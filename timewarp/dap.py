"""Language-agnostic recorder built on the Debug Adapter Protocol (DAP).

DAP is the protocol VS Code uses to talk to debuggers. Anything that speaks
it (debugpy for Python, Delve for Go, gdb for C/C++/Rust, js-debug for
JavaScript, ...) can be driven by this module: it launches the program under
the adapter, single-steps it, and turns every stop into the same
language-neutral trace events the Python tracer produces. The viewer does
not know or care which language a trace came from.

Frame identity: DAP frame ids change at every stop, so frames are matched
by position and function name. Comparing the call stack before and after a
step tells us whether the program called a function, returned from one, or
just moved to the next line.
"""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .trace import Trace

REQUEST_TIMEOUT = 30.0
LAUNCH_TIMEOUT = 180.0  # compiling a Go program can take a while
VARIABLES_TIMEOUT = 5.0  # reading variables normally takes milliseconds
EVALUATE_TIMEOUT = 1.0   # asking for one container's readable form
MAX_STACK = 64
MAX_VALUE = 80

_SKIP_VARIABLE_NAMES = {"special variables", "function variables", "class variables", "(return)"}
_SKIP_VARIABLE_TYPES = {"function", "module", "type", "builtin_function_or_method", "method"}


class DapError(Exception):
    pass


class DapTimeout(DapError):
    pass


# ---------------------------------------------------------------- client
class DapClient:
    """Minimal DAP client: Content-Length framing, request/response, events."""

    def __init__(self, rfile, wfile):
        self._r, self._w = rfile, wfile
        self._seq = 0
        self._waiters: Dict[int, List[Any]] = {}
        self._lock = threading.Lock()
        self.events: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        self.closed = False
        threading.Thread(target=self._read_loop, daemon=True).start()

    # ---- wire
    def _read_message(self) -> Optional[Dict[str, Any]]:
        length = None
        while True:
            line = self._r.readline()
            if not line:
                return None
            line = line.strip()
            if not line:
                break
            key, _, value = line.partition(b":")
            if key.strip().lower() == b"content-length":
                length = int(value.strip())
        if length is None:
            return None
        return json.loads(self._r.read(length))

    def _write(self, message: Dict[str, Any]) -> None:
        body = json.dumps(message).encode("utf-8")
        with self._lock:
            self._w.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
            self._w.flush()

    def _read_loop(self) -> None:
        try:
            while True:
                msg = self._read_message()
                if msg is None:
                    break
                kind = msg.get("type")
                if kind == "response":
                    waiter = self._waiters.get(msg.get("request_seq"))
                    if waiter:
                        waiter[1] = msg
                        waiter[0].set()
                elif kind == "event":
                    self.events.put(msg)
                elif kind == "request":  # reverse request (runInTerminal, ...): refuse
                    self._seq += 1
                    self._write({"seq": self._seq, "type": "response", "request_seq": msg["seq"],
                                 "command": msg.get("command"), "success": False,
                                 "message": "not supported by timewarp"})
        except (OSError, ValueError):
            pass
        finally:
            self.closed = True
            self.events.put({"type": "event", "event": "__closed__"})
            for waiter in list(self._waiters.values()):
                waiter[0].set()

    # ---- requests
    def send(self, command: str, arguments: Optional[Dict[str, Any]] = None) -> int:
        with self._lock:
            self._seq += 1
            seq = self._seq
        self._waiters[seq] = [threading.Event(), None]
        msg = {"seq": seq, "type": "request", "command": command}
        if arguments is not None:
            msg["arguments"] = arguments
        self._write(msg)
        return seq

    def wait(self, seq: int, timeout: float = REQUEST_TIMEOUT) -> Dict[str, Any]:
        waiter = self._waiters[seq]
        if not waiter[0].wait(timeout):
            raise DapTimeout("timed out waiting for the debug adapter")
        self._waiters.pop(seq, None)
        resp = waiter[1]
        if resp is None:
            raise DapError("debug adapter closed the connection")
        if not resp.get("success"):
            detail = ((resp.get("body") or {}).get("error") or {}).get("format") or ""
            raise DapError("%s failed: %s %s" % (resp.get("command"), resp.get("message"), detail))
        return resp.get("body") or {}

    def request(self, command: str, arguments: Optional[Dict[str, Any]] = None,
                timeout: float = REQUEST_TIMEOUT) -> Dict[str, Any]:
        return self.wait(self.send(command, arguments), timeout)

    def request_or_cancel(self, command: str, arguments: Optional[Dict[str, Any]] = None,
                          timeout: float = REQUEST_TIMEOUT) -> Dict[str, Any]:
        """Like request(), but a request that stalls is cancelled so the adapter stays usable."""
        seq = self.send(command, arguments)
        try:
            return self.wait(seq, timeout)
        except DapTimeout:
            try:
                self.request("cancel", {"requestId": seq}, 5)
                self.wait(seq, 5)  # the cancelled request still gets its (failed) response
            except DapError:
                pass
            raise


