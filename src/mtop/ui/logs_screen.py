import curses
import logging
from mtop.cloud.logs import get_job_logs
from mtop.get_nfs_logs import get_logs
from mtop.text_utils import wrap_text
from mtop.config import config as cfg


def show_logs_screen(stdscr, job_name: str, search_nfs: bool = False):
    """Show the logs screen for a job."""

    num_of_logs = 1
    logs_idx = 0

    def load_nfs_config(idx):
        logs = get_logs(job_name=job_name)
        if len(logs) == 0:
            return ["No logs were found on NFS for this job"], "None"
        with open(logs[idx], "r") as f:
            logs_content = f.read().splitlines()
        return logs_content, logs[idx]

    if search_nfs:
        logs_content, logs_path = load_nfs_config(0)
        num_of_logs = len(get_logs(job_name=job_name))
    else:
        logs_content = [
            get_job_logs(job_name, cfg.workspace_api_key, cfg.workspace_id, cfg.region)
        ]

    scroll_pos = 0
    height, width = stdscr.getmaxyx()
    visible_lines = height - 4

    # Enable arrow keys for main screen while in logs mode
    stdscr.keypad(True)

    # Pre-process logs to handle wrapping using textwrap

    def wrap_log(logs_content):
        wrapped_logs = []
        logging.info("")
        for line in logs_content:
            logging.info(line)
            if line.strip() == "":
                wrapped_logs.append("")
            else:
                wrapped_lines = wrap_text(line, width - 2)
                wrapped_logs.extend(wrapped_lines)
        return wrapped_logs

    wrapped_logs = wrap_log(logs_content)

    while True:
        stdscr.erase()

        max_scroll = max(0, len(wrapped_logs) - visible_lines)
        # Header - use full width
        header = "Job Logs - Use ↑↓ to scroll, PgUp/PgDn for page, Home/End for top/bottom, ESC to close"
        stdscr.addstr(0, 0, header[: width - 1], curses.color_pair(3) | curses.A_BOLD)
        stdscr.addstr(1, 0, "─" * (width - 1), curses.color_pair(3))

        # Display logs with proper wrapping
        for i in range(visible_lines):
            line_idx = scroll_pos + i
            if line_idx < len(wrapped_logs):
                line = wrapped_logs[line_idx]
                if 2 + i < height - 1:
                    try:
                        stdscr.addstr(2 + i, 1, line[: width - 2], curses.color_pair(2))
                    except curses.error:
                        pass

        # Footer - use full width
        footer = f"Line {scroll_pos + 1}-{min(scroll_pos + visible_lines, len(wrapped_logs))} of {len(wrapped_logs)} (Original: {len(logs_content)} entries) "

        if search_nfs:
            footer += f"Log path: {logs_path}"
        stdscr.addstr(height - 1, 1, footer[: width - 2], curses.color_pair(6))

        # stdscr.refresh()

        key = stdscr.getch()

        if key == 27:  # ESC
            break
        elif key == curses.KEY_UP and scroll_pos > 0:
            scroll_pos -= 1
        elif key == curses.KEY_DOWN and scroll_pos < max_scroll:
            scroll_pos += 1
        elif key == curses.KEY_PPAGE:  # Page Up
            scroll_pos = max(0, scroll_pos - visible_lines)
        elif key == curses.KEY_NPAGE:  # Page Down
            scroll_pos = min(max_scroll, scroll_pos + visible_lines)
        elif key == curses.KEY_HOME:  # Home - go to top
            scroll_pos = 0
        elif key == curses.KEY_END:  # End - go to bottom
            scroll_pos = max_scroll
        elif key == curses.KEY_RIGHT:
            logs_idx = min(num_of_logs - 1, logs_idx + 1)
            logs_content, logs_path = load_nfs_config(logs_idx)
            wrapped_logs = wrap_log(logs_content)
        elif key == curses.KEY_LEFT:
            logs_idx = max(0, logs_idx - 1)
            logs_content, logs_path = load_nfs_config(logs_idx)
            wrapped_logs = wrap_log(logs_content)
    stdscr.erase()
