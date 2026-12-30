# Dataset Contract

Use `doctor` when the data path is uncertain; `tables list` for availability; `tables describe <table>` for columns/units/aliases; `tables rank <table> <alias-or-column> --direction asc|desc` for reproducible rankings.

The catalog defines each Parquet key, filename, family, required flag, expected columns, identifiers, units, and aliases. Missing/invalid required data makes a command unavailable; missing optional data yields partial `coverage` plus a warning.

`doctor` lists unregistered Parquet files separately. Check `data.engineering.available_count` and individual report statuses even when required base files pass. `doctor --publication` also checks a successful `pipeline_manifest.json` against file names, row counts, sizes and columns.

Base queries work with the Parquet files alone. Engineering queries read the published reports selected by `app_ready/current.json` and require a matching pipeline manifest. Well summaries and dossiers use `.etl_state.json` with that manifest for correction history. An empty `corrections` list means the available history contains no applied changes for the API. A null value means the CLI could not verify the history.

For rankings, report requested alias, resolved column, direction, units, count, and sampled rows; inspect the leading API/asset before strong claims. Preserve scalar latitude/longitude columns and units. Map payloads, geometry, GeoJSON, rendered terrain layers and map-only coordinate systems are excluded.

`tables rank bhp` orders the original reported numbers, including flagged readings. Inspect `sample_units` for each row in the ranking or table description. For comparisons of screened absolute pressures, use the [engineering reports](engineering.md).

## Numerical inputs

Use the existing `cxstreamlit` environment. Query code and geology SQL ship with this skill. The skill reads data from the configured folder and never starts the desktop server. The numerical modules use DuckDB, PyArrow, NumPy, pandas, Pydantic 2, wellpathpy, PyProj, Shapely 2, Rasterio and Pyogrio. Asset attribute fallbacks can use Fiona. The CLI loads spatial libraries only for the relevant numerical commands.

`spatial terrain` lists raster versions and vertical references. `scans list` reports scan catalogue availability. `history active` and platform events use the published `platforms/details.parquet` inventory. See [spatial.md](spatial.md) for optional geodatabases and datum grids.

For [field reports](field-reports.md), check the BOEM reserve publication separately from the dated Sands Atlas and monthly production files. The `sand_history` and `sand_completion_history` tables expose the underlying Atlas records.

The [NAMSS catalog and BOEM seafloor anomalies](spatial.md) have separate local publications. A catalog entry can exist without local traces. [Seismic sections](seismic.md) require an indexed SEG-Y volume and `segyio`. Well ties also use SciPy. Read the vertical datum and time reference before interpreting a marker.
