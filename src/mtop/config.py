from pathlib import Path
import toml
import tomlkit


class Config:
    script_dir = Path(__file__).parent.parent.parent
    creds_path = script_dir / "creds.toml"
    with open(creds_path, "r") as file:
        creds = toml.load(file)

    client_id = creds.get("client_id")
    client_secret = creds.get("client_secret")
    workspace_api_key = creds.get("workspace_api_key")
    workspace_id = creds.get("workspace_id")

    config_path = script_dir / "config.toml"
    if not config_path.exists():
        config_path.write_text("")
    with open(config_path, "r") as file:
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
    workspace_ns = cfg.get("workspace_ns")

    def save(self, **values):
        """Persist one or more keys to config.toml.

        Uses tomlkit to round-trip the document so existing comments and
        formatting are preserved; only the given keys are updated.
        """
        if not self.config_path.exists():
            self.config_path.write_text("")
        with open(self.config_path, "r") as file:
            doc = tomlkit.load(file)

        for key, value in values.items():
            doc[key] = value

        with open(self.config_path, "w") as file:
            tomlkit.dump(doc, file)

        for key, value in values.items():
            setattr(self, key, value)


config = Config()
