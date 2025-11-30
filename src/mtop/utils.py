import functools
import threading
import time
from functools import wraps
from typing import Any, Callable


def cooldown(interval=5, skip_waiting_if_none=False):
    def decorator(func):
        cache = {}

        @wraps(func)
        def wrapper(*args, **kwargs):
            key = str((args, tuple(sorted(kwargs.items()))))
            current_time = time.time()
            last_time, cached_value = cache.get(key, (0, None))

            if skip_waiting_if_none and cached_value is None:
                cached_value = func(*args, **kwargs)
                cache[key] = (current_time, cached_value)

            if current_time - last_time >= interval:
                cached_value = func(*args, **kwargs)
                cache[key] = (current_time, cached_value)

            return cached_value

        return wrapper

    return decorator


def cached_background_thread():
    def decorator(func: Callable):
        cache = {"value": None, "updating": False}
        lock = threading.Lock()

        @functools.wraps(func)
        def wrapper(*args, **kwargs) -> Any:
            with lock:
                if not cache["updating"]:
                    cache["updating"] = True

                    def update():
                        try:
                            result = func(*args, **kwargs)
                            with lock:
                                cache["value"] = result
                        finally:
                            with lock:
                                cache["updating"] = False

                    threading.Thread(target=update, daemon=True).start()

                return cache["value"]

        return wrapper

    return decorator
