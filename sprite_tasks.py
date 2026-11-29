"""Keep a Fly Sprite awake while a job is active."""

import json
import logging
import subprocess
import threading
import time
from contextlib import contextmanager

EXPIRE_SECONDS = 300
REFRESH_SECONDS = 60
RETRY_SECONDS = 10
START_ATTEMPTS = 3


def call(socket_path, method, name, body=None):
    command = [
        "curl", "--silent", "--show-error", "--fail", "--max-time", "5",
        "--unix-socket", socket_path, "-X", method, f"http://sprite/v1/tasks/{name}",
    ]
    if body is not None:
        command.extend(["--header", "Content-Type: application/json", "--data", json.dumps(body)])
    subprocess.run(command, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=6)


@contextmanager
def hold(socket_path, job_id, stopping=None, on_retry=None):
    lost = threading.Event()
    if not socket_path:
        yield lost
        return

    name = f"nextflow-{job_id}"
    stop = threading.Event()

    def update():
        started = time.monotonic()
        call(socket_path, "PUT", name, {"expire": EXPIRE_SECONDS})
        return started + EXPIRE_SECONDS

    for attempt in range(1, START_ATTEMPTS + 1):
        try:
            expiry = update()
            break
        except (OSError, subprocess.SubprocessError):
            if attempt == START_ATTEMPTS:
                raise
            logging.warning("Could not acquire Sprite task %s, retrying", name)
            if on_retry:
                on_retry(attempt + 1)
            if stopping is None:
                time.sleep(RETRY_SECONDS)
            elif stopping.wait(RETRY_SECONDS):
                lost.set()
                yield lost
                return

    def heartbeat():
        deadline = expiry
        delay = REFRESH_SECONDS
        while not stop.wait(delay):
            try:
                deadline = update()
                delay = REFRESH_SECONDS
            except (OSError, subprocess.SubprocessError):
                logging.warning("Could not refresh Sprite task %s", name)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    lost.set()
                    return
                delay = min(RETRY_SECONDS, remaining)

    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    try:
        yield lost
    finally:
        stop.set()
        thread.join()
        try:
            call(socket_path, "DELETE", name)
        except (OSError, subprocess.SubprocessError):
            logging.warning("Could not release Sprite task %s. It will expire within five minutes.", name)
