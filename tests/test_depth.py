import pytest

from cx_og_research import build_parser, run


@pytest.mark.parametrize("md", ["nan", "inf", "-1"])
def test_spacing_rejects_invalid_reference_depth_before_reading_surveys(tmp_path, md):
    args = build_parser().parse_args([
        "--data-dir", str(tmp_path), "fields", "spacing", "001234567890",
        "--api", "001234567891", f"--md={md}",
    ])
    with pytest.raises(ValueError, match="Reference MD must be finite and nonnegative"):
        run(args)
