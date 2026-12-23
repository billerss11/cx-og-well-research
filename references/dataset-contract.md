# Dataset Contract

Use `doctor` when the data path is uncertain; `tables list` for availability; `tables describe <table>` for columns/units/aliases; `tables rank <table> <alias-or-column> --direction asc|desc` for reproducible rankings.

The catalog defines each Parquet key, filename, family, required flag, expected columns, identifiers, units, and aliases. Missing/invalid required data makes a command unavailable; missing optional data yields partial `coverage` plus a warning.

`doctor` lists unregistered Parquet files separately. `doctor --publication` also checks a successful `pipeline_manifest.json` against file names, row counts, sizes and columns.

Base queries work with the Parquet files alone. Engineering queries read the published reports selected by `app_ready/current.json` and require a matching pipeline manifest. Well summaries and dossiers use `.etl_state.json` with that manifest for correction history. An empty `corrections` list means the available history contains no applied changes for the API. A null value means the CLI could not verify the history.

For rankings, report requested alias, resolved column, direction, units, count, and sampled rows; inspect the leading API/asset before strong claims. Preserve scalar latitude/longitude columns and units. Map payloads, geometry, GeoJSON, bathymetry, shelf layers, and map-only coordinate systems are excluded.
