import curses
import logging
from mtop.get_nfs_logs import get_logs
from mtop.text_utils import wrap_text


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
            f"Logs for: {job_name}",
            "",
            "[Mock log entry 1] Job started successfully",
            "[Mock log entry 2] Loading model parameters...",
            "[Mock log entry 3] GPU memory allocated: 8x80GB",
            "[Mock log entry 4] Training progress: 45%",
            "[Mock log entry 5] Current loss: 0.1234",
            "[Mock log entry 6] Checkpoint saved",
            "[Mock log entry 7] Validation accuracy: 87.3%",
            "[Mock log entry 8] Learning rate adjusted: 0.001 -> 0.0008",
            "[Mock log entry 9] Batch processing completed",
            "[Mock log entry 10] Memory usage: 75%",
            "[Mock log entry 11] Gradient norm: 1.234",
            "[Mock log entry 12] Temperature scaled prediction",
            "[Mock log entry 13] Model checkpoint #5 saved",
            "[Mock log entry 14] Distributed training sync",
            "[Mock log entry 15] Loss convergence detected",
            "[Mock log entry 16] Evaluation metrics computed",
            "[Mock log entry 17] Training step 10000 completed",
            "[Mock log entry 18] Resource utilization optimal",
            "[Mock log entry 19] This is a very long log entry that should wrap properly across multiple lines to demonstrate the text wrapping functionality in the logs screen",
            "[Mock log entry 20] Another example of a long log entry: Model training epoch 50/100 completed with validation accuracy of 92.5% and training loss of 0.0012345",
            "",
            "...",
            "",
            "[Latest] Job running normally",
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
