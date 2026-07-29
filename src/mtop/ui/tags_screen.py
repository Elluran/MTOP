"""Tags tab: GPUs of running jobs grouped by the tag in their descriptions.

Each job's description may carry a project tag: ``#`` + digits (``#1234``)
or ``#ID`` + digits (``#ID1234``). This view sums the GPUs of *running* jobs
per tag over the selected queues and draws a colorful share bar at the top:
every tag gets a segment proportional to its share of the total (with respect
to the queue filter). Each table row below is drawn in the same color as its
segment, acting as the bar's legend; running jobs without a tag form a dim
``(no tag)`` segment. Tag colors are assigned on first sight and stay fixed
for the whole session, so they don't reshuffle when jobs start or stop.

Tag rows are selectable: Enter expands a tag into the tree of running jobs
behind it (description + GPUs each), and Enter on a job opens the same
action menu as on the Jobs tab (logs, SSH, restart, stop).

The bar's total toggles with ``T`` between the GPUs used by running jobs
(default) and the total GPU capacity of the selected queues. In capacity
mode the unused remainder shows as a dim segment. Capacity is summed per
owner queue from the cluster snapshot; the ``shared`` queue owns no nodes
(it is a pre-emptible overlay over the whole allocation), so when selected it
stands for *all* allocation GPUs and is never double counted.

Jobs are refetched periodically while the view is open through the same
cached ``list_jobs`` the main loop uses. The queue selection lives in the
filter modal (Tab) and is initialized from the queues visible on the Jobs
tab; it is local to this view (not persisted).
"""
from __future__ import annotations

import curses
import re
import threading
import time

from mtop.cloud import nodes
from mtop.cloud.jobs import (
    enrich_job_priorities,
    get_job_nodes,
    jobs_from_list_response,
    list_jobs,
)
from mtop.cloud.monitoring import apply_display_status
from mtop.config import config as cfg
from mtop.text_utils import truncate_text
from mtop.ui.action_menu import show_action_menu
from mtop.ui.mouse import is_left_click, mouse_event, wheel_direction
from mtop.ui.status_filter_menu import show_filter_menu
from mtop.ui.tabs import draw_hints, draw_tabs, hint_at, tab_at, tab_for_number
from mtop.utils import reset_cached

TAG_RE = re.compile(r"#(?i:ID)?\d+")

# Colors of the share-bar segments (color pairs 1-7 are taken by
# setup_colors). Tags get a color on first sight — cycling through this
# palette — and keep it for the rest of the session.
SEGMENT_COLORS = [
    curses.COLOR_GREEN,
    curses.COLOR_CYAN,
    curses.COLOR_MAGENTA,
    curses.COLOR_YELLOW,
    curses.COLOR_BLUE,
    curses.COLOR_RED,
    curses.COLOR_WHITE,
]
SEGMENT_PAIR_BASE = 16

# tag -> palette index, assigned on first sight (stable for the session).
_tag_color_indices: dict = {}

# Footer hint actions mapped to the keypress that triggers them, so a click
# can be dispatched through the normal key handling of the view.
HINT_KEYS = {
    "filters": ord("\t"),
    "total": ord("T"),
    "refresh": ord("r"),
}

# Seconds between job-list refreshes while the view is open. list_jobs itself
# is cached with a 10s cooldown, so this never hammers the API.
REFRESH_INTERVAL = 10.0
# Seconds between cluster-snapshot refreshes in capacity ("T") mode.
SNAPSHOT_INTERVAL = 30.0

TAG_COL_W = 22


def init_segment_colors():
    """Initialize the extra color pairs used by the share bar (best effort)."""
    for index, color in enumerate(SEGMENT_COLORS):
        try:
            curses.init_pair(
                SEGMENT_PAIR_BASE + index, color, curses.COLOR_BLACK
            )
        except curses.error:
            pass


