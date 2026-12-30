"""Polite downloading: one request at a time, a pause between them, a few retries."""

import time

import requests

PAUSE_SECONDS = 1.0
RETRY_PAUSES = (5, 20, 60)

session = requests.Session()
session.headers["User-Agent"] = "Mozilla/5.0 (compatible; pc-part-picker)"
session.headers["Accept-Language"] = "pl-PL,pl;q=0.9"


class Blocked(Exception):
    """The website refuses to answer. Continuing would only make it worse."""


def download(url, params=None):
    for pause in (*RETRY_PAUSES, None):
        time.sleep(PAUSE_SECONDS)
        try:
            response = session.get(url, params=params, timeout=60)
        except (requests.ConnectionError, requests.Timeout) as error:
            problem = str(error)
        else:
            if response.status_code == 403:
                raise Blocked(f"{url} answered 403 (access denied)")
            if response.ok:
                return response
            if response.status_code != 429 and response.status_code < 500:
                response.raise_for_status()
            problem = f"status {response.status_code}"
        if pause is not None:
            print(f"  {problem}, trying again in {pause} s")
            time.sleep(pause)
    raise Blocked(f"{url} does not work: {problem}")
