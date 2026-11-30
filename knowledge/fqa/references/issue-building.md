# Issue building: from many alerts to few issues

One field problem rarely raises one alert. The same alert comes back in every run, a part alert and a
labor alert describe the same vehicles, and neighbouring build windows overlap. Issue building groups
the alerts of all completed Emerging Issues runs into **issues**, remembers them in a registry, and
gives every issue a trend, relations to other issues and recommended actions.

| Job | Tool |
|---|---|
| Group alerts into issues, match with the registry, trend, relations, guidance | `build_alert_issues_tool` (read-only, 2 compute calls, about 45 s for 900 alerts) |
| Store the current issues as a registry snapshot | `save_alert_issue_registry_tool` (write; dry run unless `confirm=true`) |

Numbers come from SAS. The grouping and the rules are fixed Python logic, no language model.

## How it works

### 1. Describe each alert

An alert is one combination of breakout values over a window of build months. Its **vehicles** are the
units built in that window that have a claim with the alert's codes. Its **population at risk** is every
unit built in that window with the alert's unit-level codes (model, country, state).

- The breakout columns are read from each run's alert table, so runs with different breakouts are pooled.
  Understood columns: `MODEL_CD`, `PRIM_REPL_PART_CD`, `PRIM_LABOR_CD`, `CSTMR_COUNTRY_CD`,
  `CSTMR_STATE_CD`. A run with any other breakout column is skipped and listed in `skipped_runs`.
