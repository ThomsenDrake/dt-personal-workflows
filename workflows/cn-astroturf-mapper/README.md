# CN Astroturf Mapper (Mistral Studio Workflows)

> This workflow is one self-contained package in the personal Mistral workflows monorepo — see the [repo-root README](../../README.md).

Four [Mistral Workflows](https://docs.mistral.ai/studio/workflows/quickstarts/your-first-workflow) on one worker that map **potential** X Community Notes astroturfing / coordinated-rating campaigns against a list of X handles (the potential *targets*):

| Workflow | What it does | Run it |
| --- | --- | --- |
| `cn-index-ingest` | Builds a Parquet index of X's [public Community Notes dataset](https://communitynotes.x.com/guide/en/under-the-hood/download-data) for the newest daily snapshot | daily schedule |
| `cn-astroturf-mapper` | Audits the given handles against the index | on demand (the Vibe skill) |
| `cn-astroturf-watch` | Re-audits a watchlist, diffs each handle against its previous run and posts an alert | daily schedule, after ingest |
| `cn-claim-check` | Checks a stated brigading claim: one-sided rater groups, how they recur, whether their accounts look authentic, how the imbalance compares with other accounts | on demand |

> **Privacy guardrail (do not remove).** The public dataset exposes raters and note authors only as hashed pseudonymous `participantId`s. These workflows **never** map participantIds back to X handles or accounts — they report coordination *clusters of pseudonymous IDs*, never identities. Re-identification would violate X's data terms; attribution requires external data and is out of scope. Findings are hypotheses for human review, not proof of a campaign.

## How a run works

~~~mermaid
flowchart LR
    subgraph daily[cn-index-ingest, daily]
      S[resolve one snapshot date<br/>for all four tables] --> I[download + convert shards<br/>in parallel, resumable]
      I --> F[finalize: bucketed ratings,<br/>stats, status, enrollment]
      F --> G[snapshot-wide MinHash<br/>co-rating clusters]
    end
    subgraph audit[cn-astroturf-mapper]
      R[resolve handles to post IDs<br/>x.md, cached per handle] --> A[query the index: notes, ratings,<br/>status, histories, controls]
      A --> D[detectors + viewpoint model<br/>+ control calibration]
      D --> H[run history + diff]
      D --> L[LLM assessment<br/>citing finding IDs]
    end
    G -. local disk or blob mirror .-> A
~~~

- **The dataset is downloaded once a day, not once per run.** `cn-index-ingest` fetches every shard of one snapshot date (notes, ratings, status history, enrollment never mix days), converts it with DuckDB to Parquet, and partitions ratings by note and by rater, sorted by key inside each bucket so Parquet row-group statistics can skip data. An audit no longer re-streams ~184M ratings twice per run, but it is not a point lookup: with thousands of target raters, rater histories touch every `ratings_by_rater` bucket, and control sets touch most `ratings_by_note` buckets. If no index is ready, the mapper builds one inline first. `index_max_age_days` (default 3) lets an audit use a slightly older local snapshot instead of rebuilding.
- **Durable, resumable ingest.** Each shard is converted to its own checkpoint file; a retried ingest skips finished shards and resumes a partly downloaded zip with a Range request. Downloads heartbeat as bytes arrive. Downloads and DuckDB conversions share worker-wide limits across all tables (`CN_DOWNLOAD_CONCURRENCY`, default 4; `CN_CONVERT_CONCURRENCY`, default 1). A shard listing that stops early on a transient error fails the run instead of building a partial index. Finalize writes a new `build-<timestamp>/` directory and swaps `manifest.json` atomically, so a forced rebuild never deletes files a running audit is reading.
- **Full findings by reference, a bounded preview inline.** Temporal limits each payload to 2 MB, so the complete findings never travel through workflow history. `cn_analyze` stores them losslessly (participant IDs interned once, each cluster stored once, gzip; about 4–6× smaller than raw JSON) under `findings/<run_id>.json.gz` in `CN_INDEX_DIR`, and in the bucket when `CN_BLOB_CONFIG_JSON` is set. The result carries `full_findings`: the storage key, the sha256 of the canonical findings, and sizes. `examples/fetch_findings.py` loads them back and checks the hash. The markdown report is rendered from the full findings. `findings` in the result is only a preview trimmed to about 1 MB: per-handle entries carry cluster IDs only, long ID lists keep a `*_count`, and member lists and row counts shrink until it fits (`findings.result_trim` says how far).
- **One worker per run.** File-dependent steps (index, resolution cache, artifacts, Grok CLI login) run in one sticky worker session, so the files one step writes are on the disk the next step reads. Set `CN_BLOB_CONFIG_JSON` to mirror built snapshots to a bucket so any worker can reuse them; otherwise mount a volume at `CN_INDEX_DIR`. With `CN_COMPUTE=mistral_cloud` (the managed image), the index build and the analysis each run on their own Mistral Cloud VM and the bucket is required: see Deploy.

## Scoring: compared with matched controls

Raw counts grow with how much attention an account gets, so the old fixed point weights flagged ordinary accounts. Each handle is now compared with `control_sets` (default 20) sets of *other* community-noted posts drawn from the same snapshot, matched on notes per post, rating volume and calendar quarter. Control sets pool posts from many unrelated accounts, so they have no shared audience; any account with a fan base beats them on plain co-rating cluster size. The same metrics are computed on the handle and on every control set:

| metric | meaning |
| --- | --- |
| `sync_cluster_excess` | largest group of raters who rate the same notes within `co_rating_window_minutes` of each other, minus the largest such group after shuffling each rater's own delays across their notes |
| `max_cluster_size`, `direction_cluster_max` | largest co-rating cluster (Jaccard) and same-direction cluster |
| `lockstep_share` | share of raters who vote one way ≥ `direction_one_sided_threshold` |
| `significant_bursts_per_note` | one-sided bursts beyond the note's own ±2h background rate (Poisson p ≤ `burst_max_p_value`), excluding the surge right after a note is first shown |
| `sync_burst_groups` | near-simultaneous bursts on different notes sharing raters |
| `lost_helpful_rate` | notes that were Currently Rated Helpful and are not anymore |
| `concentrated_rater_share` | raters whose ratings in the whole snapshot are mostly the target's notes |

A metric *strongly exceeds* when it reaches an absolute floor (for example 6 raters for cluster size, 2 sync-burst groups, a 10% lost-helpful rate), is above every control set, and is at least 1.5× the control mean. Metrics that share inputs form one family, and a family counts once:

| family | metrics | points |
| --- | --- | --- |
| cluster | `max_cluster_size`, `direction_cluster_max`, `lockstep_share` | 0 (context only, for the fan-base reason above) |
| sync_corating | `sync_cluster_excess` (already tested against its own timing null) | 2 |
| bursts | `significant_bursts_per_note`, `sync_burst_groups` | 1 |
| outcome | `lost_helpful_rate` | 1 |
| concentration | `concentrated_rater_share` | 1 |

Severity from points: 4+ `critical`, 3 `high`, 2 `medium`, 1 `low`, else `none`. Under the null a family beats all 20 controls with probability about 1/21, so `medium` needs either the permutation-tested sync family or two independent families (about 1.4%). Cluster metrics are also not counted when the viewpoint model explains the clusters, and fewer than `min_notes_for_calibration` notes on the handle's posts caps severity at `low`. The 0–100 `coordination_score` summarizes the same comparison. Without control sets the legacy uncalibrated score is used and marked `calibrated: false`.

## Detectors

All report pseudonymous IDs only, with `finding_id`s the LLM must cite.

- **Co-rating clusters (`C-`)** — union-find on Jaccard ≥ `min_co_rating_overlap`; exact pairs up to 2M candidates, MinHash LSH beyond.
- **V1 cross-handle raters (`X-`)**, **V2 direction lockstep (`L-`, `D-` clusters)**, **V4 note-author coordination (`A-`, `AD-`)**, **V5 synchronized bursts (`S-`)** — as before.
- **V3 enrollment cohorts (`E-`)** — target-note raters grouped by the day they joined. Current snapshots publish no account-creation time (only `timestampOfLastStateChange`, which follows scorer runs), so the day of each rater's first rating stands in (`params.day_basis: "first_rating"`), and a day is flagged only when it has at least `enrollment_cohort_min_size` starts and is improbable (Poisson p ≤ `enrollment_cohort_max_p_value`, default 0.001) against that month's average day.
- **V6 baseline / permutation null** — rater histories come from the index (up to `baseline_sample_per_rater` per rater for the `max_raters_history` most active target raters).
- **V7 rater concentration (`K-`)** — thin-history accounts that mostly rate the targets.
- **V8 tag lockstep** — identical rating-reason tags inside a cluster against random pairs.
- **V9 viewpoint adjustment** — a one-factor matrix factorization (like the Community Notes scorer). Each rater's viewpoint is fitted from their ratings *outside* the target notes only (at least 10 of them); the target notes are then fitted with those rater parameters held fixed, so a group cannot be explained by a viewpoint it shows only on the targets. Clusters with no excess residual agreement, at least half their members placed by history, and a median history of 10+ ratings are marked `explained_by_viewpoint`: likely organic like-minded raters. `modelingGroup` from enrollment is reported per cluster.
- **V10 global clusters (`G-`)** — built once per snapshot over every rater with MinHash LSH; the audit reports which reach the target notes and how much of each cluster is on them.
- **V11 synchronized co-rating (`Y-`)** — raters rating the same notes within minutes of each other, tested against the per-rater delay-shuffle null.
- **Status flips (`F-`)** — read from the one-row-per-note `noteStatusHistory` columns (first / current / most recent non-NMR status): a note whose first or latest status was Currently Rated Helpful and whose current status is not lost it.
- **Stance** — every rating, burst, flip and cluster says whether it helps (`pro_target`) or hurts (`anti_target`) the target, from the note's classification.

## Measured quality

`examples/run_eval.py` builds synthetic worlds (two-faction organic raters, accounts with organic fan bases) with and without a planted campaign. Control sets are built as in production: random noted posts pooled across 40 other accounts. It measures recall (campaign rated medium+ and recovered as a cluster) and false positives (clean world rated medium+). 10 seeds per scenario:

| scenario | recall | false positives | legacy score false positives |
| --- | --- | --- | --- |
| default campaign (15 thin accounts, minutes apart) | 1.00 | 0.00 | 1.00 |
| organic fan brigade on the target (3× fans) | 0.90 | 0.00 | 1.00 |
| stealthy aged accounts (200 ratings of history, 90-min spread) | 0.90 | 0.00 | 1.00 |
| small slow campaign (8 accounts) | 0.70 | 0.00 | 1.00 |

Controls must be built the way production builds them: with one whole account per control set (`WorldSpec(control_mode="account")`, which production cannot do), the same clean worlds score lower and these numbers look better than they are.

`tests/test_eval_gate.py` runs a smaller version in CI and fails if recall or false positives regress. Synthetic worlds are a sanity check, not a measurement on real campaigns.

## Handle sources

- **x.md** (default, `handle_source: "xmd"`) — `GET {X_MD_BASE_URL}/api/v1/profiles/{handle}/posts`. Each post's `id` joins to the CN `tweetId`. `history_scope: "full"` walks the whole history (from 2006-03-21, capped at `max_history_posts`); `"recent"` covers `lookback_days`. 429 fails with an actionable error; 502/503/504 are retried (honouring `Retry-After`, `CN_XMD_RETRY_ATTEMPTS` attempts in total, default 4, each wait capped at `CN_XMD_RETRY_MAX_SECONDS`, default 60) before they, like 403/404/other 5xx and an `error` body returned with HTTP 200, add a per-handle `warning`. `X_MD_API_KEY` (Bearer) raises the import allowance — it is not an X API token.
- **Resolution cache** — with `use_resolution_cache` (default on), a complete earlier fetch is reused and only posts since its newest post are fetched.
- **xAI Grok X Search** (`"grok_x_search"`, `XAI_API_KEY`) and the **Grok CLI** (`"grok_cli"`, cached login) return post URLs inside model output, so every ID is checked: it must come from a URL under the requested handle and its snowflake timestamp must fall in the requested window. Rejected IDs are counted (`ids_rejected`) and flagged. `"auto"` tries x.md first.
- **Grok CLI login** — with `grok_cli` / `auto` and no cached login, the run pauses on a pending input whose label shows the device URL and code (`__get_pending_inputs`); submit `{"task_id": ..., "input": {"user_code": "<code>"}}` with `__submit_input`. The label is part of the execution's event history; the result and the `get_grok_auth` query never carry the code, and the CLI's token file is never read.

## Input (`cn-astroturf-mapper`)

`target_handles` is required; everything else has a default.

| field | default | notes |
| --- | --- | --- |
| `handle_source` | `"xmd"` | `"xmd"`, `"grok_x_search"`, `"grok_cli"`, `"auto"` |
| `history_scope` / `lookback_days` / `max_history_posts` / `max_tweets_per_handle` | `"full"` / 90 / 50000 / 500 | post window and caps |
| `with_replies` / `use_resolution_cache` | false / true | |
| `control_sets` / `min_notes_for_calibration` | 20 / 5 | calibration |
| `index_max_age_days` | 3 | accept an older local snapshot instead of rebuilding |
| `min_notes_for_rater`, `min_co_rating_overlap`, `min_cluster_size` | 3, 0.5, 5 | clusters |
| `co_rating_window_minutes`, `min_sync_overlap`, `min_sync_shared_notes`, `sync_null_permutations` | 30, 0.3, 3, 10 | synchronized co-rating |
| `burst_window_minutes`, `burst_min_ratings`, `burst_one_sided_ratio`, `burst_max_p_value`, `post_display_hours` | 30, 8, 0.8, 0.001, 6 | bursts |
| `direction_min_ratings`, `direction_one_sided_threshold` | 5, 0.9 | lockstep |
| `concentration_threshold`, `concentration_min_ratings` | 0.5, 3 | V7 |
| `baseline_sample_per_rater`, `max_raters_history`, `null_permutations` | 200, 3000, 200 | histories and nulls |
| `vectors` | all on | per-detector switches (names above) |
| `detect_flips`, `model`, `max_vector_rows_in_result`, `omit_tweet_ids_from_result` | true, `mistral-large-latest`, 200, false | |

`cn-astroturf-watch` takes `watchlist`, `params` (any mapper field), `alert_min_severity` (default `medium`) and `alert_on_new_clusters`. It alerts on a handle's first audit or when severity rises or a new cluster appears, at or above `alert_min_severity`. Watch runs and ad-hoc mapper runs keep separate histories (`runs/watch/`, `runs/adhoc/`), so an ad-hoc audit never moves the watch baseline. History and alert state live in the bucket when `CN_BLOB_CONFIG_JSON` is set (shared by every worker), else under `CN_INDEX_DIR`.

How watch avoids losing alerts:
- **Compared with the last delivered alert.** Alerts are owed when a handle at or above `alert_min_severity` was never alerted, rose above the severity it was last alerted at, or (with `alert_on_new_clusters`) has a cluster unlike every alerted one. That is checked against `alert_state.json`, which only changes after a successful delivery, not against the previous run. An alert that was not delivered fires again on the next run. When a handle's severity falls, its alert state is lowered too, so a later rise alerts again.
- **Delivered before anything is committed.** Order: compute owed alerts, POST, then record alert state, then commit the run as the diff baseline. A crash in between can repeat an alert (each carries `[alert <run_id>:<handle>]`), never drop one.
- **Failures are loud.** A non-2xx or network error raises, and Temporal retries for about an hour (40 attempts, at most 100 s apart). If that runs out, the watch run fails, nothing is marked delivered, and the next run alerts again. Without `CN_ALERT_WEBHOOK_URL` the run succeeds with `alert.sent: false`, a warning, and the alerts kept pending.
- **No overlapping writers.** Committing compares the stored latest run with the baseline this run diffed against and refuses to overwrite a newer one. Schedule the watch with overlap policy **Skip**. `cn-index-ingest` takes `force`, `max_age_days` and `global_clusters`.

## Output (`cn-astroturf-mapper`)

- `severity_by_handle`, `warnings`, `index` (snapshot used and whether it was local, from blob, stale or freshly built)
- `targets`: per handle source, counts, warnings, `cache` — never the post ID lists (they stay in the run artifact)
- `full_findings`: reference to the complete, untrimmed findings (`key`, `sha256`, `stored_bytes`, `json_bytes`, `local_path`, `blob`)
- `findings.per_handle[h]` (preview): `severity`, `coordination_score`, `score` (calibration detail per metric: value, control mean, p, strongly_exceeds), `metrics`, `stance`, `cluster_ids` (look them up in `findings.all_clusters`), `direction_cluster_ids`, `sync_cluster_ids`, `bursts`, `status_flips`, `noted_tweet_ids` (capped; `noted_tweet_ids_count` has the total), `vector_hits`
- `findings.vectors`: every detector's params, summary and rows; cluster member lists are capped at 50 IDs in the result (`members_total` keeps the count), fewer when the result would exceed its size budget
- `changes_since_last_run`: per handle severity change, score delta, new clusters, new noted posts
- watch only, `alert`: `alerts` owed (handle, `alert_id`, reasons, new clusters), `sent`, `delivered`
- `llm_assessment`: verdicts and evidence items that each cite finding IDs; `citation_check` counts dropped claims. Severity and score always come from the detector, and a "targeted" verdict without a valid citation, or on a handle whose calibrated severity is none, is reverted.
- `data_sources` (snapshot date, rows per table, artifact directory), `report_markdown`, `disclaimer`

## Claim check (`cn-claim-check`)

Tests a specific claim ("a bloc of ~500 accounts rates notes against these people 53-to-1") instead of searching for coordination. Counts only: participant IDs build the groups and never leave the worker; the result and report are checked for ID-like strings before they are returned.

1. **Groups.** On the claim's target accounts (`group_handles`), raters who rated notes on at least `min_handles` of them, at least `min_ratings` times, and voted against the poster in at least `one_sided_threshold` of those ratings form the against-poster group; at most 1 − threshold, the for-poster group. A vote is against the poster when it calls a misleading note helpful or a not-misleading note not helpful.
2. **Recurrence on every account.** For each target and `test_handles` account: members present, posts reached, members on 1 / 3+ / a quarter / half of the noted posts, median members per note, overlap between notes' member sets, direction. With `leave_one_out`, each target is also measured with groups rebuilt from the other targets only.
3. **Authenticity.** Against active mixed raters and every other rater on the same notes: first-rating dates (the dataset has no creation time) with a month-matched same-day batching test, enrollment state (removed, earned out), lifetime ratings and the share on the audited accounts, and hours to rate against other raters on the same note.
4. **Comparison.** The same group rule on each `comparison_sets` entry and on every pair inside it, so the against : for ratio can be read against other accounts.
5. **Outcome.** Share of the targets' misleading notes now rated Helpful, against `control_sets` matched control sets.

Verdicts are fixed rules, each `consistent`, `not consistent` or `not tested`:

| check | rule |
| --- | --- |
| C1 group size | observed within a factor of 2 of `claim.group_size` |
| C2 agreement | within 3 points of `claim.agreement_pct` (agreement with the group's majority on each note) |
| C3 helpful ratio | observed at least half of `claim.helpful_ratio` on misleading notes |
| C4 baseline | raters outside the group within 10 points of `claim.unconnected_helpful_pct` |
| C5 per account | members present within a factor of 2 of each `claim.present_on` entry |
| C6 same accounts recur | at least a quarter of present members rated half or more of an account's noted posts (leave-one-out where available) |
| C7 inauthentic accounts | any authenticity signal fires (recent starts, same-day batches, narrow, removed, fast) |
| C8 unusual imbalance | the targets' against : for ratio exceeds every comparison set's |

C1–C5 run only for numbers the claim states. With `write_summary`, the model writes a short summary that must repeat every verdict exactly (one retry); otherwise the summary is generated from the table. Input: `group_handles` (required), `test_handles`, `comparison_sets` (`{"name": [handles]}`), `claim_text`, `claim`, the group rule (`min_handles` 2, `min_ratings` 5, `one_sided_threshold` 0.9), `leave_one_out`, `batch_null_draws`, `control_sets`, and the handle-resolution fields of the mapper. See `examples/sample_claim_input.json`. Output: `verdicts`, `summary`, `findings` (groups, per_account, authenticity, outcomes, comparison, coverage), `warnings` (handles x.md could not resolve), `report_markdown`. With `CN_COMPUTE=mistral_cloud` the check runs on its own compute VM like the analysis.

## Limitations

- No rater or author geo field exists in the public dataset; geographic claims are not testable.
- All signals are correlations on pseudonymous IDs; organic partisan brigading can look similar. The viewpoint model and controls reduce that, they do not remove it.
- Raters who always rate at the same delay after a note appears keep their synchrony under the timing null; concentration, tag lockstep and global clusters cover that case.
- Control sets are other noted posts, not accounts matched on audience; a handle with an unusually engaged audience can still stand out.
- The claim check cannot tell real people coordinating through established accounts from organic partisans: both pass the authenticity checks. Comparison accounts are chosen by whoever runs it.

## Layout

~~~
workflows/cn-astroturf-mapper/
  worker/
    pyproject.toml, uv.lock          # pinned dependencies (install from the lock)
    src/worker/workflows/
      cn_astroturf_mapper.py         # the four workflows
      activities.py                  # sticky activities (index, resolve, analyze, LLM, alerts)
    src/worker/cn/
      cndata.py                      # snapshot discovery, shard probing, downloads
      index.py                       # DuckDB/Parquet index: ingest, finalize, global clusters, queries
      store.py                       # bucket: snapshots, findings, run history
      sources.py, grok_login.py      # handle resolution, ID validation, cache; Grok login
      detectors.py, graph.py         # detectors; exact / MinHash LSH similarity graph
      viewpoint.py, scoring.py       # matrix factorization; control calibration
      analysis.py                    # all detectors over one data bundle
      claimcheck.py                  # claim check: run, verdicts, summary checks, report, ID guard
      blocs.py, authenticity.py      # one-sided groups and recurrence; account authenticity checks
      comparison.py                  # the group rule on comparison accounts
      report.py, history.py          # LLM prompt + citation checks, markdown; run history, alerts
      evaluation.py                  # synthetic worlds with planted campaigns
      compute.py                     # runs the index build and the analysis on Mistral Cloud VMs
    src/worker/entrypoints/
      worker.py                      # the worker
      compute_job.py                 # what a compute VM runs
    tests/                           # unit, index, eval gate, end-to-end on a local Temporal server
  examples/  run_execution.py, run_eval.py, sample_input.json, sample_watch_input.json, sample_claim_input.json
  skill/SKILL.md
~~~

## Local development

1. `cp .env.example .env` at the repo root and set `MISTRAL_API_KEY`.
2. `cd workflows/cn-astroturf-mapper/worker && uv sync --frozen --extra dev`
3. Tests: `uv run pytest -q` (the end-to-end test starts a local Temporal dev server).
4. Worker: `mistral dev` from the repo root, or `PYTHONPATH=src uv run python -m worker.entrypoints.worker`.
5. Quality table: `uv run python ../examples/run_eval.py`.

## Deploy (managed deployment, heavy steps on Mistral Cloud VMs)

A managed worker is too small for the index: one ingest was OOM-killed converting ratings shards, the snapshot-wide cluster build needs about 12 GB of RAM, and the built index takes about 13 GB of disk that a managed worker does not have. So the image sets `CN_COMPUTE=mistral_cloud`: the managed worker orchestrates, resolves handles and calls the LLM, and the two heavy steps each run on a Mistral Cloud VM that it creates as its own service account:

| step | activity | on the VM |
| --- | --- | --- |
| index build | `cn_remote_build_index` | downloads and converts every shard, finalizes, builds the global clusters, uploads the snapshot to the bucket |
| analysis | `cn_analyze` | downloads the snapshot from the bucket, runs the detectors and controls, stores the full findings in the bucket |

`worker.cn.compute` uploads the worker source, the locked requirements and a `uv` binary, writes the job and the `CN_*` settings (mode 600), and runs `python -m worker.entrypoints.compute_job` in the background on Python 3.12. The activity heartbeats the job's progress; a retried attempt follows the same VM instead of starting over. The VM is deleted when the job ends, fails or is cancelled, and Mistral Cloud deletes it after `CN_COMPUTE_TTL_SECONDS` (13 h) in any case. The VM gets the `CN_*` settings only, never the Bitwarden token or a Mistral credential. `cn_index_status` only reads the bucket's `latest.json` and manifest: the managed worker never downloads the index.

- github_url `https://github.com/ThomsenDrake/dt-personal-workflows`, a commit SHA, deployment `cn-astroturf-mapper-worker`, dockerfile `deploy/docker/Dockerfile.cn-astroturf-mapper` (installs from `uv.lock`).
- Service account role: `cloud_user` (Mistral Cloud User), to create the VMs. Studio grants it only when the deployer holds it.
- Secret: one workspace secret holding a Bitwarden Secrets Manager machine-account token, bound as `BWS_ACCESS_TOKEN`. The image starts the worker through `bws run`, which loads every secret the machine account can read as env vars (named by their keys) and removes the token from the worker's environment. Bind `BWS_PROJECT_ID` too to read one project only, and `BWS_SERVER_URL` for an EU account (`https://vault.bitwarden.eu`).
- In the Bitwarden project: `X_MD_API_KEY`; `CN_BLOB_CONFIG_JSON`; optional `XAI_API_KEY` and `CN_ALERT_WEBHOOK_URL` (Slack-compatible incoming webhook) for `cn-astroturf-watch`. Do not add `MISTRAL_API_KEY`: a managed worker authenticates with its service account.
- `CN_BLOB_CONFIG_JSON` is a Workflows SDK `BlobStorageConfig`. For a Cloudflare R2 bucket, with an R2 API token scoped to that bucket (Object Read & Write): `{"storage_provider": "s3", "bucket_name": "cn-astroturf-index", "prefix": "cn-index", "endpoint_url": "https://<account id>.r2.cloudflarestorage.com", "region_name": "auto", "aws_access_key_id": "...", "aws_secret_access_key": "..."}`. Run history, watch alert state and full findings live there too. A lifecycle rule deleting `cn-index/snapshots/` after 7 days keeps old snapshots from piling up.
- VM size: `CN_COMPUTE_INSTANCE_TYPE` (default `3xlarge`, 24 vCPU / 32 GB), `CN_COMPUTE_REGION` (`nl-north-1`), `CN_COMPUTE_DUCKDB_MEMORY` (`16GB`), `CN_COMPUTE_DUCKDB_THREADS` (`4`). Unset `CN_COMPUTE` (or set it to `local`) to run everything on the worker itself, as in local development.
- Schedules (Studio → Workflows → Schedules, or `POST /v1/workflows/{id}/schedules`): `cn-index-ingest` daily; `cn-astroturf-watch` daily an hour later with your watchlist and overlap policy Skip.
- Tuning: `CN_DUCKDB_MEMORY`, `CN_DUCKDB_THREADS`, `CN_BUCKETS`, `CN_DOWNLOAD_CONCURRENCY`, `CN_GLOBAL_CLUSTERS` and the `CN_GLOBAL_*` knobs (see `.env.example`); the `CN_*` ones reach the VMs.
