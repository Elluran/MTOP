#!/usr/bin/env python3

import curses
import os
import signal
import sys
import textwrap
import time
from typing import List
import logging

from cloud import allocations
from cloud.jobs import list_jobs, delete_job
from get_nfs_logs import get_logs
from config import config as cfg

logging.basicConfig(filename="debug.log", level=logging.INFO)

jobs_data = [
    {
        "Job Name": "lm-mpi-job-8d478809-77d0-48df-8018-a9a8d5e8f90f",
        "Status": "Running",
        "Instance Type": "a100plus.8gpu.80vG.96C.1456G",
        "Description": "ysshakhvalieva | OBM | reasoning gigar-38B-dpo-ace_math_triplets_shuffle-beta_05 175ba",
        "Created": "2025-07-19T10:55:59Z",
        "GPUs": 8,
        "Duration": "00:03:42",
    },
    {
        "Job Name": "lm-mpi-job-919abf5b-83c6-4802-8cb6-e23289c4ab61",
        "Status": "Running",
        "Instance Type": "a100plus.8gpu.80vG.96C.1456G",
        "Description": "ysshakhvalieva | OBM | reasoning gigar-38B-dpo-ace_math_triplets_shuffle-beta_05 50ba",
        "Created": "2025-07-19T10:53:59Z",
        "GPUs": 8,
        "Duration": "00:03:54",
    },
    {
        "Job Name": "lm-mpi-job-5b10169f-622c-48b7-8f47-77bb1c277256",
        "Status": "Running",
        "Instance Type": "a100plus.8gpu.80vG.96C.1456G",
        "Description": "titovdyu | wmcore inference",
        "Created": "2025-07-17T07:38:50Z",
        "GPUs": 8,
        "Duration": "02:07:07",
    },
    {
        "Job Name": "lm-mpi-job-0ac41be6-3e15-40c9-a3d6-3cbdab6b1ba2",
        "Status": "Running",
        "Instance Type": "a100plus.8gpu.80vG.96C.1456G",
        "Description": "iafedorova | OBM | Giga2RPRO-38b-131k-v28_2-v3_dpo_masked_stem_triplets_w_cycles_shuffle_250",
        "Created": "2025-07-11T13:18:03Z",
        "GPUs": 8,
        "Duration": "08:01:30",
    },
    {
        "Job Name": "lm-mpi-job-cc1b888b-364e-4795-b876-df85ac09d13f",
        "Status": "Running",
        "Instance Type": "a100plus.8gpu.80vG.96C.1456G",
        "Description": "TEST",
        "Created": "2025-07-11T13:18:03Z",
        "GPUs": 8,
        "Duration": "08:01:30",
    },
    {
        "Job Name": "lm-mpi-job-cc1b888b-364e-4795-b876-df85ac09d13f",
        "Status": "Running",
        "Instance Type": "a100plus.8gpu.80vG.96C.1456G",
        "Description": "TEST",
        "Created": "2025-07-11T13:18:03Z",
        "GPUs": 8,
        "Duration": "08:01:30",
    },
] * 4


