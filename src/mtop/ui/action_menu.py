import curses
import subprocess

from mtop.cloud.jobs import delete_job, restart_job
from mtop.config import config as cfg
from mtop.ssh import ssh_command
from mtop.text_utils import wrap_text
from mtop.ui.constants import KEY_ESC, PAIR_ERROR, PAIR_HEADER, PAIR_NORMAL, PAIR_SELECTED
from mtop.ui.logs_screen import show_logs_screen
from mtop.ui.mouse import is_left_click, mouse_event, wheel_direction, window_coords
from mtop.ui.notifications import show_notification


def show_confirmation_dialog(
    stdscr,
    job_name: str,
    *,
    title: str = "Confirm Stop Job",
    prompt: str = "Are you sure you want to stop:",
) -> bool:
    """Show a yes/no confirmation dialog. Returns True if confirmed."""
    height, width = stdscr.getmaxyx()
    if height < 10 or width < 20:
        return False
    dialog_width = max(20, min(60, width - 2))
    dialog_height = 10
    dialog_y = (height - dialog_height) // 2
    dialog_x = (width - dialog_width) // 2

    # Create dialog window
    dialog_win = curses.newwin(dialog_height, dialog_width, dialog_y, dialog_x)
    dialog_win.keypad(True)  # Enable arrow keys
    dialog_win.box()

    # Title and message
    dialog_win.addstr(
        1,
        2,
        title[: dialog_width - 4],
        curses.color_pair(PAIR_ERROR) | curses.A_BOLD,
    )

    wrapped_name = wrap_text(job_name, dialog_width - 4)
    dialog_win.addstr(3, 2, prompt[: dialog_width - 4], curses.color_pair(PAIR_NORMAL))
    for i, line in enumerate(wrapped_name[:2]):
        dialog_win.addstr(4 + i, 2, line, curses.color_pair(PAIR_NORMAL))

    # Options
    options = ["Yes", "No"]
    selected_option = 1  # Default to "No"

    while True:
        # Clear previous options
        dialog_win.addstr(7, 2, " " * (dialog_width - 4))
        dialog_win.addstr(8, 2, " " * (dialog_width - 4))

        # Draw options
        for i, option in enumerate(options):
            color = (
                curses.color_pair(PAIR_SELECTED) if i == selected_option else curses.color_pair(PAIR_NORMAL)
            )
            prefix = ">" if i == selected_option else " "
            dialog_win.addstr(7 + i, 2, f"{prefix} {option} ({option[0]})", color)

        dialog_win.refresh()

        key = dialog_win.getch()

        confirmed = None
        if key == curses.KEY_UP and selected_option > 0:
            selected_option -= 1
        elif key == curses.KEY_DOWN and selected_option < len(options) - 1:
            selected_option += 1
        elif key == curses.KEY_MOUSE:
            event = mouse_event()
            direction = wheel_direction(event)
            if direction < 0 and selected_option > 0:
                selected_option -= 1
            elif direction > 0 and selected_option < len(options) - 1:
                selected_option += 1
            elif direction == 0 and event is not None and is_left_click(event[2]):
                coords = window_coords(dialog_win, event[0], event[1])
                if coords is not None:
                    wy, wx = coords
                    option_idx = wy - 7
                    if 0 < wx < dialog_width - 1 and 0 <= option_idx < len(options):
                        confirmed = option_idx == 0  # True if "Yes" clicked
        elif key == ord("\n") or key == curses.KEY_ENTER:
            confirmed = selected_option == 0  # True if "Yes" selected
        elif key in [ord("y"), ord("Y")]:
            confirmed = True
        elif key in [ord("n"), ord("N"), 27]:  # N, n, or ESC
            confirmed = False

        if confirmed is not None:
            dialog_win.clear()
            del dialog_win
            return confirmed


