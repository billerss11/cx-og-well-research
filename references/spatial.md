# Gulf spatial queries

Use `spatial` for text and numeric results from the local Gulf release. Coordinates use WGS84 longitude first, then latitude. Bounds use west, south, east, north.

| Action | Example arguments |
| --- | --- |
| `distance` | `--point -92.4 27.8 --point -92.42 27.82` |
| `nearest` | `-92.4 27.8 --scope active --pipeline-product OIL` |
| `wells` | `--bounds -92.5 27.5 -92.3 28 --geometry surface` |
| `wells` | `--point -92.5 27.5 --point -92.3 27.5 --point -92.3 28 --geometry bottom` |
| `wells` | `--center -92.4 27.8 --radius-m 5000` |
| `wells` | `--point -92.5 27.5 --point -92.3 28 --corridor-m 500 --geometry trajectory` |
| `wells` | `--segment 14134 --corridor-m 500` |
| `tracks` | `608074008700 --original` |
| `terrain` | No arguments required |
| `point` | `-90.15 28.9 --source bluetopo` |
| `profile` | `--segment 14134 --spacing-m 500` |
| `section` | `--point -92.45 27.75 --point -92.3 27.9 --width-m 500 --spacing-m 100` |
| `grid` | `--bounds -92.4 27.8 -92.38 27.82 --size 9` |
| `track-seabed` | `608074008700 --bounds -92.5 27.7 -92.2 27.9` |
| `seafloor` | `--bounds -90.06 27.97 -89.96 28.02` |
| `seafloor` | `--segment 11491` or `--api 608174033700 --radius-m 1000` |
| `seismic-catalog` | No arguments required |
| `seismic-nearby` | `-90.15 28.9 --radius-km 25` or `--api 608174033700` |

## Facilities and wells

`distance` sums WGS84 geodesic leg lengths. `nearest` returns the closest eligible platform and pipeline with tied facilities within 1 mm. Use `--scope all` to include statuses beyond active, or combine it with a filter such as `--pipeline-status ABN`. `--platform-scope`, repeatable `--pipeline-product` and `--pipeline-company` apply the equivalent desktop filters. A pipeline distance can end between source vertices.

`wells` returns every matching API. Choose reported wellheads, reported bottom locations or survey trajectories with `--geometry`. For a field, block or area selection, use `--scope` with `--code`, such as `--scope surface --code GC640`. Repeat `--api` to restrict results to specific APIs, or use `--wellhead-api` to include APIs sharing the reported wellhead. With no shape or identifier, the query returns the Gulf selection.

For a polygon, provide at least three `--point` vertices, with straight edges in the same projection as the desktop drawing. For a drawn corridor, provide at least two vertices and `--corridor-m`. If you provide a pipeline `--segment`, the default corridor is 500 m on each side. The radius defaults to 5,000 m. The selected position and distance can differ from the reported wellhead. The sampled elevation and slope refer to the wellhead.

`tracks` returns ordered survey stations, nominal MSL eligibility and the supporting end-depth differences. `--original` adds published survey longitude, latitude, inclination and azimuth. A missing station can break a survey leg.

## Seabed measurements

`terrain` lists local releases, datum, resolution, source and availability. `point` reports the containing source cell, elevation, water depth where applicable, and slope when adjacent cells support it. BlueTopo samples also carry contributor, coverage and uncertainty. Elevation is positive up. Depth is positive down.

`profile` samples your polyline, including its bends, or the original parts of one BOEM pipeline using `--segment`. Chainage skips gaps between disconnected parts. For each source in each part, the summary reports the highest sampled elevation and the interval with the largest absolute grade, keeping its sign. The summary records part breaks, source seams and gaps in sampled coverage.

`grid` returns native-cell elevations in north-to-south order, with each row ordered west to east. `valid_sample_count` counts elevations in the requested grid. BlueTopo modes also report `msl_valid_sample_count` and the number of BlueTopo samples without a verified NOAA/NOS VDatum 4.9 offset. In `bluetopo_auto`, BOEM and GEBCO can fill those gaps in the MSL grid. BOEM uses nominal MSL and GEBCO uses assumed MSL.

