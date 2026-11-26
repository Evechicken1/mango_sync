"""Settings of this PC, and the lab presets the setup wizard starts from."""

import json
import os
from dataclasses import asdict, dataclass, field

APP = "ManGO Sync"


def settings_dir():
    if os.environ.get("MANGO_SYNC_CONFIG"):
        return os.environ["MANGO_SYNC_CONFIG"]
    if os.name != "nt":
        return os.path.expanduser("~/.config/mango-sync")
    return os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), APP)


def state_dir():
    if os.environ.get("MANGO_SYNC_STATE"):
        return os.environ["MANGO_SYNC_STATE"]
    if os.name != "nt":       # e.g. on hlsort, where jobs run for the window
        return os.path.expanduser("~/.local/state/mango-sync")
    return os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), APP)


def settings_path():
    return os.path.join(settings_dir(), "settings.json")


SERVER_ROOT = "/gbiomed/home/HAESLER/Data"

# the lab's sorting machine, where jobs on the scratch drive can run instead of this PC
REMOTE_HOST = "hlsort@10.38.78.235"
REMOTE_SCRATCH = "/mnt/haesler_scratch"         # the scratch drive as hlsort sees it
RAW = SERVER_ROOT + "/raw"

# name -> (explanation, [(suggested local folder, ManGO collection)])
PRESETS = {
    "Rig PC": ("Uploads TDMS, FLIR and experiment files", [
        (r"C:\Users\{user}\Documents\TDMS", RAW + "/TDMS"),
        (r"C:\Users\{user}\Documents\FLIR", RAW + "/FLIR"),
        (r"C:\Users\{user}\Documents\experiment_file", RAW + "/experiment_file"),
    ]),
    "Facecam PC": ("Uploads pupil camera videos", [
        (r"D:\facecam", RAW + "/pupil_cam"),
    ]),
    "Analysis PC": ("Downloads only, nothing to upload", []),
    "Custom": ("Choose every folder yourself", []),
}


@dataclass
class Folder:
    local: str
    collection: str

    @property
    def type_name(self):
        return self.collection.rstrip("/").rsplit("/", 1)[-1]


@dataclass
class Settings:
    user_name: str = ""
    zone: str = "gbiomed"
    host: str = "gbiomed.irods.icts.kuleuven.be"
    port: int = 1247
    preset: str = "Custom"
    server_root: str = SERVER_ROOT
    folders: list = field(default_factory=list)
    scratch_root: str = r"Z:\haesler_scratch"
    download_target: str = r"Z:\haesler_scratch\raw_data"
    download_types: list = field(
        default_factory=lambda: ["TDMS", "FLIR", "experiment_file"])
    outage_minutes: int = 30
    remote_host: str = REMOTE_HOST      # "" = never run jobs elsewhere
    remote_scratch: str = REMOTE_SCRATCH
    remote_used: bool = False           # a job ran there once: look for runs at start

    @property
    def scratch_raw(self):
        return os.path.join(self.scratch_root, "raw_data") if self.scratch_root else ""

    @property
    def raw_root(self):
        return self.server_root.rstrip("/") + "/raw"

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, data):
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        s = cls(**known)
        s.folders = [f if isinstance(f, Folder) else Folder(f["local"], f["collection"])
                     for f in s.folders]
        return s


def load():
    """Settings, or None if the setup wizard has not been completed yet."""
    try:
        with open(settings_path(), encoding="utf-8") as fh:
            return Settings.from_dict(json.load(fh))
    except FileNotFoundError:
        return None
    except (ValueError, TypeError, KeyError):
        # unreadable: keep it for inspection and run the wizard again
        os.replace(settings_path(), settings_path() + ".broken")
        return None


def write_json(path, data):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp, path)


def save(settings):
    write_json(settings_path(), settings.to_dict())


def export_to(settings, path):
    """For another PC: everything except who you are."""
    data = settings.to_dict()
    data.pop("user_name")
    write_json(path, data)


def import_from(path):
    with open(path, encoding="utf-8") as fh:
        return Settings.from_dict(json.load(fh))


def preset_folders(name):
    user = os.environ.get("USERNAME", "")
    return [Folder(local.format(user=user), coll) for local, coll in PRESETS[name][1]]


def problems(settings):
    """What would stop a run, as [(level, text)]; level is 'error' or 'warning'."""
    out = []
    if not settings.user_name:
        out.append(("error", "No ManGO user name (u-number)."))
    seen = {}
    for f in settings.folders:
        if not f.collection.startswith(f"/{settings.zone}/"):
            out.append(("error", f"{f.collection} does not start with /{settings.zone}/"))
        if not os.path.isdir(f.local):
            out.append(("warning", f"Folder not found on this PC: {f.local}"))
        key = f.collection.rstrip("/").lower()
        if key in seen:
            out.append(("error", f"{f.local} and {seen[key]} both go to {f.collection}"))
        seen[key] = f.local
        for g in settings.folders:
            if g is not f and _inside(g.local, f.local):
                out.append(("error",
                            f"{g.local} is inside {f.local}: it would be uploaded twice"))
    if settings.scratch_root and not os.path.isdir(settings.scratch_root):
        out.append(("warning", f"Scratch drive not connected: {settings.scratch_root}"))
    return out


def _inside(child, parent):
    c, p = (os.path.normcase(os.path.abspath(x)) for x in (child, parent))
    return c != p and c.startswith(p.rstrip(os.sep) + os.sep)
