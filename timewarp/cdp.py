"""JavaScript recorder: drives Node.js through its built-in inspector (Chrome DevTools Protocol).

Node can pause a program and report its call stack and variables over a WebSocket, so
this recorder needs nothing but Node itself. It is a small WebSocket client written
with the standard library, plus the same stepping loop as the DAP recorder: step into
every line, read the stack and the top frame's variables, and let `StackRecorder`
turn the stops into trace events.
"""

from __future__ import annotations

import base64
import json
import os
import queue
import re
import shutil
import socket
import struct
import subprocess
import threading
from typing import Any, Dict, List, Optional
from urllib.parse import unquote, urlparse

from .stackrecorder import StackRecorder
from .trace import Trace

TIMEOUT = 30.0
MODULE_WRAPPER_NAMES = {"exports", "require", "module", "__filename", "__dirname"}


class CdpError(Exception):
    pass


# ------------------------------------------------------------- websocket
class WebSocket:
    """Just enough of RFC 6455 for a local, unencrypted connection."""

    def __init__(self, host: str, port: int, path: str):
        self.sock = socket.create_connection((host, port), timeout=TIMEOUT)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(("GET %s HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (path, host, port, key)).encode())
        self._buf = b""
        header = self._read_until(b"\r\n\r\n")
        if b" 101 " not in header.split(b"\r\n")[0]:
            raise CdpError("WebSocket handshake failed: %r" % header[:80])
        self.sock.settimeout(None)
        self._lock = threading.Lock()

    def _read_until(self, marker: bytes) -> bytes:
        while marker not in self._buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise CdpError("connection closed")
            self._buf += chunk
        head, _, self._buf = self._buf.partition(marker)
        return head

    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise CdpError("connection closed")
            self._buf += chunk
        data, self._buf = self._buf[:n], self._buf[n:]
        return data

    def send(self, text: str) -> None:
        payload = text.encode("utf-8")
        head = bytearray([0x81])  # FIN + text frame
        n = len(payload)
        if n < 126:
            head.append(0x80 | n)
        elif n < 65536:
            head.append(0x80 | 126)
            head += struct.pack(">H", n)
        else:
            head.append(0x80 | 127)
            head += struct.pack(">Q", n)
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        with self._lock:
            self.sock.sendall(bytes(head) + mask + masked)

    def recv(self) -> Optional[str]:
        """Next text message, or None when the connection is closed."""
        message = b""
        try:
            while True:
                b1, b2 = self._read_exact(2)
                opcode, length = b1 & 0x0F, b2 & 0x7F
                if length == 126:
                    length = struct.unpack(">H", self._read_exact(2))[0]
                elif length == 127:
                    length = struct.unpack(">Q", self._read_exact(8))[0]
                data = self._read_exact(length)  # server frames are not masked
                if opcode == 8:
                    return None
                if opcode == 9:  # ping -> pong
                    with self._lock:
                        self.sock.sendall(bytes([0x8A, 0x80]) + os.urandom(4))
                    continue
                message += data
                if b1 & 0x80 and opcode in (0, 1):
                    return message.decode("utf-8", "replace")
        except (CdpError, OSError):
            return None

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


# ------------------------------------------------------------ cdp client
class CdpClient:
    def __init__(self, ws: WebSocket):
        self.ws = ws
        self._id = 0
        self._waiters: Dict[int, List[Any]] = {}
        self.events: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        threading.Thread(target=self._read_loop, daemon=True).start()

    def _read_loop(self) -> None:
        while True:
            text = self.ws.recv()
            if text is None:
                break
            msg = json.loads(text)
            if "id" in msg:
                waiter = self._waiters.get(msg["id"])
                if waiter:
                    waiter[1] = msg
                    waiter[0].set()
            else:
                self.events.put(msg)
        self.events.put({"method": "__closed__"})
        for waiter in list(self._waiters.values()):
            waiter[0].set()

    def call(self, method: str, params: Optional[Dict[str, Any]] = None, timeout: float = TIMEOUT) -> Dict[str, Any]:
        self._id += 1
        mid = self._id
        waiter = self._waiters[mid] = [threading.Event(), None]
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        if not waiter[0].wait(timeout):
            raise CdpError("timed out waiting for Node (%s)" % method)
        self._waiters.pop(mid, None)
        resp = waiter[1]
        if resp is None:
            raise CdpError("Node closed the connection")
        if "error" in resp:
            raise CdpError("%s failed: %s" % (method, resp["error"].get("message")))
        return resp.get("result", {})


# ----------------------------------------------------------- value text
def _preview_value(prop: Dict[str, Any]) -> str:
    if prop.get("type") == "string":
        return json.dumps(prop.get("value", ""), ensure_ascii=False)
    if prop.get("type") == "object" and prop.get("subtype") == "null":
        return "null"
    if prop.get("type") == "boolean":
        return str(prop.get("value", "")).lower()
    return str(prop.get("value", ""))


def value_text(value: Dict[str, Any]) -> str:
    """Short, readable text for a CDP RemoteObject."""
    kind, sub = value.get("type"), value.get("subtype")
    if kind == "string":
        return json.dumps(value.get("value", ""), ensure_ascii=False)
    if kind == "boolean":
        return "true" if value.get("value") else "false"
    if kind in ("number", "bigint"):
        return str(value.get("description", value.get("value")))
    if kind == "undefined":
        return "undefined"
    if kind == "symbol":
        return value.get("description", "Symbol()")
    if sub == "null":
        return "null"
    desc = value.get("description") or value.get("className") or kind or ""
    if kind == "function":
        return desc.split("\n")[0][:40]
    preview = value.get("preview")
    if not preview:
        return desc
    props = preview.get("properties", [])
    more = ", …" if preview.get("overflow") else ""
    if sub == "array":
        return "[" + ", ".join(_preview_value(p) for p in props) + more + "]"
    if sub in ("map", "set"):
        entries = preview.get("entries", [])
        body = ", ".join(("%s => %s" % (_preview_value(e["key"]), _preview_value(e["value"])))
                         if "key" in e else _preview_value(e["value"]) for e in entries)
        return "%s {%s%s}" % (desc, body, more)
    if props:
        body = ", ".join("%s: %s" % (p["name"], _preview_value(p)) for p in props)
        prefix = "" if desc == "Object" else desc + " "
        return "%s{%s%s}" % (prefix, body, more)
    return desc


def _file_path(url: str) -> Optional[str]:
    if url.startswith("file://"):
        return unquote(urlparse(url).path)
    return None


# --------------------------------------------------------------- recorder
class NodeRecorder(StackRecorder):
    def __init__(self, script: str, args: List[str], root: str, max_events: int = 100_000, log=None):
        super().__init__(root, max_events)
        self.script, self.args = os.path.realpath(script), list(args)
        self._log = log or (lambda msg: None)
        self._proc: Optional[subprocess.Popen] = None
        self._client: Optional[CdpClient] = None
        self._scripts: Dict[str, str] = {}  # scriptId -> url
        self._running = False
        self._reached_user_code = False
        self._outside = 0
        self._out_lock = threading.Lock()
        self._stderr_tail = ""

    def _add_output(self, text: str) -> None:
        with self._out_lock:
            self.trace.output.append([len(self.trace.events), text])

    def _pump(self, stream, record: bool) -> None:
        try:
            for raw in iter(stream.readline, b""):
                if record and self._running:
                    self._add_output(raw.decode("utf-8", "replace"))
        except (OSError, ValueError):
            pass

    def _start(self) -> CdpClient:
        node = shutil.which("node")
        if not node:
            raise CdpError("Node.js not found (install it from nodejs.org)")
        self._proc = subprocess.Popen([node, "--inspect-brk=127.0.0.1:0", self.script] + self.args,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=self.root)
        url = None
        err_lines: List[str] = []
        for raw in iter(self._proc.stderr.readline, b""):
            line = raw.decode("utf-8", "replace")
            err_lines.append(line)
            m = re.search(r"ws://([\d.]+):(\d+)(/\S+)", line)
            if m:
                url = m.groups()
                break
        if not url:
            raise CdpError("Node did not start the inspector: " + "".join(err_lines)[:300])
        threading.Thread(target=self._pump, args=(self._proc.stdout, True), daemon=True).start()
        client = CdpClient(WebSocket(url[0], int(url[1]), url[2]))
        threading.Thread(target=self._watch_stderr, args=(client,), daemon=True).start()
        return client

    def _watch_stderr(self, client: CdpClient) -> None:
        """When the script ends, Node waits for the debugger instead of exiting: that is our end signal."""
        try:
            for raw in iter(self._proc.stderr.readline, b""):
                text = raw.decode("utf-8", "replace")
                if "Waiting for the debugger to disconnect" in text:
                    client.events.put({"method": "__closed__"})
                elif text.strip() and not text.startswith(("Debugger", "For help", "Debugger attached")):
                    self._stderr_tail = (self._stderr_tail + text)[-400:]
        except (OSError, ValueError):
            pass

    # ---- one pause
    def _scope_variables(self, frame: Dict[str, Any], module_level: bool) -> Dict[str, str]:
        out: Dict[str, str] = {}
        for scope in frame.get("scopeChain", []):
            if scope["type"] not in ("local", "block", "catch", "module"):
                continue
            object_id = scope["object"].get("objectId")
            if not object_id:
                continue
            props = self._client.call("Runtime.getProperties", {
                "objectId": object_id, "ownProperties": True, "generatePreview": True}).get("result", [])
            for prop in props:
                name, value = prop["name"], prop.get("value")
                if value is None or value.get("type") == "function" or name in ("arguments",):
                    continue
                if module_level and name in MODULE_WRAPPER_NAMES:
                    continue
                out.setdefault(name, value_text(value)[:80])
        return out

    def _on_pause(self, params: Dict[str, Any]) -> bool:
        frames = params.get("callFrames", [])
        user = []
        for index, cf in enumerate(frames):
            path = _file_path(self._scripts.get(cf["location"]["scriptId"], ""))
            if self.is_user_path(path):
                user.append((index, cf, path))
        if not frames or not user or user[0][0] != 0:
            return False  # the top frame is not user code
        self._reached_user_code = True
        user.reverse()  # bottom first
        shaped = []
        for position, (_, cf, path) in enumerate(user):
            name = cf.get("functionName") or ("<module>" if position == 0 else "<anonymous>")
            shaped.append({"name": name, "path": path, "line": cf["location"]["lineNumber"] + 1})
        top_cf = user[-1][1]
        variables = self._scope_variables(top_cf, module_level=shaped[-1]["name"] == "<module>")
        reason = params.get("reason")
        text = ((params.get("data") or {}).get("description") or "exception").split("\n")[0][:80]
        self.record_stop(shaped, variables, reason="exception" if reason in ("exception", "promiseRejection") else reason,
                         text=text, dedupe=self._outside == 0)
        return True

    def run(self) -> Trace:
        try:
            self._client = self._start()
            self._session()
        except CdpError as exc:
            self.error = str(exc)
        finally:
            if self._client:
                self._client.ws.close()
            if self._proc and self._proc.poll() is None:
                self._proc.kill()
        return self.finish({"language": "javascript", "script": self.script, "adapter": "node inspector"})

    def _session(self) -> None:
        c = self._client
        c.call("Runtime.enable")
        c.call("Debugger.enable")
        c.call("Debugger.setPauseOnExceptions", {"state": "uncaught"})
        c.call("Runtime.runIfWaitingForDebugger")
        self._running = True
        while True:
            try:
                ev = c.events.get(timeout=TIMEOUT)
            except queue.Empty:
                raise CdpError("timed out waiting for the program to pause")
            method = ev.get("method")
            if method == "__closed__":
                break
            if method == "Debugger.scriptParsed":
                p = ev["params"]
                self._scripts[p["scriptId"]] = p.get("url", "")
                continue
            if method != "Debugger.paused":
                continue
            if self.full:
                self.truncated = True
                break
            recorded = self._on_pause(ev["params"])
            self._outside = 0 if recorded else self._outside + 1
            if recorded:
                step = "Debugger.stepInto"
            elif not self._reached_user_code or self._outside > 3:
                step = "Debugger.resume"
            else:
                step = "Debugger.stepOut"
            try:
                c.call(step)
            except CdpError:
                break
        self.close_open_frames()


def record_node(program: str, args: Optional[List[str]] = None, root: Optional[str] = None,
                max_events: int = 100_000, log=None) -> Trace:
    """Record a JavaScript program by driving Node's inspector."""
    program = os.path.realpath(program)
    return NodeRecorder(program, list(args or []), root or os.path.dirname(program), max_events, log).run()
