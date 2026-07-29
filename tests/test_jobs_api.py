import unittest
from unittest import mock

import mtop.cloud.jobs as jobs_mod

# The raw list_jobs underneath the cooldown/background-thread decorators;
# decorator behavior itself is covered by tests/test_utils.py.
list_jobs_raw = jobs_mod.list_jobs.__wrapped__.__wrapped__


def _response(status=200, payload=None, json_error=False):
    resp = mock.MagicMock()
    resp.status_code = status
    if json_error:
        resp.json.side_effect = ValueError("no json")
    else:
        resp.json.return_value = payload if payload is not None else {}
    return resp


class ListJobsTest(unittest.TestCase):
    def setUp(self):
        token = mock.patch.object(jobs_mod, "get_token", return_value="tok")
        self.get = mock.patch.object(jobs_mod.requests, "get").start()
        token.start()
        self.addCleanup(token.stop)
        self.addCleanup(mock.patch.stopall)

    def _list(self, **kwargs):
        params = {"api_key": "key", "workspace_id": "ws", "region": "SR008"}
        params.update(kwargs)
        return list_jobs_raw(**params)

    def test_success_returns_payload(self):
        self.get.return_value = _response(200, {"jobs": [{"job_name": "j1"}]})
        result = self._list()
        self.assertEqual(result, {"jobs": [{"job_name": "j1"}]})

    def test_request_params(self):
        self.get.return_value = _response(200, {"jobs": []})
        self._list(allocation_name="alloc", status=["Running"])
        _, kwargs = self.get.call_args
        self.assertEqual(kwargs["params"]["region"], "SR008")
        self.assertEqual(kwargs["params"]["allocation_name"], "alloc")
        self.assertEqual(kwargs["params"]["status"], ["Running"])
        self.assertEqual(kwargs["headers"]["x-api-key"], "key")
        self.assertEqual(kwargs["headers"]["x-workspace-id"], "ws")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer tok")

    def test_error_status_returns_error_dict(self):
        self.get.return_value = _response(401, {"error_message": "unauthorized"})
        result = self._list()
        self.assertEqual(result["status_code"], 401)
        self.assertEqual(result["error_message"], "unauthorized")

    def test_invalid_json_returns_error_dict(self):
        self.get.return_value = _response(200, json_error=True)
        result = self._list()
        self.assertEqual(result["error_code"], -1)

    def test_network_error_returns_error_dict(self):
        self.get.side_effect = jobs_mod.requests.exceptions.Timeout("slow")
        result = self._list()
        self.assertIsNone(result["status_code"])
        self.assertIn("slow", result["error_message"])


class DeleteJobTest(unittest.TestCase):
    def setUp(self):
        token = mock.patch.object(jobs_mod, "get_token", return_value="tok")
        self.delete = mock.patch.object(jobs_mod.requests, "delete").start()
        token.start()
        self.addCleanup(token.stop)
        self.addCleanup(mock.patch.stopall)

    def _delete(self):
        return jobs_mod.delete_job(
            "job-1", region="SR008", api_key="key", workspace_id="ws"
        )

    def test_success_returns_payload(self):
        self.delete.return_value = _response(200, {"status": "deleted"})
        self.assertEqual(self._delete(), {"status": "deleted"})
        _, kwargs = self.delete.call_args
        self.assertEqual(kwargs["params"], {"region": "SR008"})

    def test_error_status_returns_error_dict(self):
        self.delete.return_value = _response(429, {"error_message": "throttled"})
        result = self._delete()
        self.assertEqual(result["status_code"], 429)
        self.assertEqual(result["error_message"], "throttled")

    def test_network_error_returns_error_dict(self):
        self.delete.side_effect = jobs_mod.requests.exceptions.ConnectionError(
            "down"
        )
        result = self._delete()
        self.assertIsNone(result["status_code"])


class RestartJobTest(unittest.TestCase):
    def setUp(self):
        token = mock.patch.object(jobs_mod, "get_token", return_value="tok")
        self.post = mock.patch.object(jobs_mod.requests, "post").start()
        token.start()
        self.addCleanup(token.stop)
        self.addCleanup(mock.patch.stopall)

    def _restart(self):
        return jobs_mod.restart_job("job-1", api_key="key", workspace_id="ws")

    def test_success_returns_payload(self):
        self.post.return_value = _response(200, {"job_name": "job-2"})
        self.assertEqual(self._restart(), {"job_name": "job-2"})
        _, kwargs = self.post.call_args
        self.assertEqual(kwargs["json"], {"job_name": "job-1"})

    def test_validation_error_returns_detail(self):
        self.post.return_value = _response(422, {"detail": "bad request"})
        result = self._restart()
        self.assertEqual(result["status_code"], 422)
        self.assertEqual(result["detail"], "bad request")

    def test_network_error_returns_error_dict(self):
        self.post.side_effect = jobs_mod.requests.exceptions.ConnectionError(
            "down"
        )
        result = self._restart()
        self.assertIsNone(result["status_code"])


if __name__ == "__main__":
    unittest.main()