def tag_color_index(tag):
    """Palette index for ``tag``, assigned on first sight (session-stable)."""
    if tag not in _tag_color_indices:
        _tag_color_indices[tag] = len(_tag_color_indices)
    return _tag_color_indices[tag]


def segment_attr(tag):
    """Color of the bar segment / table row for ``tag``."""
    return curses.color_pair(
        SEGMENT_PAIR_BASE + tag_color_index(tag) % len(SEGMENT_COLORS)
    )


def extract_tag(description):
    """First tag (``#<digits>`` or ``#ID<digits>``) in a description, or None.

    The ``ID`` prefix is case-insensitive and normalized to uppercase, so
    ``#id1234`` and ``#ID1234`` aggregate into the same tag.
    """
    match = TAG_RE.search(description or "")
    if not match:
        return None
    tag = match.group(0)
    if tag[1:3].lower() == "id":
        return "#ID" + tag[3:]
    return tag


def _job_gpus(job):
    try:
        return int(job.get("gpu_count") or 0)
    except (TypeError, ValueError):
        return 0


def aggregate_tags(jobs, queues=None):
    """Sum GPUs of running jobs per tag.

    ``queues`` limits the job queues counted (None = all queues). Returns
    ``(rows, total_gpus, total_jobs)`` where rows are dicts with
    ``tag``/``gpus``/``jobs``/``no_tag``/``job_list`` keys, sorted by GPUs
    descending with the untagged bucket (if any) pinned last. ``job_list``
    holds the bucket's running jobs sorted by GPUs descending — the tree
    shown when the tag row is expanded.
    """
    buckets = {}
    untagged = {
        "tag": "(no tag)",
        "gpus": 0,
        "jobs": 0,
        "no_tag": True,
        "job_list": [],
    }
    total_gpus = 0
    total_jobs = 0
    for job in jobs:
        if queues is not None and job.get("queue_name") not in queues:
            continue
        if job.get("display_status", job.get("status")) != "Running":
            continue
        gpus = _job_gpus(job)
        tag = extract_tag(job.get("job_desc"))
        if tag is None:
            bucket = untagged
        else:
            bucket = buckets.setdefault(
                tag,
                {"tag": tag, "gpus": 0, "jobs": 0, "no_tag": False,
                 "job_list": []},
            )
        bucket["gpus"] += gpus
        bucket["jobs"] += 1
        bucket["job_list"].append(job)
        total_gpus += gpus
        total_jobs += 1

    def job_sort_key(job):
        return (-_job_gpus(job), str(job.get("job_name") or ""))

    rows = sorted(buckets.values(), key=lambda row: (-row["gpus"], row["tag"]))
    if untagged["jobs"]:
        rows.append(untagged)
    for row in rows:
        row["job_list"].sort(key=job_sort_key)
    return rows, total_gpus, total_jobs


def queue_gpu_totals(snapshot_rows):
    """GPU capacity per owner queue from cluster-snapshot node rows."""
    totals: dict = {}
    for row in snapshot_rows:
        queue = row.get("queue")
        if queue and queue != "—":
            totals[queue] = totals.get(queue, 0) + int(row.get("total") or 0)
    return totals


def available_gpus(totals, selected, shared_queue="shared"):
    """Total GPUs available to ``selected`` queues (a union, not a sum).

    The ``shared`` queue owns no nodes of its own — it is an overlay over
    every node in the allocation — so when it is among the selected queues
    the total is the whole allocation, and its GPUs are never counted twice.
    ``selected=None`` means every queue in ``totals``.
    """
    if selected is None:
        return sum(totals.values())
    if shared_queue in selected:
        return sum(totals.values())
    return sum(totals.get(queue, 0) for queue in selected)