# --------------------------------------------------------------- adapters
@dataclass
class Adapter:
    """How to start a debug adapter and launch a program under it."""

    language: str
    command: List[str]
    launch: Dict[str, Any]
    tcp: bool = False  # adapter listens on a port ({port} in command) instead of stdio
    entry_function: Optional[str] = None  # run to this function first (Go: main.main)
    launch_first: bool = False  # adapter finishes `launch` before it accepts configuration (Delve)
    # Pretty-printers (gdb's std::map/std::vector, ...) can hang on data that is not constructed
    # yet. For such adapters the locals are listed with pretty-printing switched off by this
    # console command (it never hangs); each container is then asked for in readable form on
    # its own, with a short time limit.
    pretty_off: Optional[str] = None
    pretty_on: Optional[str] = None
    adapter_id: str = "timewarp"


def _find(name: str, extra_dirs=()) -> Optional[str]:
    found = shutil.which(name)
    if found:
        return found
    for d in list(extra_dirs) + [os.path.expanduser("~/go/bin")]:
        path = os.path.join(d, name)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def preset(language: str, program: str, args: List[str], root: str) -> Adapter:
    program = os.path.realpath(program)
    if language == "python":
        return Adapter("python", [sys.executable, "-m", "debugpy.adapter"], {
            "program": program, "args": args, "cwd": root, "console": "internalConsole",
            "stopOnEntry": True, "justMyCode": True}, adapter_id="python")
    if language == "go":
        dlv = _find("dlv")
        if not dlv:
            raise DapError("Delve not found. Install it: go install github.com/go-delve/delve/cmd/dlv@latest")
        return Adapter("go", [dlv, "dap", "--listen=127.0.0.1:{port}"], {
            "mode": "debug", "program": program, "args": args, "cwd": root, "stopOnEntry": False},
            tcp=True, entry_function="main.main", launch_first=True, adapter_id="go")
    if language in ("c", "cpp"):  # pass the compiled binary, built with -g
        language = language
        gdb = _find("gdb")
        if not gdb:
            raise DapError("gdb not found (gdb 14 or newer is needed for its DAP mode)")
        return Adapter(language, [gdb, "-i", "dap"], {
            "program": program, "args": args, "cwd": root,
            "stopAtBeginningOfMainSubprogram": True}, adapter_id="gdb",
            pretty_off="disable pretty-printer", pretty_on="enable pretty-printer")
    raise DapError("no built-in adapter for %r (use --adapter-cmd for others)" % language)


# --------------------------------------------------------------- recorder
def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _short(text: str) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= MAX_VALUE else text[: MAX_VALUE - 1] + "…"


