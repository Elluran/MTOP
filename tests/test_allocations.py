import unittest
from unittest.mock import Mock, patch

import requests

from mtop.cloud import allocations
from mtop.cloud.allocations import allocations_for_workspace, get_allocations


def _response(status_code, json_body=None):
    resp = Mock()
    resp.status_code = status_code
    if json_body is None:
        resp.json.side_effect = ValueError("no json")
    else:
        resp.json.return_value = json_body
    return resp


@patch("mtop.cloud.allocations.requests.get")
class GetAllocationsTest(unittest.TestCase):
    def test_success_returns_data(self, request_get):
        request_get.return_value = _response(200, [{"id": "a"}])
        self.assertEqual(get_allocations("tok", "key", "ws"), [{"id": "a"}])

    def test_auth_error_returns_error_dict(self, request_get):
        request_get.return_value = _response(
            401, {"error_code": "E1", "error_message": "denied"}
        )
        self.assertEqual(
            get_allocations("tok", "key", "ws"),
            {"error_code": "E1", "error_message": "denied", "status_code": 401},
        )

    def test_rate_limited_returns_error_dict(self, request_get):
        request_get.return_value = _response(
            429, {"error_code": "E2", "error_message": "slow down"}
        )
        result = get_allocations("tok", "key", "ws")
        self.assertEqual(result["status_code"], 429)

    def test_unprocessable_returns_detail(self, request_get):
        request_get.return_value = _response(422, {"detail": "bad input"})
        self.assertEqual(
            get_allocations("tok", "key", "ws"),
            {"detail": "bad input", "status_code": 422},
        )

    def test_unexpected_status_returns_generic_error(self, request_get):
        request_get.return_value = _response(503, {})
        result = get_allocations("tok", "key", "ws")
        self.assertEqual(result["error_code"], -1)
        self.assertEqual(result["status_code"], 503)

    def test_request_exception_returns_none_status(self, request_get):
        request_get.side_effect = requests.exceptions.RequestException("boom")
        result = get_allocations("tok", "key", "ws")
        self.assertEqual(result["status_code"], None)
        self.assertEqual(result["error_code"], -1)


class AllocationsForWorkspaceTest(unittest.TestCase):
    def test_keeps_only_accessible_allocations(self):
        allocs = [
            {"id": "a", "workspace_access": [{"id": "ws-1"}, {"id": "ws-2"}]},
            {"id": "b", "workspace_access": [{"id": "ws-9"}]},
            {"id": "c", "workspace_access": []},
            {"id": "d"},
        ]
        with patch.object(allocations.cfg, "workspace_id", "ws-1"):
            result = allocations_for_workspace(allocs)
        self.assertEqual([a["id"] for a in result], ["a"])


if __name__ == "__main__":
    unittest.main()
