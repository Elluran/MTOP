import glob


def get_logs(job_name):
    try:
        log_files = sorted(glob.glob(f"/home/jovyan/.mlspace-logs/{job_name}/*/*/*"))
        return log_files
    except:
        return []
