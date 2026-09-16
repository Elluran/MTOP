"""Bounded retries for read-only Cloud API requests.

Never replay mutations or retry quota/authentication failures. Each retry uses
a new connection, including when the peer drops it while reading the body.
"""
import time

import requests


def get(url, **kwargs):
    for attempt in range(3):
        try:
            response = requests.get(url, **kwargs)
        except requests.exceptions.SSLError:
            raise
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout,
                requests.exceptions.ChunkedEncodingError):
            if attempt == 2:
                raise
        else:
            if response.status_code not in {500, 502, 503, 504} or attempt == 2:
                return response
            response.close()
        time.sleep(0.25 * (2 ** attempt))
