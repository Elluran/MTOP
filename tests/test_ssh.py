import tempfile
import unittest
from pathlib import Path

from mtop.ssh import node_host, ssh_command


class NodeHostTest(unittest.TestCase):
    def test_rank_zero_uses_mpimaster(self):
        self.assertEqual(node_host("job-1"), "job-1-mpimaster-0.job-1")

    def test_worker_ranks_use_mpiworker(self):
        self.assertEqual(node_host("job-1", rank=1), "job-1-mpiworker-0.job-1")
        self.assertEqual(node_host("job-1", rank=3), "job-1-mpiworker-2.job-1")


class SshCommandTest(unittest.TestCase):
    def test_base_command_without_key(self):
        cmd = ssh_command("job-1", None, None)
        self.assertEqual(cmd[0], "ssh")
        self.assertIn("-p", cmd)
        self.assertIn("2222", cmd)
        self.assertIn("StrictHostKeyChecking=no", cmd)
        self.assertNotIn("-i", cmd)
        self.assertEqual(cmd[-1], "user@job-1-mpimaster-0.job-1")

    def test_uses_namespace_key_when_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = Path(tmp) / "ns1"
            key.write_text("secret")
            cmd = ssh_command("job-1", tmp, "ns1")
        self.assertIn("-i", cmd)
        self.assertIn(str(key), cmd)

    def test_missing_key_file_falls_back_to_default_lookup(self):
        with tempfile.TemporaryDirectory() as tmp:
            cmd = ssh_command("job-1", tmp, "ns1")
        self.assertNotIn("-i", cmd)

    def test_worker_rank_host(self):
        cmd = ssh_command("job-1", None, None, rank=2)
        self.assertEqual(cmd[-1], "user@job-1-mpiworker-1.job-1")


if __name__ == "__main__":
    unittest.main()
