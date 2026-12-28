"""The updater, for a git clone and for an unpacked ZIP. No network needed."""

import io
import shutil
import subprocess
import zipfile

import pytest

from mango_sync.core import update

A, B = "a" * 40, "b" * 40


def make_zip(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for rel, text in files.items():
            z.writestr(f"mango_sync-{B}/{rel}", text)
    return out.getvalue()


NEW = {"pyproject.toml": "new", "README.md": "new", "src/mango_sync/__init__.py": "v = 2\n",
       "src/mango_sync/core/added.py": "x = 1\n", "src/mango_sync/_commit.txt": "$Format:%H$"}


@pytest.fixture
def unpacked(tmp_path, monkeypatch):
    """An app folder from a ZIP at commit A; GitHub has commit B."""
    root = tmp_path / "app"
    for rel, text in {"pyproject.toml": "old", "README.md": "old", "mine.txt": "keep",
                      "src/mango_sync/__init__.py": "v = 1\n", "src/mango_sync/dropped.py": "",
                      "src/mango_sync/_commit.txt": A + "\n"}.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    answers = {"zip": make_zip(NEW)}

    def get(url):
        if "info/refs" in url:
            return (f"0155{A} HEAD\0symref=HEAD:refs/heads/main\n"
                    f"003f{A} refs/heads/other\n003d{B} refs/heads/main\n0000").encode()
        assert url.endswith(f"/archive/{B}.zip")
        return answers["zip"]
    monkeypatch.setattr(update, "_get", get)
    root_ = str(root)
    return root, root_, answers


def tree(root):
    return {p.relative_to(root).as_posix(): p.read_text() for p in root.rglob("*")
            if p.is_file()}


def test_zip_is_updated(unpacked):
    root, r, _ = unpacked
    assert update.available(r)
    assert update.install(r, pip=False)
    assert tree(root) == dict(NEW, **{"mine.txt": "keep", "src/mango_sync/_commit.txt": B})
    assert not update.available(r) and not update.install(r, pip=False)


@pytest.mark.parametrize("bad", [
    b"not a zip", make_zip({"README.md": "x"}), make_zip(dict(NEW, **{"../evil.py": "x"})),
    make_zip(dict(NEW, **{"src/mango_sync/core/added.py": "def ("}))])
def test_bad_download_changes_nothing(unpacked, bad):
    root, r, answers = unpacked
    before, answers["zip"] = tree(root), bad
    with pytest.raises(update.UpdateError):
        update.install(r, pip=False)
    assert tree(root) == before


def test_failure_halfway_puts_the_old_files_back(unpacked, monkeypatch):
    root, r, _ = unpacked
    before, real = tree(root), update.os.replace

    def replace(src, dst):
        if dst.endswith("added.py"):
            raise PermissionError("in use")
        real(src, dst)
    monkeypatch.setattr(update.os, "replace", replace)
    with pytest.raises(update.UpdateError, match="nothing was changed"):
        update.install(r, pip=False)
    assert tree(root) == before


@pytest.mark.skipif(not shutil.which("git"), reason="git is not installed")
def test_clone_is_updated_and_own_commits_are_kept(tmp_path):
    def git(where, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=where,
                       check=True, capture_output=True)
    src, app = tmp_path / "src", tmp_path / "app"
    src.mkdir()
    git(src, "init", "-b", "main")

    def commit(where, name):
        (where / name).write_text(name)
        git(where, "add", ".")
        git(where, "commit", "-m", name)
    commit(src, "1.txt")
    git(tmp_path, "clone", str(src), str(app))
    assert not update.available(str(app))
    commit(src, "2.txt")
    assert update.available(str(app)) and update.install(str(app), pip=False)
    assert (app / "2.txt").exists() and not update.available(str(app))
    commit(app, "mine.txt")
    assert not update.available(str(app))       # ahead of GitHub is not out of date
    commit(src, "3.txt")
    with pytest.raises(update.UpdateError):     # both changed: git refuses, nothing is lost
        update.install(str(app), pip=False)
    assert (app / "mine.txt").exists() and not (app / "3.txt").exists()
