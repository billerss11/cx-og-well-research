# Well and field geology

## Well geology

- `well geology 608114075900` returns Paleo observations, casing and formation comparisons, velocity survey stations and time ties, and hydrocarbon intervals with logging overlaps.
- Use `--section casing|paleo|time|fluids` for one subsection. The default returns all four.
- For a manual pick, pass `--version` from the previous result and repeat `--pick API "EVENT" REPORT_ID SOURCE_ROW` for each choice. Use the exact values on a selectable observation. Each API and event accepts one pick. Use a new query without picks to restore automatic selection.
- For casing comparisons, cite the original pre-spud APD, latest APD, EOR marker, or WAR inventory as applicable. Use `comparison_status`, `depth_status` and `issue` with the depths. Review conflicting setting depths in the inventory and candidate lists before drawing a conclusion.
- Time ties use released one-way travel times in milliseconds and depths below sea level in feet. Cite the survey date, the station rows and the tie status. Sample limits and conflicting observations still appear in the Paleo records.
- Cite the IHL sale, source table and row, EOR record and interval IDs, and WAR and logging run IDs where available. Overlaps use measured depth in feet and describe the documented intervals.

## Field geology

- `fields geology coverage <api...>` counts named marker events by exact API. A count of zero means the query found no named markers. A null count means the Paleo source is unavailable.
- `fields geology markers <api-a> [api-b]` returns Paleo evidence, directional station ties and successive marker comparisons. The successive comparison records name their own `api_a` and `api_b` in API order. The `alignment` records use the order on the command line.
- Use `--anchor "EVENT"` to align eligible shared events. Copy the full event from `alignment`, including the age prefix. For example, use `fields geology markers 608114037305 608114041901 --anchor "Middle Miocene (Serravallian) Discoaster sanmiguelensis"`. Each offset is B minus A in feet below sea level. Each residual subtracts the anchor offset from that event's offset. Check `comparison_order` in the successive comparison records for reversals or intervening markers. Manual picks use the same version and pick options as well geology.
- `fields geology flows <api...>` finds published BOEM event or offset matches. Use `--event PAGE-ROW`, `--radius-km 1|5`, `--independent` or `--comparable-only` to focus the query. Cite the event page, row, API and inventory cutoff, then cite the offset API and WAR evidence.
- Check `comparison_status` before interpreting a shoe-to-flow difference. A positive difference places the offset shoe deeper relative to its own mudline than the recorded flow relative to the event well's mudline. The historical inventory leaves unlisted wells' flow history unknown.

Geology uses the selected data folder's `pipeline_manifest.json` and verifies the published inputs. Shallow-flow comparisons also need the matching `app_ready` release and its `geology/shallow_flows.parquet` artifact. Source receipts report editions, retrieval dates and warnings.

## Field development history

`fields development-history EB421 --api 608044020000 --through 2002-08 --months 1` returns well chronology, the qualifying casing inventory and reported production through August 2002. Omit `--api` to include all wells in the requested fields. For a selection above 800 wells, repeat `--api` for the wells to review.

- Use `--months 1|12` for the production window, which includes the through month. The default uses the latest reported production month and a 12-month window. First oil, first production and well milestones use the available record history.
- Use `--spud-year`, `--rig` and `--suspended` to filter well rows and selected totals. The suspension filter uses the DSI casing snapshot. The query prefers one DSI inventory or, when unavailable, the earliest qualifying drilling or sidetrack inventory.
- Compare selected reported oil with the full field's reported oil over the same months. Field totals retain the full field denominator under every well filter. Report the number of wells with observations alongside volumes. A missing API-month contributes no observation. A reported null volume makes the corresponding total unknown.
