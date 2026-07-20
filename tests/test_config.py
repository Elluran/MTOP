import tempfile
import unittest
from pathlib import Path

from mtop.config import EMPTY_CREDS_TEMPLATE, _ensure_creds_file, creds_are_configured


class CredsConfiguredTest(unittest.TestCase):
    def test_all_keys_present_is_configured(self):
        creds = {
            "client_id": "id",
            "client_secret": "secret",
            "workspace_api_key": "key",
            "workspace_id": "ws",
        }
        self.assertTrue(creds_are_configured(creds))

    def test_missing_key_is_not_configured(self):
        creds = {
            "client_id": "id",
            "client_secret": "secret",
            "workspace_api_key": "key",
        }
        self.assertFalse(creds_are_configured(creds))

    def test_empty_value_is_not_configured(self):
        creds = {
            "client_id": "id",
            "client_secret": "",
            "workspace_api_key": "key",
            "workspace_id": "ws",
        }
        self.assertFalse(creds_are_configured(creds))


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
