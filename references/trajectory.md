# Trajectory

Commands: `well trajectory-analysis <api> --min-step 100`; `well dossier <api> --sections trajectory,wellpath_metrics,azimuth_dls`; `fields compare <fields...>`; `fields trajectory-comparison <field> --api <api>`; `tables rank wellpath_metrics horizontal_departure`.

Prefer `wellpath_metrics` for departure, TVD delta, closure azimuth, inclination, lateral length, DLS, type, and status. Calculations use MD/inclination/azimuth with minimum curvature and exclude artificial plot-only MD=0 rows.

`well trajectory` returns complete source stations and metric metadata. `well trajectory-analysis` returns all spacing-selected numerical diagnostic rows, including `position_delta_ft` between source-relative and calculated horizontal positions. The calculated path starts at the first selected source station; calculated TVD is relative to that origin and must not be confused with absolute source TVD. Explicit `--sample-limit` gives a labelled preview only.

`fields trajectory-comparison` reports kickoff MD, first source MD, and `trajectory_coverage`; it does not fabricate a datum row. A survey beginning after datum is a released-data coverage fact, not evidence of why the earlier interval is absent. This skill returns numerical evidence and interpretation, not a rendered trajectory.

Classification: horizontal if max inclination ≥80°; vertical if MD-weighted average inclination ≤3°; otherwise directional.

Report API, requested alias/resolved column, value, units, station count, type, and metric status. Preserve scalar latitude/longitude values. Exclude geometry, GeoJSON, rendered map layers, and map-only coordinate systems.
