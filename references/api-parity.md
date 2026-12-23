# Vue Query Parity

The skill bundles query code and reads data files directly: no `backend` import, FastAPI client/server, or Vue runtime. Parity means retrieving and interpreting the same research evidence, not reproducing maps or visual controls.

## Coverage

- Discovery/evidence: `wells search|suggestions|filter-options`; `evidence search|detail`.
- Well: `well identity|summary|availability|data-coverage|relationships|ownership|lease-activity|production|trajectory|trajectory-analysis|wellbore|casing|casing-versions|casing-analysis|war|war-record|permits|files|applications|documents|timeline|timeline-detail|raw`.
- Bulk/comparison: `well batch`; `bulk files|war`; `production compare`.
- Engineering: `engineering well-tests|sands|chemistry` queries the current published reports. See `engineering.md` for filters, evidence and units.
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

Scalar latitude/longitude fields are included in well search, summary, field-well, raw-table, and dossier results. Excluded: Vue/HTTP presentation, rendered maps, geometry, GeoJSON, bathymetry/marine layers, map-only coordinate systems, browser interactions, export buttons, and semantic/vector WAR search. Use JSON `--output` for export and `evidence search` for exact/fuzzy text.
