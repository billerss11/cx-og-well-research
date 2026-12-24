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
