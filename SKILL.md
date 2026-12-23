---
name: cx-og-well-research
description: Retrieve and interpret CX Gulf of Mexico data for wells, fields, leases, production, well tests, Sands Atlas properties, fluid chemistry, directional survey checks, regulatory evidence, infrastructure, and decommissioning. Use for exact/fuzzy discovery, evidence drill-downs, historical comparisons, statistics, and source-backed research conclusions.
---

# CX O&G Research

Use the bundled standalone CLI; never import or run the app backend. Resolve
`scripts/cx_og_research.py` relative to this `SKILL.md`; never hard-code the
skill installation path. Set `$skillRoot` to the directory containing this
loaded `SKILL.md`.

```powershell
$script = Join-Path $skillRoot "scripts\cx_og_research.py"
conda run -n cxstreamlit python $script <command...>
```

The CLI reads CX Parquet datasets and, when present, optional geodatabase
attributes for assets. It never needs geometry or the application repository.
The target is text-based retrieval, interpretation, and conclusions; maps,
charts, and visual interaction are outside this skill. Global options precede the command: `--data-dir`, `--format
json|markdown`, `--output`, `--sample-limit`. JSON is default. Use `<group> -h`
or `<group> <action> -h` for syntax.

## First-run data setup

Run the requested query normally. If the CLI reports that the data folder is
not configured or unavailable:

1. Ask the user: "Please provide the folder containing the CX Parquet files."
2. Do not ask them to set an environment variable or find the application repository.
3. Run `configure <folder>` with their answer. This validates and saves the path locally for that machine.
4. If no recognized Parquet files are found, explain that the selected folder is incorrect and ask again.
5. Retry the original query after configuration succeeds.

Use `--data-dir` only for a one-query override. `CX_OG_DATA_DIR` is an optional
advanced override; never require the user to understand or configure it.

## Route

- Discovery/evidence: `wells search|suggestions|filter-options`; `evidence search|detail`.
- Known API: `well identity|summary|availability|data-coverage|relationships|ownership|lease-activity|production|trajectory|trajectory-analysis|wellbore|casing|casing-versions|casing-analysis|war|war-record|permits|files|applications|documents|timeline|timeline-detail|raw|dossier|batch`.
- Fields/production: `fields list|wells|compare|trajectory-comparison|leases|lease-context`; `production compare`.
- Engineering reports: `engineering well-tests|sands|chemistry`. Filter by `--api`, `--field`, or `--lease`. Use `--interval` for tests and sands, or `--analyte H2S` for chemistry. See `references/engineering.md`.
- Infrastructure/regulatory: `platforms search|detail`; `pipelines search|detail`; `approvals search|options`; `flow <lease numbers...>` for reported production-flow associations.
- Gulf-wide statistics: `dashboard [all|overview|wells|production|pipelines|platforms|applications|decommissioning]` returns numerical aggregates and definitions.
- Bulk/global: `bulk files|war`; `casing search`; `decommissioning search|authorities|authority|well|pipeline|platform`; `tables list|describe|rank`; `doctor`.

## Rules

- Treat `coverage` and `warnings` as results. Missing optional data means partial coverage; empty searches are valid.
- Check `data.corrections` in `well summary` or `well dossier` for applied changes. Cite original and effective values, the reason, and supporting records. A null result means correction history is unavailable.
- For survey agreement or a depth discrepancy, use `well trajectory-analysis` and inspect `data.survey_check`. Report the endpoint differences and datum limitations. See `references/trajectory.md`.
- Use `well timeline` for chronology, then `well timeline-detail <api> <event-id>` for the exact source record, narrative, and linked sections behind any event. Do not stop at the timeline label when the user asks what happened.
- Confirm fuzzy matches with exact identifiers. Preserve IDs, dates, units, counts, ordering, and source/link confidence.
- Separate APD planned from WAR actual casing; production completion names from EOR IDs; current/terminated owners from inferred buyers/sellers.
- Return document metadata from Parquet. Do not discover or return local document paths.
- Preserve scalar latitude/longitude fields in query results. Exclude rendered maps, geometry, GeoJSON, bathymetry, shelf layers, and map-only coordinate systems.
- Detailed production, wellbore, and trajectory queries return full records by default. Ownership uses `--page` and `--page-size` with per-lease totals; continue pages when the question requires complete history. Pipeline submittals use `--history-page` and `--history-page-size`.
- `--sample-limit` bounds dossiers and previews. Explicit sampling of production comparison, trajectory analysis, or asset detail is a preview, not complete evidence. Read truncation/count metadata; never infer a trend or absence from a preview. Use `--output <result.json>` for large results and summarize the relevant evidence.
- Production streams are keyed jointly by completion, interval, and product. Their rates use validated reported producing days; whole-well/comparison rates use calendar days. Preserve `rate_basis` and `rate_status`, and distinguish requested-period totals from full-history totals. See `references/production.md`.
- Original bid participants are historical auction evidence, not current owners. MCP lease associations do not establish physical connectivity or flow direction. Exclude ambiguous platform approvals; do not replace a missing match with a guess.
- Treat seven-category coverage as evidence availability, not a quality score. For exact API batches, report `not_returned` as not returned under the requested filters, not proof that the well does not exist.
- Lead with the answer supported by retrieved records. Cite identifiers, dates, source files, units, and the calculation/denominator used. Separate reported facts from derived comparisons or inferences; retain limitations that could change the conclusion.

## References

Load only what applies:

- `references/api-parity.md`: command coverage, special forms, exclusions.
- `references/regulatory.md`: applications, evidence, documents, approvals.
- `references/assets.md`: platform dates, reported pipeline burial and cathodic protection.
- `references/production.md`, `flow.md`, `dashboard.md`: rate interpretation, reported lease associations, and Gulf-wide numerical statistics.
- `references/casing.md`, `lease.md`, `trajectory.md`, `decommissioning.md`: domain interpretation.
- `references/dataset-contract.md`: availability, schemas, units, rankings.
- `references/output-rules.md`: envelope, exit codes, answer contract.
