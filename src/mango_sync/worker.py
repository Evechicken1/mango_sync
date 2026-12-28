"""Runs one job in its own process.

stdin: one JSON object {"kind": ..., "params": {...}}; stdout: one JSON event per
line. The GUI stops a job by ending this process; nothing is lost, because
transfers are journaled on disk.
"""

import datetime as dt
import json
import logging
import os
import sys

from .core import config, jobs
from .core.connection import LoginRequired, OutageTooLong, is_auth_error

EXIT_OK, EXIT_FAILED, EXIT_LOGIN, EXIT_OUTAGE, EXIT_BUSY = 0, 1, 3, 4, 5


def unfinished_path():
    return os.path.join(config.state_dir(), "unfinished.json")


def history_dir():
    return os.path.join(config.state_dir(), "history")


def read_unfinished():
    try:
        with open(unfinished_path(), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def clear_unfinished():
    try:
        os.remove(unfinished_path())
    except OSError:
        pass


class Busy(Exception):
    """Another transfer is already running for this Windows user."""


class Lock:
    """Held by the operating system, so it disappears with the process."""

    def __enter__(self):
        os.makedirs(config.state_dir(), exist_ok=True)
        self.fh = open(os.path.join(config.state_dir(), "job.lock"), "a+")
        self.fh.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.fh.close()
            raise Busy from exc
        return self

    def __exit__(self, *_):
        self.fh.close()


def run(job, out, settings=None, opener=None):
    kind, params = job["kind"], job.get("params", {})
    big, log = kind in jobs.BIG_JOBS, None
    started = dt.datetime.now()
    if big and not params.get("preview"):
        os.makedirs(history_dir(), exist_ok=True)
        name = f"{started:%Y%m%d_%H%M%S}_{kind}.jsonl"
        log = open(os.path.join(history_dir(), name), "w", encoding="utf-8")
        log.write(json.dumps({"type": "start", "kind": kind, "params": params,
                              "time": started.isoformat(timespec="seconds")}) + "\n")

    def emit(type_, **fields):
        line = json.dumps({"type": type_, **fields}, default=str)
        out.write(line + "\n")
        out.flush()
        if log and type_ in ("result", "note", "log", "done", "failed"):
            log.write(line + "\n")
            log.flush()

    if settings is None:
        settings = (config.Settings.from_dict(job["settings"]) if "settings" in job
                    else config.load())
    if settings is None:
        emit("failed", reason="The setup has not been completed on this PC.")
        return EXIT_FAILED

    ctx = jobs.Context(settings, emit, opener)
    resumable = kind in jobs.RESUMABLE and not params.get("preview")
    try:
        if resumable:
            config.write_json(unfinished_path(), {"kind": kind, "params": params})
        jobs.JOBS[kind](ctx, **params)
        if resumable:
            clear_unfinished()
        return EXIT_OK
    except Exception as exc:  # noqa: BLE001 -- everything ends up in the window
        if is_auth_error(exc):
            emit("failed", reason="Please log in to ManGO.", code="login")
            return EXIT_LOGIN
        if isinstance(exc, OutageTooLong):
            emit("failed", reason=f"Paused: {exc}.", code="outage")
            return EXIT_OUTAGE
        if resumable:
            clear_unfinished()
        logging.getLogger(__name__).exception("job failed")
        emit("failed", reason=f"{exc}" or type(exc).__name__, code="error")
        return EXIT_FAILED
    finally:
        ctx.close()
        if log:
            log.close()


def main():
    out = open(os.dup(1), "w", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr             # libraries that print must not break the events
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("irods").setLevel(logging.CRITICAL)
    sys.unraisablehook = lambda *_: None    # the client complains about dead handles
    job = json.loads(sys.stdin.readline())
    if job["kind"] in jobs.EXCLUSIVE:
        try:
            with Lock():
                code = run(job, out)
        except Busy:
            out.write(json.dumps({"type": "failed", "code": "busy", "reason":
                                  "Another transfer is already running on this PC."}) + "\n")
            out.flush()
            code = EXIT_BUSY
    else:
        code = run(job, out)
    out.flush()
    os._exit(code)      # no waiting for the client's background threads


if __name__ == "__main__":
    main()
