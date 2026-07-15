import curses
import logging
from datetime import datetime, timedelta, timezone

from mtop.text_utils import wrap_text, wrap_instance_type

UTC_PLUS_3 = timezone(timedelta(hours=3))


def format_created_dt(value: str) -> str:
    if not value:
        return value
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.astimezone(UTC_PLUS_3).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return value


def get_status_color(status, is_selected, default):
    if is_selected:
        return curses.color_pair(1)

    if status == "Running":
        return curses.color_pair(7)
    elif status == "Completed":
        return curses.color_pair(4)
    elif status == "Pending":
        return curses.color_pair(3)
    elif status == "Starting":
        return curses.color_pair(6)
    elif status == "Failed" or status == "Terminated":
        return curses.color_pair(5)
    elif status == "Stopped":
        return curses.color_pair(2) | curses.A_DIM
    else:
        return default


def priority_symbol(priority_class: str) -> str:
    priority = (priority_class or "medium").lower()
    if priority in ("high",):
        return "H"
    if priority in ("low", "shared-low"):
        return "L"
    return "M"


def get_priority_color(symbol, is_selected, default):
    if is_selected:
        return curses.color_pair(1)
    if symbol == "H":
        return curses.color_pair(5)
    if symbol == "L":
        return curses.color_pair(3)
    return curses.color_pair(4)


MIN_TABLE_HEIGHT = 4


def table_fits(width, height, headers, col_widths):
    total_width = sum(col_widths[header] for header in headers) + len(headers) - 1
    return total_width <= width and height >= MIN_TABLE_HEIGHT


def draw_terminal_too_small(stdscr):
    stdscr.erase()
    height, width = stdscr.getmaxyx()
    lines = [
        "Terminal too small to display job table.",
        "Please resize to a wider terminal window.",
    ]
    if width > 20 and height > len(lines) + 1:
        lines.append(f"(current size: {width}x{height})")

    try:
        for i, line in enumerate(lines):
            if i >= height:
                break
            stdscr.addstr(i, 0, line[: max(0, width - 1)], curses.color_pair(5))
    except curses.error:
        pass


def clear_row(stdscr, row, width, attr=0):
    height, max_width = stdscr.getmaxyx()
    if row >= height:
        return
    safe_width = max(0, min(width, max_width))
    if safe_width == 0:
        return
    try:
        stdscr.addstr(row, 0, " " * safe_width, attr)
    except curses.error:
        pass


def draw_separator_line(stdscr, start_row, available_width):
    height, width = stdscr.getmaxyx()
    if start_row >= height:
        raise curses.error
    clear_row(stdscr, start_row, available_width)
    safe_width = max(0, min(available_width, width))
    if safe_width == 0:
        return
    stdscr.addstr(start_row, 0, "─" * safe_width)


def draw_header(stdscr, headers, start_row, col_widths, available_width):
    height, _ = stdscr.getmaxyx()
    if start_row + 2 >= height:
        raise curses.error

    draw_separator_line(stdscr, start_row, available_width)
    start_row += 1
    clear_row(stdscr, start_row, available_width)

    x = 0
    for header in headers:
        col_width = col_widths[header]
        if x + col_width > available_width:
            raise curses.error
        text = header[:col_width]
        stdscr.addstr(
            start_row, x, text, curses.color_pair(3) | curses.A_BOLD
        )
        x += col_width + 1

    draw_separator_line(stdscr, start_row + 1, available_width)
    return start_row


def format_gpu_util(util, pending=False):
    if pending:
        return ".."
    if util is None:
        return "?"
    if util >= 100:
        return "100%"
    return f"{util:.0f}%"


def seconds_to_dhm(time_str):
    """
    Convert a time string in seconds format (e.g., "1234s") to "dd:hh:mm" format.

    Args:
        time_str: String in format "1234s" or integer representing seconds

    Returns:
        String in format "dd:hh:mm"
    """
    # Extract the numeric value
    if isinstance(time_str, str):
        seconds = int(time_str.rstrip("s"))
    else:
        seconds = int(time_str)

    # Calculate days, hours, and minutes
    days = seconds // 86400  # 86400 seconds in a day
    remaining = seconds % 86400

    hours = remaining // 3600  # 3600 seconds in an hour
    remaining = remaining % 3600

    minutes = remaining // 60

    # Format as dd:hh:mm with zero padding
    return f"{days:02d}:{hours:02d}:{minutes:02d}"