- Only production-period alerts of `EIENTERPRISE` runs are used.
- **The run's data-selection filter is not applied.** `claims` per alert therefore differs from the
  `Events_AP` FQA reports (`events_ap_fqa` in the output shows FQA's number next to it).

### 2. Compare alerts

For every pair of alerts that share vehicles (Jaccard at least `pair_floor`, default 0.05):

| Component | Weight | Meaning |
|---|---|---|
| `vehicles` | 0.40 | Jaccard of the two vehicle sets |
| `build` | 0.25 | overlap of the build-month and of the geography distribution of the vehicles |
| `text` | 0.20 | overlap of comment terms; only when both alerts have 15 or more comments |
| `sequence` | 0.15 | share of shared vehicles on which one alert's first claim precedes the other's; only with 5 or more such vehicles |

The score is the weighted mean of the components that could be computed; a missing component is left
out and the other weights are rescaled. **Alerts that share no vehicle are never compared**, so a common
build profile alone does not group two alerts.

### 3. Group into issues

Alerts are merged while the average similarity between two groups stays at or above `link_threshold`
(default 0.5). Average linkage does not chain: A–B and B–C being similar does not put A and C in one
issue unless they are similar on average. Each link lists its reasons (`links`).

`grouping_stability` repeats the grouping at threshold −0.1 and +0.1 and with connected components and
reports the agreement (adjusted Rand index) and the size of the largest issue. Read it before trusting
the grouping: an agreement well below 1 means the result depends on the threshold.

### 4. Match with known issues

With `registry_caslib`, the alerts stored in the registry are pooled with the current runs. A group
that contains registry alerts inherits their issue. Every alert that is not yet in the registry gets:

| Match | Meaning |
|---|---|
| `JOINS_TRACKED` | grouped with an alert of a tracked issue (the same alert in a later run always does) |
| `REOPENED` | as above, and the tracked issue was closed or cooling |
| `NEW_ISSUE` | grouped only with other new alerts |
| `SINGLE` | no partner; saved as a watch item |

`new_alert_overlap.statement` is the sentence for the management summary, e.g. "145 of 308 new alerts
belong to issues that are already tracked". A group that holds alerts of two tracked issues lists the
second in `merged_from`; a tracked issue that falls apart gives a new issue with `split_from`.

### 5. Trend, relations, guidance

Per issue, SAS counts the vehicles once across all its alerts and computes the monthly failures per
1,000 vehicles at risk. The trend uses the last `trend_months` (12), leaving out the latest
`lag_months` (1) because claims are still arriving.

| Status | Rule |
|---|---|
| `NEW` | the issue is not in the registry yet (the `trend` field still carries one of the values below) |
| `GROWING` | rate slope positive with p < 0.05, also when recent builds raise no alert |
| `COOLING` | rate slope negative with p < 0.05, **or** no alert in builds for more than `alert_gap_months` (3) |
| `STABLE` | slope not significant |
| `NOT_ENOUGH_HISTORY` | fewer than 6 months in the regression |

`COOLING` by "no alert in recent builds" does not mean the failures stopped: the vehicles already
affected can keep failing at a steady rate. The guidance for a cooling issue quotes the current rate
and the outlook for that reason.

The 12-month outlook (`outlook_12m`) is exponential smoothing with a damped trend on the monthly
failure count. It needs `forecast_min_months` (24) of history and has no interval.

| Relation | Rule |
|---|---|
| `BROAD_TO_SPECIFIC` | at least 80 % of the smaller issue's vehicles lie in an issue at least 1.5 times as large |
| `SHARED_CAUSE` | vehicle Jaccard of the two issues at least 0.2 |
| `EARLY_SIGN_TO_FAILURE` | on shared vehicles one issue's first claim comes first in at least 70 % of at least 10 ordered cases, the shared vehicles are at least 20 % of the smaller issue, and a two-sided sign test passes at 0.05 after Bonferroni correction for the pairs tested |

Issues with fewer than 10 vehicles get no relations. A matching build profile alone is **not** a shared
cause by default: where most issues share one model and one build window it is noise.

Priority, first rule that applies:

1. `COOLING` → LOW
2. `GROWING` → HIGH
3. half or more of the alerts start at the edge of the monitoring window → MEDIUM (rule the artifact out first)
4. cost score in the top 10 % of the issues → HIGH
5. new issue built from 3 or more **different** alerts → HIGH (the same alert in three runs is one alert)
6. otherwise MEDIUM

| Rule | For | Action |
|---|---|---|
| F1 | field | review the not yet failed vehicles of the affected build window (HIGH issues only) |
| F2 | field | use the early-sign issue as trigger for a preventive check |
| F3 | field | address the market that holds half or more of the affected vehicles first |
| F4 | field | no new field action for recent builds; keep monitoring the vehicles already affected |
| E1 | engineering | start root-cause analysis now (HIGH issues) |
| E2 | engineering | investigate the more specific issue first |
| E3 | engineering | analyse together with the issue that shares vehicles |
| E4 | engineering | verify the fix, then close (tracked and cooling) |
| E5 | engineering | check for a window-edge artifact before acting |
| E6 | engineering | trend not reliable yet |

Every action carries its rule id and the numbers that triggered it. A rule that fires for several
related issues lists the three strongest and counts the rest.

## The registry

`save_alert_issue_registry_tool` writes two promoted, saved CAS tables in the caslib you name:

- `FQAAGENT_ISSUES`: one row per issue and snapshot date (status, trend, priority, counts). Appended;
  saving twice on one date replaces that date's rows.
- `FQAAGENT_ISSUE_ALERTS`: the alerts of every issue with their breakout values and build window,
  merged by alert. The alert definition is stored, so an alert stays matchable after its run's output
  table has been deleted.

Single alerts are stored as watch items (an issue of one alert). Status is written as `OPEN`; closing
an issue is a human decision and is done by setting `STATUS = 'CLOSED'` in `FQAAGENT_ISSUES`.
Always run with `confirm=false` first, show the user the counts, and write only after approval.

## Reading the result

- Start with `summary`: `issues`, `single_alerts`, `new_alert_overlap`, `grouping_stability`,
  `skipped_runs`, `warnings`.
- Issues are sorted by priority, then vehicles; ten per page (`start`, `limit`, `sort_by`).
- Quote `n_units` (vehicles, counted once), not the sum of the alerts' vehicles.
- Say "alert", never "alarm"; say "possible shared cause", not "same root cause": a relation is an
  association on shared vehicles, not a proven cause.

## Limits

- Alerts without a common vehicle are not grouped, whatever their build profile.
- The vehicle sets ignore the run's data selection (see step 1).
- Time-in-service and event-period alerts, On Demand and Threshold runs are not covered.
- The text component only works where technicians' comments are populated.
- Measured on the reference tenant (synthetic data, 892 alerts in 4 runs, November 2026): 308 issues
  and 129 single alerts at threshold 0.5; agreement 0.997 at 0.6 but 0.77 at 0.4. Almost every issue
  was the same alert reported by three runs; only 2 of 131 labor-breakout alerts grouped with part
  alerts, because labor and part codes are independent in that data. Thresholds and weights are
  defaults, not values calibrated on real field data.
