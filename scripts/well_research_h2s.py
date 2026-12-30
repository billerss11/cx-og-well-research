"""Read the dated H₂S sources used by the desktop well history."""

from datetime import date

import well_research_indicator_sql as sql


H2S_DATASETS = (
    "production", "apd_main", "apd_geologic", "apm_applications", "apm_questions",
    "apm_question_responses", "war_main", "war_text", "apm_main_prop_narrative",
)
H2S_FLAGS = ("apd", "known", "apm", "yes", "war", "narrative", "chemistry")
H2S_SOURCE = "BSEE APD, APM, WAR and extracted chemistry records"
H2S_NOTES = ["History flags describe records through the cutoff. Mentions do not establish detection."]

_MENTION = r"\bh[2₂]s\b|\bhydrogen\s+sul(?:f|ph)ide\b"

_APD = """
    WITH applications AS (
        SELECT trim(SN_APD::VARCHAR) AS id, trim(API_WELL_NUMBER::VARCHAR) AS api,
            bsee_date(APD_STATUS_DT) AS date
        FROM df_apd_main
    ), permits AS (
        SELECT id, min(api) AS api
        FROM applications
        WHERE id <> '' AND api <> ''
        GROUP BY id
        HAVING count(DISTINCT api) = 1
    ), evidence AS (
        SELECT permits.api, permits.id, m.date,
            lower(trim(g.H2S_DESIGNATION)) AS code,
            try_cast(g.H2S_ACTVTN_PLAN_TVD AS DOUBLE) AS tvd
        FROM permits JOIN selected USING (api)
        JOIN applications m USING (id, api)
        JOIN df_apd_geologic g ON trim(g.SN_APD::VARCHAR) = permits.id
    )
    SELECT DISTINCT api, id, date, NULL::VARCHAR AS text,
        upper(left(code, 1)) || substr(code, 2) AS designation,
        CASE WHEN isfinite(tvd) AND tvd > 0 THEN tvd END AS activation_tvd_ft,
        'df_apd_geologic' AS source_table, 'apd_status' AS date_basis
    FROM evidence WHERE code IN ('known', 'absent', 'unknown') AND date <= ?
"""

_APM = f"""
    SELECT api, source_id::VARCHAR AS id, evidence_date AS date,
        evidence_text AS text, answer, response_code, question, date_basis,
        source_row_id::VARCHAR AS source_row_id,
        'df_apm_question_responses' AS source_table
    FROM ({sql.APM_ANSWERS}) AS evidence
    WHERE evidence_date <= ?
"""

_WAR_LINKS = """
    SELECT m.API_WELL_NUMBER AS api, m.SN_WAR, bsee_date(m.WAR_END_DT) AS date
    FROM df_WAR_main m JOIN selected s ON s.api = m.API_WELL_NUMBER
    WHERE bsee_date(m.WAR_END_DT) <= ?
"""
_WAR = f"""
    SELECT w.api, w.SN_WAR::VARCHAR AS id, w.date, r.TEXT_REMARK AS text,
        'df_WAR' AS source_table, 'war_report_end' AS date_basis
    FROM ({_WAR_LINKS}) w JOIN df_WAR r USING (SN_WAR)
    WHERE regexp_matches(r.TEXT_REMARK, '{_MENTION}', 'i')
"""

_NARRATIVE = f"""
    SELECT a.api_well_number AS api, a.application_id::VARCHAR AS id,
        coalesce(bsee_date(a.submitted_date), bsee_date(a.application_status_date)) AS date,
        n.PROCEDURAL_NARRATIVE AS text, 'df_apm_main_prop_narrative' AS source_table,
        CASE WHEN bsee_date(a.submitted_date) IS NULL THEN 'apm_status' ELSE 'apm_submitted' END AS date_basis
    FROM df_apm_applications a JOIN selected s ON s.api = a.api_well_number
    JOIN df_apm_main_prop_narrative n ON n.SN_APM = a.application_id
    WHERE date <= ? AND regexp_matches(n.PROCEDURAL_NARRATIVE, '{_MENTION}', 'i')
"""

_CHEMISTRY = f"""
    SELECT api, source_id::VARCHAR AS id, evidence_date AS date, evidence_text AS text,
        source_table, unit, fluid_context, evidence_class, qualifier,
        COLUMNS('^(value_text|source_row_id|value_start)$'),
        is_uncertain, source_date, stated_test_date, evidence_date_basis AS date_basis
    FROM ({sql.CHEMISTRY}) AS evidence
    WHERE analyte = 'H2S' AND evidence_date <= ? AND (source_date IS NULL OR source_date <= ?)
"""

