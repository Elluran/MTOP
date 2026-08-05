import unittest
from unittest.mock import patch

import requests
import urllib3

from mtop.cloud import gateway


class FakeResponse:
    def __init__(self, status_code=200, json_data=None, lines=None, text=""):
        self.status_code = status_code
        self._json = json_data
        self._lines = lines or []
        self.text = text
        self.closed = False

    def json(self):
        if self._json is None:
            raise ValueError("no json")
        return self._json

    def iter_lines(self, decode_unicode=False):
        for line in self._lines:
            if isinstance(line, Exception):
                raise line
            yield line

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"HTTP {self.status_code}")

    def close(self):
        self.closed = True


def gateway_config():
    return patch.multiple(
        gateway.cfg,
        use_gateway=True,
        gw_api_addr="gw.local",
        gw_api_key="key",
        gw_namespace="ns-1",
        region="SR008",
    )


class NormalizeJobTest(unittest.TestCase):
    def test_maps_gateway_fields_to_table_fields(self):
        with gateway_config():
            job = gateway.normalize_job(
                {"job_name": "job-1", "status": "Failed", "created_at": 1700000000}
            )
        self.assertEqual(job["job_name"], "job-1")
        self.assertEqual(job["status"], "Failed")
        self.assertEqual(job["created_dt"], "2023-11-14T22:13:20Z")
        self.assertEqual(job["region"], "SR008")

    def test_duration_is_derived_for_live_jobs_only(self):
        with gateway_config():
            running = gateway.normalize_job(
                {"job_name": "a", "status": "Running", "created_at": 1700000000}
            )
            finished = gateway.normalize_job(
                {"job_name": "b", "status": "Completed", "created_at": 1700000000}
            )
        self.assertTrue(int(running["duration"]) > 0)
        self.assertEqual(finished["duration"], "")

    def test_bad_timestamp_yields_empty_created(self):
        with gateway_config():
            job = gateway.normalize_job({"job_name": "a", "status": "Failed"})
        self.assertEqual(job["created_dt"], "")


class ListJobsTest(unittest.TestCase):
    def test_returns_public_api_response_shape(self):
        response = FakeResponse(
            json_data=[
                {"job_name": "job-1", "status": "Running", "created_at": 1700000000},
                {"status": "Running", "created_at": 1700000000},  # no name: dropped
            ]
        )
        with gateway_config(), patch.object(gateway, "_request", return_value=response):
            result = gateway.list_jobs("SR008")
        self.assertEqual([job["job_name"] for job in result["jobs"]], ["job-1"])

    def test_request_targets_the_gateway_with_namespace_headers(self):
        with gateway_config(), patch.object(
            gateway.requests, "request", return_value=FakeResponse(json_data=[])
        ) as request:
            gateway.list_jobs("SR008")
        args, kwargs = request.call_args
        self.assertEqual(args, ("POST", "http://gw.local/job_list"))
        self.assertEqual(kwargs["json"], {"region": "SR008"})
        self.assertEqual(
            kwargs["headers"], {"X-Api-Key": "key", "X-Namespace": "ns-1"}
        )
        # The gateway is in-cluster: a configured http_proxy cannot reach it.
        self.assertEqual(kwargs["proxies"], gateway.NO_PROXY)

    def test_http_error_becomes_an_error_response(self):
        response = FakeResponse(status_code=503, json_data={"reason": "no upstream"})
        with gateway_config(), patch.object(gateway, "_request", return_value=response):
            result = gateway.list_jobs("SR008")
        self.assertEqual(result["error_message"], "no upstream")
        self.assertEqual(result["status_code"], 503)

    def test_request_exception_becomes_an_error_response(self):
        with gateway_config(), patch.object(
            gateway, "_request", side_effect=requests.exceptions.ConnectTimeout("boom")
        ):
            result = gateway.list_jobs("SR008")
        self.assertEqual(result["error_message"], "boom")

    def test_non_list_payload_is_reported(self):
        with gateway_config(), patch.object(
            gateway, "_request", return_value=FakeResponse(json_data={"jobs": []})
        ):
            result = gateway.list_jobs("SR008")
        self.assertIn("Unexpected response format", result["error_message"])


