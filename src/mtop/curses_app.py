#!/usr/bin/env python3

import curses
import os
import signal
import sys
import time
import logging

from mtop.cloud import allocations
from mtop.cloud.jobs import list_jobs, delete_job, JOB_STATUSES
from .get_nfs_logs import get_logs
from .config import config as cfg
from .text_utils import wrap_text
from mtop.ui.job_list import draw_job_list
from mtop.ui.notifications import show_notification

logging.basicConfig(filename="debug.log", level=logging.INFO)


class JobMonitor:
    def __init__(self, stdscr):
        self.stdscr = stdscr
        self.selected_job = 0
        self.prev_selected = -1
        self.scroll_offset = 0
        self.setup_colors()
        self.setup_signal_handlers()
        self.current_status_idx = 0  # set to All
        self.height, self.width = stdscr.getmaxyx()
        self.jobs_window = curses.newwin(self.height - 8, self.width, 7, 0)

    def resize_jobs_window(self):
        # Clear the screen and redraw everything after resize
        self.stdscr.clear()
        self.jobs_window.resize(self.height - 8, self.width)
        self.jobs_window.mvwin(7, 0)  # Reset window position
        self.draw_main_screen()

    def setup_colors(self):
        """Initialize color pairs for the interface."""
        curses.start_color()
        curses.init_pair(1, curses.COLOR_WHITE, curses.COLOR_BLUE)  # Selected row
        curses.init_pair(2, curses.COLOR_WHITE, curses.COLOR_BLACK)  # Normal text
        curses.init_pair(3, curses.COLOR_YELLOW, curses.COLOR_BLACK)  # Headers
        curses.init_pair(4, curses.COLOR_GREEN, curses.COLOR_BLACK)  # Status
        curses.init_pair(5, curses.COLOR_RED, curses.COLOR_BLACK)  # Error/Warning
        curses.init_pair(6, curses.COLOR_CYAN, curses.COLOR_BLACK)  # Info

    def setup_signal_handlers(self):
        """Setup signal handlers for Ctrl+C."""

        def signal_handler(signum, frame):
            sys.exit(0)

        signal.signal(signal.SIGINT, signal_handler)

    def draw_header(self):
        """Draw the application header."""
        height, width = self.stdscr.getmaxyx()
        header = "MTOP - Press ESC or Ctrl+C to quit, ENTER to select job"
        self.stdscr.addstr(0, 0, header, curses.color_pair(3) | curses.A_BOLD)
        # self.stdscr.addstr(1, 0, "="*min(len(header), width-1), curses.color_pair(3))
        self.stdscr.addstr(1, 0, "─" * width, curses.color_pair(3))

    def draw_footer(self):
        """Draw the footer with GPU total and instructions."""
        height, width = self.stdscr.getmaxyx()
        # total_gpus = sum(job["GPUs"] for job in self.jobs_data)
        status = JOB_STATUSES[self.current_status_idx]
        footer_text = f"[{status}] ↑↓: Navigate | ENTER: Select | ESC/Ctrl+C: Quit"
        self.stdscr.addstr(
            height - 1, 0, footer_text[: width - 2], curses.color_pair(6)
        )

    def draw_gpu_usage(self):
        """Draw a horizontal GPU usage bar."""
        allocation_name = "alloc-sberdevices-symformer-h100-sr008"
        height, width = self.stdscr.getmaxyx()
        bar_width = min(width - 4, 80)  # Max visual width, with padding
        bar_y = 4  # Draw near the top
        # bar_x = (width - bar_width) // 2

        if self.gpu_total == 0:
            text = "Fetching gpus info"
            dots = "." * (int(time.time() * 1.2) % 4)
            self.stdscr.addstr(bar_y, 1, text + dots, curses.color_pair(2))
            return

        # Prevent divide-by-zero
        total_gpu_num = max(1, self.gpu_total)
        used_gpus = min(self.gpu_used, total_gpu_num)

        usage_text = f"{used_gpus} / {total_gpu_num} GPUs Used"

        bar_width = min(
            width - 4 - len(usage_text) - len(allocation_name), 80
        )  # Max visual width, with padding
        used_ratio = used_gpus / total_gpu_num
        used_bar_len = int(bar_width * used_ratio)

        # GPU usage bar characters
        used_char = "█"
        free_char = "░"

        cur_x = 1
        self.stdscr.addstr(bar_y, cur_x, allocation_name, curses.color_pair(2))
        cur_x += len(allocation_name) + 1

        bar_str = used_char * used_bar_len + free_char * (bar_width - used_bar_len)

        # Draw bar
        self.stdscr.addstr(bar_y, cur_x, bar_str[:bar_width], curses.color_pair(4))
        cur_x += len(bar_str[:bar_width]) + 1

        self.stdscr.addstr(bar_y, cur_x, usage_text, curses.color_pair(2))

    def draw_main_screen(self):
        """Draw the main screen with job list."""
        # self.stdscr.clear()
        self.draw_header()
        self.draw_gpu_usage()
        self.jobs_window.erase()
        draw_job_list(
            self.jobs_window,
            self.jobs_data,
            self.selected_job,
            self.prev_selected,
            self.scroll_offset,
        )
        self.draw_footer()

        self.stdscr.noutrefresh()
        self.jobs_window.noutrefresh()
        # self.stdscr.refresh()
        curses.doupdate()
        # self.jobs_window.refresh()

    def show_action_menu(self):
        """Show the action menu for selected job."""
        job = self.jobs_data[self.selected_job]
        job_name = job["job_name"]

        height, width = self.stdscr.getmaxyx()
        menu_width = min(60, width - 4)
        menu_height = 10
        menu_y = (height - menu_height) // 2
        menu_x = (width - menu_width) // 2

        # Create menu window
        menu_win = curses.newwin(menu_height, menu_width, menu_y, menu_x)
        menu_win.keypad(True)  # Enable arrow keys
        menu_win.box()

        # Title
        wrapped_name = wrap_text(job_name, menu_width - 4)
        menu_win.addstr(
            1, 2, "Select action for:", curses.color_pair(3) | curses.A_BOLD
        )
        for i, line in enumerate(wrapped_name[:2]):  # Show max 2 lines
            menu_win.addstr(2 + i, 2, line, curses.color_pair(2) | curses.A_BOLD)

        kitten = r"""
       |\      _,,,---,,_
ZZZzz  /,`.-'`'    -.  ;-;;,_
      |,4-  ) )-,_. ,\ (  `'-'
     '---''(_/--'  `-'\_)
        """

        for idx, s in enumerate(kitten.split("\n")):
            menu_win.addstr(3 + idx, 25, s, curses.color_pair(2))

        # Menu options
        options = ["Show logs", "Show NFS logs", "Stop Job", "Cancel"]
        selected_option = 0

        while True:
            # Draw options
            for i, option in enumerate(options):
                color = (
                    curses.color_pair(1)
                    if i == selected_option
                    else curses.color_pair(2)
                )
                color = color | curses.A_BOLD
                menu_win.addstr(5 + i, 2, f"{i + 1}. {option}", color)

            # menu_win.refresh()

            key = menu_win.getch()

            if key == curses.KEY_UP and selected_option > 0:
                selected_option -= 1
            elif key == curses.KEY_DOWN and selected_option < len(options) - 1:
                selected_option += 1
            elif key == ord("\n") or key == curses.KEY_ENTER:
                if selected_option == 2:  # Stop Job
                    menu_win.clear()
                    del menu_win
                    if self.show_confirmation_dialog(job_name):
                        delete_job(
                            job_name,
                            cfg.region,
                            cfg.workspace_api_key,
                            cfg.workspace_id,
                        )
                        # self.show_notification(f"Job stopped: {truncate_text(job_name, 40)}")
                    return
                elif selected_option == 0:  # Show Logs
                    menu_win.clear()
                    del menu_win
                    self.show_logs_screen(job_name)
                    return
                elif selected_option == 1:  # Show NFS Logs
                    menu_win.clear()
                    del menu_win
                    self.show_logs_screen(job_name, search_nfs=True)
                    return
                else:  # Cancel
                    break
            elif key == 27:  # ESC
                break
            # elif key in [ord('1'), ord('2'), ord('3')]:
            #     selected_option = int(chr(key)) - 1
            #     if key == ord('1'):  # Stop Job
            #         menu_win.clear()
            #         del menu_win
            #         if self.show_confirmation_dialog(job_name):
            #             self.show_notification(f"Job stopped: {truncate_text(job_name, 40)}")
            #         return
            #     elif key == ord('2'):  # Show Logs
            #         menu_win.clear()
            #         del menu_win
            #         self.show_logs_screen(job_name)
            #         return
            #     else:  # Cancel
            #         break

        menu_win.clear()
        del menu_win

    def show_confirmation_dialog(self, job_name: str) -> bool:
        """Show confirmation dialog for stopping a job. Returns True if confirmed."""
        height, width = self.stdscr.getmaxyx()
        dialog_width = min(60, width - 4)
        dialog_height = 10
        dialog_y = (height - dialog_height) // 2
        dialog_x = (width - dialog_width) // 2

        # Create dialog window
        dialog_win = curses.newwin(dialog_height, dialog_width, dialog_y, dialog_x)
        dialog_win.keypad(True)  # Enable arrow keys
        dialog_win.box()

        # Title and message
        dialog_win.addstr(
            1, 2, "Confirm Stop Job", curses.color_pair(5) | curses.A_BOLD
        )

        wrapped_name = wrap_text(job_name, dialog_width - 4)
        dialog_win.addstr(3, 2, "Are you sure you want to stop:", curses.color_pair(2))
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
                    curses.color_pair(1)
                    if i == selected_option
                    else curses.color_pair(2)
                )
                prefix = ">" if i == selected_option else " "
                dialog_win.addstr(7 + i, 2, f"{prefix} {option} ({option[0]})", color)

            # dialog_win.refresh()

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

    def show_logs_screen(self, job_name: str, search_nfs: bool = False):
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
        height, width = self.stdscr.getmaxyx()
        visible_lines = height - 4

        # Enable arrow keys for main screen while in logs mode
        self.stdscr.keypad(True)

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
            self.stdscr.erase()

            max_scroll = max(0, len(wrapped_logs) - visible_lines)
            # Header - use full width
            header = "Job Logs - Use ↑↓ to scroll, PgUp/PgDn for page, Home/End for top/bottom, ESC to close"
            self.stdscr.addstr(
                0, 0, header[: width - 1], curses.color_pair(3) | curses.A_BOLD
            )
            self.stdscr.addstr(1, 0, "─" * (width - 1), curses.color_pair(3))

            # Display logs with proper wrapping
            for i in range(visible_lines):
                line_idx = scroll_pos + i
                if line_idx < len(wrapped_logs):
                    line = wrapped_logs[line_idx]
                    if 2 + i < height - 1:
                        try:
                            self.stdscr.addstr(
                                2 + i, 1, line[: width - 2], curses.color_pair(2)
                            )
                        except curses.error:
                            pass

            # Footer - use full width
            footer = f"Line {scroll_pos + 1}-{min(scroll_pos + visible_lines, len(wrapped_logs))} of {len(wrapped_logs)} (Original: {len(logs_content)} entries) "

            if search_nfs:
                footer += f"Log path: {logs_path}"
            self.stdscr.addstr(height - 1, 1, footer[: width - 2], curses.color_pair(6))

            # self.stdscr.refresh()

            key = self.stdscr.getch()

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
        self.stdscr.erase()

    def run(self):
        """Main application loop."""
        curses.curs_set(0)  # Hide cursor
        self.stdscr.nodelay(True)  # non-blocking input
        self.stdscr.timeout(200)

        while True:
            if JOB_STATUSES[self.current_status_idx] == "ALL":
                status = []
            else:
                status = [JOB_STATUSES[self.current_status_idx]]

            self.jobs_data = list_jobs(
                api_key=cfg.workspace_api_key,
                workspace_id=cfg.workspace_id,
                region=cfg.region,
                status=status,
            )["jobs"]

            alloc_status = allocations.get_allocation_status()
            if alloc_status:
                gpu = alloc_status["gpu"]
                self.gpu_total = int(gpu["all"])
                self.gpu_used = int(gpu["current"])
            else:
                self.gpu_total = 0
                self.gpu_used = 0

            self.draw_main_screen()

            key = self.stdscr.getch()

            if key == 27:
                break  # It was a real ESC press
            elif key == 3:  # Ctrl+C
                break
            elif key == curses.KEY_UP and self.selected_job > 0:
                self.prev_selected = self.selected_job
                self.selected_job -= 1
            elif key == curses.KEY_DOWN and self.selected_job < len(self.jobs_data) - 1:
                self.prev_selected = self.selected_job
                self.selected_job += 1
            elif key == ord("\n") or key == curses.KEY_ENTER:
                self.show_action_menu()
            elif key == ord("\t"):
                self.current_status_idx = (self.current_status_idx + 1) % len(
                    JOB_STATUSES
                )
            elif key == curses.KEY_BTAB:
                self.current_status_idx = self.current_status_idx - 1
                if self.current_status_idx < 0:
                    self.current_status_idx = len(JOB_STATUSES) - 1
            elif key == curses.KEY_RESIZE:
                self.height, self.width = self.stdscr.getmaxyx()
                self.resize_jobs_window()
                # Force a full redraw after resize
                self.draw_main_screen()
                curses.doupdate()


def main(stdscr):
    """Main function to run the job monitor."""
    app = JobMonitor(stdscr)
    app.run()


def main_wrapper():
    try:
        os.environ.setdefault("ESCDELAY", "25")
        curses.wrapper(main)
    except KeyboardInterrupt:
        print("\nExiting...")
        sys.exit(0)


if __name__ == "__main__":
    main_wrapper()
