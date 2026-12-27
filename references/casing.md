# Casing

Commands: `casing search <sizes> [--source any|apd|war] [--match all|any] [--tolerance N] [--filter text] [--latest-only]`; `well casing <api>`; `well casing-versions <api>`; `well casing-analysis <api> --source apd|war --version N --units feet|meters`; `well dossier <api> --sections casing,apd_casing,war_casing,casing_comparison`.

APD is planned; WAR/tubular is reported actual. Never merge their claims. Report requested sizes/tolerance, source, match mode, API count, representative depths, and units.

Compare the same report ID and version. In `well casing-analysis`, `string_count` counts rows. One specification can span several depth intervals. If several specifications share several depth intervals, each specification appears once with `ambiguous_depth` set to true and its depths left blank. Never assign a depth to a specific string in that case. The maximum depth covers only the rows with an identifiable bottom depth.

Comparison uses the latest APD and WAR snapshots. Check `war_casing` for strings that appear only in earlier reports.


## Inspect one depth

`well casing-at-depth 608244001500 --source war --version 1 --md 9000` checks the selected report at a measured depth. Use `--units meters` for metric depth input and output. Outside diameters remain in inches. Version 1 is the latest record for the selected source. Both top and shoe are inclusive. Keep overlapping rows and equal diameters separate.

Use `--tvd` instead of `--md` only for a strictly increasing MD and TVD sequence within the published survey. The calculation uses finite stations eligible for the desktop trajectory. It uses station values within 0.001 ft and linear interpolation between stations. A null active count means the requested TVD could not be resolved. Missing tops stay unresolved unless you supply `--assume-top`. To reproduce the viewer's drawing assumption use `--assume-top 0` and cite the affected rows. The original top remains null.

WAR liner and shoe test pressures use `liner_test_pressure_psi` and `shoe_test_pressure_psi`. Only APD specifications supply `burst_psi` and `collapse_psi`.

Use `engineering casing --api <api>` for a dated shoe comparison. This report pairs the latest casing WAR with the closest eligible APD dated 0–365 days earlier. For uniquely matched type, diameter and valid depths, `md_difference_ft` equals reported minus planned MD. Check `match_status` and cite both record IDs. Use `well geology <api> --section casing` for pre-spud and latest formation comparisons.