class LogsTest(unittest.TestCase):
    def test_returns_joined_lines(self):
        response = FakeResponse(lines=["line 1", "", "line 2"])
        with gateway_config(), patch.object(gateway, "_request", return_value=response):
            text = gateway.get_job_logs("job-1", "SR008")
        self.assertEqual(text, "line 1\nline 2")
        self.assertTrue(response.closed)

    def test_idle_stream_is_reported_as_end_of_log_so_far(self):
        timeout = requests.exceptions.ConnectionError(
            urllib3.exceptions.ReadTimeoutError(None, "/", "read timed out")
        )
        response = FakeResponse(lines=["line 1", timeout])
        with gateway_config(), patch.object(gateway, "_request", return_value=response):
            text = gateway.get_job_logs("job-1", "SR008")
        self.assertEqual(
            text.splitlines(),
            ["line 1", "[end of log so far — the job is still writing]"],
        )

    def test_idle_stream_without_output_raises(self):
        timeout = requests.exceptions.ReadTimeout("read timed out")
        response = FakeResponse(lines=[timeout])
        with gateway_config(), patch.object(
            gateway, "_request", return_value=response
        ), self.assertRaises(RuntimeError) as ctx:
            gateway.get_job_logs("job-1", "SR008")
        self.assertIn("timed out", str(ctx.exception))

    def test_line_cap_is_reported(self):
        lines = [f"line {i}" for i in range(gateway.LOGS_MAX_LINES + 10)]
        response = FakeResponse(lines=lines)
        with gateway_config(), patch.object(gateway, "_request", return_value=response):
            text = gateway.get_job_logs("job-1", "SR008")
        read = text.splitlines()
        self.assertEqual(len(read), gateway.LOGS_MAX_LINES + 1)
        self.assertIn(str(gateway.LOGS_MAX_LINES), read[-1])

    def test_http_error_raises(self):
        response = FakeResponse(status_code=500, text="boom")
        with gateway_config(), patch.object(
            gateway, "_request", return_value=response
        ), self.assertRaises(RuntimeError):
            gateway.get_job_logs("job-1", "SR008")
        self.assertTrue(response.closed)


class JobActionsTest(unittest.TestCase):
    def test_delete_job_posts_name_and_region(self):
        with gateway_config(), patch.object(
            gateway, "_request", return_value=FakeResponse()
        ) as request:
            result = gateway.delete_job("job-1", "SR008")
        self.assertEqual(result, {"job_name": "job-1"})
        self.assertEqual(
            request.call_args.kwargs["json"],
            {"job_name": "job-1", "region": "SR008"},
        )

    def test_delete_job_failure_is_reported(self):
        with gateway_config(), patch.object(
            gateway, "_request", return_value=FakeResponse(status_code=404, text="nope")
        ):
            result = gateway.delete_job("job-1", "SR008")
        self.assertEqual(result["status_code"], 404)

    def test_restart_job_returns_new_job_name(self):
        response = FakeResponse(json_data={"job_name": "job-2"})
        with gateway_config(), patch.object(gateway, "_request", return_value=response):
            self.assertEqual(gateway.restart_job("job-1"), {"job_name": "job-2"})

    def test_get_job_nodes_returns_node_names(self):
        response = FakeResponse(json_data={"node_names": ["node-a", "node-b"]})
        with gateway_config(), patch.object(gateway, "_request", return_value=response):
            self.assertEqual(
                gateway.get_job_nodes("job-1"), ["node-a", "node-b"]
            )

    def test_get_job_nodes_failure_raises(self):
        with gateway_config(), patch.object(
            gateway, "_request", side_effect=requests.exceptions.ConnectionError("boom")
        ), self.assertRaises(RuntimeError):
            gateway.get_job_nodes("job-1")


class DispatchTest(unittest.TestCase):
    """The cloud layer must route to the gateway without its callers knowing."""

    def test_list_jobs_uses_the_gateway(self):
        from mtop.cloud import jobs as jobs_mod

        with gateway_config(), patch.object(
            jobs_mod.gateway, "list_jobs", return_value={"jobs": []}
        ) as gw, patch.object(jobs_mod, "get_token") as get_token:
            jobs_mod.list_jobs.__wrapped__.__wrapped__(
                api_key="key", workspace_id="ws", region="SR008"
            )
        gw.assert_called_once_with("SR008")
        get_token.assert_not_called()

    def test_job_actions_and_logs_use_the_gateway(self):
        from mtop.cloud import jobs as jobs_mod
        from mtop.cloud import logs as logs_mod

        with gateway_config(), patch.object(jobs_mod.gateway, "delete_job") as delete, \
                patch.object(jobs_mod.gateway, "restart_job") as restart, \
                patch.object(jobs_mod.gateway, "get_job_nodes") as nodes, \
                patch.object(logs_mod.gateway, "get_job_logs") as logs:
            jobs_mod.delete_job("job-1", "SR008", "key", "ws")
            jobs_mod.restart_job("job-1", "key", "ws")
            jobs_mod.get_job_nodes("job-1")
            logs_mod.get_job_logs("job-1", region="SR008")
        delete.assert_called_once_with("job-1", "SR008")
        restart.assert_called_once_with("job-1")
        nodes.assert_called_once_with("job-1")
        logs.assert_called_once_with("job-1", "SR008")

    def test_priority_enrichment_is_skipped(self):
        from mtop.cloud import jobs as jobs_mod

        jobs = [{"job_name": "a", "queue_id": "q1"}]
        with gateway_config(), patch.object(jobs_mod, "_priority_cache", {}):
            jobs_mod.enrich_job_priorities(jobs)
        self.assertNotIn("priority_class", jobs[0])


if __name__ == "__main__":
    unittest.main()