def show_action_menu(jobs_data, selected_job, stdscr, nodes_state=None):
    """Show the action menu for selected job.

    ``nodes_state`` is an optional zero-arg callable returning the cached
    node-fetch state dict (``{"loading", "nodes", "error"}``) for this job,
    as maintained by ``JobMonitor.job_nodes_cache``. Nodes are fetched on a
    background thread so the menu opens instantly; the Nodes line updates
    live once the fetch completes. Without it, no nodes are shown.
    """
    if not jobs_data or not 0 <= selected_job < len(jobs_data):
        return
    job = jobs_data[selected_job]
    job_name = job.get("job_name") or "—"
    job_description = job.get("job_desc") or "—"

    def current_nodes_text():
        if nodes_state is None:
            return "unknown"
        state = nodes_state() or {}
        if state.get("loading"):
            return "loading…"
        if state.get("error"):
            return "unavailable"
        node_names = state.get("nodes") or []
        if not node_names and not state:
            return "unknown"
        return ", ".join(node_names) if node_names else "not assigned"

    height, width = stdscr.getmaxyx()
    if height < 14 or width < 22:
        show_notification(stdscr, "Terminal is too small for job details")
        return
    menu_width = max(20, min(64, width - 2))
    content_width = max(1, menu_width - 4)
    options = [
        "Show logs",
        "Show NFS logs",
        "SSH rank 0",
        "Restart Job",
        "Stop Job",
        "Close",
    ]
    # Cap node lines so a huge assignment can't overflow the terminal; the
    # window grows vertically to fit whatever fits within this cap.
    MAX_NODE_LINES = 6

    def build_details(nodes_text):
        lines = [f"Status: {job.get('display_status', job.get('status', '—'))}"]
        # Priority, queue, GPUs and the description come from the public API;
        # in gateway mode there is nothing to put on those rows.
        if not getattr(cfg, "use_gateway", False):
            lines += [
                f"Priority: {job.get('priority_class') or '?'}",
                f"Queue: {job.get('queue_name') or '—'}",
                f"GPUs: {job.get('gpu_count', '—')}",
            ]
        # The node list may wrap over several rows; the window resizes so the
        # description below stays visible instead of being erased.
        lines.extend(wrap_text(f"Nodes: {nodes_text}", content_width)[:MAX_NODE_LINES])
        if not getattr(cfg, "use_gateway", False):
            lines.extend(
                wrap_text(f"Description: {job_description}", content_width)[:2]
            )
        return lines

    kitten = [
        r"       |\      _,,,---,,_",
        r"ZZZzz  /,`.-'`'    -.  ;-;;,_",
        r"      |,4-  ) )-,_. ,\ (  `'-'",
        r"     '---''(_/--'  `-'\_)",
    ]
    kitten_width = max(len(line) for line in kitten)
    kitten_col = menu_width - kitten_width - 5
    show_kitten = kitten_col >= 28

    wrapped_name = wrap_text(job_name, menu_width - 4)
    name_lines = wrapped_name[:2]
    selected_option_idx = 0

    def curr_option():
        return options[selected_option_idx]

    def notify_result(action, result):
        if not isinstance(result, dict):
            show_notification(stdscr, f"{action} failed: invalid API response")
            return
        error = result.get("error_message") or result.get("detail")
        if error or result.get("status_code"):
            show_notification(stdscr, f"{action} failed: {error or 'API error'}")
        else:
            show_notification(stdscr, f"{action} requested")

    menu_win = None
    drawn_detail_count = -1  # number of detail rows the current window was built for

    def build_window(detail_count):
        """(Re)create the menu window sized to fit ``detail_count`` detail rows."""
        header_lines = 1 + len(name_lines) + detail_count
        menu_height = min(height, header_lines + len(options) + 3)
        menu_y = (height - menu_height) // 2
        menu_x = (width - menu_width) // 2
        win = curses.newwin(menu_height, menu_width, menu_y, menu_x)
        win.keypad(True)
        win.timeout(200)  # Refresh nodes line while the background fetch runs
        win.box()
        win.addstr(1, 2, "Job details", curses.color_pair(PAIR_HEADER) | curses.A_BOLD)
        line = 2
        for text in name_lines:
            win.addstr(line, 2, text, curses.color_pair(PAIR_NORMAL) | curses.A_BOLD)
            line += 1
        if show_kitten:
            kitten_row = menu_height - 1 - len(kitten)
            for idx, art in enumerate(kitten):
                win.addstr(kitten_row + idx, kitten_col, art, curses.color_pair(PAIR_NORMAL))
        return win, menu_height

    while True:
        details = build_details(current_nodes_text())
        # Clamp to what the terminal can show, keeping options + borders visible.
        max_detail_rows = max(1, height - len(name_lines) - len(options) - 4)
        detail_count = min(len(details), max_detail_rows)

        if menu_win is None or detail_count != drawn_detail_count:
            if menu_win is not None:
                # A growing window (the usual case once nodes resolve) fully
                # covers the old footprint, so just drop it and redraw on top.
                del menu_win
            menu_win, menu_height = build_window(detail_count)
            drawn_detail_count = detail_count

        details_start = 2 + len(name_lines)
        options_row = menu_height - 1 - len(options)

        # Draw options
        for i in range(len(options)):
            color = (
                curses.color_pair(PAIR_SELECTED)
                if i == selected_option_idx
                else curses.color_pair(PAIR_NORMAL)
            )
            color = color | curses.A_BOLD
            menu_win.addstr(options_row + i, 2, f"{i + 1}. {options[i]}", color)

        # Draw detail rows
        for row in range(detail_count):
            text = details[row] if row < len(details) else ""
            menu_win.addstr(
                details_start + row, 2,
                text[:content_width].ljust(content_width),
                curses.color_pair(PAIR_NORMAL),
            )
        menu_win.refresh()

        key = menu_win.getch()

        if key == -1:  # timeout tick — just redraw
            continue
        activated = None
        if key == curses.KEY_UP and selected_option_idx > 0:
            selected_option_idx -= 1
        elif key == curses.KEY_DOWN and selected_option_idx < len(options) - 1:
            selected_option_idx += 1
        elif key == curses.KEY_MOUSE:
            event = mouse_event()
            direction = wheel_direction(event)
            if direction < 0 and selected_option_idx > 0:
                selected_option_idx -= 1
            elif direction > 0 and selected_option_idx < len(options) - 1:
                selected_option_idx += 1
            elif direction == 0 and event is not None and is_left_click(event[2]):
                coords = window_coords(menu_win, event[0], event[1])
                if coords is not None:
                    wy, wx = coords
                    option_idx = wy - options_row
                    if 0 < wx < menu_width - 1 and 0 <= option_idx < len(options):
                        selected_option_idx = option_idx
                        activated = option_idx
        elif key == ord("\n") or key == curses.KEY_ENTER:
            activated = selected_option_idx
        elif key == KEY_ESC:
            break
        elif key in [ord(str(i)) for i in range(1, 7)]:
            selected_option_idx = int(chr(key)) - 1

        if activated is not None:
            if curr_option() == "Restart Job":
                menu_win.clear()
                del menu_win
                if show_confirmation_dialog(
                    stdscr,
                    job_name,
                    title="Confirm Restart Job",
                    prompt="Restart job (creates a new job with same params):",
                ):
                    result = restart_job(
                        job_name,
                        cfg.workspace_api_key,
                        cfg.workspace_id,
                    )
                    notify_result("Restart", result)
                return
            elif curr_option() == "Stop Job":
                menu_win.clear()
                del menu_win
                if show_confirmation_dialog(stdscr, job_name):
                    result = delete_job(
                        job_name,
                        cfg.region,
                        cfg.workspace_api_key,
                        cfg.workspace_id,
                    )
                    notify_result("Stop", result)
                return
            elif curr_option() == "Show logs":
                menu_win.clear()
                del menu_win
                show_logs_screen(stdscr, job_name)
                return
            elif curr_option() == "Show NFS logs":
                menu_win.clear()
                del menu_win
                show_logs_screen(stdscr, job_name, search_nfs=True)
                return
            elif curr_option() == "SSH rank 0":
                error = None
                curses.def_prog_mode()
                curses.endwin()
                try:
                    subprocess.run(
                        ssh_command(job_name, cfg.ssh_dir, cfg.workspace_ns),
                        check=False,
                    )
                except OSError as exc:
                    error = str(exc)
                finally:
                    curses.reset_prog_mode()
                    curses.curs_set(0)
                    stdscr.refresh()
                if error:
                    show_notification(stdscr, f"SSH failed: {error}")
            elif curr_option() == "Close":
                break

    menu_win.clear()
    del menu_win
