import json
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from cx_og_research import build_parser, run
import well_research_war as war


def _run(data_dir, *arguments):
    return run(build_parser().parse_args(["--data-dir", str(data_dir), *arguments]))


@pytest.fixture
def published_index(tmp_path):
    index = tmp_path / "versions" / "test-version"
    index.mkdir(parents=True)
    (tmp_path / war.INDEX_POINTER).write_text(json.dumps({"index_dir": r"versions\test-version"}))
    (index / "manifest.json").write_text(json.dumps({
        "model_name": war.EMBEDDING_MODEL, "created_at": "2026-01-01T00:00:00Z",
    }))
    (index / "index.faiss").touch()
    (index / "chunks.parquet").touch()
    return index


def test_semantic_returns_two_rankings_with_full_passages(tmp_path, published_index, write_parquet, monkeypatch):
    first_passage = "Ran pipe and circulated returns. " * 20
    second_passage = "No returns during circulation. " * 20
    write_parquet(published_index, "chunks.parquet", [
        {"vector_id": 7, "chunk_id": "ch-b", "SN_WAR": "3", "API_WELL_NUMBER": "012345678901",
         "chunk_text": second_passage, "local_path": str(tmp_path)},
        {"vector_id": 2, "chunk_id": "ch-a", "SN_WAR": "6", "API_WELL_NUMBER": "012345678902",
         "chunk_text": first_passage, "local_path": str(tmp_path)},
    ])

    def search(query_vector, n):
        np.testing.assert_allclose(query_vector, [[0.6, 0.8]])
        assert n == 3
        return np.array([[0.98, 0.83, -1.0]]), np.array([[2, 7, -1]])

    def encode(queries, **kwargs):
        assert queries == ["lost returns"]
        assert kwargs["prompt"] == war.QWEN_QUERY_PROMPT
        assert kwargs["normalize_embeddings"]
        return [[3.0, 4.0]]

    def predict(pairs, **kwargs):
        assert pairs == [("lost returns", first_passage.strip()), ("lost returns", second_passage.strip())]
        assert kwargs == {"batch_size": 8, "show_progress_bar": False}
        return [0.2, 0.9]

    fake_faiss = SimpleNamespace(read_index=lambda _: SimpleNamespace(ntotal=3, search=search))
    monkeypatch.setitem(sys.modules, "faiss", fake_faiss)
    monkeypatch.setattr(war, "_load_models", lambda _: (SimpleNamespace(encode=encode), SimpleNamespace(predict=predict)))
    result, status = _run(tmp_path, "evidence", "semantic", " lost   returns ", "--index-root", str(tmp_path))
    assert status == 0
    data = result["data"]
    assert data["result_kind"] == "candidate_passages"
    assert data["index"]["version"] == "test-version"
    assert data["candidate_count"] == 2
    assert [row["chunk_id"] for row in data["vector_results"]] == ["ch-a", "ch-b"]
    assert [row["chunk_id"] for row in data["reranked_results"]] == ["ch-b", "ch-a"]
    first = data["reranked_results"][0]
    assert first["rank"] == 1 and first["vector_rank"] == 2
    assert first["rerank_score"] == pytest.approx(0.9)
    assert first["passage"] == second_passage.strip()
    assert "local_path" not in first and str(tmp_path) not in str(result)


def test_semantic_reports_missing_faiss(tmp_path, published_index, monkeypatch):
    monkeypatch.setitem(sys.modules, "faiss", None)
    result, status = _run(tmp_path, "evidence", "semantic", "lost returns", "--index-root", str(tmp_path))
    assert status == 3 and result["data"] is None
    assert result["coverage"][0]["status"] == "unavailable"
    assert "faiss" in result["warnings"][0]
    assert str(tmp_path) not in str(result)


def test_semantic_reports_missing_published_pointer(tmp_path):
    result, status = _run(tmp_path, "evidence", "semantic", "lost returns", "--index-root", str(tmp_path))
    assert status == 3 and "index pointer is missing" in result["warnings"][0]


def test_semantic_reports_missing_cache_without_creating_it(tmp_path):
    cache = tmp_path / "model-cache"
    with pytest.raises(war.ResearchDataError, match="model cache is missing"):
        war._load_models(cache)
    assert not cache.exists()


