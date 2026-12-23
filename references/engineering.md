# Engineering reports

Use the configured data folder. The CLI reads the current published report under `app_ready` and checks its manifest against `pipeline_manifest.json`. If the report is missing or stale, report unavailable coverage. Other queries can still use the base Parquet files.

All three commands accept exact `--api`, `--field` and `--lease` filters. Preserve leading zeros. Text comparisons ignore case. Use `--page` and `--page-size` (1–100) until you have the relevant rows. `data.total_count` counts matches across pages.

- `engineering well-tests --api 177154058300 --interval S01` returns BSEE 5140/5142 tests by descending test date. Cite the file, page, row, test duration and units. Distinguish measured test volumes from daily rates and monthly production. Check `quality_flags` and `gravity_status`. Use Atlas properties only for `atlas_status=matched`.
- `engineering sands --field WC045 --interval S05` returns BOEM Sands Atlas properties and completion links. The API filter selects the completion well. `discovery_api` identifies the discovery well. Check `match_status` and `interval_sand_count` before attributing a sand to an interval. An Atlas value may cover several completions.
- `engineering chemistry --api 608124005600 --analyte H2S` returns WAR and APM observations by descending source date. Read `evidence_text` and cite `source_id`. Preserve the sampling point, fluid, unit, qualifier, range, evidence class and uncertainty. Separate stated test dates from report dates. A passage can describe multiple samples. For example, WAR `-205711` gives 7 ppm in the high-pressure separator and 18 ppm in the low-pressure separator. The extracted value alone cannot establish a well-wide maximum.
