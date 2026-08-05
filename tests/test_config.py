import tempfile
import unittest
from pathlib import Path

from mtop.config import (
    EMPTY_CREDS_TEMPLATE,
    _ensure_creds_file,
    creds_are_configured,
    resolve_creds,
)


class CredsConfiguredTest(unittest.TestCase):
    def test_all_keys_present_is_configured(self):
        creds = {
            "client_id": "id",
            "client_secret": "secret",
            "workspace_api_key": "key",
            "workspace_id": "ws",
        }
        self.assertTrue(creds_are_configured(creds, {}))

    def test_missing_key_without_env_is_not_configured(self):
        creds = {
            "client_id": "id",
            "client_secret": "secret",
            "workspace_api_key": "key",
        }
        self.assertFalse(creds_are_configured(creds, {}))

    def test_empty_value_is_not_configured(self):
        creds = {
            "client_id": "id",
            "client_secret": "",
            "workspace_api_key": "key",
            "workspace_id": "ws",
        }
        self.assertFalse(creds_are_configured(creds, {}))


class ResolveCredsTest(unittest.TestCase):
    def test_env_fills_missing_keys(self):
        creds = {"client_id": "id", "client_secret": "secret"}
        env = {"GWAPI_KEY": "env-key", "WORKSPACE_ID": "env-ws"}
        self.assertEqual(
            resolve_creds(creds, env),
            {
                "client_id": "id",
                "client_secret": "secret",
                "workspace_api_key": "env-key",
                "workspace_id": "env-ws",
            },
        )
        self.assertTrue(creds_are_configured(creds, env))

    def test_file_wins_over_env(self):
        creds = {"workspace_api_key": "file-key", "workspace_id": "file-ws"}
        env = {"GWAPI_KEY": "env-key", "WORKSPACE_ID": "env-ws"}
        resolved = resolve_creds(creds, env)
        self.assertEqual(resolved["workspace_api_key"], "file-key")
        self.assertEqual(resolved["workspace_id"], "file-ws")

    def test_first_listed_variable_wins(self):
        env = {"WORKSPACE_ID": "ws-1", "MLS_NTB_WORKSPACE_ID": "ws-2"}
        self.assertEqual(resolve_creds({}, env)["workspace_id"], "ws-1")

    def test_workspace_id_from_nb_prefix(self):
        env = {"NB_PREFIX": "/sr008/notebook/ws-uuid/"}
        self.assertEqual(resolve_creds({}, env)["workspace_id"], "ws-uuid")

    def test_client_credentials_have_no_mlspace_env_fallback(self):
        env = {"GWAPI_KEY": "env-key", "WORKSPACE_ID": "env-ws"}
        resolved = resolve_creds({}, env)
        self.assertIsNone(resolved["client_id"])
        self.assertIsNone(resolved["client_secret"])
        self.assertFalse(creds_are_configured({}, env))

    def test_empty_env_values_are_ignored(self):
        env = {"GWAPI_KEY": "", "WORKSPACE_ID": "", "NB_PREFIX": ""}
        self.assertIsNone(resolve_creds({}, env)["workspace_api_key"])
        self.assertIsNone(resolve_creds({}, env)["workspace_id"])


class EnsureCredsFileTest(unittest.TestCase):
    def test_creates_template_when_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "creds.toml"
            _ensure_creds_file(path)
            self.assertTrue(path.exists())
            self.assertEqual(path.read_text(), EMPTY_CREDS_TEMPLATE)

    def test_creates_template_when_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "creds.toml"
            path.write_text("")
            _ensure_creds_file(path)
            self.assertEqual(path.read_text(), EMPTY_CREDS_TEMPLATE)

    def test_leaves_populated_file_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "creds.toml"
            original = 'client_id = "abc"\n'
            path.write_text(original)
            _ensure_creds_file(path)
            self.assertEqual(path.read_text(), original)


if __name__ == "__main__":
    unittest.main()
