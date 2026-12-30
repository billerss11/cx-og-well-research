import json

import pytest

from cx_og_research import build_parser, run


def query(data_dir, *tokens):
    args = build_parser().parse_args(["--data-dir", str(data_dir), *map(str, tokens)])
    result, status = run(args)
    assert status == 0, result
    return result


@pytest.mark.parametrize("gis_available", [False, True])
def test_platform_search_understands_compound_ids(tmp_path, write_parquet, monkeypatch, gis_available):
    rows = [
        {
            "COMPLEX_ID_NUM": complex_id, "STRUCTURE_NUMBER": number, "STRUCTURE_NAME": name,
            "STRUC_TYPE_CODE": "TLP", "BUS_ASC_NAME": "Shell", "FIELD_NAME_CODE": "GB426",
            "INSTALL_DATE": "2/5/1994", "REMOVAL_DATE": removal, "LEASE_NUMBER": "G08241",
            "AREA_CODE": "GB", "BLOCK_NUMBER": "426", "WATER_DEPTH": 2860,
            "MAJ_STRUC_FLAG": "Y", "MANNED_24_HR_FL": "Y",
        }
        for complex_id, number, name, removal in (
            ("24080", "1", "Auger", ""), ("24080", "10", "Auger B", "2025-01-01"),
            ("124080", "1", "Other", ""),
        )
    ]
    write_parquet(tmp_path, "df_gom_structure.parquet", rows)
    monkeypatch.setattr(
        "well_research_current._gdb_property_rows",
        lambda *_: (rows if gis_available else None, []),
    )
    match = query(tmp_path, "platforms", "search", "--query", "24080:1")["data"]
    assert [row["structure_name"] for row in match["rows"]] == ["Auger"]
    later = query(tmp_path, "platforms", "search", "--query", "24080:1", "--page", 2)["data"]
    assert later["rows"] == [] and later["total_count"] == 1
    match = query(tmp_path, "platforms", "search", "--query", "complex:24080", "--status", "removed")["data"]
    assert [row["structure_name"] for row in match["rows"]] == ["Auger B"]
    assert query(tmp_path, "platforms", "search", "--query", "shell")["data"]["total_count"] == 3


def test_plan_scan_checks_nonempty_pdf_in_gulf_archive_on_each_query(tmp_path):
    raw = tmp_path / "unzipped" / "ScannedDocsRawData"
    raw.mkdir(parents=True)
    (raw / "scan_plans.txt").write_text(
        "DOC_ID,REGION,LEASE_NUMBER,AREA_BLOCK,CONTROL_NUMBER,DOC_TYPE,DATE_RECEIVED,DOC_PAGES,DOC_FILESIZE\n"
        "43,Gulf of Mexico,G11111,MC 1,S-8072,EP,1/25/2022,7,123\n"
        "44,Gulf of Mexico,G11111,MC 1,S-8072,EP,1/25/2022,8,456\n",
        encoding="ascii",
    )
    archive = tmp_path / "private-archive"
    folder = archive / "PLANS" / "000"
    folder.mkdir(parents=True)
    (folder / "PLANS_43.pdf").write_bytes(b"%PDF")
    (folder / "PLANS_44.pdf").touch()
    args = ("scans", "search", "--plan", "S-8072", "--gulf-pdf-dir", archive)
    result = query(tmp_path, *args)
    assert {row["document_id"]: row["available"] for row in result["data"]["rows"]} == {"43": True, "44": False}
    assert archive.name not in json.dumps(result)
    (folder / "PLANS_44.pdf").write_bytes(b"%PDF")
    assert all(row["available"] for row in query(tmp_path, *args)["data"]["rows"])

    result = query(tmp_path, "scans", "search", "--query", "PLANS_43.pdf", "--gulf-pdf-dir", tmp_path / "offline")
    assert result["data"]["rows"][0]["available"] is None


def test_directional_scan_ignores_old_batch_and_per_api_copies(tmp_path):
    data = tmp_path / "data"
    raw = data / "unzipped" / "ScannedDocsRawData"
    raw.mkdir(parents=True)
    api = "608174095301"
    (raw / "scan_dir_surveys.txt").write_text(
        "DOC_ID,REGION,WELL_NAME,API_WELL_NUMBER,LEASE_NUMBER,RECEIPT_DATE,DOC_PAGES,DOC_FILESIZE\n"
        + "".join(f"{doc},Gulf of Mexico,TD001,{api},G14658,7/5/2005,3,123\n"
                  for doc in (129890, 129891, 129892)),
        encoding="ascii",
    )
    directional = tmp_path / "files" / "directional_surveys"
    batch = directional / "batch_1829" / "PDF" / "129"
    batch.mkdir(parents=True)
    (batch / "129890.pdf").write_bytes(b"%PDF")
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "scans.csv").write_text(
        f"DOC_ID,API\n129891,{api}\n129892,{api}\n129892,608174095302\n",
        encoding="ascii",
    )
    for doc in (129891, 129892):
        name = f"dirsurv-{doc}"
        folder = archive / api / name
        folder.mkdir(parents=True)
        (folder / f"{api}_{name}.pdf").write_bytes(b"%PDF")

    (tmp_path / "config.yaml").write_text(
        "PARQUET_FOLDER_PATH: data\nGULF_PDF_PATH: gulf\nSURVEY_ARCHIVE_PATH: archive\n"
    )
    folder = tmp_path / "gulf" / "DIRSURV" / "129"
    folder.mkdir(parents=True)
    (folder / "DIRSURV_129892.pdf").write_bytes(b"%PDF")
    result = query(data, "scans", "search", "--series", "DIRSURV")
    assert {row["document_id"]: row["available"] for row in result["data"]["rows"]} == {
        "129890": False, "129891": False, "129892": True,
    }


def test_scan_paths_match_the_selected_data_publication(tmp_path):
    data = tmp_path / "data"
    raw = data / "unzipped" / "ScannedDocsRawData"
    raw.mkdir(parents=True)
    (raw / "scan_plans.txt").write_text(
        "DOC_ID,REGION,LEASE_NUMBER,AREA_BLOCK,CONTROL_NUMBER,DOC_TYPE,DATE_RECEIVED,DOC_PAGES,DOC_FILESIZE\n"
        "43,Gulf of Mexico,G11111,MC 1,S-8072,EP,1/25/2022,7,123\n"
    )
    folder = tmp_path / "private" / "PLANS" / "000"
    folder.mkdir(parents=True)
    (folder / "PLANS_43.pdf").write_bytes(b"%PDF")
    config = tmp_path / "config.yaml"
    config.write_text("PARQUET_FOLDER_PATH: data\n")
    (tmp_path / "config.local.yaml").write_text("GULF_PDF_PATH: private\n")
    args = ("scans", "search", "--plan", "S-8072")
    result = query(data, *args)
    assert result["data"]["rows"][0]["available"] is True
    assert "private" not in json.dumps(result)
    (tmp_path / "config.local.yaml").write_text("PLAN_PDF_PATH: private/PLANS\n")
    assert query(data, *args)["data"]["rows"][0]["available"] is None
    override = query(data, *args, "--gulf-pdf-dir", tmp_path)
    assert override["data"]["rows"][0]["available"] is False
    with pytest.raises(ValueError, match="separate"):
        query(data, "--output", folder / "PLANS_43.pdf", *args)
    with pytest.raises(ValueError, match="separate"):
        query(data, "--output", raw / "scan_plans.txt", *args)
    config.write_text("PARQUET_FOLDER_PATH: other\n")
    assert query(data, *args)["data"]["rows"][0]["available"] is None
