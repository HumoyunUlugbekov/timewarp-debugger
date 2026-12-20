"""Command line: timewarp record | replay | info"""

from __future__ import annotations

import argparse
import os
import sys

from .pytracer import record
from .replay import Replay
from .server import serve
from .trace import Trace


def _info(trace: Trace, path: str) -> None:
    size = os.path.getsize(path)
    n = len(trace)
    print("file      :", path)
    print("language  :", trace.meta.get("language"))
    print("events    : %d%s" % (n, " (truncated)" if trace.meta.get("truncated") else ""))
    print("size      : %d bytes (%.1f bytes/event)" % (size, size / n if n else 0))
    print("functions :", len({e["n"] for e in trace.events}))
    if trace.meta.get("error"):
        print("crashed   : yes (the trace includes everything up to the crash)")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="timewarp", description="Time-travel debugger")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_rec = sub.add_parser("record", help="run a program and record it")
    p_rec.add_argument("script")
    p_rec.add_argument("args", nargs=argparse.REMAINDER, help="arguments for the script")
    p_rec.add_argument("-o", "--output", help="trace file (default: <script>.twt)")
    p_rec.add_argument("--max-events", type=int, default=500_000)
    p_rec.add_argument("--replay", action="store_true", help="open the viewer afterwards")

    p_play = sub.add_parser("replay", help="open a trace in the browser")
    p_play.add_argument("trace")
    p_play.add_argument("--port", type=int, default=8765)
    p_play.add_argument("--no-browser", action="store_true")

    p_info = sub.add_parser("info", help="print statistics about a trace")
    p_info.add_argument("trace")

    ns = parser.parse_args(argv)

    if ns.cmd == "record":
        out = ns.output or os.path.splitext(ns.script)[0] + ".twt"
        trace = record(ns.script, ns.args, max_events=ns.max_events)
        trace.save(out)
        print("\nrecorded %d events -> %s" % (len(trace), out), file=sys.stderr)
        if trace.meta.get("error"):
            print("the program crashed:\n" + trace.meta["error"], file=sys.stderr)
        if ns.replay:
            serve(Replay(trace))
        return 0

    trace = Trace.load(ns.trace)
    if ns.cmd == "info":
        _info(trace, ns.trace)
    else:
        serve(Replay(trace), port=ns.port, open_browser=not ns.no_browser)
    return 0


if __name__ == "__main__":
    sys.exit(main())
