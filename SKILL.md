---
name: cx-og-well-research
description: Research CX Gulf of Mexico wells, fields, production, geology, infrastructure, regulation and decommissioning from local data. Use for engineering reports, WAR events, H2S history, BHP surveys, field reserves, injection by sand, historical comparisons, spatial selections, survey spacing, seafloor anomalies, NAMSS coverage and indexed SEG-Y sections. Returns text and structured data only.
---

# CX O&G Research

Use the bundled standalone CLI; never import or run the app backend. Resolve
`scripts/cx_og_research.py` relative to this `SKILL.md`; never hard-code the
skill installation path. Set `$skillRoot` to the directory containing this
loaded `SKILL.md`.

```powershell
$script = Join-Path $skillRoot "scripts\cx_og_research.py"
conda run -n cxstreamlit --no-capture-output python $script <command...>
```

Read the configured CX data directory directly. Engineering reports require its matching `app_ready` release. Engineering Events, semantic WAR search, compiled reports, field reserves, seafloor anomalies and seismic surveys use separate local publications. Load only the sources needed for the query. No application installation or browser is needed.

Global options precede the command. Use `--data-dir`, `--format json|markdown`, `--output`, `--sample-limit` or `--selection <file.json>`. JSON is the default. Use `<group> <action> -h` for syntax. Keep exact 12-digit APIs, including leading zeros. For carrying a complete well selection across reports, see [api-parity.md](references/api-parity.md).

## Data discovery and setup

Run the requested query normally. The CLI checks `--data-dir`, then
`CX_OG_DATA_DIR`, then saved settings. On Windows it also reads the original
user-profile settings when sandbox-redirection hides the `LOCALAPPDATA` copy.
If saved settings are missing, invalid or point to an unavailable folder, it
checks the current directory and its parents for `config.yaml` plus
`config.local.yaml`. The nearest `PARQUET_FOLDER_PATH` setting wins and resolves
relative to that project. Only if none of those configurations names a data
folder does it try their `data` subdirectories. Automatic project discovery
requires `df_boreholes.parquet`; it does not scan other folders or drives.
Malformed project configuration or an unavailable project path is an error,
not permission to select another dataset.

When working in a CX checkout, run from its root or a subdirectory. Do not ask
for the Parquet path just because the sandbox settings file is absent. If a
path supplied explicitly or through `CX_OG_DATA_DIR` is unavailable, check that
override instead of silently selecting another dataset. If only a report,
index, event library or terrain source is missing, keep the current data folder
and check the relevant reference.

Only when no available data folder can be found, ask the user for the folder
containing the CX Parquet files. Run `configure <folder>` with their answer;
this validates and saves the path locally. Retry the query after configuration
succeeds. Do not ask them to set an environment variable or find the repository.

Use `--data-dir` only for a one-query override. `CX_OG_DATA_DIR` is an optional
advanced override; never require the user to understand or configure it.

## Route

- Discovery and evidence. Use `wells search|suggestions|filter-options` for well metadata. Search WAR remarks and attachment names with `evidence search|detail`. Exact searches use whole words or phrases. For related wording, use `evidence semantic` and verify candidates against `well war-record`. Read [regulatory.md](references/regulatory.md) for search, compiled WAR text and scan availability.
- Known API: `well identity|summary|availability|data-coverage|relationships|ownership|lease-activity|production|trajectory|trajectory-analysis|wellbore|casing|casing-versions|casing-analysis|war|war-record|war-report|permits|files|applications|documents|timeline|timeline-detail|raw|dossier|batch`.
- Fields and production. Use `fields list|wells|compare|trajectory-comparison` for well sets, `fields leases` for borehole links, and `fields lease-context` for Appendix A, active leases and fallback blocks. For selected series use `production compare` with repeated `--series-key`. See [production.md](references/production.md).
- Reserves and injection. Use `fields reserves <field>` for annual BOEM revisions. Use `fields injection sands <field>` to find a sand ID, then `fields injection series` to compare dated injection and production. Read [field-reports.md](references/field-reports.md) for exclusions, rates and time lags.
- Engineering reports. Search 50 topics in English or Chinese with `engineering list --query <term>`. Use `engineering describe <topic>` for versions, filters and units. Run `engineering <topic>`, `annual`, `series` or `suggestions`. For one well use `well pressure-control <api>` or `well logging-runs <api>`. See [engineering.md](references/engineering.md) for completions, drilling, interventions, pressure profiles, pipeline repairs, platform output and gas disposition.
- H₂S history. Use `well h2s <api>` for dated records or `wells indicators --metric h2s_history` for a region. Repeat the filters with `wells indicator-evidence --metric h2s_history` to inspect source records. Keep APD designations, APM answers, text mentions and chemistry readings separate. See [gulf.md](references/gulf.md).
- Engineering Events. Use `events list` and `events describe <topic>` for published WAR extraction rules. Use `events query|statistics|diagnostics|detail` to trace counts and measurements to the report, review history and flags. Pin the release and review revision. See [events.md](references/events.md) for filters, exclusions and CSV export.
- BHP surveys. Use `well raw <api> bhp_surveys --metric` and check each row’s units before comparing readings. Keep gauge and absolute pressure separate. See [engineering.md](references/engineering.md).
- Depth and geology. Use `well evidence-depths <api> --md <feet>` and read `data.inspection` for overlapping records. Check casing separately with `well casing-at-depth`. Use `well geology`, `fields geology coverage|markers|flows`, `fields development-history` and `fields spacing`. See [geology.md](references/geology.md), [casing.md](references/casing.md) and [trajectory.md](references/trajectory.md).
- Geography. Use `spatial distance|nearest|wells|tracks|terrain|point|profile|section|grid|track-seabed`. Use `spatial seafloor` for BOEM anomalies by bounds, wellhead or pipeline segment. Proximity alone cannot establish a leak. Read [spatial.md](references/spatial.md) for datum limits and input order.
- Seismic. Use `spatial seismic-catalog` or `spatial seismic-nearby` for [NAMSS coverage](references/spatial.md). For local SEG-Y data, run `seismic volumes` before `seismic section`. Read [seismic.md](references/seismic.md) for sampling limits and well ties. A survey footprint alone cannot confirm trace availability.
- Gulf analysis. Use `wells indicator-options|indicators|indicator-evidence` for filtered populations, distributions and source records. Use `history period|cumulative|compare|active|batch` for dated events or snapshots. Use `--grid-km` or `--heatmap` with indicators or history for numerical aggregates or weights. See [gulf.md](references/gulf.md) for examples and denominators.
- Scanned documents. Use `scans list|search` by well, lease, segment, plan, company or series. See [regulatory.md](references/regulatory.md).
- Infrastructure/regulatory: `platforms search|detail`; `pipelines search|detail`; `approvals search|options`; `flow <lease numbers...>` for reported production-flow associations.
- Gulf-wide statistics: `dashboard [all|overview|wells|production|pipelines|platforms|applications|decommissioning]` returns numerical aggregates and definitions.
- Bulk/global: `bulk files|war`; `casing search`; `decommissioning search|authorities|authority|well|pipeline|platform`; `tables list|describe|rank`; `doctor`.

