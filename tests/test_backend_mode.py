import unittest
from unittest.mock import patch

from mtop.config import resolve_backend, resolve_gateway
from mtop.ui.job_list import GATEWAY_MISSING_COLUMNS, available_columns, resolve_columns
from mtop.ui.settings_screen import fields
from mtop.ui.tabs import PUBLIC_API_ONLY, enabled_tab_keys

FULL_CREDS = {
    "client_id": "id",
    "client_secret": "secret",
    "workspace_api_key": "key",
    "workspace_id": "ws",
}

GATEWAY_ENV = {
    "GWAPI_ADDR": "gw.local",
    "GWAPI_KEY": "gw-key",
    "NAMESPACE": "ns-1",
    "WORKSPACE_ID": "ws-1",
}


class ResolveGatewayTest(unittest.TestCase):
    def test_reads_the_mlspace_variables(self):
        self.assertEqual(
            resolve_gateway(GATEWAY_ENV),
            {"addr": "gw.local", "api_key": "gw-key", "namespace": "ns-1"},
        )

    def test_namespace_falls_back_to_nb_prefix(self):
        env = dict(GATEWAY_ENV, NAMESPACE="")
        env["NB_PREFIX"] = "/sr008/notebook/ws-uuid/"
        self.assertEqual(resolve_gateway(env)["namespace"], "ws-uuid")

    def test_missing_variables_resolve_to_none(self):
        self.assertEqual(
            resolve_gateway({}),
            {"addr": None, "api_key": None, "namespace": None},
        )


class ResolveBackendTest(unittest.TestCase):
    def test_full_creds_choose_the_public_api(self):
        backend = resolve_backend(FULL_CREDS, GATEWAY_ENV)
        self.assertEqual(backend["mode"], "public")
        self.assertEqual(backend["missing"], ())

    def test_client_creds_missing_falls_back_to_the_gateway(self):
        backend = resolve_backend({}, GATEWAY_ENV)
        self.assertEqual(backend["mode"], "gateway")
        self.assertEqual(backend["missing"], ("client_id", "client_secret"))
        # GWAPI_KEY doubles as the workspace api key.
        self.assertEqual(backend["creds"]["workspace_api_key"], "gw-key")

    def test_gateway_mode_does_not_need_the_workspace_credentials(self):
        env = dict(GATEWAY_ENV)
        del env["WORKSPACE_ID"]
        backend = resolve_backend({}, env)
        self.assertEqual(backend["mode"], "gateway")
        self.assertIn("workspace_id", backend["missing"])

    def test_no_creds_and_no_gateway_leaves_no_backend(self):
        backend = resolve_backend({}, {})
        self.assertIsNone(backend["mode"])
        self.assertEqual(len(backend["missing"]), 4)

    def test_partial_gateway_env_is_not_usable(self):
        env = dict(GATEWAY_ENV)
        del env["NAMESPACE"]
        self.assertIsNone(resolve_backend({}, env)["mode"])


class GatewayModeUiTest(unittest.TestCase):
    def test_public_api_tabs_are_hidden(self):
        with patch("mtop.ui.tabs.cfg.use_gateway", True), patch(
            "mtop.ui.tabs.cfg.tabs", None
        ):
            keys = enabled_tab_keys()
        self.assertEqual(keys, ["jobs", "settings"])
        for key in PUBLIC_API_ONLY:
            self.assertNotIn(key, keys)

    def test_saved_tabs_cannot_re_enable_hidden_tabs(self):
        with patch("mtop.ui.tabs.cfg.use_gateway", True), patch(
            "mtop.ui.tabs.cfg.tabs", ["jobs", "nodes", "tags", "settings"]
        ):
            self.assertEqual(enabled_tab_keys(), ["jobs", "settings"])

    def test_columns_without_gateway_data_are_dropped(self):
        with patch("mtop.ui.job_list.cfg.use_gateway", True):
            columns = available_columns()
            resolved = resolve_columns(["Job Name", "Utlz", "Queue"])
            fallback = resolve_columns(list(GATEWAY_MISSING_COLUMNS))
        self.assertEqual(columns, ["Job Name", "Status", "Created", "Duration"])
        self.assertEqual(resolved, ["Job Name"])
        # A selection of only unavailable columns falls back to all available.
        self.assertEqual(fallback, columns)

    def test_all_columns_stay_available_on_the_public_api(self):
        with patch("mtop.ui.job_list.cfg.use_gateway", False):
            self.assertIn("Utlz", available_columns())

    def test_allocation_and_queue_fields_are_hidden(self):
        with patch("mtop.ui.settings_screen.cfg.use_gateway", True):
            self.assertEqual(fields(), ["Workspace", "Tabs", "Ignore proxy"])
        with patch("mtop.ui.settings_screen.cfg.use_gateway", False):
            self.assertIn("Allocation", fields())


if __name__ == "__main__":
    unittest.main()
