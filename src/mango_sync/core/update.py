"""Updating the app itself, for a git clone and for an unpacked ZIP."""

import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

REPO = "https://github.com/Evechicken1/mango_sync"
BRANCH = "main"
# which commit an unpacked ZIP is: GitHub fills it in (export-subst in .gitattributes)
COMMIT_FILE = "src/mango_sync/_commit.txt"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class UpdateError(Exception):
    """Shown to the user as it is."""


def root_dir():
    """The folder Install.bat was run in."""
    d = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
    if not os.path.isfile(os.path.join(d, "pyproject.toml")):
        raise UpdateError("This copy was not installed with Install.bat and cannot be updated.")
    return d


def is_clone(root):
    return os.path.exists(os.path.join(root, ".git"))


def _run(args, root, timeout):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
    try:
        p = subprocess.run(args, cwd=root, env=env, timeout=timeout, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           creationflags=NO_WINDOW)
    except FileNotFoundError as exc:
        raise UpdateError(f"{args[0]} is not installed on this PC.") from exc
    except subprocess.TimeoutExpired as exc:
        raise UpdateError("The update took too long. Try again.") from exc
    text = p.stdout.decode("utf-8", "replace").strip()
    if p.returncode:
        raise UpdateError(f"The update failed: {text[-400:]}")
    return text


def _get(url):
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return r.read()
    except OSError as exc:
        raise UpdateError(f"GitHub cannot be reached: {exc}") from exc


def latest():
    """The newest commit. Asked the way git does it: GitHub's API refuses after a few
    questions per hour from one address, and the whole university shares one."""
    refs = _get(f"{REPO}.git/info/refs?service=git-upload-pack")
    m = re.search(rb"([0-9a-f]{40}) refs/heads/" + BRANCH.encode() + rb"\n", refs)
    if not m:
        raise UpdateError("GitHub gave no version.")
    return m[1].decode()


def installed(root):
    """The commit of an unpacked ZIP, or "" if unknown."""
    try:
        with open(os.path.join(root, COMMIT_FILE), encoding="utf-8") as fh:
            text = fh.read().strip()
    except OSError:
        return ""
    return text if re.fullmatch(r"[0-9a-f]{40}", text) else ""


def available(root=None):
    """Is there a newer version? Changes nothing in the program."""
    root = root or root_dir()
    if is_clone(root):
        _run(["git", "fetch", "--quiet"], root, 60)
        return _run(["git", "rev-list", "--count", "HEAD..@{upstream}"], root, 30) != "0"
    return installed(root) != latest()


def install(root=None, pip=True):
    """Get the newest version. True if anything changed."""
    root = root or root_dir()
    newer = available(root)
    if newer:
        if is_clone(root):
            _run(["git", "pull", "--ff-only", "--quiet"], root, 300)
        else:
            commit = latest()
            _unpack(_get(f"{REPO}/archive/{commit}.zip"), root, commit)
    if pip:         # also when nothing is new: an earlier update may have stopped here
        _run([sys.executable, "-m", "pip", "install", "-q", "--disable-pip-version-check",
              "-e", "."], root, 900)
    return newer


def _read_zip(data):
    """{relative path: bytes} of a GitHub ZIP, checked before anything is replaced."""
    files = {}
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for info in z.infolist():
                rel = info.filename.partition("/")[2]       # without "mango_sync-<commit>/"
                if info.is_dir() or not rel:
                    continue
                if "\\" in rel or ":" in rel or ".." in rel.split("/") or rel.startswith("/"):
                    raise UpdateError("The download has an unexpected file name.")
                files[rel] = z.read(info)
        for rel, content in files.items():
            if rel.endswith(".py"):
                compile(content, rel, "exec")
    except (zipfile.BadZipFile, SyntaxError, ValueError) as exc:
        raise UpdateError("The download is damaged. Try again.") from exc
    if not {"pyproject.toml", "src/mango_sync/__init__.py"} <= set(files):
        raise UpdateError("The download is not ManGO Sync.")
    return files


def _unpack(data, root, commit):
    """Replace the program's files; if that fails halfway, put the old ones back."""
    files = _read_zip(data)
    files[COMMIT_FILE] = commit.encode()
    package = os.path.join(root, "src", "mango_sync")
    old = [os.path.relpath(os.path.join(d, n), root).replace(os.sep, "/")
           for d, _, names in os.walk(package) for n in names if n.endswith(".py")]
    gone = [rel for rel in old if rel not in files]
    with tempfile.TemporaryDirectory() as keep:
        saved = []
        try:
            for rel in [*files, *gone]:
                path = os.path.join(root, *rel.split("/"))
                backup = None
                if os.path.exists(path):
                    backup = os.path.join(keep, str(len(saved)))
                    shutil.copy2(path, backup)
                saved.append((path, backup))
                if rel in files:
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    with open(path + ".new", "wb") as fh:
                        fh.write(files[rel])
                    os.replace(path + ".new", path)
                else:
                    os.remove(path)
        except OSError as exc:
            for path, backup in saved:
                if backup:
                    shutil.copy2(backup, path)
                elif os.path.exists(path):
                    os.remove(path)
                if os.path.exists(path + ".new"):
                    os.remove(path + ".new")
            raise UpdateError(f"The update failed and nothing was changed: {exc}") from exc