_SOURCES = (
    ("apd", "APD designations", ("df_apd_main", "df_apd_geologic"), _APD,
     "SELECT api, bool_or(designation = 'Known') FROM evidence GROUP BY api"),
    ("apm", "APM questionnaire", ("df_apm_applications", "df_apm_questions", "df_apm_question_responses"), _APM,
     "SELECT api, bool_or(answer = 'yes') FROM evidence WHERE answer IS NOT NULL GROUP BY api"),
    ("war", "Well Activity Report remarks", ("df_WAR_main", "df_WAR"), _WAR, "SELECT DISTINCT api FROM evidence"),
    ("narrative", "APM procedure narratives", ("df_apm_applications", "df_apm_main_prop_narrative"), _NARRATIVE,
     "SELECT DISTINCT api FROM evidence"),
    ("chemistry", "fluid chemistry", ("chemistry",), _CHEMISTRY, "SELECT DISTINCT api FROM evidence"),
)


def h2s_history(connection, sources, cutoff: date | None, *, detail=False):
    wells, records, warnings = {}, [], []
    result = {"wells": wells, "records": records, "warnings": warnings}
    if cutoff is None:
        warnings.append("H₂S history is unavailable without a cutoff month.")
        return result

    single_well = detail and connection.execute("SELECT count(*) FROM selected").fetchone()[0] == 1
    for kind, label, required, query, summary in _SOURCES:
        if not all(name in sources for name in required):
            warnings.append(f"H₂S source unavailable: {label}.")
            continue
        params = [cutoff, cutoff] if kind == "chemistry" else [cutoff]
        if single_well and kind == "war":
            # Filter report IDs first so a single well's lookup can skip unrelated text.
            ids = connection.execute(
                f"SELECT DISTINCT SN_WAR FROM ({_WAR_LINKS}) AS links WHERE SN_WAR IS NOT NULL", params,
            ).fetchall()
            if not ids:
                continue
            placeholders = ", ".join("?" for _ in ids)
            query += f" AND r.SN_WAR IN ({placeholders})"
            params.extend(report_id for report_id, in ids)
        # Keep distinct remarks from one report in a stable order across page requests.
        statement = "SELECT DISTINCT * FROM evidence ORDER BY ALL" if detail else summary
        cursor = connection.execute(f"WITH evidence AS ({query}) {statement}", params)
        if detail:
            columns = [field[0] for field in cursor.description]
            for row in cursor.fetchall():
                record = dict(zip(columns, (value.isoformat() if isinstance(value, date) else value for value in row)))
                records.append({"kind": kind, **record})
                if kind == "apm" and record["answer"] is None:
                    continue
                flags = wells.setdefault(record["api"], dict.fromkeys(H2S_FLAGS, False))
                flags[kind] = True
                if kind == "apd" and record["designation"] == "Known":
                    flags["known"] = True
                if kind == "apm" and record["answer"] == "yes":
                    flags["yes"] = True
        else:
            for api, *positive in cursor.fetchall():
                flags = wells.setdefault(api, dict.fromkeys(H2S_FLAGS, False))
                flags[kind] = True
                if kind == "apd":
                    flags["known"] = positive[0]
                elif kind == "apm":
                    flags["yes"] = positive[0]

    records.sort(key=lambda row: (
        row["date"], row["api"], row["kind"], row["id"] or "",
        row.get("source_row_id") or "", row.get("value_start") or 0,
    ), reverse=True)
    return result


def register_h2s(well, api_type):
    parser = well.add_parser("h2s", help="Dated H₂S history for one well")
    parser.add_argument("api", type=api_type)
    parser.add_argument("--cutoff-month", help="YYYY-MM, inclusive")


def run_h2s(args, data_dir, envelope):
    from well_research_indicators import GulfEngineeringRepository

    engine = GulfEngineeringRepository(data_dir)
    data = engine.h2s([args.api], args.cutoff_month, detail=True)
    data.pop("wells")
    query = {"api": args.api, "cutoff_month": args.cutoff_month}
    result = envelope("well.h2s", query, {"api": args.api, **data}, data_dir=data_dir,
                      datasets=H2S_DATASETS, source_family=H2S_SOURCE, warnings=data["warnings"],
                      join_identifier="Exact API, permit and report identifiers with an inclusive cutoff month.",
                      units={"activation_tvd_ft": "ft"})
    engine.add_report_coverage(result, "chemistry")
    return result, 0