`section` reports terrain samples along A–B, projected survey stations, latest WAR casing shoes where the survey supports projection, platforms inside the strip and discrete pipeline crossings. Use `profile.section_summary` for the MSL section and `profile.summary` for native-datum samples. The desktop leaves BlueTopo NAVD88 samples out of the MSL section. Section width is the distance to either side of the axis. Reversing the endpoints reverses chainage and offset sign. The pipeline source supplies horizontal chainage and location. Pipeline elevation and clearance are unknown.

`track-seabed` estimates the crossings of a survey against a 97-by-97 terrain grid within the bounds you supply. It reports connected survey intervals above, below or with unknown relation to the sampled seabed. The desktop treats bed contact as above and reports a crossing when the path leaves on the opposite side. The first crossing corresponds to the desktop marker for an equivalent native terrain grid and horizontal projection. Supply `--projection-bounds` when the desktop scene uses a different extent than its terrain grid. Use `msl_display_level`, source and terrain extent alongside the result. Add `--strict` to require a strict end-depth match. If `excluded_by_strict_filter` is true, the estimated MSL reference failed that screen and the CLI skipped the crossing calculation. A missing crossing can reflect missing coverage. Use source surveys and verified vertical references for clearance decisions.

## BOEM water-bottom anomalies

`seafloor` uses `seafloor/anomalies.sqlite3`. Choose `--bounds` for a study area, `--segment` for a pipeline overlap, or `--api` for wellhead proximity. Use a 100–10,000 m wellhead radius. The default is 1,000 m. The wellhead lookup requires the published BSEE WGS84 coordinates in `df_boreholes.parquet`. Pipeline queries read `unzipped/Pipelines.gdb` or the path supplied by `--pipelines-gdb`.

Each row retains the canonical BOEM object ID and any duplicate source IDs. For a pipeline, `overlap_m` measures each polygon's intersection with the route. `unique_overlap_m` measures the union of those intersections, so shared route lengths count once. A boundary touch can have zero length. For a well, `distance_m` measures the horizontal distance to the polygon and is zero when the polygon covers the wellhead. The scalar location in an anomaly row is a representative point of the polygon or its intersection. Use the BOEM record link and publication date to cite the observation. Spatial overlap or proximity alone cannot establish a leak.

## NAMSS survey coverage

`seismic-catalog` lists survey IDs, source and release metadata, and counts of footprint and trackline surveys from `seismic/catalog/catalog.json`. `seismic-nearby` measures the horizontal distance from a supplied WGS84 point or published Gulf wellhead to the survey coverage. Use a radius greater than zero and up to 250 km. The default is 25 km. `inside_footprint` includes the boundary, `near_footprint` measures distance to the polygon, and `near_trackline` measures distance to the line. Use the survey ID and coverage source URL when citing a match. A footprint match indicates catalog coverage. The coverage search does not test whether a trace exists at that point.

Repeat `--api` to match multiple wellheads or put `--selection <file.json>` before `spatial` to reuse a well selection. Read `points` alongside `matches` to distinguish valid wellheads with no matches from wells with unavailable positions or an unavailable catalog. Look up survey IDs in `seismic-catalog` for the corresponding source metadata. `local_status` is `ready` for a validated local index, `downloaded` for an eligible ZIP in `seismic/archives`, `missing` for an absent or incomplete archive, or `unknown` when the archive link or status is unavailable.

## Local inputs

The CLI looks for `Pipelines.gdb`, `Platforms.gdb`, `GEBCO_2025_Gulf.cog.tif`, `us_noaa_conus.tif` and `NOAA_VDatum_4_9_Gulf.tif` in the configured data folder's `unzipped` directory. Published BOEM and BlueTopo raster releases live in `bathymetry/boem` and `bathymetry/bluetopo`. Override paths with `--pipelines-gdb`, `--platforms-gdb`, `--gebco`, `--horizontal-grid`, `--vdatum-grid`, `--boem-dir` or `--bluetopo-dir` on the relevant command. The verified NADCON grid supplies the preferred local datum operation. When it is unavailable, BOEM GIS and raster conversion use the narrower EPSG:15856 operation and report the operation in source metadata.

Terrain modes are `auto`, `boem`, `gebco`, `bluetopo`, and `bluetopo_auto`. `auto` reads BOEM East, BOEM West, then GEBCO as coverage allows. `bluetopo_auto` prioritizes measured BlueTopo, followed by BOEM, interpolated BlueTopo and GEBCO. Record source and units with each reported value.
