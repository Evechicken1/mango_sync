"""Jobs that run on another machine (hlsort) for a window on a PC, and keep running
when that window, the SSH connection or the PC goes away.

This module runs ON THAT MACHINE, started over SSH by remote_client.py:

  python -m mango_sync.remote start            job JSON on stdin; prints the run id,
                                               then follows it like `follow ID 0`
  python -m mango_sync.remote follow ID N      the run's events from line N on, live,
                                               ending with {"type": "remote_end", "code"}
  python -m mango_sync.remote stop ID          ends the run (resumable, like Stop)
  python -m mango_sync.remote list             runs that are going, and recent ones
  python -m mango_sync.remote version          PROTOCOL

Each run has a folder <state>/remote/<id>/ with job.json, events.jsonl (one worker
event per line), pid and, once it ended, exit (the exit code).
"""

import datetime as dt
import json
import os
import signal
import subprocess
import sys
import time
import uuid

from . import worker
from .core import config

PROTOCOL = 1            # raise when the window and this side no longer understand each other
KEEP_RUNS = 30          # finished runs kept for `list`


def runs_dir():
    return os.path.join(config.state_dir(), "remote")


def run_dir(run_id):
    if not run_id or any(c in run_id for c in "/\\.") or len(run_id) > 64:
        raise ValueError(f"not a run id: {run_id!r}")
    return os.path.join(runs_dir(), run_id)


def _say(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def _alive(pid):
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                             capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # a finished child that was never waited for is a zombie: not running any more
    try:
        with open(f"/proc/{pid}/stat") as fh:
            return fh.read().split()[2] != "Z"
    except OSError:
        return True


def _read(path, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return default


def state(run_id):
    """'running', 'ended' (exit file written) or 'lost' (process gone without one)."""
    d = run_dir(run_id)
    if _read(os.path.join(d, "exit")) is not None:
        return "ended"
    pid = _read(os.path.join(d, "pid"))
    if pid is None:         # just created; the runner has not written its pid yet
        started = os.path.getmtime(os.path.join(d, "job.json"))
        return "running" if time.time() - started < 30 else "lost"
    return "running" if _alive(int(pid)) else "lost"


# --------------------------------------------------------------------------
def start():
    job = json.loads(sys.stdin.readline())
    run_id = f"{dt.datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}"
    d = run_dir(run_id)
    os.makedirs(d)
    config.write_json(os.path.join(d, "job.json"), job)
    open(os.path.join(d, "events.jsonl"), "w").close()
    log = open(os.path.join(d, "runner.log"), "w")
    kw = {"start_new_session": True} if os.name != "nt" else {
        "creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
    subprocess.Popen([sys.executable, "-m", "mango_sync.remote", "run", run_id],
                     stdin=subprocess.DEVNULL, stdout=log, stderr=log, close_fds=True,
                     cwd=os.getcwd(), **kw)
    _say({"type": "remote", "id": run_id, "protocol": PROTOCOL})
    _prune()
    return follow(run_id, 0)


def run(run_id):
    """The detached runner: the worker, writing its events to events.jsonl."""
    d = run_dir(run_id)
    with open(os.path.join(d, "pid"), "w") as fh:
        fh.write(str(os.getpid()))
    with open(os.path.join(d, "job.json"), encoding="utf-8") as fh:
        job = json.load(fh)
    out = open(os.path.join(d, "events.jsonl"), "a", encoding="utf-8", buffering=1)
    code = worker.EXIT_FAILED
    try:
        if job["kind"] in worker.jobs.BIG_JOBS:
            try:
                with worker.Lock():
                    code = worker.run(job, out)
            except worker.Busy:
                out.write(json.dumps({"type": "failed", "code": "busy", "reason":
                                      "Another transfer is already running on this "
                                      "machine."}) + "\n")
                code = worker.EXIT_BUSY
        else:
            code = worker.run(job, out)
    finally:
        out.close()
        with open(os.path.join(d, "exit"), "w") as fh:
            fh.write(str(code))
    os._exit(code)      # no waiting for the iRODS client's background threads


def follow(run_id, start_line=0, poll=0.5):
    """Print the run's events from line start_line on, until it has ended."""
    d = run_dir(run_id)
    path = os.path.join(d, "events.jsonl")
    with open(path, encoding="utf-8") as fh:
        n, partial, ended = 0, "", None
        while True:
            chunk = fh.readline()
            if chunk:
                partial += chunk
                if not partial.endswith("\n"):
                    continue            # the runner is still writing this line
                line, partial = partial, ""
                if n >= start_line:
                    sys.stdout.write(line)
                    sys.stdout.flush()
                n += 1
                continue
            if ended is not None:       # everything written before the end is out
                code = _read(os.path.join(d, "exit"))
                if ended == "lost":
                    _say({"type": "failed", "code": "error",
                          "reason": "The job on hlsort stopped unexpectedly. "
                                    "Start it again to continue."})
                _say({"type": "remote_end", "code": int(code) if code else 1, "lines": n})
                return 0
            st = state(run_id)
            if st != "running":
                ended = st              # read once more: lines written just before
                continue
            time.sleep(poll)


def stop(run_id):
    d = run_dir(run_id)
    pid = _read(os.path.join(d, "pid"))
    if pid and state(run_id) == "running":
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", pid], capture_output=True)
        else:
            try:
                os.killpg(int(pid), signal.SIGTERM)
            except ProcessLookupError:
                pass
            for _ in range(50):
                if not _alive(int(pid)):
                    break
                time.sleep(0.1)
            else:
                try:
                    os.killpg(int(pid), signal.SIGKILL)
                except ProcessLookupError:
                    pass
    if _read(os.path.join(d, "exit")) is None:
        with open(os.path.join(d, "exit"), "w") as fh:
            fh.write("-1")
    _say({"type": "stopped", "id": run_id})
    return 0


def list_runs():
    out = []
    if os.path.isdir(runs_dir()):
        for run_id in sorted(os.listdir(runs_dir()), reverse=True):
            d = os.path.join(runs_dir(), run_id)
            try:
                with open(os.path.join(d, "job.json"), encoding="utf-8") as fh:
                    job = json.load(fh)
                st = state(run_id)
            except (OSError, ValueError):
                continue
            code = _read(os.path.join(d, "exit"))
            out.append({"id": run_id, "kind": job.get("kind"), "params": job.get("params"),
                        "origin": job.get("origin", ""), "state": st,
                        "code": int(code) if code else None})
    _say({"type": "runs", "runs": out, "protocol": PROTOCOL})
    return 0


def _prune():
    try:
        names = sorted(os.listdir(runs_dir()), reverse=True)
    except OSError:
        return
    for run_id in names[KEEP_RUNS:]:
        try:
            if state(run_id) == "running":
                continue
            d = run_dir(run_id)
            for name in os.listdir(d):
                os.remove(os.path.join(d, name))
            os.rmdir(d)
        except (OSError, ValueError):
            pass


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    cmd, args = (argv[0] if argv else ""), argv[1:]
    if cmd == "start":
        return start()
    if cmd == "run":
        return run(args[0])
    if cmd == "follow":
        return follow(args[0], int(args[1]) if len(args) > 1 else 0)
    if cmd == "stop":
        return stop(args[0])
    if cmd == "list":
        return list_runs()
    if cmd == "version":
        _say({"type": "version", "protocol": PROTOCOL})
        return 0
    sys.exit(__doc__)


if __name__ == "__main__":
    sys.exit(main())
