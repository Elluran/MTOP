import functools
import logging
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
            elif current_time - last_time >= interval:
                cached_value = func(*args, **kwargs)
                cache[key] = (current_time, cached_value)

            return cached_value

        wrapper.reset_cache = cache.clear
        return wrapper

    return decorator


def reset_cached(func):
    """Clear caches on a (possibly multiply-decorated) function.

    Walks the ``__wrapped__`` chain left by ``functools.wraps`` and invokes
    any ``reset_cache`` hook attached by the caching decorators, so a function
    wrapped by both :func:`cooldown` and :func:`cached_background_thread` is
    fully reset.
    """
    while func is not None:
        reset = getattr(func, "reset_cache", None)
        if callable(reset):
            reset()
        func = getattr(func, "__wrapped__", None)


def cached_background_thread(blocking_first=False):
    """Cache a function's result and refresh it on a background thread.

    Callers get the last cached value immediately (``None`` before the first
    result lands). When ``blocking_first`` is set, the very first call runs
    synchronously so the caller receives real data instead of ``None`` on
    startup; all subsequent refreshes still happen in the background.
    """

    def decorator(func: Callable):
        cache = {}
        generation = 0
        lock = threading.Lock()

        def cache_key(args, kwargs):
            return repr((args, tuple(sorted(kwargs.items()))))

        def update(key, current_generation, args, kwargs):
            try:
                result = func(*args, **kwargs)
            except Exception:
                logging.exception("background refresh failed in %s", func.__name__)
            else:
                with lock:
                    if current_generation == generation and key in cache:
                        cache[key]["value"] = result
            finally:
                with lock:
                    if current_generation == generation and key in cache:
                        cache[key]["updating"] = False

        @functools.wraps(func)
        def wrapper(*args, **kwargs) -> Any:
            key = cache_key(args, kwargs)
            run_sync = False
            with lock:
                entry = cache.setdefault(key, {"value": None, "updating": False})
                current_generation = generation
                if not entry["updating"]:
                    entry["updating"] = True
                    if blocking_first and entry["value"] is None:
                        run_sync = True
                    else:
                        threading.Thread(
                            target=update,
                            args=(key, current_generation, args, kwargs),
                            daemon=True,
                        ).start()

            if run_sync:
                update(key, current_generation, args, kwargs)

            with lock:
                return cache.get(key, {}).get("value")

        def reset():
            nonlocal generation
            with lock:
                generation += 1
                cache.clear()

        wrapper.reset_cache = reset
        return wrapper

    return decorator
