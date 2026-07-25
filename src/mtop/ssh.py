"""Direct SSH access to job nodes.

Replaces the removed `mlspace ssh by-rank` CLI call: the node hostname is
derived from the job name, so no external tool is needed.
"""

from __future__ import annotations

from pathlib import Path

SSH_PORT = 2222
SSH_USER = "user"


def node_host(job_name: str, rank: int = 0) -> str:
    """Hostname of the node running the given job rank."""
    if rank == 0:
        return f"{job_name}-mpimaster-0.{job_name}"
    return f"{job_name}-mpiworker-{rank - 1}.{job_name}"


def ssh_command(
    job_name: str,
    ssh_dir: str | None,
    namespace: str | None,
    rank: int = 0,
) -> list[str]:
    """Build the ssh argv for an interactive session on a job node.

    Uses the per-namespace private key <ssh_dir>/<namespace> when it exists;
    otherwise falls back to ssh's default key lookup.
    """
    cmd = ["ssh", "-p", str(SSH_PORT), "-o", "StrictHostKeyChecking=no"]
    if ssh_dir and namespace:
        key = Path(ssh_dir).expanduser() / namespace
        if key.is_file():
            cmd += ["-i", str(key)]
    cmd.append(f"{SSH_USER}@{node_host(job_name, rank)}")
    return cmd
