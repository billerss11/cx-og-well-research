"""Search published WAR passages and read compiled well activity reports."""

from __future__ import annotations

import json
import os
from pathlib import Path

from well_research_core import ResearchDataError


EMBEDDING_MODEL = "Qwen/Qwen3-Embedding-0.6B"
RERANKER_MODEL = "Qwen/Qwen3-Reranker-0.6B"
INDEX_POINTER = "current_qwen_qwen3-embedding-0.6b.json"
RESULT_LIMIT = 10
CANDIDATE_COUNT = 40
QWEN_QUERY_PROMPT = (
    "Instruct: Given a well activity report search query, retrieve relevant "
    "offshore oil and gas WAR activity report passages that match the "
    "operation, equipment, test, failure, or well issue described.\n"
    "Query: "
)


def register(evidence_commands, well_commands, exact_api):
    semantic = evidence_commands.add_parser("semantic", help="Rank published WAR passages with local models")
    semantic.add_argument("query")
    semantic.add_argument("--index-root", type=Path, help="Directory containing the published index pointer")
    semantic.add_argument("--model-cache", type=Path, help="Directory containing the local Hugging Face caches")
    report = well_commands.add_parser("war-report", help="Read the compiled WAR text for one exact API")
    report.add_argument("api_well_number", type=exact_api)
    report.add_argument("--documents-dir", type=Path, help="Directory containing the compiled WAR documents")


def _index_artifacts(root):
    root = root.resolve()
    pointer = root / INDEX_POINTER
    if not pointer.is_file():
        raise ResearchDataError("The active WAR semantic index pointer is missing. Use --index-root to locate it.")
    try:
        relative = json.loads(pointer.read_text(encoding="utf-8"))["index_dir"]
        if not isinstance(relative, str) or not relative:
            raise ValueError
        index_dir = (root / relative.replace("\\", "/")).resolve()
        if not index_dir.is_relative_to(root):
            raise ValueError
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ResearchDataError("The active WAR semantic index pointer is invalid.") from exc

    manifest_path = index_dir / "manifest.json"
    index_path = index_dir / "index.faiss"
    metadata_path = index_dir / "metadata.duckdb"
    if not metadata_path.is_file():
        metadata_path = index_dir / "chunks.parquet"
    for path in (manifest_path, index_path, metadata_path):
        if not path.is_file():
            raise ResearchDataError(f"Required WAR semantic index artifact is missing: {path.name}.")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest["model_name"] != EMBEDDING_MODEL:
            raise ValueError
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ResearchDataError("The WAR semantic index manifest does not identify the desktop embedding model.") from exc
    return manifest, index_path, metadata_path


def _load_models(cache_root):
    if not cache_root.is_dir():
        raise ResearchDataError("The local WAR model cache is missing. Use --model-cache to locate it.")
    os.environ.update(
        HF_HOME=str(cache_root), HF_HUB_CACHE=str(cache_root / "hub"),
        SENTENCE_TRANSFORMERS_HOME=str(cache_root / "sentence_transformers"),
        HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
    )
    import torch
    from sentence_transformers import CrossEncoder, SentenceTransformer

    device = "cuda" if torch.cuda.is_available() else "cpu"
    local = {
        "device": device, "cache_folder": os.environ["SENTENCE_TRANSFORMERS_HOME"],
        "local_files_only": True,
    }
    try:
        encoder = SentenceTransformer(EMBEDDING_MODEL, **local)
    except OSError as exc:
        raise ResearchDataError(f"The local WAR model cache does not contain {EMBEDDING_MODEL}.") from exc
    try:
        reranker = CrossEncoder(
            RERANKER_MODEL, **local, trust_remote_code=True,
            model_kwargs={"dtype": torch.float16} if device == "cuda" else {},
        )
    except OSError as exc:
        raise ResearchDataError(f"The local WAR model cache does not contain {RERANKER_MODEL}.") from exc
    return encoder, reranker


def _candidates(metadata_path, scores, vector_ids):
    import pandas as pd

    if not vector_ids:
        return []
    if metadata_path.suffix == ".duckdb":
        import duckdb

        placeholders = ", ".join("?" for _ in vector_ids)
        with duckdb.connect(str(metadata_path), read_only=True) as db:
            rows = db.execute(f"SELECT * FROM chunks WHERE vector_id IN ({placeholders})", vector_ids).fetchdf()
    else:
        rows = pd.read_parquet(metadata_path)
        if "vector_id" not in rows:
            rows = rows.iloc[vector_ids].assign(vector_id=vector_ids)
        rows = rows[rows["vector_id"].isin(vector_ids)]
    rows_by_id = rows.set_index("vector_id").to_dict("index")

    def text(value):
        if pd.isna(value):
            return None
        if isinstance(value, pd.Timestamp):
            return value.isoformat()
        return str(value).strip() or None

    candidates = []
    for rank, (score, vector_id) in enumerate(zip(scores, vector_ids), 1):
        if vector_id not in rows_by_id:
            raise ResearchDataError(f"The published WAR metadata lacks FAISS vector ID {vector_id}.")
        row = rows_by_id[vector_id]
        passage = text(row.get("chunk_text")) or ""
        candidates.append({
            "rank": rank, "vector_rank": rank, "vector_score": float(score), "rerank_score": None,
            "chunk_id": text(row.get("chunk_id")) or "",
            "api_well_number": text(row.get("API_WELL_NUMBER")) or "",
            "report_id": text(row.get("SN_WAR")) or "",
            "start_date": text(row.get("WAR_START_DT")), "end_date": text(row.get("WAR_END_DT")),
            "operator_name": text(row.get("BUS_ASC_NAME")), "field_name": text(row.get("OPERATOR FIELD")),
            "passage": passage, "preview": text(row.get("text_preview")) or passage[:320],
        })
    return candidates


