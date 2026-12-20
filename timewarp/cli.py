"""Command line: timewarp record | replay | info"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys

from .cdp import CdpError, record_node
from .dap import Adapter, DapError, record_dap
from .jdi import JdiError, record_java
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
    p_rec.add_argument("-l", "--language", default="python", choices=["python", "go", "c", "cpp", "rust", "javascript", "java", "ruby", "fortran", "d", "pascal", "ada"],
                       help="python uses the built-in tracer; javascript uses Node's inspector and java the JDK's debug interface; every other language (and --dap) drives a debug adapter")
    p_rec.add_argument("--dap", action="store_true", help="record Python through debugpy instead of the built-in tracer")
    p_rec.add_argument("--root", help="only record code under this directory (default: the program's directory)")
    p_rec.add_argument("--adapter-cmd", help="command of any other DAP adapter, e.g. 'node js-debug/src/dapDebugServer.js {port}'")
    p_rec.add_argument("--launch-json", help="JSON arguments for the adapter's launch request (with --adapter-cmd)")
    p_rec.add_argument("--max-events", type=int, default=None,
                       help="stop recording after this many events (default 500000, or 100000 via DAP)")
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
        own = {"javascript": record_node, "java": record_java}  # recorders that need no debug adapter
        use_dap = ns.dap or ns.language not in ("python", *own) or bool(ns.adapter_cmd)
        if ns.language in own and not ns.adapter_cmd:
            try:
                trace = own[ns.language](ns.script, ns.args, root=ns.root, max_events=ns.max_events or 100_000)
            except (CdpError, JdiError) as exc:
                print("timewarp: %s" % exc, file=sys.stderr)
                return 1
        elif not use_dap:
            trace = record(ns.script, ns.args, max_events=ns.max_events or 500_000)
        else:
            adapter = None
            if ns.adapter_cmd:
                launch = json.loads(ns.launch_json or "{}")
                launch.setdefault("program", os.path.realpath(ns.script))
                launch.setdefault("args", ns.args)
                adapter = Adapter(ns.language, shlex.split(ns.adapter_cmd), launch, tcp="{port}" in ns.adapter_cmd)
            try:
                trace = record_dap(ns.language, ns.script, ns.args, root=ns.root,
                                   max_events=ns.max_events or 100_000, adapter=adapter)
            except DapError as exc:
                print("timewarp: %s" % exc, file=sys.stderr)
                return 1
        trace.save(out)
        print("\nrecorded %d events -> %s" % (len(trace), out), file=sys.stderr)
        if trace.meta.get("error"):
            what = "the debug adapter reported" if use_dap else "the program crashed"
            print(what + ":\n" + trace.meta["error"], file=sys.stderr)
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
