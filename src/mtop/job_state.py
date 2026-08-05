"""Data layer behind the Jobs view: what is fetched, cached and enriched.

``JobState`` owns everything that comes from the API — the job list, the
allocation name, the GPU bars' numbers, the per-job node cache — and knows
nothing about curses. Errors are not raised out of ``refresh``: they land in
``jobs_error`` (shown in the header) or in the log, so the UI keeps drawing
the last good data.
"""

import logging
import threading
import time

from mtop.cloud import allocations, nodes
from mtop.cloud.jobs import (
    enrich_job_priorities,
    get_job_nodes,
    jobs_from_list_response,
    list_jobs,
    reset_priority_cache,
)
from mtop.cloud.monitoring import (
    apply_display_status,
    get_job_gpu_utilization,
    is_gpu_util_loading,
    reset_monitoring_cache,
)
from mtop.config import config as cfg
from mtop.job_filters import known_queues_from
from mtop.utils import reset_cached

# How long a fetched per-job node list stays fresh.
JOB_NODES_TTL = 30


class JobState:
    def __init__(self):
        # Resolved lazily from the allocations API (see current_allocation_name);
        # shown on the GPU usage bar and selectable in the filter menu.
        self.allocation_name = None
        self.all_jobs_data = []
        self.jobs_error = None
        # Queue names discovered from live job data, in discovery order.
        self.known_queues = []
        self.gpu_total = 0
        self.gpu_used = 0
        # Occupancy of the configured queue (cfg.queue_name) on its own nodes;
        # refreshed from the rate-limited /nodes endpoint in the background.
        self.queue_occupancy = None
        self.job_nodes_cache = {}
        self.job_nodes_lock = threading.Lock()

    def refresh(self):
        """One round of data collection for the Jobs view.

        Every step tolerates failure on its own so one dead endpoint doesn't
        blank the rest of the screen.
        """
        self._refresh_jobs()
        self._refresh_gpu_util()
        enrich_job_priorities(self.all_jobs_data)
        apply_display_status(self.all_jobs_data)
        self.known_queues = known_queues_from(self.known_queues, self.all_jobs_data)
        if cfg.use_gateway:
            # Allocations, GPU numbers and queue occupancy are public-API only.
            return
        if self.allocation_name is None:
            try:
                self.allocation_name = self.current_allocation_name()
            except Exception as exc:
                self.jobs_error = str(exc)
        self._refresh_allocation_status()
        self._refresh_queue_occupancy()

    def _refresh_jobs(self):
        try:
            response = list_jobs(
                api_key=cfg.workspace_api_key,
                workspace_id=cfg.workspace_id,
                region=cfg.region,
                allocation_name=self.allocation_name,
                status=[]
            )
        except Exception as exc:
            self.jobs_error = str(exc)
            return
        if response is None:
            return
        jobs, error = jobs_from_list_response(response)
        if error:
            self.jobs_error = error
        else:
            self.jobs_error = None
            self.all_jobs_data = jobs

    def _refresh_gpu_util(self):
        try:
            util_by_job = get_job_gpu_utilization(self.all_jobs_data) or {}
        except Exception as exc:
            logging.warning("monitoring refresh failed: %s", exc)
            return
        loading = is_gpu_util_loading()
        for job in self.all_jobs_data:
            job_name = job.get("job_name")
            job["gpu_util"] = util_by_job.get(job_name)
            job["gpu_util_pending"] = (
                loading
                and job.get("status") == "Running"
                and job_name not in util_by_job
            )

    def _refresh_allocation_status(self):
        try:
            alloc_status = allocations.get_allocation_status()
            gpu = (alloc_status or {}).get("gpu") or {}
            if "all" in gpu and "current" in gpu:
                self.gpu_total = int(gpu["all"])
                self.gpu_used = int(gpu["current"])
        except Exception as exc:
            logging.warning("allocation status refresh failed: %s", exc)

    def _refresh_queue_occupancy(self):
        if not getattr(cfg, "queue_name", None):
            return
        try:
            occupancy = nodes.get_queue_occupancy()
            if occupancy is not None:
                self.queue_occupancy = occupancy
        except Exception as exc:
            logging.warning("queue occupancy refresh failed: %s", exc)

    def current_allocation_name(self, block=False):
        """Name of the configured allocation, or None if not yet resolved.

        With ``block=True`` the allocations list is fetched synchronously so a
        name is returned even before the background cache has warmed up.
        """
        allocs = (
            allocations.fetch_allocations_blocking()
            if block
            else (allocations.list_allocations() or [])
        )
        for alloc in allocs:
            if alloc.get("id") == cfg.allocation_id:
                return alloc.get("name")
        return None

    def job_labels(self):
        """Map job name -> description for workspace workloads (Nodes/Queue)."""
        return {
            job.get("job_name"): job.get("job_desc") or job.get("job_name")
            for job in self.all_jobs_data
            if job.get("job_name")
        }

    def schedule_job_nodes_fetch(self, job_name):
        """Fetch a job's nodes on a background thread (30s cache freshness)."""
        now = time.time()
        with self.job_nodes_lock:
            cached = self.job_nodes_cache.get(job_name)
            if cached and now - cached.get("updated_at", 0) < JOB_NODES_TTL:
                return
            self.job_nodes_cache[job_name] = {
                "loading": True,
                "nodes": [],
                "error": None,
                "updated_at": 0,
            }

        def load():
            try:
                node_names = get_job_nodes(
                    job_name,
                    cfg.workspace_api_key,
                    cfg.workspace_id
                )
                result = {
                    "loading": False,
                    "nodes": node_names,
                    "error": None,
                    "updated_at": time.time(),
                }
            except Exception as exc:
                result = {
                    "loading": False,
                    "nodes": [],
                    "error": str(exc),
                    "updated_at": time.time(),
                }
            with self.job_nodes_lock:
                self.job_nodes_cache[job_name] = result

        threading.Thread(target=load, daemon=True).start()

    def nodes_state(self, job_name):
        """Snapshot of one job's node-fetch state (safe to read while drawing)."""
        with self.job_nodes_lock:
            return dict(self.job_nodes_cache.get(job_name) or {})

    def nodes_states(self, job_names):
        with self.job_nodes_lock:
            return {
                job_name: dict(self.job_nodes_cache.get(job_name, {}))
                for job_name in job_names
            }

    def reset_scope_caches(self):
        """Drop cached job/allocation/queue data after scope changes."""
        reset_cached(list_jobs)
        reset_cached(allocations.list_allocations)
        allocations.reset_allocation_status_cache()
        nodes.reset_queue_occupancy_cache()
        reset_priority_cache()
        reset_monitoring_cache()
        self.all_jobs_data = []
        self.gpu_total = 0
        self.gpu_used = 0
        self.queue_occupancy = None
        self.known_queues = []
        with self.job_nodes_lock:
            self.job_nodes_cache.clear()
