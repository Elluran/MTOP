# MTOP — Cluster Job Monitor

MTOP is a terminal-based (TUI) tool for monitoring and managing ML training jobs running on the [Cloud.ru AI](https://api.ai.cloud.ru) cluster. It presents a live, `htop`-style interface over jobs in a workspace, with quick access to logs, SSH, and job control.

> **Note for agents:** Keep this file in sync with the codebase. If your changes affect anything already described here (features, project structure, keybindings, configuration, or UI behavior), update this document in the same change.

## Features

- **Workspace, allocation & queue selection on startup** — If no workspace is set in `config.toml` (`region` empty/missing), MTOP shows a blocking single-select menu on launch to choose one of `DGX2-MT`, `A100-MT`, `SR003`, `SR004`, `SR005`, `SR006`, or `SR008`; the choice is persisted as `region`. If `allocation_id` is also missing, a second single-select menu follows (after workspace selection) listing allocations the workspace can access (from `workspace_access` on `/v2/allocations`); the choice is persisted as `allocation_id`, and `region` is updated to the allocation's `region_key` when present. If `queue_name` is missing, a third single-select menu follows listing the allocation's queues that own at least one node (from `/v2/allocations/{id}/nodes`; queues with no nodes such as the pre-emptible `shared` overlay are excluded); the choice is persisted as `queue_name`. Each prompt appears only until its value is configured; Esc/Ctrl+C at any prompt exits. After launch, the same workspace/allocation/queue choices can be changed at any time from the **Settings tab** (`5`).
- **Live job list** — Periodically refreshes jobs from the Cloud.ru public API (`/v2/jobs`), showing name, status, queue priority, current attempt (**Re**), queue, description, creation time, GPU count, average GPU utilization over each job's last hour alive (**Utlz**), instance type, and duration. The **Status**, **Queue**, **P** (priority), and **Re** columns are sized to just fit their longest value (never narrower than their header). Priorities and attempt counts are joined from `/v2/queues/{queue_id}/jobs`, because `ListJobsItem` exposes neither.
- **Attempt counter (`Re`)** — Right-aligned attempt number from `try_count` (`retry_count + 1`), i.e. `1` for a job still on its first run, `6` for one that has been retried five times. The API reports no retry *limit* anywhere (`/v2/jobs`, `/v2/jobs/{name}`, the queue jobs/pods endpoints and the gateway all lack it, and observed `retry_count` runs well past 10), so there is no "n of m" to display. The counter comes with the priority join, so jobs the queue endpoint no longer lists — anything finished — show `?`, exactly like their priority.
- **Status, queue & allocation filtering** — Press Tab to open a modal with three sections: **Statuses** (Running, Pending, InQueue, Starting, Completed, Failed, Stopped, Terminated) and **Queues** (discovered live from each job's `queue_name`), both multi-select checkboxes, plus **Allocation**, a single-select list. Enter toggles the highlighted item; Esc closes the menu with the current selection. **InQueue** is a filter for Pending jobs returned by `/awaiting-launch-resources`; the displayed API status remains Pending. **Starting** is inferred from a running pod.
- **Allocation selection** — Choosing an allocation in the filter menu scopes the whole app to it: the job list is fetched for that allocation (`allocation_name` + the allocation's `region_key`), the GPU usage bar and monitoring `project_id` refresh for it, and the choice is persisted to `config.toml` (`allocation_id` and `region`) so it's restored on the next launch. The list is limited to allocations the workspace has access to.
- **Search** — Filter jobs by name, description, status, or instance type (`/` key).
- **Click to select, click again to open** — In every table view (Jobs, Jupyter, Nodes, Tags) a left click selects the row under the cursor, and a click on the row that is *already* selected opens the same modal Enter does: the job action menu (Jobs, and job rows on Tags), node details (Nodes) or the pause/resume menu (Jupyter). No double-click timing is involved — the two clicks can be any distance apart, and a real double click works by being two clicks. Note that the first row is selected on entry, so one click on it opens it. **Tag rows on the Tags tab are the exception**: they expand/collapse on any single click, selected or not, since expanding is cheap and reversible.
- **Click to copy job names** — Left-clicking a **Job Name** cell also copies the full job name to the local clipboard via the terminal's OSC 52 escape, so it works over SSH (inside tmux it requires `set -g set-clipboard on`); a transient footer notice confirms the copy.
- **Clickable tabs, hints, headers & menus** — Left-clicking a bottom-panel tab switches to it (on every view that shows the panel). Clicking an actionable footer hint (jobs: *Tab filters*, */ search*, *S sort*, *C columns*; Nodes/Jupyter: *Tab/f filters*, */ search*, *r refresh*) triggers the same action as its key. Modal menu items activate on click: items in the filter/sort/columns modals toggle, single-select pickers (workspace/allocation/queue) choose the clicked item, the job action menu, its stop/restart confirmations, the Jupyter pause/resume menu, and the Settings fields all behave as if Enter were pressed on the clicked row.
- **Configurable job sorting** — Press `S` to open a modal with two single-select sections: **Sort by** (**None** plus one entry per *visible* table column, see below) and **Direction** (Ascending/Descending). The job list re-sorts live while the menu is open, and the choice is persisted to `config.toml` (`sort_column`, `sort_descending`); the default is Created descending (newest first). Sorting by a column that was later hidden keeps working; it just isn't listed in the modal. **None** (stored as an empty `sort_column`) turns sorting off, leaving jobs in the order the API returned them.
- **Click a column header to sort** — Left-clicking a job-table column header sorts by it ascending, the next click switches to descending, and the third turns sorting off again (`cycle_sort` in `job_filters.py`). The active sort column carries a ▲/▼ arrow in its header (a tight column such as **GPUs** gives up its last character for it), and each click is persisted like the `S` modal's choice.
- **Configurable columns** — Press `C` to open a modal multi-select of the job-table columns (`ALL_COLUMNS` in `ui/job_list.py`). The table re-renders live while the menu is open; the choice is persisted to `config.toml` (`columns`, canonical order) and limits the variants in the `S` sort menu. An empty selection is ignored so at least one column always stays visible; hiding **Job Name** disables click-to-copy.
- **GPU usage bar** — Displays current vs. total GPU utilization for the selected allocation and physical occupancy of the configured queue. Shared GPUs are marked as reclaimable.
- **Queue view (`2` / `Q`)** — Scrollable free-nodes report for the configured `queue_name`: allocation name, queue, node count, GPUs available (counting `shared`-queue GPUs as free since they're pre-empted when the owner needs the node), and per-node detail grouped by occupancy (fully-free nodes, then `1/8`…`8/8`), listing each node with the queue's own tasks (and own `shared` tasks), with the job description shown after each known task name. The node data is requested **once**, when the tab is opened. Scroll with ↑↓/wheel, PgUp/PgDn, Home/End.
- **Jupyter view (`3`)** — Lists Jupyter servers from queues selected in the main Tab filter, with status, node, GPU, owner and age. Every column is sized to just fit its longest value (never narrower than its own header, and never wider than needed, so no filler space is added on wide terminals). If the resulting table is wider than the terminal, Description and then Name give up width (widest first, down to 12/20) so the trailing columns stay visible.
- **Nodes view (`4`)** — Lists nodes owned by queues selected in the main Tab filter, with physical/effective GPU availability and known workspace workloads. Tab/F filters all/used/full/partial/free, workload type and queue; Enter (or a click on the selected row) opens node details.
- **Tags view (`5`)** — Sums the GPUs of **running** jobs per project tag found in job descriptions (`#1234` or `#ID1234`; the `ID` prefix is case-insensitive and normalized, the first tag in a description wins; untagged jobs form a `(no tag)` bucket) over the queues chosen in the view's Tab filter (multi-select, initialized from the Jobs-tab queue selection, not persisted). A colorful share bar at the top gives each tag a segment proportional to its share of the total; table rows are colored like their segments and act as the legend. Tag colors are assigned on first sight and stay fixed for the session (they don't reshuffle when jobs start/stop). Tag rows are selectable (↑↓/wheel/click): Enter — or a single click on the tag row, selected or not — expands a tag into the tree of its running jobs (GPUs + description each), and Enter (or a click on the already-selected job row) opens the same action menu as on the Jobs tab (logs, NFS logs, SSH rank 0, restart, stop; priorities and nodes are enriched like on the Jobs tab). `T` toggles the bar's total between GPUs used by running jobs and the GPU **capacity of the selected queues** (summed per owner queue from the cluster snapshot; the `shared` queue owns no nodes — it is an overlay over the whole allocation, so it stands for all allocation GPUs and is never double counted), with the unused remainder drawn as a dim segment; the Share column follows the same total. Header row matches the Jobs view; jobs refresh in the background via the shared cached `list_jobs`.
- **Settings view (`5`)** — Implemented in `ui/settings_screen.py`; the app hands it a `SettingsContext` (current allocation name + callbacks to resolve an allocation change, reset scope caches and re-resolve the allocation name), so the screen owns no job state. Lists the current **Workspace**, **Allocation**, **Queue**, enabled **Tabs**, and **Ignore proxy** as editable fields. Pressing Enter on a field opens a modal menu to choose a variant (single-select for workspaces from the built-in list, allocations from `workspace_access`, queues that own at least one node, and Yes/No for the proxy bypass; multi-select for the bottom-panel tabs, Settings excluded). Choices are persisted to `config.toml`; scope changes reset caches. Choosing a new allocation whose current queue no longer applies prompts for a queue as well.
- **Proxy bypass** — By default requests follow the system proxy (`http_proxy`/`https_proxy` from the environment, as `requests` does). Setting **Ignore proxy** to Yes (`ignore_proxy` in `config.toml`) makes every API call connect directly, bypassing those variables; the setting is read per request, so it takes effect immediately (caches are reset on the change).
- **Configurable tabs** — The bottom-panel tabs (Jobs, Queue, Jupyter, Nodes, Tags) can be enabled/disabled from the Settings view (`tabs` in `config.toml`; absent means all). Only enabled tabs are drawn, and their number shortcuts adapt to the enabled set (1..N in display order). Settings is not among the options and always stays enabled (it is the only way back to the tab configuration). Disabling Jobs only hides its tab and number shortcut — the main view still shows the job list.
- **Per-job actions** (Enter on a job):
  - View status, priority, queue and assigned nodes
  - View logs via the API
  - View logs from NFS (`~/.mlspace-logs/`)
  - SSH to rank 0 via direct ssh (`ssh.py`: host `<job>-mpimaster-0.<job>`, port 2222, key `<ssh_dir>/<workspace_ns>`); no external CLI needed
  - Restart a job (creates a new job with the same parameters), with confirmation
  - Stop (delete) a job, with confirmation
- **Unified screen header** — Every view (Jobs, Queue, Jupyter, Nodes, Tags, Settings) opens with the same two rows: the `MTOP - <phrase>` title and a horizontal rule (`draw_screen_header` in `ui/draw_utils.py`). The phrase is picked at random per launch and typed out on the Jobs view; the other views are handed the finished text. On Jupyter and Nodes the filter/status line sits below the header (row 2), with the table starting at row 4.
- **Color-coded statuses** — Running, Starting, completed, failed, and other states are highlighted in the job table.
- **Color-coded priorities** — Queue priority (`priority_class` from the API) is shown in a compact **P** column as H (high, red), M (medium, green), or L (low, yellow).
- **Cached authentication** — Service-account tokens are obtained once and stored in `token.json` until expiry.
- **Credentials from the environment** — `workspace_api_key` and `workspace_id` may be left empty in `creds.toml`; they then come from the variables the MLSpace Jupyter image exports — the same ones `client_lib` reads (`config.py`: `CREDS_ENV_FALLBACKS`, resolved by `resolve_creds`), with the file always winning: `workspace_api_key` ← `GWAPI_KEY`, `workspace_id` ← `WORKSPACE_ID`/`MLS_NTB_WORKSPACE_ID`/third segment of `NB_PREFIX`. `client_id`/`client_secret` have no environment source at all (nothing in the image carries them) and the public API rejects every request without a Bearer token, so they must be filled in for public mode.
- **Two backends (`cfg.backend`)** — `resolve_backend` in `config.py` picks one at import time: **public** (all four credentials resolved — the Distributed Train public API, everything below applies) or **gateway** (`cfg.use_gateway`: `client_id`/`client_secret` missing but `GWAPI_ADDR`/`GWAPI_KEY`/`NAMESPACE` present, i.e. running inside an MLSpace Jupyter server). Only when neither is possible does MTOP print the missing credentials and exit; in gateway mode it prints them as a warning and starts with a reduced feature set.
- **Gateway mode** — `cloud/gateway.py` talks to the in-cluster gateway `client_lib` uses (`http://$GWAPI_ADDR`, `X-Api-Key` + `X-Namespace`, no Bearer token, proxies always bypassed since the address is cluster-internal). The dispatch is invisible to callers: `cloud/jobs.py` (`list_jobs`, `delete_job`, `restart_job`, `get_job_nodes`) and `cloud/logs.py` route to it when `gateway.in_use()`. What the gateway does not have is hidden rather than shown empty: the Queue/Jupyter/Nodes/Tags tabs (`ui/tabs.py`: `PUBLIC_API_ONLY`), the columns with no data (`ui/job_list.py`: `GATEWAY_MISSING_COLUMNS` — `P`, `Re`, Description, Queue, GPUs, Utlz, Instance Type), the Allocation/Queue fields in Settings (`ui/settings_screen.py`: `PUBLIC_API_ONLY_FIELDS`), the same rows in the job action menu, and both GPU bars (replaced by one "GPU usage unavailable" line). The allocation/queue startup prompts are skipped — the region is the whole scope — and `allocations.py`, `nodes.py`, `monitoring.py` and the priority enrichment return empty/None instead of calling the public API. `Duration` is derived from the creation time for live jobs only (the gateway reports no end time); `created_dt` comes from its `created_at`. Its `/read_logs/v2` streams and follows a live job's log, so reads stop at 25s / 20000 lines / 5s idle and the last line says which limit was hit.

## Project Structure

```
mtop/
├── pyproject.toml          # Package metadata; entry point: mtop → curses_app:main_wrapper; pytest + ruff config (E/W/F/I/UP/B/SIM, line-length 120)
├── tests/conftest.py       # Pins the backend to the public API for every test (the resolved backend depends on creds.toml, so run the suite with pytest, not unittest discovery)
├── config.toml             # Region (workspace), allocation_id, optional project_id, persisted status/queue filter, queue_name, sort_column + sort_descending, visible columns, enabled tabs, ignore_proxy (+ optional shared_queue, gpu_per_node, workspace_ns, ssh_dir)
├── creds.toml              # client_id, client_secret, workspace_api_key, workspace_id (the workspace ones may be left empty and come from the environment instead)
└── src/mtop/
    ├── curses_app.py       # Main TUI loop (JobMonitor): view state, key/mouse dispatch, modals, tab routing, startup prompts
    ├── job_state.py        # JobState: everything fetched from the API (jobs, allocation name, GPU numbers, per-job nodes) + one refresh() round; no curses
    ├── job_filters.py      # Pure job filter/search/sort helpers + SORT_KEYS and the header-click sort cycle (no curses, no network)
    ├── clipboard.py        # OSC 52 clipboard copy (click-to-copy)
    ├── config.py           # Loads creds.toml (with per-key environment fallbacks) and config.toml (creates empty templates if absent) into a Config singleton
    ├── ssh.py              # Direct SSH to job nodes: host derived from job name, per-namespace key from ssh_dir/workspace_ns
    ├── text_utils.py       # Text wrapping helpers for the UI
    ├── utils.py            # API call cooldown and background-thread caching decorators
    ├── get_nfs_logs.py     # Resolves log file paths on NFS for a job
    ├── cloud/              # Cloud.ru API client layer
    │   ├── http.py         # requests get/post/delete wrappers honouring the ignore_proxy setting
    │   ├── gateway.py      # In-cluster gateway backend (client_lib's API) used when client_id/client_secret are absent: jobs, logs, stop, restart, job nodes
    │   ├── auth.py         # Service auth and token caching
    │   ├── jobs.py         # list_jobs, delete_job, restart_job
    │   ├── allocations.py  # Allocation list and GPU resource status
    │   ├── nodes.py        # Allocation nodes/queues: free-nodes report + queue occupancy
    │   ├── monitoring.py   # Per-job GPU utilization from the Monitoring API
    │   └── logs.py         # Fetch job logs from the API
    └── ui/                 # Curses UI components
        ├── constants.py    # Named color pairs, key codes (Esc/Ctrl+C/Enter), poll timeout
        ├── draw_utils.py   # safe_addstr (clipping, never raises), draw_screen_header (the shared two-row title+rule), restore_poll_mode
        ├── main_screen.py  # Jobs view rendering (MainScreen): header + typing animation, GPU bars, job window, footer, click hit-testing; drawn from a ``MainFrame`` snapshot
        ├── job_list.py     # Renders the scrollable job table (sort arrow in the header); returns row and header spans for click hit-testing
        ├── mouse.py        # Mouse wheel + click helpers (incl. screen→window coord translation)
        ├── action_menu.py  # Per-job action menu and stop confirmation (both clickable)
        ├── status_filter_menu.py  # Modal for statuses/queues (checkbox) & allocation (radio); also reused (all-radio) for the `S` sort menu and (all-checkbox) for the `C` columns menu; items toggle on click
        ├── workspace_menu.py  # Single-select picker (workspace/allocation/queue/yes-no) + the built-in ``WORKSPACES`` list; click chooses an item
        ├── settings_screen.py # Settings tab: editable workspace/allocation/queue/tabs/ignore-proxy fields; scope changes applied via a SettingsContext
        ├── logs_screen.py  # Scrollable log viewer
        ├── resource_screen.py  # Nodes/Jupyter views and details; clickable footer tabs+hints
        ├── free_nodes_screen.py  # Queue view: scrollable free-nodes report; clickable footer tabs
        ├── tags_screen.py    # Tags view: per-tag GPU usage of running jobs, colorful share bar (T toggles used/capacity total), queue filter (Tab); session-stable tag colors; expandable tag→jobs tree with the Jobs-tab action menu
        ├── tabs.py           # Shared bottom tab panel (Jobs, Queue, Jupyter, Nodes, Tags, Settings); enabled tabs + dynamic number shortcuts from config ``tabs``; click hit-testing for tabs & footer hints
        └── notifications.py
```

## Configuration & Usage

1. Fill in `creds.toml` at the project root (keys already present in the environment may be left empty — see *Credentials from the environment*). Both `creds.toml` and `config.toml` are created with empty templates on first launch if missing. MTOP exits with an error listing the missing credentials only when no backend is reachable at all; with the gateway environment present it starts in *gateway mode* instead. Workspace, allocation, and queue are then chosen via startup menus and persisted automatically.
2. Install: `pip install -e .` (or use `uv`).
3. Run: `mtop`

### Keybindings

| Key | Action |
|-----|--------|
| ↑ / ↓ / mouse wheel | Navigate jobs (wheel also scrolls lists, menus & logs) |
| Enter | Open action menu for selected job |
| Left click on a table row | Select it (Jobs, Jupyter, Nodes, Tags); a Tags tag row also expands |
| Left click on the selected row | Open its modal, as Enter does |
| `N` | Independently expand/collapse assigned nodes below selected jobs |
| Tab | Open filter menu (statuses & queues multi-select; allocation single-select) |
| Left click on a column header | Sort by that column: ascending → descending → off — persisted to config |
| `S` | Open sort menu (column single-select among visible columns, plus None; ascending/descending) — persisted to config |
| `C` | Open columns menu (multi-select of visible table columns) — persisted to config |
| `/` | Search / filter |
| `1`–`6` | Switch to the tab with that number (numbers adapt to enabled tabs; defaults: `1` Jobs, `2`/`Q` Queue, `3` Jupyter, `4` Nodes, `5` Tags, `6` Settings) |
| Esc | Back / close |
| Ctrl+C | Quit |

## APIs & Documentation

MTOP talks to two Cloud.ru services: the **Distributed Train public API** (jobs, allocations, logs) and the **Monitoring service API** (per-job GPU metrics for the **Utlz** column).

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
| `GET /public/v2/allocations/{allocation_id}/nodes` | Nodes (owner queue + `resource_usage`) for the queue occupancy bar & free-nodes report (`cloud/nodes.py`). **Workspace-wide daily quota (~10000/day)** — fetched sparingly |
| `GET /public/v2/queues/?allocation_id=...` | Resolve queue ids by name (`cloud/nodes.py`) |
| `GET /public/v2/queues/{queue_id}/pods` | Pods of a queue (`node_name`, `limits.gpu`, `user_email`, ...) for occupancy (`cloud/nodes.py`); `user_email` is shown only for Jupyter servers — jobs display no user |
| `GET /public/v2/queues/{queue_id}/notebooks` | Jupyter servers of a queue, to tag notebook tasks in the report (`cloud/nodes.py`) |
| `GET /public/v2/queues/{queue_id}/jobs` | Job priorities and attempt counts (`try_count`) for the main table; lists live jobs only |

Docs:
- [Distributed Train API reference](https://cloud.ru/docs/aicloud/mlspace/concepts/api)
- [Cloud.ru AI API base](https://api.ai.cloud.ru)

Auth: Bearer token from `service_auth`, plus `x-api-key` and `x-workspace-id` headers (from `creds.toml`, or from the environment for keys left empty there).

### In-cluster gateway API (gateway-mode fallback)

Base URL: `http://$GWAPI_ADDR` (e.g. `global-gw.aicloud-api.svc.cluster.local`), reachable only from inside the cluster. Implementation: `cloud/gateway.py`.

| Endpoint | Used for |
|----------|----------|
| `POST /job_list` | Job list — returns only `job_name`, `status`, `created_at` |
| `POST /read_logs/v2` | Job logs (streams; follows a live job, so reads are bounded) |
| `POST /delete_job/v2` | Stop job |
| `POST /restart_job` | Restart job |
| `GET /job_dispatcher/jobs/{job_name}/nodes` | Assigned nodes shown in job details |

Auth: `X-Api-Key: $GWAPI_KEY` + `X-Namespace: $NAMESPACE` — no Bearer token, which is why this backend needs nothing but environment variables. There are no allocation, queue, pod, notebook or metric endpoints here, hence the hidden tabs/columns in gateway mode.

### Monitoring service API (GPU utilization)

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
- Fetches run in a **background thread**; running jobs appear first (~1s), historical jobs fill in progressively
- Display: `85%` = measured, `..` = loading (running only), `?` = no monitoring data for that window

**Not used (auth failed with service token):** Grafana-compatible `query_range` at `https://monitoring.api.cloud.ru/grafana/v2/{project_id}/api/v1/query_range` — kept as a code fallback only.
