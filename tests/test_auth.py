import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import mtop.cloud.auth as auth_mod


def _response(status=200, payload=None):
    resp = mock.MagicMock()
    resp.status_code = status
    resp.json.return_value = payload if payload is not None else {}
    return resp


class AuthRequestTest(unittest.TestCase):
    @mock.patch.object(auth_mod.requests, "post")
    def test_success_returns_token_payload(self, post):
        post.return_value = _response(200, {"status": "ok", "token": {}})
        self.assertEqual(auth_mod.auth(), {"status": "ok", "token": {}})

    @mock.patch.object(auth_mod.requests, "post")
    def test_error_status_returns_error_dict(self, post):
        post.return_value = _response(
            401, {"error_code": "x", "error_message": "bad creds"}
        )
        result = auth_mod.auth()
        self.assertEqual(result["status_code"], 401)
        self.assertEqual(result["error_message"], "bad creds")

    @mock.patch.object(auth_mod.requests, "post")
    def test_unexpected_status_returns_generic_error(self, post):
        post.return_value = _response(418, {})
        result = auth_mod.auth()
        self.assertEqual(result["status_code"], 418)
        self.assertEqual(result["error_code"], -1)

    @mock.patch.object(auth_mod.requests, "post")
    def test_network_error_returns_error_dict(self, post):
        post.side_effect = auth_mod.requests.exceptions.ConnectionError("down")
        result = auth_mod.auth()
        self.assertIsNone(result["status_code"])
        self.assertIn("down", result["error_message"])


class GetTokenTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.token_file = Path(self.tmp.name) / "token.json"
        patcher = mock.patch.object(auth_mod, "TOKEN_FILE", self.token_file)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def _write_token(self, expires_at):
        self.token_file.write_text(
            json.dumps({"access_token": "cached", "expires_at": expires_at})
        )

    def _ok_response(self):
        return {
            "status": "ok",
            "token": {"access_token": "fresh", "expires_in": 3600},
        }

    def test_returns_cached_token_when_valid(self):
        self._write_token(time.time() + 3600)
        with mock.patch.object(auth_mod, "auth") as auth_fn:
            self.assertEqual(auth_mod.get_token(), "cached")
            auth_fn.assert_not_called()

    def test_reauthenticates_when_expired(self):
        self._write_token(time.time() - 1)
        with mock.patch.object(
            auth_mod, "auth", return_value=self._ok_response()
        ) as auth_fn:
            self.assertEqual(auth_mod.get_token(), "fresh")
            auth_fn.assert_called_once()
        data = json.loads(self.token_file.read_text())
        self.assertEqual(data["access_token"], "fresh")

    def test_missing_file_authenticates(self):
        with mock.patch.object(auth_mod, "auth", return_value=self._ok_response()):
            self.assertEqual(auth_mod.get_token(), "fresh")

    def test_corrupt_file_reauthenticates(self):
        self.token_file.write_text("not json")
        with mock.patch.object(auth_mod, "auth", return_value=self._ok_response()):
            self.assertEqual(auth_mod.get_token(), "fresh")

    def test_auth_failure_raises(self):
        with mock.patch.object(
            auth_mod, "auth", return_value={"error_message": "nope"}
        ), self.assertRaisesRegex(RuntimeError, "Authentication failed: nope"):
            auth_mod.get_token()


if __name__ == "__main__":
    unittest.main()
