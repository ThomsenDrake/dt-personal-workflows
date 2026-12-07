---
name: |
  cn-astroturf-mapper
description: |
  Run the deployed `cn-astroturf-mapper` Mistral Studio workflow on the `cn-astroturf-mapper-worker` deployment to map potential X Community Notes astroturfing / coordinated-rating campaigns against given X handles (targets), or set up its daily index and watchlist. Load this skill whenever the user asks to detect, map, or analyze astroturfing campaigns, brigading, or coordinated note ratings targeting specific X accounts, to watch accounts for new campaigns, or says to run the cn-astroturf-mapper workflow.
---

# CN Astroturf Mapper Runner

The `cn-astroturf-mapper-worker` deployment runs three workflows:

- `cn-astroturf-mapper` — audit the given handles (what users usually want)
- `cn-index-ingest` — build the daily index of X's public Community Notes dataset (normally scheduled)
- `cn-astroturf-watch` — re-audit a watchlist, compare with the last delivered alert, post an alert (normally scheduled)

**Privacy guardrail:** the workflows analyze X's *public* Community Notes dataset and report
coordination clusters of **pseudonymous participant IDs only**. Never map those IDs to X
handles/accounts, and say so when presenting results. Findings are hypotheses for human review,
not proof of a campaign.

## What to run

Use the connected Mistral connector (`mistral_mcp`) tools:

1. `execute_workflow` with
   - `workflow_identifier`: `cn-astroturf-mapper`
   - `deployment_name`: `cn-astroturf-mapper-worker`
   - `input`: see "Input" below
   - `_confirmationReason`: e.g. "User asked to map potential Community Notes astroturfing targeting the given handles."
2. Poll `get_workflow_execution` with the returned `execution_id` until `status` is `COMPLETED` or
   `FAILED` (use `read_workflow_execution_events` with `wait_seconds` between polls; the
   `get_steps` query shows `grok_login`, `index`, `resolve_targets`, `analyze`, `assess`). On
   `FAILED`, read `get_workflow_execution_logs`, report the failure, and stop.
3. The first run on a fresh worker builds the index (`index` step shows `building <date>`): this
   downloads the full public dataset once and can take a long time. Tell the user; later runs reuse it.
4. Only with `handle_source` `"grok_cli"`/`"auto"`: on each poll also run
   `query_workflow_execution` with `query_name` `__get_pending_inputs` and drive the Grok login below.

## Grok device-code login (only for handle_source "grok_cli"/"auto")

1. `__get_pending_inputs` returns an entry whose `label` starts with
   "grok device login: open <url> and enter code <code>".
2. Tell the user to open <url> and enter <code> with their grok.com / X login.
3. Submit: `update_workflow_execution` with `update_name` `__submit_input`,
   `input` `{"task_id": <task_id>, "input": {"user_code": "<code>"}}`.
4. If the 10-minute window lapses, the run continues and falls back to x.md per handle.

## Input

```json
{
  "target_handles": ["handle1", "handle2"],
  "handle_source": "xmd",
  "history_scope": "full",
  "lookback_days": 90,
  "with_replies": false
}
```

`target_handles` is the only required field. Map user phrasing onto `input`:

- `@somehandle`, `x.com/somehandle`, or bare `somehandle` → append to `target_handles` (strip `@`
  and URLs; if the user names no handle, ask which handles are the suspected targets).
- "only recent posts" / "last N days" → `history_scope: "recent"`, `lookback_days: N`. The default
  `"full"` audits each target's community-noted posts over its whole history, up to
  `max_history_posts` posts fetched per handle.
- "include replies" → `with_replies: true`. Never set `with_reposts: true`.
- "use Grok / xAI search" → `handle_source: "grok_x_search"` (needs `XAI_API_KEY` on the deployment)
  or `"grok_cli"` (expect the login pause). "x.md first, Grok as fallback" → `"auto"`.
- "more / less sensitive" → lower / raise `min_cluster_size` and `min_co_rating_overlap`;
  "faster or slower coordination" → `co_rating_window_minutes`.
- "skip the slow parts" → `vectors: {"baseline_null_model": false, "viewpoint_adjustment": false}`
  and a smaller `control_sets` (default 20; fewer controls make severity coarser).
- "use today's data even if it means rebuilding" → `index_max_age_days: 0`.

## Output

Summarize for the user from `result`:

