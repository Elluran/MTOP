"""Pure filter/sort helpers behind the Jobs view.

No curses, no network: everything here takes job dicts (as returned by
``cloud.jobs.jobs_from_list_response``) plus the current filter state and
returns new lists/sets.
"""

# Rank used to sort the compact priority column meaningfully (H < M < L).
PRIORITY_RANK = {
    "high": 0,
    "medium": 1,
    "shared-medium": 1,
    "low": 2,
    "shared-low": 2,
}


def _try_count(value):
    """Attempt number for sorting; unknown counts sort as ``-1``."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return -1


def _duration_seconds(value):
    """Parse a duration string like ``"1234s"`` into seconds for sorting."""
    try:
        return int(str(value).rstrip("s"))
    except (TypeError, ValueError):
        return 0


# Sort keys for the "S" sort modal, one per job-table column.
SORT_KEYS = {
    "Job Name": lambda job: str(job.get("job_name") or "").lower(),
    "Status": lambda job: str(
        job.get("display_status", job.get("status") or "")
    ).lower(),
    "P": lambda job: PRIORITY_RANK.get(
        (job.get("priority_class") or "").lower(), len(PRIORITY_RANK)
    ),
    # Jobs whose attempt counter has not been joined yet sort below the rest.
    "Re": lambda job: _try_count(job.get("try_count")),
    "Description": lambda job: str(job.get("job_desc") or "").lower(),
    "Queue": lambda job: str(job.get("queue_name") or "").lower(),
    "Created": lambda job: str(job.get("created_dt") or ""),
    "GPUs": lambda job: int(job.get("gpu_count") or 0),
    "Utlz": lambda job: (
        -1.0 if job.get("gpu_util") is None else float(job.get("gpu_util"))
    ),
    "Instance Type": lambda job: str(job.get("instance_type") or "").lower(),
    "Duration": lambda job: _duration_seconds(job.get("duration")),
}

DEFAULT_SORT_COLUMN = "Created"
DEFAULT_SORT_DESCENDING = True

# Sorting turned off: jobs keep the order the API returned them in. Stored in
# config.toml as an empty ``sort_column`` (toml has no null).
NO_SORT = ""


def apply_search(jobs, query):
    """Filter jobs by a free-text query over the searchable fields."""
    if not query:
        return jobs

    query = query.lower()
    filtered = []
    for job in jobs:
        name = str(job.get("job_name", "")).lower()
        desc = str(job.get("job_desc", "")).lower()
        status = str(job.get("display_status", job.get("status", ""))).lower()
        instance = str(job.get("instance_type", "")).lower()
        queue = str(job.get("queue_name", "")).lower()

        if (
            query in name
            or query in desc
            or query in status
            or query in instance
            or query in queue
        ):
            filtered.append(job)
    return filtered


def filter_by_status(jobs, selected_statuses, status_options):
    """Keep jobs whose displayed status is selected.

    ``InQueue`` is not an API status: it selects Pending jobs the API reported
    as awaiting launch resources.
    """
    if set(status_options).issubset(selected_statuses):
        return jobs
    return [
        job
        for job in jobs
        if (
            job.get("display_status", job.get("status"))
            in selected_statuses
            or (
                "InQueue" in selected_statuses
                and job.get("in_queue", False)
                and job.get("display_status", job.get("status")) == "Pending"
            )
        )
    ]


def filter_by_queue(jobs, hidden_queues):
    if not hidden_queues:
        return jobs
    return [job for job in jobs if job.get("queue_name") not in hidden_queues]


def sort_jobs(jobs, column, descending):
    if column == NO_SORT:
        return list(jobs)
    key_fn = SORT_KEYS.get(column, SORT_KEYS[DEFAULT_SORT_COLUMN])
    return sorted(
        jobs,
        key=lambda job: (key_fn(job), str(job.get("job_name") or "").lower()),
        reverse=descending
    )


def resolve_sort(column, descending):
    """Validate a persisted sort choice, falling back to the defaults.

    An empty ``column`` is the explicit "no sorting" state; a missing one
    (``None``) means nothing was persisted yet.
    """
    if column != NO_SORT and column not in SORT_KEYS:
        column = DEFAULT_SORT_COLUMN
    return (
        column,
        DEFAULT_SORT_DESCENDING if descending is None else descending,
    )


def cycle_sort(column, descending, clicked):
    """Next sort state after a click on the ``clicked`` column header.

    Cycles ascending → descending → no sorting; clicking a different column
    starts that cycle over on it.
    """
    if column != clicked:
        return clicked, False
    if not descending:
        return clicked, True
    return NO_SORT, DEFAULT_SORT_DESCENDING


def resolve_selected_statuses(saved, status_options):
    """Persisted status filter, defaulting to all options."""
    if saved:
        selected = {s for s in saved if s in status_options}
        if selected:
            return selected
    return set(status_options)


def ordered_statuses(status_options, selected_statuses):
    """Selected statuses in the canonical ``status_options`` order."""
    return [s for s in status_options if s in selected_statuses]


def all_statuses_selected(status_options, selected_statuses):
    return set(status_options).issubset(selected_statuses)


def known_queues_from(known_queues, jobs):
    """``known_queues`` plus queues newly seen in ``jobs``, in discovery order."""
    seen = set(known_queues)
    result = list(known_queues)
    for job in jobs:
        queue = job.get("queue_name")
        if queue and queue not in seen:
            seen.add(queue)
            result.append(queue)
    return result


def visible_queues(known_queues, hidden_queues):
    return [q for q in known_queues if q not in hidden_queues]
