# MTOP — Cluster Job Monitor

MTOP is a terminal-based (TUI) tool for monitoring and managing ML training jobs running on the [Cloud.ru AI](https://api.ai.cloud.ru) cluster. It presents a live, `htop`-style interface over jobs in a workspace, with quick access to logs, SSH, and job control.

> **Note for agents:** Keep this file in sync with the codebase. If your changes affect anything already described here (features, project structure, keybindings, configuration, or UI behavior), update this document in the same change.

## Features

- **Live job list** — Periodically refreshes jobs from the Cloud.ru public API (`/v2/jobs`), showing name, status, queue priority, description, creation time, GPU count, instance type, and duration.
- **Status filtering** — Cycle through ALL, Running, Pending, Completed, Failed, Stopped, and Terminated with Tab / Shift+Tab.
- **Search** — Filter jobs by name, description, status, or instance type (`/` key).
- **GPU usage bar** — Displays current vs. total GPU utilization for the configured allocation.
- **Per-job actions** (Enter on a job):
  - View logs via the API
  - View logs from NFS (`~/.mlspace-logs/`)
  - SSH to rank 0 via `mlspace ssh by-rank`
  - Stop (delete) a job, with confirmation
- **Color-coded statuses** — Running, completed, failed, and other states are highlighted in the job table.
- **Color-coded priorities** — Queue priority (`priority_class` from the API) is shown in a compact **P** column as H (high, red), M (medium, green), or L (low, yellow).
- **Cached authentication** — Service-account tokens are obtained once and stored in `token.json` until expiry.

## Project Structure

```
mtop/
├── pyproject.toml          # Package metadata; entry point: mtop → curses_app:main_wrapper
├── config.toml             # Region and allocation_id
├── creds.toml              # client_id, client_secret, workspace_api_key, workspace_id
└── src/mtop/
    ├── curses_app.py       # Main TUI loop (JobMonitor)
    ├── config.py           # Loads creds.toml and config.toml into a Config singleton
    ├── text_utils.py       # Text wrapping helpers for the UI
    ├── utils.py            # API call cooldown and background-thread caching decorators
    ├── get_nfs_logs.py     # Resolves log file paths on NFS for a job
    ├── cloud/              # Cloud.ru API client layer
    │   ├── auth.py         # Service auth and token caching
    │   ├── jobs.py         # list_jobs, delete_job
    │   ├── allocations.py  # Allocation list and GPU resource status
    │   └── logs.py         # Fetch job logs from the API
    └── ui/                 # Curses UI components
        ├── job_list.py     # Renders the scrollable job table
        ├── action_menu.py  # Per-job action menu and stop confirmation
        ├── logs_screen.py  # Scrollable log viewer
        └── notifications.py
```

## Configuration & Usage

1. Fill in `creds.toml` and `config.toml` at the project root.
2. Install: `pip install -e .` (or use `uv`).
3. Run: `mtop`

### Keybindings

| Key | Action |
|-----|--------|
| ↑ / ↓ | Navigate jobs |
| Enter | Open action menu for selected job |
| Tab / Shift+Tab | Cycle job status filter |
| `/` | Search / filter |
| Esc / Ctrl+C | Quit |
