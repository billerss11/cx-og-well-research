# Engineering Events in WAR reports

Use `events` for observations extracted from WAR remarks by published rules. Use `engineering` for the separate tabular engineering reports. A single WAR can contain several observations of the same kind. The count of observations alone cannot establish how many distinct incidents occurred.

## Find and verify evidence

```text
events list --query pipe
events describe pipe_recovery
events query pipe_recovery --filter outcome:eq:freed --date-from 2020-01-01
events statistics pipe_recovery --field outcome
events diagnostics pipe_recovery --kind excluded
events detail <occurrence_id> --release <release_id> --review-revision <revision>
```

`events list` searches English and Chinese labels, topic keys and categories. It gives totals before review filters. `unresolved` counts observations pending review. Use `events describe <topic>` to check active fields, choices, units, references, rules and build counts. Use the actual keys from this release.

For each result, preserve `release_id`, `topic_version`, `review_revision` and `source_id`. Reuse `--release` and `--review-revision` on follow-up queries and pages. If the review revision changes, repeat the comparison with the new revision. `events releases` lists published snapshots. `events history <topic> [--version N]` lists changes or returns one version’s definition. A historical release uses the current applicable review decisions.

Read `events detail` for the frozen report text, extraction spans, flags, decisions and review history. Cite API, WAR report ID, dates, occurrence ID and rule IDs. Check `source_state` for `same`, `changed` or `missing` against the live WAR. Keep the frozen evidence separate from any newer report. Verify unusual values and outcomes in context. A rule match alone does not establish a cause. For questions about completeness, check `evidence search` for alternative wording and inspect the original WAR. A sentence may describe several operations with different outcomes. Diagnostics only cover candidates that triggered a rule.

## Filters and counts

Use `--api` up to 100 times, or pass `--selection` before `events`. `--operator` and `--rig` match substrings. Date limits use inclusive `YYYY-MM-DD`. The default `--date-basis activity` uses the extracted date. Use `--date-basis report` for overlapping report windows. `--date-flags dated` requires an explicit activity date without a date warning.

The default review scope includes accepted observations and unflagged unreviewed observations. Use `--review all|accepted|needs_review|unreviewed|rejected` for a different population. `--value-flags`, `--date-flags` and `--duplicate-flags` accept `auto|include|exclude|only`. With default review, include every warning group you intend to allow. Exclusions also apply to accepted records. The review counts hold the threshold filter fixed. Threshold counts hold the review filter fixed.

```text
events statistics pressure_test_attempt --field test_pressure --filter test_pressure:gte:5000 --reference test_pressure=gauge
events query pressure_test_attempt --filter test_pressure:gte:5000 --reference test_pressure=gauge --threshold indeterminate
events query pipe_recovery --review needs_review --duplicate-flags only
events export pipe_recovery --filter outcome:eq:freed --csv freed.csv
```

Repeat `--filter FIELD:OP:VALUE` to combine conditions. Use `eq`, text `contains`, numeric `gte` or `lte`, or `FIELD:empty` and `FIELD:filled` without a value. Use canonical units. Keep MD, TVD and BML separate, and distinguish gauge, absolute and unspecified pressure. An unspecified reference does not include every basis. The default numeric screen returns `meets`. Use `--threshold fails|indeterminate` for the other groups. Ranges, limits, missing values and mismatched references can prevent a definite comparison.

`events statistics <topic> --field <field>` summarizes the full selection. For quantities, `included` covers exact readings on the selected basis. Report `qualified` and `missing` separately. Without a field, statistics group by extraction status. `selected_apis` contains all matched wells. Use `--page` and `--page-size 25|50|100` on `query`, or export all matches to a new CSV. The global `--output` saves the normal JSON or Markdown response.

`events diagnostics --kind excluded|unresolved|all` returns 25 candidate matches per page, including source excerpts and reasons. These candidates are separate from observations awaiting review. Check `ignored_filters` because only report-level fields can restrict diagnostics.

## Local data

The CLI reads `files/engineering_events` beside the configured data folder or `ENGINEERING_EVENTS_PATH` in a matching local CX configuration. Use `--events-dir` after the action for another folder containing `library.sqlite3`, `sources` and `builds`. Check `coverage` for omitted or blank reports. `war_freshness` compares the frozen source with the current WAR publication. `freshness` also accounts for the extraction engine version. If stale or unavailable, identify the snapshot used and qualify any conclusion about current coverage. The skill leaves publications and review decisions unchanged.
