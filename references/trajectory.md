# Trajectory

Use `well trajectory-analysis <api>` for position differences. The default minimum spacing is 10 ft of measured depth for both analysis and dossiers. If the desktop spacing changed, match it with `--min-step`, for example `--min-step 100`.

Other commands include `well dossier <api> --sections trajectory,wellpath_metrics,azimuth_dls`, `fields compare <fields...>`, `fields trajectory-comparison <field> --api <api>` and `tables rank wellpath_metrics horizontal_departure`.

Prefer `wellpath_metrics` for departure, TVD delta, closure azimuth, inclination, lateral length, DLS, type, and status. Calculations use MD/inclination/azimuth with minimum curvature and exclude artificial plot-only MD=0 rows.

`well trajectory` returns the source stations and metric metadata. For each selected station, `position_delta_ft` measures the horizontal gap between the published position and the calculated path. The CLI uses `pyproj` to measure ground offsets from the first station using WGS84 coordinates. Without those coordinates the gap is unavailable. Calculated TVD starts at zero at the first selected station. Keep it separate from absolute source TVD. Explicit `--sample-limit` gives a labelled preview only.

`data.survey_check` uses every published station in file order, independent of spacing and preview limits. Compare Azimuth and Points station counts, mismatches and maximum differences. Endpoint deltas are survey minus borehole header, in feet. Check RKB against header TVD minus subsea TD. For applied corrections, consult `well summary` and cite the matching API and survey run.

The strict numerical screen requires agreement between the two station sequences, a consistent header and path, Azimuth endpoint MD and TVD within 0.5 ft of the header, and exact Points endpoint TVD agreement. The estimated display tier allows an Azimuth endpoint TVD difference up to 10 ft after the header, station, path and MD checks pass. Inspect `status` and `warnings` for other cases. Points TVD references the rig Kelly bushing. The Azimuth TVD reference remains unspecified, so agreement supports only an inferred common datum.

`fields trajectory-comparison` reports kickoff MD, first source MD, and `trajectory_coverage`; it does not fabricate a datum row. A survey beginning after datum is a released-data coverage fact, not evidence of why the earlier interval is absent. This skill returns numerical evidence and interpretation, not a rendered trajectory.

Classification: horizontal if max inclination ≥80°; vertical if MD-weighted average inclination ≤3°; otherwise directional.

Report API, requested alias/resolved column, value, units, station count, type, and metric status. Preserve scalar latitude/longitude values. Exclude geometry, GeoJSON, rendered map layers, and map-only coordinate systems.

## Wellbore evidence depths

Run `well evidence-depths <api>` with the exact 12-digit API. The command reads the published Azimuth survey and uses minimum curvature to calculate positions at 20 ft MD intervals, the final station, and each in-range evidence depth. `evidence_ties` links geological marker tops, bottomhole pressure test MDs, perforation endpoints, and open-hole logging interval endpoints to `rows` by `measured_depth_ft`.

Interpolation begins at the first published survey station. `outside_survey` identifies evidence beyond the surveyed MD range, and `survey_unavailable` identifies evidence without a calculable position. First-station source TVD sets the vertical reference when available, otherwise TVD is relative to that station. East and north offsets are in feet from the first station. Inclination and azimuth are estimates reconstructed from the resampled positions. Use `well trajectory` for the published station angles.

Add `--md <feet>` to inspect one measured depth, for example `well evidence-depths 608084002001 --md 18350`. Read the calculated TVD, offsets, inclination and azimuth in `inspection.station`. At an MD between calculated rows, the CLI interpolates between the adjacent rows and follows the shorter rotation when azimuth crosses north. The CLI reports `outside_survey` for a depth beyond the survey and `survey_unavailable` if it cannot calculate a path.

`inspection.matches` lists each intersecting source row, including coincident and overlapping records. Use `reported_top_md_ft` and `reported_base_md_ft` for the full depth range in increasing MD order. The `covered_*` depths give the part inside the survey. `clipped` marks a range cut short by the survey. A nonzero interval needs some length inside the survey to count, while a point at either survey endpoint counts. Read `evidence_group_counts` to tell missing datasets from groups with no records.


## Well spacing

```text
fields spacing 608174059704 --api 608174088202 --strict
fields spacing 608174059704 --field MC807 --md 26743.4
```

Use the first API as the reference. Repeat `--api` for neighbors or use `--field` for an entire field. With both, the field checks membership and the explicit APIs determine the set. The limit is 800 distinct APIs including the reference. With `--md`, rank the nearest surveyed position on each neighbor at that reference MD in feet. Without it, search the full surveyed length of each pair.

Read `surveys` and `excluded`. The calculation uses straight segments between ordered WGS84 survey stations in a tangent plane centered on the first reference station. Nominal depth below mean sea level equals TVD minus rig elevation. Report both MDs, 3D and horizontal separation, wellhead distance and the datum screen for each well.

The strict screen requires header and path consistency, MD and TVD endpoint differences within 0.5 ft, and agreement between final Points TVD and the header. The estimated screen allows a TVD difference up to 10 ft while retaining the 0.5 ft MD limit and the other header and path checks. Use `--strict` to exclude estimates. A shared parent section can give zero separation. Survey uncertainty and tubular dimensions are outside this calculation.

## Departure, survey start and position

Each `well trajectory-analysis` station reports source and calculated horizontal departure from the first analyzed station in feet. `position_delta_ft` measures the horizontal distance between the two positions. A missing coordinate can leave the source departure and distance unknown.

In `fields trajectory-comparison`, `kickoff_context` compares the first released MD with kickoff. Read the before, at or after relation with the absolute difference in feet. `source_station_count` includes all returned stations. `plotted_point_count` and `omitted_station_count` check usable TVD and both horizontal coordinates. Lack of the source columns leaves those counts unknown.

Well summaries and field queries distinguish original `reported_*` coordinates from verified WGS84 latitude and longitude. `well relationships` uses the desktop's same-area and block check plus a spherical distance of at most 0.05 statute miles between WGS84 positions. Proximity alone cannot confirm a physical connection. For nearest assets without the block restriction, use `spatial nearest`.
