# MTOP — Cluster Job Monitor

MTOP is a terminal-based (TUI) tool for monitoring and managing ML training jobs running on the [Cloud.ru AI](https://api.ai.cloud.ru) cluster. It presents a live, `htop`-style interface over jobs in a workspace, with quick access to logs, SSH, and job control.

> **Note for agents:** Keep this file in sync with the codebase. If your changes affect anything already described here (features, project structure, keybindings, configuration, or UI behavior), update this document in the same change.

## Features

- **Multiple owner queues** — Team owner queues are discovered from allocation-scoped workspace jobs/notebooks and the physical placement of their non-shared workloads; foreign Monitoring records and shared placement cannot add another team's queue. Discovery is persisted with workspace/allocation identity and a 26-hour disk TTL. `additional_queues` is an optional explicit supplement; changing primary queue preserves it, changing region/allocation clears it. All owners appear in Jobs/resource filters even without current rows and participate in Nodes/Jupyters, gap recovery and TUI/Telegram GPU totals. Discovery widens an already-open resource view and invalidates a narrower snapshot/occupancy result. Partial disk writes never reuse another scope's sections. Jupyter queue filtering matches both workload and physical node queue. Occupancy counts the union of physical nodes once, without charging placed notebook metadata a second time.
- **Job-size occupancy fallback** — Requested GPU counts from listed Running/Starting jobs are capped by physical owner capacity remaining after observed Jupyter and shared usage. A partially placed job cannot inflate this estimate beyond the available node capacity.
- **Workspace, allocation & queue selection on startup** — If no workspace is set in `config.toml` (`region` empty/missing), MTOP shows a blocking single-select menu on launch to choose one of `DGX2-MT`, `A100-MT`, `SR003`, `SR004`, `SR005`, `SR006`, or `SR008`; the choice is persisted as `region`. If `allocation_id` is also missing, a second single-select menu follows (after workspace selection) listing allocations the workspace can access (from `workspace_access` on `/v2/allocations`); the choice is persisted as `allocation_id`, and `region` is updated to the allocation's `region_key` when present. If `queue_name` is missing, a third single-select menu follows listing the allocation's queues that own at least one node (from `/v2/allocations/{id}/nodes`; queues with no nodes such as the pre-emptible `shared` overlay are excluded); the choice is persisted as `queue_name`. Each prompt appears only until its value is configured; Esc/Ctrl+C at any prompt exits. Press **`S`** at any time to re-run all three setup menus; choices are saved only after the queue step completes (aborting leaves `config.toml` unchanged).
- **Live job list** — Periodically refreshes jobs from the Cloud.ru public API (`/v2/jobs`), showing full job name (wrapped on hyphens, not truncated), status, queue priority, queue, description, compact creation time (`mm-dd HH:MM` UTC+3), GPU count, average GPU utilization over each job's last hour alive (**Utlz**), and instance type (wrapped). Fetches are scoped to the selected API statuses (`Starting`/`InQueue` map to `Pending`), use a 6000-row page, and join every page, so the API `count` is not silently truncated at 500. Monitoring work is limited to 80 rows around the selection and queue priority refreshes every five minutes. Columns are separated by `│`, with extra space after **Job Name**. Remaining table width goes to **Description**. Running priorities are reused from the allocation Monitoring snapshot; the rate-limited `/v2/queues/{queue_id}/jobs` cache remains the fallback for queue-only states.
- **Status, queue & allocation filtering** — Press Tab to open a modal with three sections: **Statuses** (Running, Pending, InQueue, Starting, Completed, Failed, Stopped, Terminated) and **Queues**, both multi-select checkboxes, plus **Allocation**, a single-select list. Queue choices always include configured owners, shared/default overlays and persisted hidden queues, alongside names discovered from jobs; empty or status-filtered job responses never remove these choices. Enter toggles the highlighted item; Esc closes the menu with the current selection. Overlay choices filter jobs without widening the physical owner scope of Nodes/Jupyters. **InQueue** is a filter for Pending jobs returned by `/awaiting-launch-resources`; the displayed API status remains Pending. **Starting** is inferred from a running pod.
- **Allocation selection** — Choosing an allocation in the filter menu scopes the whole app to it: the job list is fetched for that allocation (`allocation_name` + the allocation's `region_key`), the GPU usage bar and monitoring `project_id` refresh for it, and the choice is persisted to `config.toml` (`allocation_id` and `region`) so it's restored on the next launch. The list is limited to allocations the workspace has access to.
- **Search** — Filter jobs by name, description, status, or instance type (`/` key).
- **GPU usage bar** — Allocation GPU bar plus queue occupancy. Breakdown is disjoint: **jobs**, **jupyter/interactive remainder** on the selected owner queue, and pre-emptible **shared pods actually placed on those nodes**. Allocation-wide live identities and job priorities come primarily from `mls_kube_pod_status_phase`, refreshed once per minute in a single-flight background snapshot. When allocation `allocated.gpu` exceeds the Monitoring workload sum on a relevant node, owner/default/shared `/queues/{id}/pods` fill only that gap and are cached for five minutes. Nodes, queue ids and the last good inventory are disk-cached. A daily pods 429 uses stale identities and a six-hour cooldown. The UI explicitly marks cached/rate-limited data and does not invent `?` owners.
- **Nodes view (`2` / `Q`)** — Node, physical allocation queue, used GPUs, and **Who** (no Free/Eff/N). Queue filter also sees workload queues on the node (`default`, `shared`). A relevant physical `default` node hosting the current workspace notebook is visible but remains labelled `default`; it is never reclassified as the configured Custom queue. Who comes from Monitoring `created_by`, gap-recovery queue pods, and current-workspace job metadata. If all identity sources are unavailable, Used still follows `/allocations/.../nodes` and the detail view says `Unattributed allocation` rather than inventing an owner. Tab/F filters occupancy, type and queue exactly. Enter opens details to stop a job or pause/resume Jupyter.
- **Jupyters view (`3`)** — Combines allocation-wide running Jupyter from Monitoring/queue-gap recovery with current-workspace `/notebooks` metadata. `Queue` is the workload/submission queue; `Node Queue` is the physical queue reported for the node, so a truthful row can be `default → nnmusic-multi` or `default → default`. Paused/CPU/not-yet-placed notebooks can still have Node `—`.
- **Per-job actions** (Enter on a job):
  - View status, priority, queue and assigned nodes
  - View logs via the API
  - View logs from NFS (`~/.mlspace-logs/`)
  - SSH to rank 0 via `mlspace ssh by-rank`
  - Restart a job (creates a new job with the same parameters), with confirmation
  - Stop (delete) a job, with confirmation
- **Color-coded statuses** — Running, Starting, completed, failed, and other states are highlighted in the job table.
- **Color-coded priorities** — Queue priority (`priority_class` from the API) is shown in a compact **P** column as H (high, red), M (medium, green), or L (low, yellow).
- **Cached authentication** — Service-account tokens are obtained once and stored in `token.json` until expiry.

## Project Structure

```
mtop/
├── pyproject.toml          # Entry points: mtop → curses_app; mtop-tg → tg.bot
├── config.toml             # Region (workspace), allocation_id, optional project_id, persisted status/queue filter, queue_name (+ optional shared_queue, default_queue, gpu_per_node, workspace_ns)
├── creds.toml              # Cloud.ru creds + optional telegram_bot_token / telegram_allow
└── src/mtop/
    ├── curses_app.py       # Main TUI loop (JobMonitor)
    ├── config.py           # Loads creds.toml and config.toml (creates empty templates if absent) into a Config singleton
    ├── text_utils.py       # Text wrapping helpers for the UI
    ├── utils.py            # API call cooldown and background-thread caching decorators
    ├── get_nfs_logs.py     # Resolves log file paths on NFS for a job
    ├── cloud/              # Cloud.ru API client layer
    │   ├── auth.py         # Service auth and token caching
    │   ├── jobs.py         # list_jobs, delete_job, restart_job
    │   ├── allocations.py  # Allocation list and GPU resource status
    │   ├── nodes.py        # Allocation nodes/queues: free-nodes report + queue occupancy
    │   ├── monitoring.py   # Per-job GPU utilization + pod-state source for allocation inventory
    │   └── logs.py         # Fetch job logs from the API
    ├── tg/                 # Telegram bot (aiogram) over cloud/ — phone-friendly UI
    │   ├── bot.py          # Handlers + polling entry (mtop-tg)
    │   └── service.py      # Sync adapters + message formatting
    └── ui/                 # Curses UI components
        ├── job_list.py     # Renders the scrollable job table
        ├── action_menu.py  # Per-job action menu and stop confirmation
        ├── status_filter_menu.py  # Modal for statuses/queues (checkbox) & allocation (radio)
        ├── workspace_menu.py  # First-launch workspace (region) picker
        ├── logs_screen.py  # Scrollable log viewer
        ├── resource_screen.py  # Nodes/Jupyters views and details
        ├── free_nodes_screen.py  # Legacy free-nodes renderer
        └── notifications.py
```

## Configuration & Usage

1. Fill in `creds.toml` at the project root. Both `creds.toml` and `config.toml` are created with empty templates on first launch if missing; MTOP exits with an error until `creds.toml` is filled in. Workspace, allocation, and queue are then chosen via startup menus and persisted automatically.
2. Install: `pip install -e .` (or use `uv`).
3. Run: `mtop`

### Keybindings

| Key | Action |
|-----|--------|
| ↑ / ↓ | Navigate jobs |
| Enter | Jobs: action menu. Nodes: details (Enter again to stop/pause). Jupyter: pause/resume |
| `N` | Independently expand/collapse assigned nodes below selected jobs |
| Tab | Open filter menu (statuses & queues multi-select; allocation single-select) |
| `/` | Search / filter |
| `1` | Jobs view |
| `2` / `Q` | Nodes view |
| `3` | Jupyters view |
| `S` | Re-run setup (workspace, allocation & queue); Esc aborts without saving |
| Esc | Back / close |
| Ctrl+C | Quit |

## APIs & Documentation

MTOP talks to two Cloud.ru services: the **Distributed Train public API** (jobs, allocations, logs) and the **Monitoring service API** (per-job GPU metrics for **Utlz** plus allocation-wide pod state for Nodes/Jupyter identities).

### Distributed Train public API

Base URL: [https://api.ai.cloud.ru](https://api.ai.cloud.ru)

| Endpoint | Used for |
|----------|----------|
| `POST /public/v2/service_auth` | Service-account token (`cloud/auth.py`) |
| `GET /public/v2/jobs` | Job list (`cloud/jobs.py`) |
| `GET /public/v2/jobs/{job_name}/nodes` | Assigned nodes shown in job details |
| `GET /public/v2/jobs/{job_name}/logs` | Job logs (`cloud/logs.py`) |
| `DELETE /public/v2/jobs/{job_name}` | Stop job (`cloud/jobs.py`) |
| `POST /public/v2/jobs/restart` | Restart job (`cloud/jobs.py`) |
| `GET /public/v2/allocations` | Allocation list; provides `project_id` for monitoring (`cloud/allocations.py`) |
| `GET /public/v2/allocations/{allocation_id}/resources_status` | Allocation GPU occupancy bar (`cloud/allocations.py`) |
| `GET /public/v2/allocations/{allocation_id}/nodes` | Nodes (owner queue + `resource_usage`) for the queue occupancy bar & free-nodes report (`cloud/nodes.py`); cached for five minutes and persisted |
| `GET /public/v2/queues/?allocation_id=...` | Resolve queue ids by name (`cloud/nodes.py`); observed limit 120/min, with ids also recovered from nodes/jobs/notebooks and disk |
| `GET /public/v2/queues/{queue_id}/pods` | Pods of a queue (`node_name`, `limits.gpu`, `user_email`, ...) for occupancy (`cloud/nodes.py`); observed workspace limit 10000/day |
| `GET /public/v2/queues/{queue_id}/notebooks` | Jupyter servers of a queue, to tag notebook tasks in the report (`cloud/nodes.py`) |
| `GET /public/v2/queues/{queue_id}/jobs` | Job priorities for the main table |

Docs:
- [Distributed Train API reference](https://cloud.ru/docs/aicloud/mlspace/concepts/api)
- [Cloud.ru AI API base](https://api.ai.cloud.ru)

Auth: Bearer token from `service_auth`, plus `x-api-key` and `x-workspace-id` headers (from `creds.toml`).

### Monitoring service API (GPU utilization and workload identity)

Implementation: `cloud/monitoring.py`

Docs:
- [Distributed Train monitoring metrics](https://cloud.ru/docs/aicloud/mlspace/concepts/monitoring__monitoring-metrics) — metric names, labels, and types
- [Get metric history (`export_metrics`)](https://cloud.ru/docs/service-monitoring/ug/topics/guides__metrics__get__history) — primary endpoint used by MTOP
- [Monitoring service API overview](https://cloud.ru/docs/service-monitoring/ug/topics/api-ref)
- [Distributed Train dashboards](https://cloud.ru/docs/aicloud/mlspace/concepts/monitoring__dashboards) — same metrics in the web UI

**Endpoint used:**

```
GET https://monitoring.api.cloud.ru/v1/{project_id}/export_metrics
  ?match=<PromQL selector>
  &start=<unix_ms>
  &end=<unix_ms>
Authorization: Bearer <service_auth token>
```

**`project_id` resolution:** read from the allocation record returned by `GET /v2/allocations` (field `project_id` on the allocation matching `allocation_id` in `config.toml`). Can be overridden by setting `project_id` in `config.toml`.

**Metric for the Utlz column:** `mls_DCGM_FI_DEV_GPU_UTIL` (DCGM GPU compute utilization %, gauge). Other useful metrics from the same source: `mls_DCGM_FI_DEV_FB_USED` (VRAM), `mls_DCGM_FI_DEV_POWER_USAGE`.

**Nodes/Jupyter inventory:** `mls_kube_pod_status_phase{product_type="mlspace", allocation="...", phase="Running"}`. Only a latest value of `1` observed within two minutes is accepted. Labels `node`, `queue_name`, `workspace`, `workspace_id`, `created_by`, `instance_type`, and `product_instance_type` provide allocation-wide placement and ownership. Monitoring can omit a live node; MTOP detects this by comparing workload GPU with allocation `allocated.gpu` and fills the affected node from five-minute-cached owner/default/shared queue pods. Workspace notebook metadata adds descriptions, UUIDs, creation times and canonical workload queues.

**Starting status detection:** `mls_kube_pod_status_phase` with `phase="Running"` and latest value `1`. If the jobs API reports `Pending` but monitoring shows a live Running pod for that `product_instance_name`, MTOP displays **Starting** (container is up, API status lagging). Stale pod specs from failed/requeued jobs (k8s `Pending` only) are ignored.

**Typical `match` filter:**

```promql
mls_DCGM_FI_DEV_GPU_UTIL{product_type="mlspace",product_instance_type="job",workspace_id="<workspace_id>"}
```

Per-job fallback adds `product_instance_name="<job_name>"`. Key labels:

| Label | Meaning |
|-------|---------|
| `product_instance_name` | Job name (matches `job_name` from the jobs API) |
| `product_instance_type` | `job` or `jupyter_server` |
| `workspace_id` | Workspace UUID |
| `allocation` | Allocation name |
| `gpu` | GPU device index |

**Response format:** newline-delimited JSON (one time series per line):

```json
{"metric": {"__name__": "mls_DCGM_FI_DEV_GPU_UTIL", "product_instance_name": "lm-mpi-job-...", ...}, "values": [97, 98, ...], "timestamps": [1783608948857, ...]}
```

**API constraints:**
- Max export window: **24 hours** per request
- `match` must be a plain selector (no aggregation functions or range vectors)
- Same service-account Bearer token works for this endpoint

**How the Utlz column is computed:**
- **Running jobs:** average GPU % over the last hour up to now
- **Stopped / completed / failed jobs:** average over the last hour the job was alive — window `[max(created_dt, end − 1h), end]`, where `end` is `completed_dt` (fallback: `updated_dt` or `created_dt + duration`)
- Values are averaged across all GPUs for the job within that window
- Fetches run in a **background thread** for at most 80 rows around the current selection; running jobs appear first (~1s), and historical jobs fill in as they approach the viewport
- Display: `85%` = measured, `..` = loading (running only), `?` = no monitoring data for that window

**Not used (auth failed with service token):** Grafana-compatible `query_range` at `https://monitoring.api.cloud.ru/grafana/v2/{project_id}/api/v1/query_range` — kept as a code fallback only.