## Rules

- Treat `coverage` and `warnings` as results. Missing optional data means partial coverage; empty searches are valid.
- Check `data.corrections` in `well summary` or `well dossier` for applied changes. Cite original and effective values, the reason, and supporting records. A manual instruction provides no independent corroboration. A null result means correction history is unavailable.
- For survey agreement or a depth discrepancy, use `well trajectory-analysis` and inspect `data.survey_check`. Report the endpoint differences and datum limitations. See `references/trajectory.md`.
- Use `well timeline` for chronology, then `well timeline-detail <api> <event-id>` for the exact source record, narrative, and linked sections behind any event. Do not stop at the timeline label when the user asks what happened.
- Confirm fuzzy matches with exact identifiers. Preserve IDs, dates, units, counts, ordering, and source/link confidence.
- Separate APD planned from WAR actual casing; production completion names from EOR IDs; current/terminated owners from inferred buyers/sellers.
- Return scan and attachment metadata only. For the compiled text of one well’s activity reports use `well war-report <api>`. Identify scans by series and document ID together. Keep local PDF paths private.
- Report numerical measurements, scalar WGS84 longitude and latitude, datums, coverage and source IDs. Distinguish the original reported coordinates from the converted WGS84 position. Return JSON, Markdown or prose. Never render a map or visualization or return GeoJSON or raw geometry.
- Treat spacing and seabed crossings as screening estimates. Shared well sections can give zero separation. Pipeline crossings locate a route horizontally. They cannot establish pipeline elevation, contact or clearance.
- Keep filed equipment ratings, planned tests and WAR test pressures separate. For high-angle logging, use in-interval stations and report survey coverage. For reused intervals, check the completion date, Atlas edition and match status.
- Detailed production, wellbore, and trajectory queries return full records by default. Ownership uses `--page` and `--page-size` with per-lease totals; continue pages when the question requires complete history. Pipeline submittals use `--history-page` and `--history-page-size`.
- `--sample-limit` bounds dossiers and previews. Explicit sampling of production comparison, trajectory analysis, or asset detail is a preview, not complete evidence. Read truncation/count metadata; never infer a trend or absence from a preview. Use `--output <result.json>` for large results and summarize the relevant evidence.
- Production streams are keyed jointly by completion, interval, and product. Their rates use validated reported producing days; whole-well/comparison rates use calendar days. Preserve `rate_basis` and `rate_status`, and distinguish requested-period totals from full-history totals. See `references/production.md`.
- Original bid participants are historical auction evidence, not current owners. MCP lease associations do not establish physical connectivity or flow direction. Exclude ambiguous platform approvals; do not replace a missing match with a guess.
- Treat seven-category coverage as evidence availability, not a quality score. For exact API batches, report `not_returned` as not returned under the requested filters, not proof that the well does not exist.
- Lead with the answer supported by retrieved records. Cite identifiers, dates, source files, units, and the calculation/denominator used. Separate reported facts from derived comparisons or inferences; retain limitations that could change the conclusion.

## References

Load the reference for the question.

- `references/api-parity.md`: command coverage, special forms, exclusions.
- `references/regulatory.md`: applications, evidence, documents, approvals.
- `references/assets.md`: platform dates, reported pipeline burial and cathodic protection.
- `references/production.md`, `flow.md`, `dashboard.md`: rate interpretation, reported lease associations, and Gulf-wide numerical statistics.
- `references/casing.md`, `lease.md`, `trajectory.md`, `decommissioning.md`: domain interpretation.
- `references/dataset-contract.md`: availability, schemas, units, rankings.
- `references/output-rules.md`: envelope, exit codes, answer contract.