class DapRecorder:
    def __init__(self, adapter: Adapter, root: str, max_events: int = 100_000, log=None):
        self.adapter = adapter
        self.root = os.path.realpath(root)
        self.max_events = max_events
        self.trace = Trace()
        self.truncated = False
        self.error: Optional[str] = None
        self._log = log or (lambda msg: None)
        self._proc: Optional[subprocess.Popen] = None
        self._sock: Optional[socket.socket] = None
        self._client: Optional[DapClient] = None
        self._file_idx: Dict[str, int] = {}
        self._stack: List[Dict[str, Any]] = []  # our view of the call stack, bottom first
        self._next_fid = 0
        self._reached_user_code = False
        self._outside = 0
        self._running = False
        self._backoff: Dict[tuple, List[int]] = {}  # (function, variable) -> [stops to skip, next penalty]
        self._out_lock = threading.Lock()

    # ---- connection
    def _connect(self) -> DapClient:
        cmd = list(self.adapter.command)
        if self.adapter.tcp:
            port = _free_port()
            cmd = [c.replace("{port}", str(port)) for c in cmd]
        self._proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL, cwd=self.root)
        if not self.adapter.tcp:
            return DapClient(self._proc.stdout, self._proc.stdin)
        threading.Thread(target=self._pump_stdout, daemon=True).start()
        deadline = time.time() + 60
        while time.time() < deadline:
            if self._proc.poll() is not None:
                raise DapError("debug adapter exited immediately: %s" % " ".join(cmd))
            try:
                self._sock = socket.create_connection(("127.0.0.1", port), timeout=1)
                self._sock.settimeout(None)
                return DapClient(self._sock.makefile("rb"), self._sock.makefile("wb"))
            except OSError:
                time.sleep(0.1)
        raise DapError("could not connect to the debug adapter")

    def _pump_stdout(self) -> None:
        """Delve runs the program with the adapter's own stdout: capture it."""
        try:
            for raw in iter(self._proc.stdout.readline, b""):
                if self._running:
                    self._add_output(raw.decode("utf-8", "replace"))
        except (OSError, ValueError):
            pass

    def _close(self) -> None:
        try:
            if self._client and not self._client.closed:
                seq = self._client.send("disconnect", {"terminateDebuggee": True})
                self._client.wait(seq, 5)
        except (DapError, OSError):
            pass
        for closer in (getattr(self._sock, "close", None),):
            if closer:
                try:
                    closer()
                except OSError:
                    pass
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(5)
            except subprocess.TimeoutExpired:
                self._proc.kill()

    # ---- helpers
    def _is_user(self, frame: Dict[str, Any]) -> bool:
        path = (frame.get("source") or {}).get("path")
        if not path:
            return False
        real = os.path.realpath(path)
        return real.startswith(self.root + os.sep) and "site-packages" not in real

    def _file_index(self, path: str) -> int:
        real = os.path.realpath(path)
        if real not in self._file_idx:
            self._file_idx[real] = len(self.trace.files)
            self.trace.files.append(real)
        return self._file_idx[real]

    def _emit(self, kind: str, node: Dict[str, Any], changed, gone=None, r=None, depth=None) -> None:
        ev = {"k": kind, "f": node["file"], "l": node["line"], "n": node["name"], "i": node["fid"],
              "d": depth if depth is not None else len(self._stack), "c": changed}
        if gone:
            ev["x"] = gone
        if r is not None:
            ev["r"] = r
        self.trace.events.append(ev)

    def _variables(self, reference: int, count: Optional[int] = None) -> List[Dict[str, Any]]:
        args: Dict[str, Any] = {"variablesReference": reference}
        if count:
            args["count"] = count
        try:
            return self._client.request_or_cancel("variables", args, VARIABLES_TIMEOUT).get("variables", [])
        except DapTimeout:
            return []  # the stalled read was cancelled; carry on without these values

    def _repl(self, command: str, frame_id: int) -> None:
        try:
            self._client.request("evaluate", {"expression": command, "context": "repl", "frameId": frame_id}, 15)
        except DapError:
            pass

    @staticmethod
    def _as_text(children: List[Dict[str, Any]], more: bool) -> Optional[str]:
        shown = children[:10]
        if not shown:
            return None
        tail = ", ..." if more or len(children) > len(shown) else ""
        if all(c.get("name", "").lstrip("[").rstrip("]").isdigit() for c in shown):  # array
            return "[" + ", ".join(c.get("value", "") for c in shown) + tail + "]"
        return "{" + ", ".join("%s=%s" % (c.get("name"), c.get("value", "")) for c in shown) + tail + "}"

    def _expand(self, reference: int, fallback: str) -> str:
        """Some adapters (gdb) give arrays/structs an empty value: show their first items."""
        children = self._variables(reference, count=11)
        return self._as_text(children, False) or fallback

    def _pretty(self, name: str, function: str, frame_id: int) -> Optional[str]:
        """Readable form of one container (e.g. 'std::vector of length 3 = [3, 5, 2]').

        Returns None to keep the plain expansion. A variable whose printer stalls is
        skipped for the next 2, then 4, then 8 stops (it is probably not initialised yet).
        """
        key = (function, name)
        wait = self._backoff.get(key)
        if wait and wait[0] > 0:
            wait[0] -= 1
            return None
        try:
            body = self._client.request_or_cancel(
                "evaluate", {"expression": name, "context": "watch", "frameId": frame_id}, EVALUATE_TIMEOUT)
        except DapTimeout:
            penalty = min((wait[1] if wait else 1) * 2, 8)
            self._backoff[key] = [penalty, penalty]
            self._log("%s() %s: readable form stalled, skipping it for %d stops" % (function, name, penalty))
            return None
        except DapError:
            return None
        self._backoff.pop(key, None)
        result = body.get("result", "")
        ref = body.get("variablesReference")
        if re.fullmatch(r"\{[^={}]*\}", result):  # gdb prints a plain array as {1, 2, 3}
            return "[" + result[1:-1] + "]"
        if result.startswith("{") or not (result or ref):
            return result or None  # a struct printed in one piece already shows its values
        if not ref:
            return result
        try:  # printer summary ("std::vector of length 3") or struct (empty result): read the children
            kids = self._client.request_or_cancel(
                "variables", {"variablesReference": ref, "count": 11}, EVALUATE_TIMEOUT).get("variables", [])
        except DapTimeout:
            penalty = min((wait[1] if wait else 1) * 2, 8)
            self._backoff[key] = [penalty, penalty]
            self._log("%s() %s: reading its elements stalled, skipping it for %d stops" % (function, name, penalty))
            return result or None
        except DapError:
            return result or None
        items = self._as_text(kids, False)
        if not result:
            return items  # struct: {field=value, ...}, nested containers already in readable form
        if items and items.startswith("["):
            result = "%s = %s" % (result, items)
        return result

    def _locals(self, frame_id: int, function: str) -> Dict[str, str]:
        out: Dict[str, str] = {}
        candidates: List[str] = []
        raw_mode = bool(self.adapter.pretty_off)
        scopes = self._client.request("scopes", {"frameId": frame_id}).get("scopes", [])
        wanted = [s for s in scopes if any(w in s.get("name", "").lower() for w in ("local", "argument"))]
        if raw_mode:
            self._repl(self.adapter.pretty_off, frame_id)
        try:
            for scope in wanted or scopes[:1]:
                for var in self._variables(scope["variablesReference"]):
                    name = var.get("name", "")
                    if (name.startswith(("__", "~")) or name in _SKIP_VARIABLE_NAMES
                            or var.get("type") in _SKIP_VARIABLE_TYPES):
                        continue
                    value = var.get("value", "")
                    if (not value or value.endswith("{...}")) and var.get("variablesReference"):
                        value = self._expand(var["variablesReference"], value)
                        candidates.append(name)
                    out[name] = _short(value)
        finally:
            if raw_mode:
                self._repl(self.adapter.pretty_on, frame_id)
        if raw_mode:
            for name in candidates:
                pretty = self._pretty(name, function, frame_id)
                if pretty is not None:
                    out[name] = _short(pretty)
        return out

    # ---- one stop -> trace events
    def _on_stop(self, body: Dict[str, Any]) -> bool:
        """Record the stop. Returns False if it should be skipped (not user code)."""
        thread = body.get("threadId")
        if thread is None:
            threads = self._client.request("threads").get("threads", [])
            thread = threads[0]["id"] if threads else 1
        self._thread = thread
        frames = self._client.request("stackTrace", {"threadId": thread, "levels": MAX_STACK}).get("stackFrames", [])
        if not frames or not self._is_user(frames[0]):
            return False
        self._reached_user_code = True
        user = [f for f in reversed(frames) if self._is_user(f)]  # bottom first
        names = [f["name"] for f in user]
        common = 0
        while (common < len(self._stack) and common < len(names)
               and self._stack[common]["name"] == names[common]):
            common += 1

        for node in reversed(self._stack[common:]):  # functions we left
            self._emit("return", node, {}, depth=len(self._stack))
            self._stack.pop()
        top_frame = user[-1]
        variables = self._locals(top_frame["id"], top_frame["name"])
        pushed = False
        for frame in user[common:]:  # functions we entered
            node = {"fid": self._next_fid, "name": frame["name"], "line": frame.get("line", 0),
                    "file": self._file_index(frame["source"]["path"]), "snap": {}}
            self._next_fid += 1
            self._stack.append(node)
            is_top = frame is top_frame
            node["snap"] = dict(variables) if is_top else {}
            self._emit("call", node, dict(node["snap"]))
            pushed = True
        if pushed:
            return True

        node = self._stack[-1]
        node["line"] = top_frame.get("line", node["line"])
        old = node["snap"]
        changed = {k: v for k, v in variables.items() if old.get(k) != v}
        gone = [k for k in old if k not in variables]
        node["snap"] = variables
        reason = body.get("reason")
        if reason == "exception":
            self._emit("exception", node, changed, gone, r=_short(body.get("text") or body.get("description") or "exception"))
        elif (not changed and not gone and self._outside == 0 and getattr(self, "_last_line", None) == node["line"]
              and getattr(self, "_last_fid", None) == node["fid"]):
            pass  # landed back on the same line after stepping out of library code
        else:
            self._emit("line", node, changed, gone)
        self._last_line, self._last_fid = node["line"], node["fid"]
        return True

    # ---- main loop
    def run(self) -> Trace:
        try:
            self._client = self._connect()
            self._session()
        except DapError as exc:
            self.error = str(exc)
        finally:
            self._close()
        for path in self.trace.files:
            try:
                with open(path, encoding="utf-8") as fh:
                    self.trace.sources[path] = fh.read()
            except (OSError, UnicodeDecodeError):
                self.trace.sources[path] = ""
        self.trace.meta = {"language": self.adapter.language, "script": self.adapter.launch.get("program"),
                           "adapter": os.path.basename(self.adapter.command[0]), "events": len(self.trace.events),
                           "truncated": self.truncated, "error": self.error}
        return self.trace

    def _session(self) -> None:
        c = self._client
        c.request("initialize", {"adapterID": self.adapter.adapter_id, "clientID": "timewarp",
                                 "linesStartAt1": True, "columnsStartAt1": True, "pathFormat": "path"},
                  timeout=LAUNCH_TIMEOUT)
        launch_seq = c.send("launch", self.adapter.launch)
        launch_done = False
        if self.adapter.launch_first:
            c.wait(launch_seq, LAUNCH_TIMEOUT)
            launch_done = True
        # Adapters differ: some send `initialized` right away, some answer launch first.
        deadline = time.time() + LAUNCH_TIMEOUT
        while time.time() < deadline:
            if launch_done or c._waiters[launch_seq][0].is_set():
                launch_done = True
                break
            try:
                ev = c.events.get(timeout=0.2)
            except queue.Empty:
                continue
            if ev["event"] == "initialized":
                break
            self._handle_passive(ev)
        else:
            raise DapError("debug adapter never became ready")
        if self.adapter.entry_function:
            try:
                c.request("setFunctionBreakpoints", {"breakpoints": [{"name": self.adapter.entry_function}]})
            except DapError:
                pass
        if self.adapter.language == "python":
            try:
                c.request("setExceptionBreakpoints", {"filters": ["uncaught"]})
            except DapError:
                pass
        c.request("configurationDone")
        self._running = True
        if not launch_done:
            c.wait(launch_seq, LAUNCH_TIMEOUT)

        stop_wait = LAUNCH_TIMEOUT
        exited_at = None
        while True:
            try:
                ev = c.events.get(timeout=stop_wait if exited_at is None else 2.0)
            except queue.Empty:
                if exited_at is not None:
                    break
                raise DapError("timed out waiting for the program to stop")
            name = ev["event"]
            if name in ("terminated", "__closed__"):
                break
            if name == "exited":
                exited_at = time.time()
                continue
            if name != "stopped":
                self._handle_passive(ev)
                continue
            stop_wait = REQUEST_TIMEOUT
            body = ev.get("body") or {}
            if len(self.trace.events) >= self.max_events:
                self.truncated = True
                break
            recorded = self._on_stop(body)
            self._outside = 0 if recorded else self._outside + 1
            thread = getattr(self, "_thread", body.get("threadId") or 1)
            if recorded:
                command = "stepIn"
            elif not self._reached_user_code or self._outside > 3:
                command = "continue"
            else:
                command = "stepOut"
            try:
                c.request(command, {"threadId": thread}, timeout=REQUEST_TIMEOUT)
            except DapError as exc:
                if command != "stepIn":
                    raise
                # cannot step any further (e.g. program is finishing)
                self._log(str(exc))
                try:
                    c.request("continue", {"threadId": thread})
                except DapError:
                    break
        # close the call tree for whatever was still running
        for node in reversed(self._stack):
            self._emit("return", node, {}, depth=len(self._stack))
            self._stack.pop()

    def _add_output(self, text: str) -> None:
        with self._out_lock:
            self.trace.output.append([len(self.trace.events), text])

    def _handle_passive(self, ev: Dict[str, Any]) -> None:
        if ev["event"] == "output":
            body = ev.get("body") or {}
            if self._running and body.get("category") == "stdout" and body.get("output"):
                self._add_output(body["output"])


def record_dap(language: str, program: str, args: Optional[List[str]] = None,
               root: Optional[str] = None, max_events: int = 100_000,
               adapter: Optional[Adapter] = None, log=None) -> Trace:
    """Record `program` by driving a debug adapter. Returns the trace."""
    program = os.path.realpath(program)
    root = os.path.realpath(root or os.path.dirname(program))
    adapter = adapter or preset(language, program, list(args or []), root)
    return DapRecorder(adapter, root, max_events=max_events, log=log).run()
