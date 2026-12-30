"""Search public scan catalogues and check for local copies without opening PDFs."""
from __future__ import annotations

import re
from pathlib import Path
from typing import NamedTuple

import duckdb

from well_research_config import DATASETS
from well_research_current import ResearchDataError
from well_research_sources import Sources
from well_research_settings import publication_paths


class ScanCatalog(NamedTuple):
    source: str
    description: str
    reference: str
    date: str = "DOC_IMPORTED_DATE"


# Only these known source files and column names may be used in catalogue queries.
CATALOGS = {
    "WELL": ScanCatalog("well_files", "WELL_NAME", "API_WELL_NUMBER LEASE_NUMBER"),
    "WPT": ScanCatalog("well_potential_tests", "WELL_NAME", "API_WELL_NUMBER LEASE_NUMBER", "TEST_DATE"),
    "DIRSURV": ScanCatalog("dir_surveys", "WELL_NAME", "API_WELL_NUMBER LEASE_NUMBER", "RECEIPT_DATE"),
    "PIPEMAPS": ScanCatalog("pipeline_maps", "DOC_TYPE", "SEGMENT_NUMBER ORIG_LEASE_NUMBER DEST_LEASE_NUMBER", "DOC_DATE"),
    "ROW": ScanCatalog("row", "DOC_TYPE", "SEGMENT_NUMBER ROW_NUMBER", "DOC_DATE"),
    "PLANS": ScanCatalog("plans", "DOC_TYPE", "CONTROL_NUMBER LEASE_NUMBER AREA_BLOCK", "DATE_RECEIVED"),
    "ACTIVE-INACTIVE": ScanCatalog("active_inactive_leases", "DOC_TYPE", "LEASE_NUMBER DOC_BAR_CODE"),
    "ADJUD": ScanCatalog("adjudication_files", "DOC_TYPE DATA_SET", "LEASE_NUMBER DOC_BAR_CODE", "DOC_DATE"),
    "EXPLEASE": ScanCatalog("expired_leases", "DOC_TYPE", "LEASE_NUMBER AREA_BLOCK"),
    "RENLEASES": ScanCatalog("renleases", "DOC_TYPE", "LEASE_NUMBER DOC_BAR_CODE"),
    "SOPSOO": ScanCatalog("sop_soo", "", "LEASE_NUMBER", "DOC_DATE"),
    "COLLATERAL": ScanCatalog("collateral_files", "DOC_TYPE COMPANY_NAME", "BOND_NUMBER LEASE_NUMBER COMPANY_NUMBER", "DOC_DATE"),
    "COMPANY": ScanCatalog("company_files", "COMPANY_NAME DOC_TYPE", "COMPANY_NUMBER DOC_BAR_CODE", "APPROVED_DATE"),
    "GGPERMITS": ScanCatalog("gg_permits", "DOC_TYPE APPLICANT_NAME", "PERMIT_NUMBER", "DOC_DATE"),
    "UNITS": ScanCatalog("units", "UNIT_NAME RESERVOIR_NAME", "UNIT_NUMBER OCS_NUMBER"),
}

SCOPES = {
    "plan": ("CONTROL_NUMBER", ("PLANS",)),
    "well": ("API_WELL_NUMBER", ("WELL", "WPT", "DIRSURV")),
    "lease": ("LEASE_NUMBER", ("ACTIVE-INACTIVE", "ADJUD", "EXPLEASE", "RENLEASES",
                               "SOPSOO", "COLLATERAL", "PLANS", "UNITS", "WELL", "WPT",
                               "DIRSURV", "PIPEMAPS")),
    "segment": ("SEGMENT_NUMBER", ("PIPEMAPS", "ROW")),
    "company": ("COMPANY_NUMBER", ("COMPANY", "COLLATERAL")),
}


def _label(columns: str) -> str:
    values = ", ".join(f"NULLIF(trim({column}), '')" for column in columns.split())
    return f"concat_ws(' · ', {values})" if values else "''"


