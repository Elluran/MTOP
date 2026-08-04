from pathlib import Path

import toml
import tomlkit

EMPTY_CREDS_TEMPLATE = """client_id = ""
client_secret = ""
workspace_api_key = ""
workspace_id = ""
"""

CREDS_MISSING_MSG = (
    "Please fill in creds.toml with your Cloud.ru credentials "
    "(client_id, client_secret, workspace_api_key, workspace_id). "
    "See README.md for setup instructions."
)

CREDS_KEYS = ("client_id", "client_secret", "workspace_api_key", "workspace_id")


def _ensure_creds_file(path: Path) -> None:
    if not path.exists() or path.stat().st_size == 0:
        path.write_text(EMPTY_CREDS_TEMPLATE)


def creds_are_configured(creds: dict) -> bool:
    return all(creds.get(key) for key in CREDS_KEYS)


class Config:
    script_dir = Path(__file__).parent.parent.parent
    creds_path = script_dir / "creds.toml"
    _ensure_creds_file(creds_path)
    with open(creds_path) as file:
        creds = toml.load(file) or {}

    client_id = creds.get("client_id")
    client_secret = creds.get("client_secret")
    workspace_api_key = creds.get("workspace_api_key")
    workspace_id = creds.get("workspace_id")
    creds_missing = not creds_are_configured(creds)

    config_path = script_dir / "config.toml"
    if not config_path.exists():
        config_path.write_text("")
    with open(config_path) as file:
        cfg = toml.load(file)

    region = cfg.get("region")
    allocation_id = cfg.get("allocation_id")
    project_id = cfg.get("project_id")
    statuses = cfg.get("statuses")
    hidden_queues = cfg.get("hidden_queues")
    # Queue we "own" in the allocation: its node occupancy is shown on the GPU
    # usage bar and in the free-nodes report ("Q" screen).
    queue_name = cfg.get("queue_name")
    # Queue whose jobs are pre-empted when the owner needs the node; those GPUs
    # count as free in the report. Defaults to "shared".
    shared_queue = cfg.get("shared_queue", "shared")
    # GPU count per node, used as a fallback when the API doesn't report it.
    gpu_per_node = cfg.get("gpu_per_node", 8)
    # k8s namespace of our team's pods; used to mark foreign shared pods in the
    # report. Optional — when unset, foreign pods are not filtered out.
    # Also names the SSH private key (<ssh_dir>/<workspace_ns>) for "SSH rank 0".
    workspace_ns = cfg.get("workspace_ns")
    # Directory with per-namespace SSH keys used by "SSH rank 0". Defaults to
    # ~/.ssh; set explicitly when $HOME doesn't point to the real home dir.
    ssh_dir = cfg.get("ssh_dir", "~/.ssh")
    # Job list sorting chosen in the "S" modal: column header and direction.
    sort_column = cfg.get("sort_column")
    sort_descending = cfg.get("sort_descending")
    # Visible job-table columns chosen in the "C" modal (subset of ALL_COLUMNS
    # in ui/job_list.py); None means all columns are shown.
    columns = cfg.get("columns")
    # When true, API requests bypass the http_proxy/https_proxy environment
    # variables (see cloud/http.py); toggled from the Settings tab.
    ignore_proxy = cfg.get("ignore_proxy", False)
    # Enabled bottom-panel tabs chosen in the Settings tab (subset of TAB_DEFS
    # in ui/tabs.py); None means all tabs are shown. Jobs and Settings always
    # stay enabled. Tab numbers adapt to the enabled tabs (1..N).
    tabs = cfg.get("tabs")

    def save(self, **values):
        """Persist one or more keys to config.toml.

        Uses tomlkit to round-trip the document so existing comments and
        formatting are preserved; only the given keys are updated.
        """
        if not self.config_path.exists():
            self.config_path.write_text("")
        with open(self.config_path) as file:
            doc = tomlkit.load(file)

        for key, value in values.items():
            doc[key] = value

        with open(self.config_path, "w") as file:
            tomlkit.dump(doc, file)

        for key, value in values.items():
            setattr(self, key, value)


config = Config()