def test_report_returns_full_text_and_preserves_line_endings(tmp_path):
    api = "012345678901"
    bucket = tmp_path / "api_0123"
    bucket.mkdir()
    text = "Well Activity Report: 012345678901\r\n\r\nDate: 2026-01-01\r\nRecorded ±3 ft.\r\n"
    (bucket / f"WAR_{api}.txt").write_bytes(text.encode("utf-8"))
    result, status = _run(tmp_path, "well", "war-report", api, "--documents-dir", str(tmp_path))
    assert status == 0
    assert result["data"] == {"api_well_number": api, "report_available": True, "report_text": text}
    assert result["provenance"]["datasets"] == [f"WAR_{api}.txt"]
    assert str(tmp_path) not in str(result)


def test_report_flags_unavailable_and_unreadable_documents(tmp_path):
    api = "012345678901"
    result, status = _run(tmp_path, "well", "war-report", api, "--documents-dir", str(tmp_path))
    assert status == 3 and "No compiled WAR report" in result["warnings"][0]
    assert not result["data"]["report_available"] and result["data"]["report_text"] is None

    bucket = tmp_path / "api_0123"
    bucket.mkdir()
    (bucket / f"WAR_{api}.txt").write_bytes(b"\xff")
    result, status = _run(tmp_path, "well", "war-report", api, "--documents-dir", str(tmp_path))
    assert status == 3 and "could not be read as UTF-8" in result["warnings"][0]


def test_war_publications_cannot_be_used_as_output(tmp_path, published_index):
    api = "012345678901"
    doc = tmp_path / "api_0123" / f"WAR_{api}.txt"
    doc.parent.mkdir()
    doc.write_text("original")
    with pytest.raises(ValueError, match="outside"):
        _run(tmp_path, "--output", str(doc), "well", "war-report", api, "--documents-dir", str(tmp_path))
    manifest = published_index / "manifest.json"
    with pytest.raises(ValueError, match="outside"):
        _run(tmp_path, "--output", str(manifest), "evidence", "semantic", "lost returns",
             "--index-root", str(tmp_path))
    assert doc.read_text() == "original" and json.loads(manifest.read_text())["model_name"] == war.EMBEDDING_MODEL


def test_war_rows_link_only_their_own_compiled_document(tmp_path, write_parquet):
    data = tmp_path / "data"
    data.mkdir()
    api = "012345678901"
    write_parquet(data, "df_WAR_main.parquet", [dict(
        API_WELL_NUMBER=api, SN_WAR="-1", WAR_START_DT="2010-01-01", WAR_END_DT="2010-01-07",
        RIG_NAME="Rig", BUS_ASC_NAME="Operator", MMS_COMPANY_NUM="1", WATER_DEPTH=40, RKB_ELEVATION=10,
        BOP_TEST_DATE=None, RAM_TST_PRSS=None, ANNULAR_TST_PRSS=None,
    )])
    write_parquet(data, "df_WAR.parquet", [dict(SN_WAR="-1", TEXT_REMARK="Tested")])
    page, _ = _run(data, "well", "war", api)
    assert page["data"]["rows"][0]["report_available"] is False
    legacy, status = _run(data, "well", "war", api[1:])
    assert status == 0 and not legacy["data"]["rows"]
    doc = tmp_path / "files" / "war_documents" / "api_0123" / f"WAR_{api}.txt"
    doc.parent.mkdir(parents=True)
    doc.write_text("Compiled")
    row, _ = _run(data, "well", "war-record", api, "-1")
    assert row["data"]["report_available"] is True
    with pytest.raises(ValueError, match="outside"):
        _run(data, "--output", str(doc), "well", "war", api)


def test_war_missing_collection_does_not_replace_a_saved_result(tmp_path, monkeypatch):
    from cx_og_research import main

    output = tmp_path / "prior.json"
    output.write_text("original")
    monkeypatch.setattr("sys.argv", [
        "cli", "--data-dir", str(tmp_path), "--output", str(output),
        "well", "war-report", "012345678901", "--documents-dir", str(tmp_path / "missing"),
    ])
    assert main() == 3 and output.read_text() == "original"
