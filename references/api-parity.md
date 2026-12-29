# Desktop research queries

The skill bundles query code and reads data files directly: no `backend` import, FastAPI client/server, or Vue runtime. Parity means retrieving and interpreting the same research evidence, not reproducing maps or visual controls.

## Coverage

- Discovery/evidence: `wells search|suggestions|filter-options`; `evidence search|detail|semantic`. See [regulatory.md](regulatory.md) for offline model and index requirements.
- Well: `well identity|summary|availability|data-coverage|relationships|ownership|lease-activity|production|trajectory|trajectory-analysis|wellbore|casing|casing-versions|casing-analysis|war|war-record|war-report|permits|files|applications|documents|timeline|timeline-detail|raw`.
- Bulk/comparison: `well batch`; `bulk files|war`; `production compare`.
- Engineering. Use `engineering list` for all 32 reports, `engineering describe <topic>` for filter and unit details, and `engineering <topic>` for data. See `engineering.md` for filters, evidence and units.
- Engineering Events. See [events.md](events.md) for the published WAR library, extraction rules, filters, statistics, diagnostics, review history and export.
- Gulf indicators and history. See [gulf.md](gulf.md) for evidence, equal-area grids, numerical heatmap weights and dated batches.
- Fields: `fields list|wells|compare|trajectory-comparison|leases|lease-context`.
- Assets/regulatory: `pipelines search|detail`; `platforms search|detail`; `approvals search|options`.
- Decommissioning: `decommissioning search|authorities|authority|well|pipeline|platform`.
- Flow: `flow <leases...>`; also included in ownership and pipeline detail.
- Statistics: `dashboard [all|overview|wells|production|pipelines|platforms|applications|decommissioning]`.

Well search includes seven-category evidence coverage and exact-batch requested/matched/not-returned lists. Ownership includes original auction participants and per-lease history pagination. Platform detail includes authority and INC/inspection histories with ambiguity-safe approval matching. Wellbore evidence includes completions and hydrocarbon-bearing intervals and their linked-completion counts.

Production and numerical trajectory detail are complete by default. `well production` supports `--date-from`, `--date-to`, `--completion`, `--interval`, `--product`, and `--trim-inactive`; `production compare` supports date windows and trimming. `well ownership` supports `--page` and `--page-size` (up to 200). Pipeline `--product` may repeat or contain comma-separated codes. `decommissioning authorities --scope all|actionable|empty` filters before pagination.

Field trajectory retrieval preserves source MDs, kickoff MD, first reported MD, and source-coverage classification. Numerical trajectory analysis returns source-versus-calculated position differences and checks the full Azimuth and Points sequences against the borehole header.

Special forms: `fields trajectory-comparison <fields...> --api <api> [--api <api>...]`; `production compare <apis...> --group-by well|completion|product|interval`; `well casing-analysis <api> --source apd|war --version N --units feet|meters`; authority types `LSE|ROW|RUE`.

`well timeline-detail <api> <event-id>` returns the exact source event plus its narrative and linked source sections. It is the CLI drill-down for timeline events; use it instead of inferring detail from the timeline title or summary.

For cathodic protection use `pipelines detail <segment>`; inspect `data.segment` and `data.permit_history.rows`; null means not reported.

## Numerical selections

Save the complete JSON result of `spatial wells`, `wells indicators`, `events statistics` or `fields development-history` with `--output`. Pass that file to another command with the global `--selection` option. A JSON array of exact API strings also works. The CLI rejects empty and incomplete selections. Indicators include the full filtered API set for up to 800 wells, even if only one page of metrics is shown.

```powershell
conda run -n cxstreamlit python $script --output wells.json spatial wells --segment 14134 --corridor-m 500 --geometry trajectory
conda run -n cxstreamlit python $script --selection wells.json engineering logging-runs --preset
conda run -n cxstreamlit python $script --selection wells.json wells indicators --metric monthly_oil_bbl --cutoff-month 2026-09
```

Other destinations include `well batch`, `bulk files`, `bulk war`, `production compare`, `fields trajectory-comparison`, `fields spacing`, `fields development-history`, `spatial wells`, `wells indicator-evidence` and well-based `history` queries. The file supplies only the API list. Pass any cutoff, filters, cost scenario or field again. For engineering reports or `events query|statistics|diagnostics|export`, select at most 100 wells. Never silently narrow a larger population.

For numerical geology, depth inspections, spatial sampling and period comparisons, see `geology.md`, `casing.md`, `trajectory.md`, `spatial.md` and `gulf.md`. Output retains scalar coordinates and numerical measurements. The skill reads published data. Rendering, interactive map controls, editing or publishing extraction rules, changing review decisions and rebuilding indexes belong to the desktop or data maintenance tools.
