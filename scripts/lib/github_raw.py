"""One file from raw.githubusercontent.com, tried again when the server is the problem (PT-370).

It answers `503 Backend.max_conn reached` for minutes at a time, and a check that gives up at
once fails a PR that has nothing wrong. A 5xx or a dropped connection is tried again after a
growing pause; any other answer (a 404: a wrong path) fails at once. Once one file has used up
its tries the server is down: the files after it get one try each, so a check ends in time to
say so.
"""

import http.client
import time
import urllib.error
import urllib.request

PAUSES = (2, 5, 15, 30)  # seconds before each further try
gave_up = False  # a file has used up its tries


def read(url: str) -> bytes:
    global gave_up
    for pause in (None,) if gave_up else (*PAUSES, None):
        try:
            with urllib.request.urlopen(url, timeout=10) as response:  # noqa: S310 (https, from the caller)
                data: bytes = response.read()
            return data
        except (OSError, http.client.HTTPException) as error:
            # HTTPError is an OSError too: below 500 the server has answered.
            answered = isinstance(error, urllib.error.HTTPError) and error.code < 500
            if answered:
                raise
            if pause is None:
                gave_up = True
                raise
            if isinstance(error, urllib.error.HTTPError):
                error.close()
            print(f"{url}: {error}; trying again in {pause} s", flush=True)
            time.sleep(pause)
    raise AssertionError("unreachable")