def _semantic(query, index_root, model_cache):
    manifest, index_path, metadata_path = _index_artifacts(index_root)
    import faiss
    import numpy as np

    index = faiss.read_index(str(index_path))
    encoder, reranker = _load_models(model_cache)
    candidates = []
    if index.ntotal:
        vector = np.asarray(encoder.encode(
            [query], prompt=QWEN_QUERY_PROMPT, batch_size=1, convert_to_numpy=True,
            normalize_embeddings=True, show_progress_bar=False,
        ), dtype=np.float32)
        norms = np.linalg.norm(vector, axis=1, keepdims=True)
        scores, ids = index.search(vector / np.where(norms == 0, 1, norms), min(CANDIDATE_COUNT, index.ntotal))
        valid = ids[0] >= 0
        candidates = _candidates(metadata_path, scores[0][valid], ids[0][valid].tolist())

    reranked = []
    if candidates:
        pairs = [(query, row["passage"]) for row in candidates]
        scores = np.asarray(reranker.predict(pairs, batch_size=8, show_progress_bar=False), dtype=np.float32).reshape(-1)
        ranked = sorted(range(len(candidates)), key=lambda i: float(scores[i]), reverse=True)[:RESULT_LIMIT]
        reranked = [dict(candidates[i], rank=rank, rerank_score=float(scores[i])) for rank, i in enumerate(ranked, 1)]
    return {
        "query": query, "vector_results": candidates[:RESULT_LIMIT], "reranked_results": reranked,
        "result_limit": RESULT_LIMIT, "candidate_count": len(candidates),
        "index": {
            "version": manifest.get("version_label") or index_path.parent.name,
            "model_name": EMBEDDING_MODEL, "created_at": manifest.get("created_at"),
        },
        "reranker_model": RERANKER_MODEL, "result_kind": "candidate_passages",
    }, metadata_path.name


def compiled_report_path(root, api):
    if len(api) != 12 or not api.isascii() or not api.isdigit():
        return None
    root = root.resolve()
    try:
        candidate = (root / f"api_{api[:4]}" / f"WAR_{api}.txt").resolve()
        if candidate.is_relative_to(root) and candidate.is_file() and candidate.stat().st_size:
            return candidate
    except (OSError, RuntimeError):
        pass
    return None


def _report(root, api):
    if not root.is_dir():
        return None, "The compiled WAR documents directory is missing. Use --documents-dir to locate it."
    path = compiled_report_path(root, api)
    if path is None:
        return None, "No compiled WAR report is available for this API in the selected collection."
    try:
        with path.open(encoding="utf-8", newline="") as report:
            return report.read(), None
    except (OSError, UnicodeError):
        return None, "The compiled WAR report could not be read as UTF-8."


def run(args, data_dir, envelope):
    files = data_dir.parent / "files"
    if args.action == "war-report":
        api = args.api_well_number
        root = (args.documents_dir or files / "war_documents").expanduser()
        if args.output and args.output.resolve().is_relative_to(root.resolve()):
            raise ValueError("Save the result outside the compiled WAR directory.")
        text, warning = _report(root, api)
        filename = f"WAR_{api}.txt"
        result = envelope(
            "well.war-report", {"api_well_number": api},
            {"api_well_number": api, "report_available": text is not None, "report_text": text},
            data_dir=data_dir, datasets=[], source_family="BSEE compiled Well Activity Reports",
            join_identifier="API well number", warnings=[warning] if warning else [],
        )
        result["provenance"]["datasets"] = [filename]
        result["coverage"].append({
            "source": filename, "family": "Compiled WAR report", "required": True,
            "status": "available" if text is not None else "unavailable",
            "record_count": 1 if text is not None else None,
        })
        return result, 3 if warning else 0

    if not 3 <= len(args.query.strip()) <= 500:
        raise ValueError("A WAR semantic query must contain 3 to 500 characters.")
    query = " ".join(args.query.split())
    index_root = (args.index_root or files / "war_semantic_index").expanduser()
    model_cache = (args.model_cache or files / "huggingface_cache").expanduser().resolve()
    if args.output and any(args.output.resolve().is_relative_to(root.resolve()) for root in (model_cache, index_root)):
        raise ValueError("Save the result outside the WAR index and model directories.")
    warnings = ["Review candidate passages against the cited WAR records before confirming an event."]
    data = None
    datasets = []
    try:
        data, metadata = _semantic(query, index_root, model_cache)
        datasets = ["df_WAR.parquet", "df_WAR_main.parquet", "manifest.json", "index.faiss", metadata]
    except ResearchDataError as exc:
        warnings = [str(exc)]
    except ImportError as exc:
        dependency = (exc.name or "a local model or index package").split(".")[0]
        warnings = [f"WAR semantic search requires {dependency} in the active Python environment."]
    except Exception as exc:
        warnings = [f"The published WAR index or cached models could not complete the search ({type(exc).__name__})."]
    result = envelope(
        "evidence.semantic", {"query": query}, data, data_dir=data_dir, datasets=[],
        source_family="BSEE Well Activity Report Semantic Index", join_identifier="SN_WAR → API_WELL_NUMBER",
        warnings=warnings, derived_fields={
            "vector_score": "Cosine similarity from the configured embedding model",
            "rerank_score": "Cross-encoder relevance score on its native scale",
        },
    )
    result["provenance"]["datasets"] = datasets
    result["coverage"].append({
        "source": "Published WAR semantic index and local models", "family": "WAR semantic search",
        "required": True, "status": "available" if data is not None else "unavailable", "record_count": None,
    })
    return result, 0 if data is not None else 3
