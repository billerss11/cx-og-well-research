# Decommissioning

Commands: `decommissioning search --api <api>|--lease <lease>|--area <area> --block <block>`; `decommissioning authorities --query <number> --type LSE|ROW|RUE`; `decommissioning authority <type> <number>`; `decommissioning well <api>`; `decommissioning pipeline <segment>`; `decommissioning platform <complex> <structure>`.

Search options: `--min-cost`, `--cost-case p50|p70|p90|dtr`, `--pa-adjustment Y|N`. Use `tables describe decom_spud_well|decom_totals` for columns; ranking aliases include `decom_cost`, `p50_cost`, `p70_cost`, `p90_cost`.

Report filters, scenario, USD units, counts, sum/max, installed/proposed status, and source level. When `has_estimate` is false, report “no published estimate” even if the scenario totals contain zeros. Keep lease and category totals separate from individual asset estimates. `authorities` discovers LSE/ROW/RUE; `authority` returns inventory/cost/assets; asset commands return exact estimates. Use `pipelines detail`, not decommissioning data, for cathodic protection/MAOP.

The `obligation_count` on each authority inventory row sums all eight work categories. Platform removal and site clearance are separate obligations even when they concern one structure. For a list of selected APIs, use `wells indicators --metric abandonment_cost_usd` with `--scenario` and `--cutoff-month`. Check `selection_coverage` for requested APIs, eligible wells, matching wells, estimates and exclusions.
