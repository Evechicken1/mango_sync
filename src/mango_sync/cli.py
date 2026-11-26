"""Command line, for scheduled or scripted use. Uses the settings from the app."""

import argparse
import json
import sys

from . import worker
from .core import config, jobs


class _Printer:
    """Shows worker events as text."""

    def write(self, line):
        e = json.loads(line)
        kind = e["type"]
        if kind == "phase":
            print(f"== {e['text']}")
        elif kind == "result":
            print(f"{e['status']:<10} {e['path']}  {e.get('reason', '')}".rstrip())
        elif kind == "progress" and e["total"]:
            print(f"  {100 * e['done'] / e['total']:5.1f}%", end="\r", file=sys.stderr)
        elif kind == "waiting":
            print(f"no connection; giving up in {e['seconds_left']} s", file=sys.stderr)
        elif kind == "units":
            for u in e["units"]:
                print(f"{u['status']:<13} {u['label']}/{u['name']}  {u['reason']}".rstrip())
        elif kind in ("note", "failed"):
            print(e.get("text") or e["reason"], file=sys.stderr)
        elif kind == "done":
            print("Done:", ", ".join(f"{v} {k}" for k, v in e["totals"].items()) or "nothing to do")

    def flush(self):
        pass


def main(argv=None):
    p = argparse.ArgumentParser(prog="mango-sync", description=__doc__)
    sub = p.add_subparsers(dest="kind", required=True)
    a = sub.add_parser("upload", help="upload new files of the configured folders")
    a.add_argument("--from", dest="source", choices=["local", "scratch"], default="local",
                   help="this PC's folders (default) or the scratch drive")
    a.add_argument("folders", nargs="*",
                   help="only these folders (default: all of --from)")
    a.add_argument("--preview", action="store_true")
    a = sub.add_parser("download", help="download the sessions of an exp_info CSV")
    a.add_argument("csv")
    a.add_argument("--target")
    a.add_argument("--preview", action="store_true")
    a = sub.add_parser("scratch", help="copy days to the scratch drive")
    a.add_argument("days", nargs="+")
    a.add_argument("--preview", action="store_true")
    a = sub.add_parser("check", help="report what is safely on ManGO (deletes nothing)")
    a.add_argument("where", choices=["local", "scratch"])
    sub.add_parser("login", help="log in to ManGO in the browser")
    args = p.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")    # file names the console cannot show

    params = {}
    kind = args.kind
    if kind == "download":
        params = {"sessions": jobs.read_sessions(args.csv), "target": args.target,
                  "preview": args.preview}
    elif kind == "scratch":
        kind, params = "scratch_copy", {"days": args.days, "preview": args.preview}
    elif kind == "check":
        kind, params = "cleanup_check", {"where": args.where}
    elif kind == "upload":
        params = {"preview": args.preview, "source": args.source,
                  "folders": args.folders or None}
    if config.load() is None:
        sys.exit("Start ManGO Sync once and complete the setup first.")
    job = {"kind": kind, "params": params}
    try:
        if kind in jobs.BIG_JOBS:
            with worker.Lock():
                code = worker.run(job, _Printer())
        else:
            code = worker.run(job, _Printer())
    except worker.Busy:
        sys.exit("Another transfer is already running on this PC.")
    sys.exit(code)


if __name__ == "__main__":
    main()
