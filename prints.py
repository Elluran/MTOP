import re
from tabulate import tabulate
import textwrap


def parse_duration(duration_str):
    """
    Converts duration string like '90061s' to '01:01:01' (dd:hh:mm).
    """
    match = re.match(r"(\d+)s", duration_str)
    if not match:
        return "00:00:00"
    total_seconds = int(match.group(1))
    days = total_seconds // 86400
    hours = (total_seconds % 86400) // 3600
    minutes = (total_seconds % 3600) // 60
    return f"{days:02}:{hours:02}:{minutes:02}"


def print_jobs_table(jobs, wrap_width=30):
    """
    Print a formatted table of job details with wrapped text and formatted durations.

    Args:
        jobs (list): List of job dictionaries.
        wrap_width (int): Character width to wrap long fields.
    """
    if not jobs:
        print("No jobs to display.")
        return

    table_data = []
    for job in jobs:
        job_name = textwrap.fill(job.get("job_name", ""), width=wrap_width)
        job_desc = textwrap.fill(job.get("job_desc", ""), width=wrap_width)
        status = job.get("status", "")
        instance_type = job.get("instance_type", "")
        created_dt = job.get("created_dt", "")
        gpu_count = job.get("gpu_count", "")
        raw_duration = job.get("duration", "")
        formatted_duration = parse_duration(raw_duration)

        table_data.append([
            job_name,
            status,
            instance_type,
            job_desc,
            created_dt,
            gpu_count,
            formatted_duration
        ])

    headers = ["Job Name", "Status", "Instance Type", "Description", "Created", "GPUs", "Duration"]

    print(tabulate(table_data, headers=headers, tablefmt="fancy_grid"))


def print_gpu_usage_bar(status_data, bar_length=100):
    """
    Print total and free GPU count and a visual ASCII bar of usage.

    Args:
        status_data (dict): Response from get_allocation_status().
        bar_length (int): Number of characters to use for the bar.
    """
    if "gpu" not in status_data:
        print("No GPU data found.")
        return

    total = int(status_data["gpu"].get("all", 0))
    available = int(status_data["gpu"].get("available", 0))
    used = total - available

    # print(f"GPUs: Total = {total}, Free = {available}, Used = {used}")

    if total == 0:
        print("No GPU capacity reported.")
        return

    # Normalize bar to fit into `bar_length` characters
    used_blocks = round((used / total) * bar_length)
    free_blocks = bar_length - used_blocks

    bar = "█" * used_blocks + "░" * free_blocks
    print(f"|{bar}| {used}/{total}")