class JobMonitor:
    def __init__(self, stdscr):
        self.stdscr = stdscr
        self.selected_job = 0
        self.scroll_offset = 0
        self.setup_colors()
        self.setup_signal_handlers()
        self.show_inactive_jobs = False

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

    def wrap_text(self, text: str, width: int) -> List[str]:
        """Wrap text using textwrap module."""
        if not text:
            return [""]
        return textwrap.wrap(
            text, width=width, break_long_words=True, break_on_hyphens=True
        )

    def truncate_text(self, text: str, width: int) -> str:
        """Truncate text to fit within width, adding ellipsis if needed."""
        if len(text) <= width:
            return text
        return text[: width - 3] + "..."

    def draw_header(self):
        """Draw the application header."""
        height, width = self.stdscr.getmaxyx()
        header = " Job Monitor - Press ESC or Ctrl+C to quit, ENTER to select job"
        self.stdscr.addstr(
            0, 0, header[: width - 1], curses.color_pair(3) | curses.A_BOLD
        )
        # self.stdscr.addstr(1, 0, "="*min(len(header), width-1), curses.color_pair(3))
        self.stdscr.addstr(1, 0, " " + "─" * (width - 2), curses.color_pair(3))

    def draw_job_list(self):
        """Draw the list of jobs."""
        height, width = self.stdscr.getmaxyx()
        start_row = 7

        # Column headers
        headers = [
            "Job Name",
            "Status",
            "Description",
            "Created",
            "GPUs",
            "Instance Type",
            "Duration",
        ]

        header_to_data_key = {
            "Job Name": "job_name",
            "Status": "status",
            "Description": "job_desc",
            "Created": "created_dt",
            "GPUs": "gpu_count",
            "Instance Type": "instance_type",
            "Duration": "duration",
        }

        # Calculate column widths to fit full width
        available_width = width - 3  # Leave 1 char margin on each side
        separators = len(headers) - 1  # Space between columns
        usable_width = available_width - separators

        # Fixed widths for columns that must not wrap (calculated from sample data)
        fixed_widths = {
            "Status": 9,  # Status - "Running" fits in 8
            "Instance Type": 28,  # Instance Type - "a100plus.8gpu.80vG.96C.1456G" needs ~30
            "Created": 19,  # Created - "2025-07-19T10:55:59Z" needs 19
            "GPUs": 4,  # GPUs - max expected is 4 chars
            "Duration": 8,  # Duration - "00:03:42" needs 8, could be longer for days
        }

        # Calculate remaining width for Job Name and Description
        fixed_total = sum(fixed_widths.values())
        remaining_width = usable_width - fixed_total

        # Distribute remaining width between Job Name (index 0) and Description (index 3)
        # Give more space to Job Name since it's typically longer
        job_name_width = min(max(20, remaining_width * 50 // 100), 47)
        description_width = max(
            15, remaining_width - job_name_width
        )  # Rest to description

        col_widths = dict(**fixed_widths)
        col_widths["Job Name"] = job_name_width
        col_widths["Description"] = description_width

        # Draw separator line
        self.stdscr.addstr(start_row, 1, "─" * available_width)

        start_row += 1

        # Draw headers
        x = 1
        for header in headers:
            col_width = col_widths[header]
            self.stdscr.addstr(
                start_row, x, header[:col_width], curses.color_pair(3) | curses.A_BOLD
            )
            x += col_width + 1

        # Draw separator line
        self.stdscr.addstr(start_row + 1, 1, "─" * available_width)

        # Calculate how many rows each job might need (for wrapping)

        job_display_data = []
        for job in self.jobs_data:
            # Handle text wrapping/truncation for each column
            wrapped_columns = []
            max_lines = 1
            for header in headers:
                text = str(job[header_to_data_key[header]])
                col_width = col_widths[header]

                if header in ["Job Name", "Description"]:
                    wrapped_lines = self.wrap_text(text, col_width)
                else:
                    wrapped_lines = [text]

                wrapped_columns.append(wrapped_lines)
                max_lines = max(max_lines, len(wrapped_lines))

            job_display_data.append((wrapped_columns, max_lines))

        # Draw job data with proper wrapping
        visible_rows = height - start_row - 4  # Leave space for footer
        current_row = start_row + 2

        required_lines = job_display_data[self.selected_job][1]
        skip_lines = self.selected_job

        for i in range(self.selected_job - 1, -1, -1):
            wrapped_columns, max_lines = job_display_data[i]
            if required_lines + max_lines + 10 < visible_rows:
                skip_lines = i
                required_lines += max_lines
            else:
                break

        for i in range(len(self.jobs_data)):
            if i < self.scroll_offset or i < skip_lines:
                continue
            if current_row >= height - 2:  # Stop if we run out of space
                break

            wrapped_columns, max_lines = job_display_data[i]

            # Check if we have enough space for this job's rows
            lines_left = height - 2 - current_row
            wrapped_columns = wrapped_columns[:lines_left]
            max_lines = min(max_lines, lines_left)
            if current_row + max_lines > height - 2:
                break

            # Highlight selected job
            color = (
                curses.color_pair(1) if i == self.selected_job else curses.color_pair(2)
            )

            # Clear all rows for this job
            for row_offset in range(max_lines):
                if current_row + row_offset < height - 1:
                    try:
                        self.stdscr.addstr(
                            current_row + row_offset, 1, " " * (width - 2), color
                        )
                    except curses.error:
                        pass

            # Draw wrapped content for each column
            for row_offset in range(max_lines):
                x = 1
                for col_idx, (wrapped_lines, col_width) in enumerate(
                    zip(wrapped_columns, col_widths)
                ):
                    header = headers[col_idx]
                    col_width = col_widths[header]

                    if row_offset < len(wrapped_lines):
                        text = wrapped_lines[row_offset]
                    else:
                        text = ""

                    color = (
                        curses.color_pair(1)
                        if i == self.selected_job
                        else curses.color_pair(2)
                    )
                    display_text = text.ljust(col_width)[:col_width]

                    if headers[col_idx] == "Instance Type":
                        color = (
                            curses.color_pair(1)
                            if i == self.selected_job
                            else curses.color_pair(2) | curses.A_DIM
                        )
                    elif headers[col_idx] == "GPUs":
                        display_text = text.rjust(col_width)[:col_width]
                    elif headers[col_idx] == "Status":
                        if text == "Running":
                            color = (
                                curses.color_pair(1)
                                if i == self.selected_job
                                else curses.color_pair(4)
                            )
                        elif text == "Failed":
                            color = (
                                curses.color_pair(1)
                                if i == self.selected_job
                                else curses.color_pair(5)
                            )
                        elif text == "Stopped":
                            color = (
                                curses.color_pair(1)
                                if i == self.selected_job
                                else curses.color_pair(2) | curses.A_DIM
                            )

                    if (
                        current_row + row_offset < height - 1
                        and x + len(display_text) < width - 1
                    ):
                        try:
                            self.stdscr.addstr(
                                current_row + row_offset, x, display_text, color
                            )
                        except curses.error:
                            pass
                    x += col_width + 1

            self.stdscr.addstr(
                current_row + max_lines,
                1,
                "-" * available_width,
                curses.color_pair(2) | curses.A_DIM,
            )
            current_row += max_lines + 1

    def draw_footer(self):
        """Draw the footer with GPU total and instructions."""
        height, width = self.stdscr.getmaxyx()
        total_gpus = sum(job["GPUs"] for job in self.jobs_data)
        footer_text = f"Total GPUs: {total_gpus} | ↑↓: Navigate | ENTER: Select | ESC/Ctrl+C: Quit"
        self.stdscr.addstr(
            height - 2, 1, footer_text[: width - 2], curses.color_pair(6)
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
        self.stdscr.erase()
        self.draw_header()
        self.draw_gpu_usage()
        self.draw_job_list()
        # self.draw_footer()
        self.stdscr.refresh()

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
        wrapped_name = self.wrap_text(job_name, menu_width - 4)
        menu_win.addstr(
            1, 2, "Select action for:", curses.color_pair(3) | curses.A_BOLD
        )
        for i, line in enumerate(wrapped_name[:2]):  # Show max 2 lines
            menu_win.addstr(2 + i, 2, line, curses.color_pair(2) | curses.A_BOLD)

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

            menu_win.refresh()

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
                        # self.show_notification(f"Job stopped: {self.truncate_text(job_name, 40)}")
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
            #             self.show_notification(f"Job stopped: {self.truncate_text(job_name, 40)}")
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

        wrapped_name = self.wrap_text(job_name, dialog_width - 4)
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
                    wrapped_lines = self.wrap_text(line, width - 2)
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

            footer += f"Log path: {logs_path}"
            self.stdscr.addstr(height - 1, 1, footer[: width - 2], curses.color_pair(6))

            self.stdscr.refresh()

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

    def show_notification(self, message: str):
        """Show a notification message."""
        height, width = self.stdscr.getmaxyx()
        msg_width = min(len(message) + 4, width - 4)
        msg_height = 5
        msg_y = (height - msg_height) // 2
        msg_x = (width - msg_width) // 2

        # Create notification window
        msg_win = curses.newwin(msg_height, msg_width, msg_y, msg_x)
        msg_win.box()

        msg_win.addstr(1, 2, "Notification", curses.color_pair(4) | curses.A_BOLD)
        wrapped_msg = self.wrap_text(message, msg_width - 4)
        for i, line in enumerate(wrapped_msg[:2]):
            msg_win.addstr(2 + i, 2, line, curses.color_pair(2))

        msg_win.addstr(msg_height - 2, 2, "Press any key...", curses.color_pair(6))
        msg_win.refresh()

        msg_win.getch()
        msg_win.clear()
        del msg_win

    def run(self):
        """Main application loop."""
        curses.curs_set(0)  # Hide cursor
        self.stdscr.nodelay(True)  # non-blocking input
        self.stdscr.timeout(200)

        while True:
            if self.show_inactive_jobs:
                status = []
            else:
                status = ["Running", "Pending", "Completing"]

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
                self.selected_job -= 1
            elif key == curses.KEY_DOWN and self.selected_job < len(self.jobs_data) - 1:
                self.selected_job += 1
            elif key == ord("\n") or key == curses.KEY_ENTER:
                self.show_action_menu()
            elif key == ord("\t"):
                self.show_inactive_jobs = not self.show_inactive_jobs


def main(stdscr):
    """Main function to run the job monitor."""
    app = JobMonitor(stdscr)
    app.run()


if __name__ == "__main__":
    try:
        os.environ.setdefault("ESCDELAY", "25")
        curses.wrapper(main)
    except KeyboardInterrupt:
        print("\nExiting...")
        sys.exit(0)
