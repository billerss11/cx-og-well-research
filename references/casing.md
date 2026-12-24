# Casing

Commands: `casing search <sizes> [--source any|apd|war] [--match all|any] [--tolerance N] [--filter text] [--latest-only]`; `well casing <api>`; `well casing-versions <api>`; `well casing-analysis <api> --source apd|war --version N --units feet|meters`; `well dossier <api> --sections casing,apd_casing,war_casing,casing_comparison`.

APD is planned; WAR/tubular is reported actual. Never merge their claims. Report requested sizes/tolerance, source, match mode, API count, representative depths, and units.

Compare the same report ID and version. In `well casing-analysis`, `string_count` counts rows. One specification can span several depth intervals. If several specifications share several depth intervals, each specification appears once with `ambiguous_depth` set to true and its depths left blank. Never assign a depth to a specific string in that case. The maximum depth covers only the rows with an identifiable bottom depth.

Comparison uses the latest APD and WAR snapshots. Check `war_casing` for strings that appear only in earlier reports.