def share_segments(shares, bar_width, total=None):
    """Integer segment widths for ``shares`` fitting in ``bar_width``.

    ``shares`` is a list of ``(key, value)`` pairs. Widths are proportional
    to the values over ``total`` (defaults to the sum of the values) and
    assigned with the largest-remainder method. Segments span exactly
    ``bar_width`` columns when the values cover the total; with an explicit
    larger ``total`` the uncovered remainder is left empty.
    """
    covered = sum(value for _, value in shares)
    if total is None:
        total = covered
    if total <= 0 or bar_width <= 0:
        return [(key, 0) for key, _ in shares]
    # Width the values should occupy in total; equals bar_width when the
    # values cover the total.
    target = min(bar_width, int(round(covered * bar_width / total)))
    result = []
    remainders = []
    assigned = 0
    for index, (key, value) in enumerate(shares):
        exact = value * bar_width / total
        width = int(exact)
        result.append([key, width])
        remainders.append((exact - width, index))
        assigned += width
    for _, index in sorted(remainders, reverse=True)[: target - assigned]:
        result[index][1] += 1
    return [(key, width) for key, width in result]


def _job_label(job):
    """Tree-line label for a job: its description (name only as a fallback)."""
    return job.get("job_desc") or job.get("job_name") or "—"


def show_tags_screen(stdscr, allocation_name=None, initial_queues=None,
                     header="MTOP"):
    """Show the per-tag GPU usage view.

    ``initial_queues`` is the set of queue names visible on the Jobs tab
    (None = no queue filtering). ``header`` is the top-line text, matching
    the Jobs view header. Returns the key of the tab to switch to ("jobs",
    "queue", "jupyter", "nodes", "settings") or "quit".
    """
    init_segment_colors()
    stdscr.keypad(True)
    stdscr.nodelay(False)
    stdscr.timeout(200)

    state: dict = {"jobs": None, "error": None}
    visible_queues = None if initial_queues is None else set(initial_queues)
    capacity_mode = False
    selected = 0
    expanded_tags: set = set()
    scroll = 0
    last_fetch = 0.0
    # Cluster snapshot (node capacity per queue), fetched on a background
    # thread while capacity mode is on.
    snapshot: dict = {"data": None, "pending": False}
    snapshot_lock = threading.Lock()
    last_snapshot = 0.0
    # Per-job node names for the action menu (30s cache freshness).
    job_nodes_cache: dict = {}
    job_nodes_lock = threading.Lock()
    # Click spans of the actionable footer hints, refreshed by every draw.
    footer_spans = []

    def fetch(force=False):
        if force:
            reset_cached(list_jobs)
        try:
            response = list_jobs(
                api_key=cfg.workspace_api_key,
                workspace_id=cfg.workspace_id,
                region=cfg.region,
                allocation_name=allocation_name,
                status=[],
            )
        except Exception as exc:
            state["error"] = str(exc)
            return
        if response is None:
            return  # refresh still in flight; keep the last data
        jobs, error = jobs_from_list_response(response)
        if error:
            state["error"] = error
            return
        apply_display_status(jobs)
        enrich_job_priorities(jobs)
        state["jobs"] = jobs
        state["error"] = None

    def load_snapshot():
        nonlocal last_snapshot
        with snapshot_lock:
            if snapshot["pending"]:
                return
            snapshot["pending"] = True
            last_snapshot = time.time()

        def worker():
            data: dict = {"nodes": [], "error": None}
            try:
                # Only node capacity is needed; limiting the inventory to the
                # shared queue keeps this cheap (no per-queue pod fetches).
                data = nodes.get_cluster_snapshot(
                    allocation_name,
                    queue_names={getattr(cfg, "shared_queue", "shared")},
                )
            except Exception as exc:
                data = {"nodes": [], "error": str(exc)}
            finally:
                with snapshot_lock:
                    snapshot["data"] = data
                    snapshot["pending"] = False

        threading.Thread(target=worker, daemon=True).start()

    def schedule_nodes_fetch(job_name):
        """Fetch a job's nodes on a background thread (30s cache freshness)."""
        now = time.time()
        with job_nodes_lock:
            cached = job_nodes_cache.get(job_name)
            if cached and now - cached.get("updated_at", 0) < 30:
                return
            job_nodes_cache[job_name] = {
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
                    cfg.workspace_id,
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
            with job_nodes_lock:
                job_nodes_cache[job_name] = result

        threading.Thread(target=load, daemon=True).start()

    def known_queues():
        queues = []
        seen = set()
        for job in state["jobs"] or []:
            queue = job.get("queue_name")
            if queue and queue not in seen:
                seen.add(queue)
                queues.append(queue)
        return queues

    def flattened(rows):
        """Selectable rows: a row per tag, plus its jobs when expanded."""
        items = []
        for row in rows:
            items.append(("tag", row, None))
            if row["tag"] in expanded_tags:
                for job in row["job_list"]:
                    items.append(("job", row, job))
        return items

    def draw():
        nonlocal scroll, selected
        stdscr.erase()
        height, width = stdscr.getmaxyx()
        loading = state["jobs"] is None
        rows, total_gpus, total_jobs = aggregate_tags(
            state["jobs"] or [], visible_queues
        )
        items = flattened(rows)
        selected = min(selected, max(0, len(items) - 1))
        with snapshot_lock:
            snap = snapshot["data"]
        totals = queue_gpu_totals(snap["nodes"]) if snap else {}
        capacity = (
            available_gpus(
                totals, visible_queues, getattr(cfg, "shared_queue", "shared")
            )
            if snap
            else None
        )

        # Header (rows 0-1): same text as on the Jobs view.
        try:
            stdscr.addstr(
                0,
                0,
                header[: max(0, width - 1)],
                curses.color_pair(3) | curses.A_BOLD,
            )
            stdscr.addstr(1, 0, "─" * max(0, width - 1), curses.color_pair(3))
        except curses.error:
            pass

        # Share bar (row 3, with an empty line before and after it): one
        # segment per tag, proportional to its share of the bar's total. The
        # total is the GPUs used by running jobs, or — in capacity mode (T) —
        # the GPU capacity of the selected queues, with the unused remainder
        # drawn as a dim segment.
        bar_width = max(0, width - 2)

        def draw_segments(segments, total):
            x = 1
            for key, seg_width in share_segments(segments, bar_width, total):
                if seg_width <= 0 or x >= width - 1:
                    continue
                if key == "free":
                    attr = curses.color_pair(2) | curses.A_DIM
                    glyph = "░"
                elif rows[key]["no_tag"]:
                    attr = curses.color_pair(2) | curses.A_DIM
                    glyph = "█"
                else:
                    attr = segment_attr(rows[key]["tag"])
                    glyph = "█"
                stdscr.addstr(3, x, glyph * min(seg_width, width - 1 - x), attr)
                x += seg_width

        try:
            if loading:
                dots = "." * (int(time.time() * 1.2) % 4)
                stdscr.addstr(
                    3,
                    1,
                    ("Fetching jobs" + dots)[: max(0, width - 2)],
                    curses.color_pair(2),
                )
            elif capacity_mode and capacity is None:
                dots = "." * (int(time.time() * 1.2) % 4)
                stdscr.addstr(
                    3,
                    1,
                    ("Fetching queue capacity" + dots)[: max(0, width - 2)],
                    curses.color_pair(2),
                )
            elif capacity_mode and (capacity or 0) <= 0:
                text = "No GPUs in the selected queues"
                stdscr.addstr(
                    3,
                    1,
                    text[: max(0, width - 2)],
                    curses.color_pair(2) | curses.A_DIM,
                )
            elif not capacity_mode and total_gpus <= 0:
                text = "No running jobs"
                if visible_queues is not None:
                    text += " in the selected queues"
                stdscr.addstr(
                    3,
                    1,
                    text[: max(0, width - 2)],
                    curses.color_pair(2) | curses.A_DIM,
                )
            elif capacity_mode:
                segments: list = [
                    (index, row["gpus"])
                    for index, row in enumerate(rows)
                    if row["gpus"] > 0
                ]
                free = max(0, (capacity or 0) - total_gpus)
                if free:
                    segments.append(("free", free))
                draw_segments(segments, capacity)
            else:
                segments = [
                    (index, row["gpus"]) for index, row in enumerate(rows)
                ]
                draw_segments(segments, None)
        except curses.error:
            pass

        # Info line (row 5).
        if visible_queues is None:
            queues_text = "all queues"
        elif visible_queues:
            queues_text = "queues: " + ",".join(sorted(visible_queues))
        else:
            queues_text = "queues: NONE"
        if capacity_mode and capacity:
            gpus_text = f"{total_gpus} / {capacity} GPUs used"
        else:
            gpus_text = f"{total_gpus} GPUs used"
        info = f"{total_jobs} running jobs · {gpus_text} · {queues_text}"
        if state["error"]:
            info += " · API error (cached data)"
        try:
            stdscr.addstr(
                5, 1, info[: max(0, width - 2)], curses.color_pair(6)
            )
            stdscr.addstr(6, 0, "─" * max(0, width - 1), curses.color_pair(3))
            header_row = (
                f"{'Tag':<{TAG_COL_W}} {'GPUs':>6} {'Jobs':>6} {'Share':>7}"
            )
            stdscr.addstr(
                7, 0, header_row[: max(0, width - 1)], curses.color_pair(3)
            )
        except curses.error:
            pass

        # Tag rows and, under expanded tags, their jobs (row 8+). Tag rows
        # are colored like their bar segments; the Share column uses the same
        # total as the bar (T toggles it).
        denominator = capacity if capacity_mode and capacity else total_gpus
        visible_rows = max(1, height - 8 - 2)
        if selected < scroll:
            scroll = selected
        elif selected >= scroll + visible_rows:
            scroll = selected - visible_rows + 1
        scroll = min(scroll, max(0, len(items) - visible_rows))
        for i, item in enumerate(items[scroll : scroll + visible_rows]):
            index = scroll + i
            kind, row, job = item
            highlighted = index == selected
            if kind == "tag":
                marker = "▾" if row["tag"] in expanded_tags else "▸"
                share = (
                    100.0 * row["gpus"] / denominator if denominator else 0.0
                )
                tag_text = truncate_text(
                    f"{marker} {row['tag']}", TAG_COL_W
                )
                text = (
                    f"{tag_text:<{TAG_COL_W}} "
                    f"{row['gpus']:>6} {row['jobs']:>6} {share:>6.1f}%"
                )
                if highlighted:
                    attr = curses.color_pair(1)
                elif row["no_tag"]:
                    attr = curses.color_pair(2) | curses.A_DIM
                else:
                    attr = segment_attr(row["tag"])
            else:
                label = truncate_text(
                    _job_label(job), max(1, width - 16)
                )
                text = f"      {_job_gpus(job):>3} GPU  {label}"
                attr = (
                    curses.color_pair(1)
                    if highlighted
                    else curses.color_pair(2)
                )
            try:
                stdscr.addstr(
                    8 + i,
                    0,
                    text.ljust(max(0, width - 1))[: max(0, width - 1)],
                    attr,
                )
            except curses.error:
                pass

        # Footer: tabs panel on the left, hints after it.
        segments = [
            ("Tab filters", "filters"),
            (f"T total:{'capacity' if capacity_mode else 'used'}", "total"),
            ("r refresh", "refresh"),
            ("↑↓ select", None),
            ("Enter expand/details", None),
            ("Esc back", None),
            ("Ctrl+C quit", None),
        ]
        row = height - 1
        tabs_end = draw_tabs(stdscr, row, active="tags")
        hint_x = tabs_end + 2
        footer_spans[:] = []
        if hint_x < width - 1:
            footer_spans[:] = draw_hints(
                stdscr,
                row,
                hint_x,
                segments,
                max(0, width - 1 - hint_x),
            )
        stdscr.refresh()
        return items, visible_rows

    fetch()  # warm from the shared cache; refreshes in the background
    last_fetch = time.time()
    while True:
        if time.time() - last_fetch >= REFRESH_INTERVAL:
            fetch()
            last_fetch = time.time()
        if capacity_mode and time.time() - last_snapshot >= SNAPSHOT_INTERVAL:
            load_snapshot()
        items, visible_rows = draw()
        key = stdscr.getch()
        if key == 3:  # Ctrl+C
            return "quit"
        if key == 27:  # Esc
            return "jobs"
        dest = tab_for_number(key)
        if dest and dest != "tags":
            return dest
        if key == curses.KEY_MOUSE:
            event = mouse_event()
            direction = wheel_direction(event)
            if direction == 0 and event is not None and is_left_click(event[2]):
                click_x, click_y = event[0], event[1]
                height, width = stdscr.getmaxyx()
                if click_y == height - 1:
                    dest = tab_at(click_x, width)
                    if dest and dest != "tags":
                        return dest
                    if dest is None:
                        action = hint_at(footer_spans, click_x)
                        if action is not None:
                            curses.ungetch(HINT_KEYS[action])
                else:
                    index = click_y - 8 + scroll
                    if 0 <= index < len(items):
                        selected = index
                        kind, row, _ = items[index]
                        if kind == "tag":
                            tag = row["tag"]
                            if tag in expanded_tags:
                                expanded_tags.discard(tag)
                            else:
                                expanded_tags.add(tag)
            elif direction < 0 and selected > 0:
                selected -= 1
            elif direction > 0 and selected < len(items) - 1:
                selected += 1
        elif key == curses.KEY_UP and selected > 0:
            selected -= 1
        elif key == curses.KEY_DOWN and selected < len(items) - 1:
            selected += 1
        elif key == curses.KEY_PPAGE:
            selected = max(0, selected - visible_rows)
        elif key == curses.KEY_NPAGE:
            selected = min(max(0, len(items) - 1), selected + visible_rows)
        elif key == curses.KEY_HOME:
            selected = 0
        elif key == curses.KEY_END:
            selected = max(0, len(items) - 1)
        elif key in (10, 13, curses.KEY_ENTER) and items:
            kind, row, job = items[selected]
            if kind == "tag":
                tag = row["tag"]
                if tag in expanded_tags:
                    expanded_tags.discard(tag)
                else:
                    expanded_tags.add(tag)
            elif job.get("job_name"):
                job_name = job["job_name"]
                schedule_nodes_fetch(job_name)

                def nodes_state(name=job_name):
                    with job_nodes_lock:
                        return dict(job_nodes_cache.get(name) or {})

                show_action_menu(
                    row["job_list"],
                    row["job_list"].index(job),
                    stdscr,
                    nodes_state=nodes_state,
                )
                stdscr.nodelay(False)
                stdscr.timeout(200)
        elif key in (ord("t"), ord("T")):
            capacity_mode = not capacity_mode
            if capacity_mode:
                load_snapshot()
        elif key in (ord("r"), ord("R")):
            fetch(force=True)
            last_fetch = time.time()
            if capacity_mode:
                load_snapshot()
        elif key == ord("\t"):
            queues = known_queues()
            if visible_queues is None:
                selected_queues = {(0, q) for q in queues}
            else:
                selected_queues = {
                    (0, q) for q in queues if q in visible_queues
                }

            def apply_queue_filter(selection):
                nonlocal visible_queues
                chosen = {item for (sec, item) in selection if sec == 0}
                visible_queues = None if set(queues) <= chosen else chosen
                draw()

            result = show_filter_menu(
                stdscr,
                [("Queues", queues)],
                selected_queues,
                on_change=apply_queue_filter,
                modal_title="Tag queues",
            )
            apply_queue_filter(result)
            stdscr.nodelay(False)
            stdscr.timeout(200)