def draw_job_list(stdscr, jobs_data, selected_job, bottommost_job, scroll_offset):
    """Draw the list of jobs."""
    height, width = stdscr.getmaxyx()
    current_row = 0

    # Column headers
    headers = [
        "Job Name",
        "Status",
        "P",
        "Description",
        "Created",
        "GPUs",
        "Utlz",
        "Instance Type",
        "Duration",
    ]

    header_to_data_key = {
        "Job Name": "job_name",
        "Status": "status",
        "P": "priority_class",
        "Description": "job_desc",
        "Created": "created_dt",
        "GPUs": "gpu_count",
        "Utlz": "gpu_util",
        "Instance Type": "instance_type",
        "Duration": "duration",
    }

    available_width = width
    separators = len(headers) - 1  # Space between columns
    usable_width = available_width - separators

    # Fixed widths for columns that must not wrap (calculated from sample data)
    fixed_widths = {
        "Status": 10,  # Status - "Running" fits in 8
        "P": 2,
        "Instance Type": 28,  # Instance Type - "a100plus.8gpu.80vG.96C.1456G" needs ~30
        "Created": 19,  # Created - "2025-07-19 13:55:59" (UTC+3) needs 19
        "GPUs": 4,  # GPUs - max expected is 4 chars
        "Utlz": 4,  # GPU utilization % over the last hour
        "Duration": 8,  # Duration - "00:03:42" needs 8, could be longer for days
    }

    # Calculate remaining width for Job Name and Description
    fixed_total = sum(fixed_widths.values())
    remaining_width = usable_width - fixed_total

    if remaining_width < 25:
        fixed_widths["Instance Type"] = 7
        fixed_total = sum(fixed_widths.values())
        remaining_width = usable_width - fixed_total
    elif remaining_width < 100:
        fixed_widths["Instance Type"] = 14
        fixed_total = sum(fixed_widths.values())
        remaining_width = usable_width - fixed_total

    # Distribute remaining width between Job Name and Description
    job_name_width = min(max(20, remaining_width * 55 // 100), 47)
    description_width = max(12, remaining_width - job_name_width)

    col_widths = dict(**fixed_widths)
    col_widths["Job Name"] = job_name_width
    col_widths["Description"] = description_width

    if not table_fits(available_width, height, headers, col_widths):
        draw_terminal_too_small(stdscr)
        return

    try:
        current_row = draw_header(
            stdscr, headers, current_row, col_widths, available_width
        )
    except curses.error:
        draw_terminal_too_small(stdscr)
        return

    # Calculate how many rows each job might need (for wrapping)

    job_display_data = []
    for job in jobs_data:
        # Handle text wrapping/truncation for each column
        wrapped_columns = []
        max_lines = 1
        for header in headers:
            if header == "P":
                text = priority_symbol(job.get("priority_class", "medium"))
            elif header == "Status":
                text = str(job.get("display_status", job.get("status", "")))
            elif header == "Utlz":
                text = format_gpu_util(
                    job.get("gpu_util"), job.get("gpu_util_pending", False)
                )
            elif header == "Created":
                text = format_created_dt(str(job.get("created_dt", "")))
            else:
                text = str(job[header_to_data_key[header]])
            col_width = col_widths[header]

            if header in ["Job Name", "Description"]:
                wrapped_lines = wrap_text(text, col_width)
            elif header == "Instance Type":
                wrapped_lines = wrap_instance_type(text, col_width)
            elif header == "Duration":
                wrapped_lines = [seconds_to_dhm(text)]
            elif header == "P":
                wrapped_lines = [text.center(col_width)]
            else:
                wrapped_lines = [text]

            wrapped_columns.append(wrapped_lines)
            max_lines = max(max_lines, len(wrapped_lines))

        job_display_data.append((wrapped_columns, max_lines))

    # Draw job data with proper wrapping
    visible_rows = height - current_row - 4  # Leave space for footer
    current_row = current_row + 2

    if len(job_display_data) == 0:
        return

    required_lines = job_display_data[selected_job][1]
    skip_lines = selected_job

    for i in range(selected_job - 1, -1, -1):
        wrapped_columns, max_lines = job_display_data[i]
        if required_lines + max_lines < visible_rows:
            skip_lines = i
            required_lines += max_lines + 1
        else:
            break

    for job_idx in range(len(jobs_data)):
        if job_idx < scroll_offset or job_idx < skip_lines:
            continue
        # if current_row >= height - 2:  # Stop if we run out of space
        #     break

        wrapped_columns, max_lines = job_display_data[job_idx]

        # Check if we have enough space for this job's rows
        lines_left = max(height - current_row, 0)
        wrapped_columns = [col[:lines_left] for col in wrapped_columns]
        max_lines = min(max_lines, lines_left)
        if current_row + max_lines > height - 2:
            break

        # Highlight selected job
        color = (
            curses.color_pair(1) if job_idx == selected_job else curses.color_pair(2)
        )

        # Clear all rows for this job
        for row_offset in range(max_lines):
            if current_row + row_offset < height - 1:
                try:
                    clear_row(
                        stdscr, current_row + row_offset, available_width, color
                    )
                except curses.error:
                    pass

        # logging.info(f"{max_lines=}")
        # Draw wrapped content for each column
        for row_offset in range(max_lines):
            x = 0
            for col_idx, (wrapped_lines, col_width) in enumerate(
                zip(wrapped_columns, col_widths)
            ):
                # logging.info(f"{col_idx=}, {job_idx=}")
                header = headers[col_idx]
                col_width = col_widths[header]

                # logging.info(f"{wrapped_lines=}")

                if row_offset < len(wrapped_lines):
                    text = wrapped_lines[row_offset]
                else:
                    text = ""

                # logging.info(f"{text=}")
                # logging.info(f"{row_offset=}")
                # logging.info("")

                color = (
                    curses.color_pair(1)
                    if job_idx == selected_job
                    else curses.color_pair(2)
                )
                display_text = text.ljust(col_width)[:col_width]

                if headers[col_idx] == "Instance Type":
                    color = (
                        curses.color_pair(1)
                        if job_idx == selected_job
                        else curses.color_pair(2) | curses.A_DIM
                    )
                elif headers[col_idx] in ("GPUs", "Utlz"):
                    display_text = text.rjust(col_width)[:col_width]
                elif headers[col_idx] == "Status":
                    color = get_status_color(
                        text, job_idx == selected_job, default=color
                    )
                elif headers[col_idx] == "P":
                    color = get_priority_color(
                        text.strip(), job_idx == selected_job, default=color
                    )

                if x + len(display_text) > available_width:
                    display_text = display_text[: max(0, available_width - x)]
                try:
                    stdscr.addstr(current_row + row_offset, x, display_text, color)
                except curses.error:
                    logging.info("curses.error 194 job_list.py")
                    pass
                x += col_width + 1

        if max_lines != 0:
            stdscr.addstr(
                current_row + max_lines,
                0,
                "-" * available_width,
                curses.color_pair(2) | curses.A_DIM,
            )
            current_row += max_lines + 1

    # breakpoint()
