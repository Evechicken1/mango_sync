"""The PC side of jobs that run on hlsort (see remote.py for the other side).

The window starts this like the worker (job JSON on stdin, one event per line on
stdout), so a job on hlsort looks the same as one on this PC. It:
  - makes sure hlsort has exactly this version of the app: copies it over SSH
    and, the first time, sets up a Python environment there,
  - translates scratch drive paths (Y:\\raw_data\\... <-> /mnt/haesler_scratch/...),
  - starts the job there and passes its events on, reconnecting when the line drops.
    The job itself keeps running on hlsort whatever happens here.

  python -m mango_sync.remote_client               job JSON on stdin: start it
  python -m mango_sync.remote_client attach ID     follow a run that is going
  python -m mango_sync.remote_client stop ID
  python -m mango_sync.remote_client list
"""

import datetime as dt
import gzip
import hashlib
import io
import json
import ntpath
import os
import re
import subprocess
import sys
import tarfile
import time

from . import worker
from .core import config

# where the app lives on hlsort, and its own Python (the sorting environments stay untouched)
APP_DIR = "~/mango_sync_app"
PYTHON = "$HOME/micromamba/envs/mango-sync/bin/python"
DEPS = ["python-irodsclient>=3.3,<3.4", "send2trash>=1.8", "mango_auth>=0.0.11"]
SETUP = r"""set -e
export MAMBA_ROOT_PREFIX=$HOME/micromamba
mkdir -p {app} && cd {app}
rm -rf src.new && mkdir src.new && tar -xzf - -C src.new
if [ ! -x "{py}" ]; then
  $HOME/.local/bin/micromamba create -y -q -n mango-sync -c conda-forge python=3.12 pip >/dev/null
fi
"{py}" -m pip install -q --disable-pip-version-check {deps}
rm -rf src && mv src.new src && echo {hash} > CODE_HASH
"""
EXIT_DETACHED = 6       # the line to hlsort is gone for good; the job runs on there
RETRY_SECONDS = 10


class RemoteError(Exception):
    pass