- `severity_by_handle` and, per handle in `findings.per_handle[h]`: `severity`
  (`none/low/medium/high/critical`), `coordination_score` (0–100), and from `score`: whether it was
  `calibrated` against control sets, `controls_used`, `low_evidence`, and the metrics whose
  `strongly_exceeds` is true (value vs control mean). A metric strongly exceeds when it passes an
  absolute floor, is above every matched control set, and is at least 1.5x the control mean.
  Severity adds points per independent metric family (synchronized co-rating 2; bursts, lost-helpful
  outcome and rater concentration 1 each; plain cluster size 0), so correlated metrics count once.
  `low_evidence` means fewer than `min_notes_for_calibration` notes, which caps severity at low.
- The main clusters: synchronized co-rating clusters (`Y-…`, raters acting within minutes of each
  other), co-rating clusters (`C-…`), with size, `stance` (`pro_target` helps the target,
  `anti_target` hurts it) and `explained_by_viewpoint` (true means likely organic like-minded raters).
  Never resolve member IDs.
- `changes_since_last_run` (severity change, new clusters, new noted posts). Ad-hoc runs and the
  watch keep separate histories.
- `llm_assessment`: per-handle verdict and evidence; each evidence item cites finding IDs.
  Mention `citation_check.dropped` if claims were dropped.
- `warnings` (index age, unavailable tables, unresolved handles) and `index.snapshot_key`.
- `report_markdown` for the full report (rendered from the complete findings). `findings` is a
  trimmed preview; the complete findings are in storage, referenced by `full_findings` (key and
  sha256). If the user needs every cluster member or ID, point them to `full_findings`.
- Always end with `result.disclaimer`.

## Checking a specific claim

When the user quotes a claim of brigading ("about 500 accounts rate notes against X 53-to-1"), run
`cn-claim-check` on the same deployment instead of the mapper. Input: `group_handles` (the claim's
targets), optional `test_handles` (other accounts to measure the groups on), `comparison_sets`
(named sets of other accounts, so the imbalance can be compared), `claim_text`, and `claim` with
only the numbers the claim states (`group_size`, `agreement_pct`, `helpful_ratio`,
`unconnected_helpful_pct`, `present_on`). See `examples/sample_claim_input.json`. Report the
`verdicts` table (each `consistent`, `not consistent` or `not tested`), then `summary.text`, and
list `warnings` (handles that could not be resolved). Counts only: never ask for or report rater
IDs. Always end with `result.disclaimer`.

## Watchlist and daily index

When the user wants ongoing monitoring:

- `cn-astroturf-watch` input: `{"watchlist": ["h1", "h2"], "params": {...any mapper fields...},
  "alert_min_severity": "medium", "alert_on_new_clusters": true}`. It posts to the
  `CN_ALERT_WEBHOOK_URL` secret (Slack-compatible) when a handle at or above `alert_min_severity`
  was never alerted, rose above its last alerted severity, or has a new cluster. It compares with the
  last alert actually delivered, so an alert that failed to send fires again next run. `alert.sent:
  false` with `alerts` listed means they are still pending (for example the webhook secret is missing).
- Schedule `cn-index-ingest` (input `{}`) daily and `cn-astroturf-watch` an hour later with overlap
  policy Skip, in Studio
  (Workflows → Schedules) or via the schedules API. Confirm the schedule and watchlist with the user
  before creating it.

## Troubleshooting

- Deployment not ready → `get_workflow_deployment` for `cn-astroturf-mapper-worker`; report
  `ready` / `rollout_status` / `active_worker_count`.
- Workflow not registered → `list_workflow_registrations` with the workflow name; the worker code in
  `workflows/cn-astroturf-mapper/worker` of the dt-personal-workflows monorepo must be deployed
  (dockerfile `deploy/docker/Dockerfile.cn-astroturf-mapper`).
- `FAILED` with "no Community Notes snapshot reachable" → the public data host is unreachable or the
  layout changed; check `CN_DATA_BASE` / `CN_LOOKBACK_DAYS`.
- `FAILED` with an x.md 429 → bind the `x_md_api_key` secret (`X_MD_API_KEY`, an x.md key, not an
  X token) or audit fewer handles per run. x.md 403/404/5xx only add a per-handle `warning`.
- A handle `warning` with "rejected" → Grok returned post IDs outside the window or for another
  account; those IDs were dropped.
- Index builds run out of disk or memory → mount a volume at `CN_INDEX_DIR`, raise
  `CN_DUCKDB_MEMORY`, or set `CN_BLOB_CONFIG_JSON` so one build is shared.
