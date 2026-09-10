# Reported production-flow context

Use `flow <lease numbers...>`, `well ownership <api>`, or `pipelines detail <segment>`.

The query normalizes lease identifiers, joins reported lease units to measurement locations and commingling systems, and enriches with reported operator and area/block data. Preserve lease, measurement-location, system, FMP, and status identifiers and any missing-enrichment warnings.

These are source-reported lease associations. They do not establish physical pipeline connectivity, directional flow, ownership of a connected asset, current operating activity, or a volume allocation. Distinguish source-reported status from an inference about actual operations. An empty available query means no published matching association; missing core sources mean unknown/partial coverage.