def _record_filter(series: str, column: str) -> str:
    if column == "LEASE_NUMBER":
        if series == "PIPEMAPS":
            return "? IN (upper(trim(ORIG_LEASE_NUMBER)), upper(trim(DEST_LEASE_NUMBER)))"
        if series in ("ADJUD", "UNITS"):
            # Some adjudication entries use periods between lease numbers.
            field = "OCS_NUMBER" if series == "UNITS" else column
            return rf"list_contains(regexp_split_to_array(upper(trim({field})), '[,.;\s]+'), ?)"
    if column == "COMPANY_NUMBER":
        return "ltrim(trim(COMPANY_NUMBER), '0') = ltrim(?, '0') AND trim(COMPANY_NUMBER) <> ''"
    if column == "SEGMENT_NUMBER":
        # Keep explicit segments such as 1667/1669 and 0356. Never expand ranges.
        return r"""list_contains(list_transform(
            regexp_split_to_array(trim(SEGMENT_NUMBER), '[-/\s]+'),
            part -> ltrim(part, '0')
        ), ltrim(?, '0')) AND trim(SEGMENT_NUMBER) <> ''"""
    return f"upper(trim({column})) = ?"




WELL_SOURCES = {"WELL": "scan_well_files", "WPT": "well_potential_tests", "DIRSURV": "directional_surveys"}


def well_counts(data_dir, api):
    counts = {}
    for series, key in WELL_SOURCES.items():
        path = data_dir / DATASETS[key]
        column = "SOURCE_API" if series == "WELL" else "API_WELL_NUMBER"
        counts[series] = Sources(data_dir)._rows(
            f"SELECT count(*) AS n FROM read_parquet(?) WHERE trim({column}) = ?", [str(path), api]
        )[0]["n"] if path.is_file() else None
    return counts


def _local_pdf_available(row: dict, root: Path | None) -> bool | None:
    if root is None:
        return None
    series, document_id = row["series"], int(row["document_id"])
    try:
        root = root.expanduser().resolve()
        if not root.is_dir():
            return None
        path = (root / series / f"{document_id // 1000:03d}" / f"{series}_{document_id}.pdf").resolve()
        return path.is_relative_to(root) and path.is_file() and path.stat().st_size > 0
    except (OSError, RuntimeError):
        return None


def register(commands):
    group = commands.add_parser("scans", help="Scanned public document metadata by series, ID or entity")
    subs = group.add_subparsers(dest="action", required=True)
    subs.add_parser("list")
    search = subs.add_parser("search")
    scope = search.add_mutually_exclusive_group()
    scope.add_argument("--series", type=str.upper, choices=sorted(CATALOGS))
    for name in SCOPES:
        scope.add_argument("--" + name)
    search.add_argument("--query", default="", help="Document number, filename, description or reference")
    search.add_argument("--page", type=int, default=1)
    search.add_argument("--page-size", type=int, default=25)
    search.add_argument("--gulf-pdf-dir", type=Path, help="Gulf archive containing the series directories")


def _catalogue(data_dir, name):
    key = WELL_SOURCES.get(name)
    if key and (data_dir / DATASETS[key]).is_file():
        return data_dir / DATASETS[key]
    return data_dir / "unzipped" / "ScannedDocsRawData" / f"scan_{CATALOGS[name].source}.txt"


def _query(data_dir, name, column, value):
    source = _catalogue(data_dir, name)
    if not source.is_file():
        return None
    params = [str(source)]
    if source.suffix == ".parquet":
        table = "read_parquet(?)"
        if name == "WELL":
            table = "(SELECT *, SOURCE_API AS API_WELL_NUMBER FROM read_parquet(?))"
    else:
        table = "read_csv(?, header=true, all_varchar=true, encoding='latin-1')"
    catalog = CATALOGS[name]
    match = ""
    if column == "CONTROL_NUMBER":
        if not re.fullmatch("[A-Z]+-[0-9]+", value):
            raise ValueError("Plan control should look like S-8072")
        match = r"""AND regexp_full_match(upper(trim(CONTROL_NUMBER)),
                     '[A-Z]+-[0-9]+(\s*[,/]\s*[A-Z]+-[0-9]+)*')
                   AND list_contains(list_transform(regexp_split_to_array(upper(trim(CONTROL_NUMBER)), '\s*[,/]\s*'),
                        part -> regexp_replace(part, '-0*([0-9]+)$', '-\1')), ?)"""
        params.append(re.sub(r"-0*([0-9]+)$", r"-\1", value))
    elif column:
        match = "AND " + _record_filter(name, column)
        params.append(value)
    if name in WELL_SOURCES:
        well = "trim(API_WELL_NUMBER) AS reported_api, trim(LEASE_NUMBER) AS lease,"
    else:
        well = "NULL AS reported_api, NULL AS lease,"
    sql = f"""
        SELECT '{name}' AS series, trim(DOC_ID::VARCHAR) AS document_id,
               {_label(catalog.description)} AS description, {_label(catalog.reference)} AS reference,
               {well} '{catalog.date}' AS date_basis, trim({catalog.date}::VARCHAR) AS date,
               try_cast(DOC_PAGES AS BIGINT) AS pages, try_cast(DOC_FILESIZE AS BIGINT) AS file_bytes
        FROM {table}
        WHERE trim(REGION) IN ('Gulf of America','Gulf of Mexico')
          AND regexp_full_match(trim(DOC_ID::VARCHAR), '[1-9][0-9]{{0,8}}') {match}
    """
    return sql, params


