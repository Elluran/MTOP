import curses
import subprocess
from mtop.text_utils import wrap_text
from mtop.cloud.jobs import delete_job, get_job_nodes, restart_job
from mtop.config import config as cfg
from mtop.ui.logs_screen import show_logs_screen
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
        curses.color_pair(5) | curses.A_BOLD,
    )

    wrapped_name = wrap_text(job_name, dialog_width - 4)
    dialog_win.addstr(3, 2, prompt[: dialog_width - 4], curses.color_pair(2))
    for i, line in enumerate(wrapped_name[:2]):
        dialog_win.addstr(4 + i, 2, line, curses.color_pair(2))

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
                curses.color_pair(1) if i == selected_option else curses.color_pair(2)
            )
            prefix = ">" if i == selected_option else " "
            dialog_win.addstr(7 + i, 2, f"{prefix} {option} ({option[0]})", color)

        dialog_win.refresh()

        key = dialog_win.getch()

        if key == curses.KEY_UP and selected_option > 0:
            selected_option -= 1
        elif key == curses.KEY_DOWN and selected_option < len(options) - 1:
            selected_option += 1
        elif key == ord("\n") or key == curses.KEY_ENTER:
            result = selected_option == 0  # True if "Yes" selected
            dialog_win.clear()
            del dialog_win
            return result
        elif key in [ord("y"), ord("Y")]:
            dialog_win.clear()
            del dialog_win
            return True
        elif key in [ord("n"), ord("N"), 27]:  # N, n, or ESC
            dialog_win.clear()
            del dialog_win
            return False


def show_action_menu(jobs_data, selected_job, stdscr):
    """Show the action menu for selected job."""
    if not jobs_data or not 0 <= selected_job < len(jobs_data):
        return
    job = jobs_data[selected_job]
    job_name = job.get("job_name") or "—"
    job_description = job.get("job_desc") or "—"
    try:
        node_names = get_job_nodes(
            job_name,
            cfg.workspace_api_key,
            cfg.workspace_id,
        )
        nodes_text = ", ".join(node_names) if node_names else "not assigned"
    except Exception:
        nodes_text = "unavailable"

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
    details = [
        f"Status: {job.get('display_status', job.get('status', '—'))}",
        f"Priority: {job.get('priority_class') or '?'}",
        f"Queue: {job.get('queue_name') or '—'}",
        f"GPUs: {job.get('gpu_count', '—')}",
    ]
    details.extend(wrap_text(f"Nodes: {nodes_text}", content_width)[:2])
    details.extend(wrap_text(f"Description: {job_description}", content_width)[:2])
    details = details[: max(1, height - len(options) - 8)]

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
    header_lines = 1 + len(name_lines) + len(details)
    menu_height = min(height, header_lines + len(options) + 3)
    menu_y = (height - menu_height) // 2
    menu_x = (width - menu_width) // 2

    menu_win = curses.newwin(menu_height, menu_width, menu_y, menu_x)
    menu_win.keypad(True)
    menu_win.box()

    menu_win.addstr(1, 2, "Job details", curses.color_pair(3) | curses.A_BOLD)
    current_line = 2
    for line in name_lines:
        menu_win.addstr(current_line, 2, line, curses.color_pair(2) | curses.A_BOLD)
        current_line += 1
    for line in details:
        menu_win.addstr(current_line, 2, line[:content_width], curses.color_pair(2))
        current_line += 1
    current_line += 1
    if show_kitten:
        kitten_row = menu_height - 1 - len(kitten)
        for idx, line in enumerate(kitten):
            menu_win.addstr(kitten_row + idx, kitten_col, line, curses.color_pair(2))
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

    while True:
        # Draw options
        for i in range(len(options)):
            color = (
                curses.color_pair(1)
                if i == selected_option_idx
                else curses.color_pair(2)
            )
            color = color | curses.A_BOLD
            menu_win.addstr(current_line + i, 2, f"{i + 1}. {options[i]}", color)

        menu_win.refresh()

        key = menu_win.getch()

        if key == curses.KEY_UP and selected_option_idx > 0:
            selected_option_idx -= 1
        elif key == curses.KEY_DOWN and selected_option_idx < len(options) - 1:
            selected_option_idx += 1
        elif key == ord("\n") or key == curses.KEY_ENTER:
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
                        [
                            "mlspace",
                            "ssh",
                            "by-rank",
                            "--rank",
                            "0",
                            job_name,
                        ],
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
        elif key == 27:  # ESC
            break
        elif key in [ord(str(i)) for i in range(1, 7)]:
            selected_option_idx = int(chr(key)) - 1

    menu_win.clear()
    del menu_win