# --------------------------------------------------------------------------
# Paths
# --------------------------------------------------------------------------
class Paths:
    """The scratch drive as this PC (Y:\\) and as hlsort (/mnt/haesler_scratch) sees it."""

    def __init__(self, local_root, remote_root):
        self.local = ntpath.normpath(local_root).rstrip("\\/") if local_root else ""
        self.remote = remote_root.rstrip("/")

    def _local_rest(self, s):
        """The part of a local path below the scratch root, or None."""
        if not self.local or not isinstance(s, str):
            return None
        n = ntpath.normpath(s)
        root = ntpath.normcase(self.local)
        if ntpath.normcase(n) == root:
            return ""
        if ntpath.normcase(n).startswith(root + "\\"):
            return n[len(self.local):]
        return None

    def to_remote(self, obj):
        if isinstance(obj, dict):
            return {k: self.to_remote(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self.to_remote(v) for v in obj]
        rest = self._local_rest(obj)
        return obj if rest is None else self.remote + rest.replace("\\", "/")

    def to_local(self, obj):
        if isinstance(obj, dict):
            return {k: self.to_local(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self.to_local(v) for v in obj]
        if isinstance(obj, str) and self.local:
            t = obj.replace("\\", "/")
            if t == self.remote or t.startswith(self.remote + "/"):
                return self.local + t[len(self.remote):].replace("/", "\\")
        return obj

    def unreachable(self, obj):
        """Local paths in obj that are not on the scratch drive (hlsort cannot see them)."""
        if isinstance(obj, dict):
            return [p for v in obj.values() for p in self.unreachable(v)]
        if isinstance(obj, list):
            return [p for v in obj for p in self.unreachable(v)]
        if isinstance(obj, str) and re.match(r"^([A-Za-z]:[\\/]|\\\\)", obj):
            return [] if self._local_rest(obj) is not None else [obj]
        return []


def remote_settings(settings, paths):
    """These settings as the job on hlsort needs them."""
    d = settings.to_dict()
    d["scratch_root"] = paths.remote
    d["download_target"] = paths.to_remote(d["download_target"])
    d["folders"] = [paths.to_remote(f) for f in d["folders"]
                    if paths._local_rest(f["local"]) is not None]
    return d


# --------------------------------------------------------------------------
# SSH
# --------------------------------------------------------------------------
def ssh_argv(settings, command):
    return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
            "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4",
            settings.remote_host, command]


def remote_argv(settings, args):
    """Run `python -m mango_sync.remote ARGS` on hlsort."""
    return ssh_argv(settings, f"cd {APP_DIR}/src && exec {PYTHON} -m mango_sync.remote "
                    + " ".join(args))


def _run(argv, data=None, timeout=60):
    kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    try:
        return subprocess.run(argv, input=data, capture_output=True, timeout=timeout, **kw)
    except FileNotFoundError as exc:
        raise RemoteError("ssh was not found on this PC") from exc
    except subprocess.TimeoutExpired as exc:
        raise RemoteError("hlsort did not answer in time") from exc


def _why(proc):
    text = (proc.stderr or b"").decode("utf-8", "replace").strip().splitlines()
    return text[-1] if text else f"ssh ended with code {proc.returncode}"


# --------------------------------------------------------------------------
# Keeping hlsort on this version
# --------------------------------------------------------------------------
def _package_files():
    pkg = os.path.dirname(os.path.abspath(__file__))
    for root, dirs, files in os.walk(pkg):
        # hlsort has no window: the gui package (and PySide6) stays here
        dirs[:] = sorted(d for d in dirs if d not in ("__pycache__", "gui"))
        for name in sorted(files):
            if name.endswith(".py"):
                path = os.path.join(root, name)
                rel = os.path.relpath(path, os.path.dirname(pkg)).replace(os.sep, "/")
                yield rel, path


def code_hash():
    h = hashlib.sha256(" ".join(DEPS).encode())
    for rel, path in _package_files():
        h.update(rel.encode())
        with open(path, "rb") as fh:
            h.update(hashlib.sha256(fh.read()).digest())
    return h.hexdigest()[:16]


def code_tar():
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as gz, \
            tarfile.open(fileobj=gz, mode="w") as tar:
        for rel, path in _package_files():
            tar.add(path, arcname=rel)
    return buf.getvalue()


def ensure_code(settings, emit):
    """Copy this version of the app to hlsort if it has another one."""
    want = code_hash()
    p = _run(ssh_argv(settings, f"cat {APP_DIR}/CODE_HASH 2>/dev/null; true"), timeout=40)
    if p.returncode != 0:
        raise RemoteError(f"Could not reach hlsort: {_why(p)}")
    if p.stdout.decode().strip() == want:
        return
    emit("phase", text="Preparing hlsort (the first time this takes a few minutes)")
    script = SETUP.format(app=APP_DIR, py=PYTHON, hash=want,
                          deps=" ".join(f"'{d}'" for d in DEPS))
    p = _run(ssh_argv(settings, script), data=code_tar(), timeout=1800)
    if p.returncode != 0:
        raise RemoteError(f"Could not set up ManGO Sync on hlsort: {_why(p)}")


# --------------------------------------------------------------------------
# Running and following a job
# --------------------------------------------------------------------------
class Follower:
    """Passes the events of one run on to `out`, with local paths, and keeps a
    local history file of it (like the worker does for jobs on this PC)."""

    def __init__(self, settings, paths, out, kind, params):
        self.settings, self.paths, self.out = settings, paths, out
        self.kind, self.params = kind, params
        self.run_id, self.lines, self.code, self.log = None, 0, None, None

    def emit(self, type_, **fields):
        self._out({"type": type_, **fields})

    def _out(self, event):
        line = json.dumps(event, default=str)
        self.out.write(line + "\n")
        self.out.flush()
        if self.log and event["type"] in ("result", "note", "log", "done", "failed"):
            self.log.write(line + "\n")
            self.log.flush()

    def _open_log(self, fresh):
        if self.params.get("preview") or self.run_id is None or self.kind not in \
                worker.jobs.BIG_JOBS:
            return
        os.makedirs(worker.history_dir(), exist_ok=True)
        path = os.path.join(worker.history_dir(), f"{self.run_id}_{self.kind}.jsonl")
        if fresh or not os.path.exists(path):
            self.log = open(path, "w", encoding="utf-8")
            started = dt.datetime.strptime(self.run_id[:15], "%Y%m%d_%H%M%S")
            self.log.write(json.dumps({"type": "start", "kind": self.kind,
                                       "params": self.params, "on": "hlsort",
                                       "time": started.isoformat(timespec="seconds")})
                           + "\n")
        else:
            self.log = open(path, "a", encoding="utf-8")

    def read(self, proc):
        """Pass on what one SSH connection gives; True once the run has ended."""
        for raw in proc.stdout:
            try:
                event = json.loads(raw)
            except ValueError:
                continue
            kind = event.get("type")
            if kind == "remote":
                self.run_id = event["id"]
                self._open_log(fresh=True)
                self._out(event)
            elif kind == "remote_end":
                self.code = event["code"]
                return True
            else:
                self.lines += 1
                self._out(self.paths.to_local(event))
        return False

    def follow(self, first_proc):
        """Follow until the run ends; reconnect while the line is down."""
        proc = first_proc
        while True:
            ended = self.read(proc)
            proc.wait()
            if ended:
                return self.code
            if self.run_id is None:
                raise RemoteError(f"hlsort did not start the job: {_stderr(proc)}")
            patience = self.settings.outage_minutes * 60
            deadline = time.monotonic() + patience
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    self.emit("failed", code="detached", reason=(
                        "Lost the connection to hlsort. The job keeps running there; "
                        "reopen ManGO Sync to see it."))
                    return EXIT_DETACHED
                self.emit("waiting", seconds_left=int(left))
                time.sleep(RETRY_SECONDS)
                proc = _popen(remote_argv(self.settings, ["follow", self.run_id,
                                                          str(self.lines)]))
                first = proc.stdout.peek(1) if hasattr(proc.stdout, "peek") else b"x"
                if first or proc.poll() is None:
                    break


def _popen(argv, stdin=None):
    kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    return subprocess.Popen(argv, stdin=stdin, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, **kw)


def _stderr(proc):
    try:
        text = proc.stderr.read().decode("utf-8", "replace").strip().splitlines()
    except (OSError, ValueError):
        text = []
    return text[-1] if text else f"ssh ended with code {proc.returncode}"


def start(job, out, settings=None):
    settings = settings or config.Settings.from_dict(job["settings"])
    paths = Paths(settings.scratch_root, settings.remote_scratch)
    f = Follower(settings, paths, out, job["kind"], job.get("params", {}))
    far = paths.unreachable(job.get("params", {}))
    if far:
        f.emit("failed", code="error", reason=f"{far[0]} is not on the scratch drive, "
                                              "so hlsort cannot reach it.")
        return worker.EXIT_FAILED
    try:
        ensure_code(settings, f.emit)
        sent = {"kind": job["kind"], "params": paths.to_remote(job.get("params", {})),
                "settings": remote_settings(settings, paths),
                "origin": f"{os.environ.get('USERNAME', '')}@"
                          f"{os.environ.get('COMPUTERNAME', '')}"}
        proc = _popen(remote_argv(settings, ["start"]), stdin=subprocess.PIPE)
        proc.stdin.write((json.dumps(sent) + "\n").encode("utf-8"))
        proc.stdin.close()
        return _ended(f, f.follow(proc))
    except (RemoteError, OSError) as exc:
        f.emit("failed", code="error", reason=str(exc) or type(exc).__name__)
        return worker.EXIT_FAILED


def _ended(f, code):
    if code is not None and code < 0:
        f.emit("failed", code="error", reason="The job was stopped on hlsort.")
        return worker.EXIT_FAILED
    return code


def attach(run_id, out, settings=None, kind="", params=None):
    settings = settings or config.load()
    paths = Paths(settings.scratch_root, settings.remote_scratch)
    f = Follower(settings, paths, out, kind, params or {})
    f.run_id = run_id
    f._open_log(fresh=True)
    try:
        return _ended(f, f.follow(_popen(remote_argv(settings, ["follow", run_id, "0"]))))
    except (RemoteError, OSError) as exc:
        f.emit("failed", code="error", reason=str(exc))
        return worker.EXIT_FAILED


def stop(run_id, settings=None):
    settings = settings or config.load()
    p = _run(remote_argv(settings, ["stop", run_id]), timeout=60)
    return 0 if p.returncode == 0 else worker.EXIT_FAILED


def list_runs(settings=None):
    """[run] on hlsort, newest first, with local paths; [] if it cannot be asked."""
    settings = settings or config.load()
    if not settings or not settings.remote_host:
        return []
    paths = Paths(settings.scratch_root, settings.remote_scratch)
    try:
        p = _run(remote_argv(settings, ["list"]), timeout=40)
    except RemoteError:
        return []
    for line in p.stdout.decode("utf-8", "replace").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("type") == "runs":
            return paths.to_local(e["runs"])
    return []


def main():
    out = open(os.dup(1), "w", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr
    args = sys.argv[1:]
    if args[:1] == ["attach"]:
        meta = json.loads(sys.stdin.readline() or "{}")
        code = attach(args[1], out, kind=meta.get("kind", ""), params=meta.get("params"))
    elif args[:1] == ["stop"]:
        code = stop(args[1])
    elif args[:1] == ["list"]:
        out.write(json.dumps({"type": "runs", "runs": list_runs()}) + "\n")
        code = 0
    else:
        code = start(json.loads(sys.stdin.readline()), out)
    out.flush()
    os._exit(code if code is not None else 1)


if __name__ == "__main__":
    main()
