import unittest
from unittest.mock import Mock, patch

import requests

from mtop.cloud.logs import get_job_logs


def _response(status_code=200, content_type="application/json", json_body=None, text=""):
    resp = Mock()
    resp.status_code = status_code
    resp.headers = {"Content-Type": content_type}
    resp.text = text
    if json_body is None:
        resp.json.side_effect = ValueError("no json")
    else:
        resp.json.return_value = json_body
    return resp


@patch("mtop.cloud.logs.get_token", return_value="token")
@patch("mtop.cloud.logs.requests.get")
class GetJobLogsTest(unittest.TestCase):
    def test_json_content_type_returns_parsed_body(self, request_get, _token):
        request_get.return_value = _response(json_body={"logs": ["line"]})
        self.assertEqual(get_job_logs("job-1"), {"logs": ["line"]})

    def test_non_json_content_type_returns_text(self, request_get, _token):
        request_get.return_value = _response(
            content_type="text/plain", json_body=None, text="raw log text"
        )
        self.assertEqual(get_job_logs("job-1"), "raw log text")

    def test_non_200_with_json_body_raises(self, request_get, _token):
        request_get.return_value = _response(
            status_code=500, json_body={"error": "boom"}
        )
        with self.assertRaises(RuntimeError) as ctx:
            get_job_logs("job-1")
        self.assertIn("500", str(ctx.exception))
        self.assertIn("boom", str(ctx.exception))

    def test_non_200_with_text_body_raises(self, request_get, _token):
        request_get.return_value = _response(
            status_code=404, json_body=None, text="not found"
        )
        with self.assertRaises(RuntimeError) as ctx:
            get_job_logs("job-1")
        self.assertIn("404", str(ctx.exception))
        self.assertIn("not found", str(ctx.exception))

    def test_request_exception_raises_runtime_error(self, request_get, _token):
        request_get.side_effect = requests.exceptions.RequestException("network down")
        with self.assertRaises(RuntimeError) as ctx:
            get_job_logs("job-1")
        self.assertIn("Logs request failed", str(ctx.exception))

    def test_optional_headers_added_when_provided(self, request_get, _token):
        request_get.return_value = _response(json_body={})
        get_job_logs("job-1", api_key="key", workspace_id="ws", region="SR001")
        _, kwargs = request_get.call_args
        self.assertEqual(kwargs["headers"]["X-Api-Key"], "key")
        self.assertEqual(kwargs["headers"]["x-workspace-id"], "ws")
        self.assertEqual(kwargs["params"], {"region": "SR001"})

    def test_optional_headers_omitted_when_absent(self, request_get, _token):
        request_get.return_value = _response(json_body={})
        get_job_logs("job-1")
        _, kwargs = request_get.call_args
        self.assertNotIn("X-Api-Key", kwargs["headers"])
        self.assertNotIn("x-workspace-id", kwargs["headers"])
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer token")


if __name__ == "__main__":
    unittest.main()
