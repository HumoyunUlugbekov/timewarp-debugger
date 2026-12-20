"""Turns a sequence of debugger stops into trace events.

Recorders that observe a program one stop at a time (the Debug Adapter Protocol
recorder, the Node.js one) tell this class where the program is after each step:
the user-code call stack and the variables of the top frame. By comparing the
stack with the previous one it works out whether the program called a function,
returned from one, or just moved to the next line, and emits the same events as
the built-in Python tracer. Frames are matched by position and function name,
because debuggers do not give frames a stable identity across stops.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from .trace import Trace


class StackRecorder:
    def __init__(self, root: str, max_events: int):
        self.root = os.path.realpath(root)
        self.max_events = max_events
        self.trace = Trace()
        self.truncated = False
        self.error: Optional[str] = None
        self._file_idx: Dict[str, int] = {}
        self._stack: List[Dict[str, Any]] = []  # our view of the call stack, bottom first
        self._next_fid = 0
        self._last_line: Optional[int] = None
        self._last_fid: Optional[int] = None

    # ---- helpers
    def is_user_path(self, path: Optional[str]) -> bool:
        if not path:
            return False
        real = os.path.realpath(path)
        return real.startswith(self.root + os.sep) and "site-packages" not in real and "node_modules" not in real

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

    @property
    def full(self) -> bool:
        return len(self.trace.events) >= self.max_events

    # ---- one stop -> trace events
    def record_stop(self, frames: List[Dict[str, Any]], variables: Dict[str, str],
                    reason: Optional[str] = None, text: Optional[str] = None, dedupe: bool = True) -> None:
        """`frames`: user-code frames, bottom first, each {"name", "path", "line"};
        `variables`: the top frame's variables as {name: short text}."""
        names = [f["name"] for f in frames]
        common = 0
        while (common < len(self._stack) and common < len(names)
               and self._stack[common]["name"] == names[common]):
            common += 1

        for node in reversed(self._stack[common:]):  # functions we left
            self._emit("return", node, {}, depth=len(self._stack))
            self._stack.pop()
        top = frames[-1]
        pushed = False
        for frame in frames[common:]:  # functions we entered
            node = {"fid": self._next_fid, "name": frame["name"], "line": frame.get("line", 0),
                    "file": self._file_index(frame["path"]), "snap": {}}
            self._next_fid += 1
            self._stack.append(node)
            node["snap"] = dict(variables) if frame is top else {}
            self._emit("call", node, dict(node["snap"]))
            pushed = True
        if pushed:
            return

        node = self._stack[-1]
        node["line"] = top.get("line", node["line"])
        old = node["snap"]
        changed = {k: v for k, v in variables.items() if old.get(k) != v}
        gone = [k for k in old if k not in variables]
        node["snap"] = variables
        if reason == "exception":
            self._emit("exception", node, changed, gone, r=text or "exception")
        elif not changed and not gone and dedupe and self._last_line == node["line"] and self._last_fid == node["fid"]:
            pass  # landed back on the same line after stepping out of library code
        else:
            self._emit("line", node, changed, gone)
        self._last_line, self._last_fid = node["line"], node["fid"]

    def close_open_frames(self) -> None:
        """Close the call tree for whatever was still running."""
        for node in reversed(self._stack):
            self._emit("return", node, {}, depth=len(self._stack))
            self._stack.pop()

    def finish(self, meta: Dict[str, Any]) -> Trace:
        """Attach the source code of every recorded file and the metadata."""
        for path in self.trace.files:
            try:
                with open(path, encoding="utf-8") as fh:
                    self.trace.sources[path] = fh.read()
            except (OSError, UnicodeDecodeError):
                self.trace.sources[path] = ""
        meta.update({"events": len(self.trace.events), "truncated": self.truncated, "error": self.error})
        self.trace.meta = meta
        return self.trace
