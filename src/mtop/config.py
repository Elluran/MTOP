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
    with open(config_path, "r") as file:
        cfg = toml.load(file)

    region = cfg.get("region")
    allocation_id = cfg.get("allocation_id")
    project_id = cfg.get("project_id")
    statuses = cfg.get("statuses")
    hidden_queues = cfg.get("hidden_queues")

    def save(self, **values):
        """Persist one or more keys to config.toml.

        Uses tomlkit to round-trip the document so existing comments and
        formatting are preserved; only the given keys are updated.
        """
        with open(self.config_path, "r") as file:
            doc = tomlkit.load(file)

        for key, value in values.items():
            doc[key] = value

        with open(self.config_path, "w") as file:
            tomlkit.dump(doc, file)

        for key, value in values.items():
            setattr(self, key, value)


config = Config()