def run(args, data_dir, envelope):
    missing = []
    if args.output:
        destination = args.output.resolve()
        if (destination.suffix.lower() == ".pdf" or destination.name.lower() == "scans.csv"
                or any(destination == _catalogue(data_dir, name).resolve() for name in CATALOGS)):
            raise ValueError("Choose a result file separate from the scan catalogues and PDFs.")
    if args.action == "list":
        selected = list(CATALOGS)
        data = [{"series": k, "status": "available" if _catalogue(data_dir, k).is_file() else "unavailable",
                 "date_basis": v.date, "reference_columns": v.reference.split()} for k, v in CATALOGS.items()]
    else:
        if min(args.page, args.page_size) < 1:
            raise ValueError("Page and page size must be positive")
        scope = next((k for k in SCOPES if getattr(args, k) is not None), None)
        value = getattr(args, scope).strip().upper() if scope else None
        if scope and not value:
            raise ValueError("An exact identifier is required")
        if not scope and not args.series:
            filename = re.fullmatch(r"([A-Z-]+)_[1-9][0-9]{0,8}\.PDF", args.query.strip().upper())
            if not filename or filename[1] not in CATALOGS:
                raise ValueError("Specify a series, entity, or a complete scan label such as DIRSURV_129890.pdf")
            args.series = filename[1]
        column, selected = SCOPES[scope] if scope else (None, (args.series,))
        queries, params = [], []
        for name in selected:
            pair = _query(data_dir, name, column, value)
            if pair is None:
                missing.append(name)
            else:
                queries.append(pair[0])
                params.extend(pair[1])
        if not queries:
            raise ResearchDataError("No requested scan catalogue is available: " + ", ".join(missing))
        sql = f"SELECT * FROM ({' UNION ALL '.join(queries)}) AS scans"
        query = args.query.strip().upper()
        if query:
            sql += """ WHERE document_id=? OR series || '_' || document_id || '.PDF'=?
                       OR contains(upper(reference), ?) OR contains(upper(description), ?)"""
            params.extend([query] * 4)
        with duckdb.connect() as db:
            db.execute("CREATE TEMP TABLE matching AS " + sql, params)
            total = db.execute("SELECT count(*) FROM matching").fetchone()[0]
            result = db.execute("""SELECT * FROM matching ORDER BY document_id=? DESC, series,
                                   document_id::BIGINT DESC, reference LIMIT ? OFFSET ?""",
                                [query, args.page_size, (args.page-1)*args.page_size])
            columns = [d[0] for d in result.description]
            rows = [dict(zip(columns, row)) for row in result.fetchall()]
        archive = args.gulf_pdf_dir or publication_paths(data_dir, ("GULF_PDF_PATH",)).get("GULF_PDF_PATH")
        for row in rows:
            row["available"] = _local_pdf_available(row, archive)
        data = {"rows": rows, "total_count": total, "page": args.page, "page_size": args.page_size}
    request = {key: value for key, value in vars(args).items() if key not in {"output", "data_dir", "gulf_pdf_dir"}}
    result = envelope("scans." + args.action, request, data, data_dir=data_dir, datasets=[],
                      source_family="BSEE Gulf scanned document catalogues", join_identifier="Series and DOC_ID",
                      warnings=["Unavailable scan catalogues: " + ", ".join(missing)] if missing else [],
                      units={"pages": "pages", "file_bytes": "bytes"})
    for name in selected:
        path = _catalogue(data_dir, name)
        result["provenance"]["datasets"].append(path.name)
        result["coverage"].append({"source": path.name, "series": name, "family": "documents",
                                   "status": "available" if path.is_file() else "unavailable",
                                   "required": False, "record_count": None})
    return result, 0
