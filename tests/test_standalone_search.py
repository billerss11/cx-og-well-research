"""Regression cases that run with no application or published CX files."""

import ast

import pytest

from conftest import SCRIPTS
from well_research_current import _rig_register, _search_terms, search_evidence


def test_runtime_layer_has_no_backend_imports():
    for path in SCRIPTS.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert "backend.app" not in source and "TestClient" not in source
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.ImportFrom):
                modules = [node.module or ""]
            elif isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            else:
                continue
            assert not {name.split(".")[0] for name in modules} & {"backend", "core", "frontend"}, path


def test_search_terms_obey_desktop_limit():
    terms = [str(i) for i in range(30)]
    assert _search_terms("\n".join(terms)) == terms
    assert _search_terms("Pipe, PIPE\r\nDrill String") == ["Pipe", "Drill String"]
    with pytest.raises(ValueError, match="30"):
        _search_terms(",".join([*terms, "extra"]))


def test_exact_word_boundaries_and_fuzzy_matches_without_shared_trigrams(tmp_path, write_parquet):
    api = "001234567890"
    write_parquet(tmp_path, "df_boreholes.parquet", [{
        "API_WELL_NUMBER": api, "WELL_NAME": "Test", "WELL_NAME_SUFFIX": "01",
        "COMPANY_NAME": "Company", "OPERATOR FIELD": "Test Field",
    }])
    write_parquet(tmp_path, "df_WAR_main.parquet", [
        {"API_WELL_NUMBER": api, "BUS_ASC_NAME": "Company", "SN_WAR": str(i),
         "WAR_START_DT": "2000-01-01", "WAR_END_DT": "2000-01-02"} for i in range(3)
    ])
    write_parquet(tmp_path, "df_WAR.parquet", [
        {"SN_WAR": str(i), "TEXT_REMARK": text}
        for i, text in enumerate(["fired", "fire hazard", "ABXDE"])
    ])
    write_parquet(tmp_path, "df_apd_apm_att.parquet", [
        {"API_WELL_NUMBER": api, "BUS_ASC_NAME": "Company", "Source": "APM",
         "ATT_EXTENSION": ".pdf", "ATT_NAME": name} for name in ["fire.pdf", "fire.pdf", "fire_report"]
    ])
    exact = search_evidence(tmp_path, "fire")
    assert exact["match_totals"] == {
        "distinct_wells": 1, "distinct_war_matches": 1,
        "raw_attachment_rows": 2, "collapsed_attachment_rows": 1,
    }
    fuzzy = search_evidence(tmp_path, "ABCDE", threshold=80, match_mode="fuzzy")
    assert fuzzy["match_totals"]["distinct_war_matches"] == 1
    assert fuzzy["rows"][0]["best_match_score"] == 80


def test_register_matches_only_unambiguous_integral_keys(tmp_path, write_parquet):
    write_parquet(tmp_path, "df_apm_rig_view.parquet", [
        {"RIG_ID_NUM": key, "RIG_NAME": name, "RIG_TYPE_CODE": "T",
         "ABS_CERT_EXPR_DT": "2001-01-01", "CG_CERT_EXPR_DT": "2001-02-01"}
        for key, name in [(123, "A"), (456, "B"), (456, "C")]
    ])
    rows = [{"source_family": "APM", "rig_id": value} for value in ("123.0", "123.4", "456.0", None)]
    rows.append({"source_family": "APD", "rig_id": "123"})
    matched = _rig_register(tmp_path, rows)
    assert list(matched) == ["123.0"]
    assert matched["123.0"]["rig_name"] == "A"
