import glob


def get_logs(job_name):
    return sorted(glob.glob(f"/home/jovyan/.mlspace-logs/{job_name}/*/*/*"))
