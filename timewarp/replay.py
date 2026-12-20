"""Replay engine: rebuild program state at any step of a trace."""

from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional

from .trace import Trace

CHECKPOINT_EVERY = 256


def _apply(stack: List[Dict[str, Any]], ev: Dict[str, Any]) -> None:
    """Advance `stack` (list of frames) by one event, in place."""
    # A frame that returned at the previous step disappears now.
    if stack and stack[-1].get("done"):
        stack.pop()
    kind = ev["k"]
    if kind == "call":
        stack.append(
            {"fid": ev["i"], "name": ev["n"], "file": ev["f"], "line": ev["l"], "vars": dict(ev["c"])}
        )
        return
    frame = stack[-1]
    frame["line"] = ev["l"]
    frame["vars"].update(ev["c"])
    for name in ev.get("x", ()):
        frame["vars"].pop(name, None)
    if kind == "return":
        frame["done"] = True
        frame["ret"] = ev.get("r")
    elif kind == "exception":
        frame["exc"] = ev.get("r")


class Replay:
    def __init__(self, trace: Trace):
        self.trace = trace
        self._checkpoints: Dict[int, List[Dict[str, Any]]] = {}
        stack: List[Dict[str, Any]] = []
        for step, ev in enumerate(trace.events):
            if step % CHECKPOINT_EVERY == 0:
                self._checkpoints[step] = copy.deepcopy(stack)
            _apply(stack, ev)

    def __len__(self) -> int:
        return len(self.trace.events)

    # -------------------------------------------------------------- state
    def stack_at(self, step: int) -> List[Dict[str, Any]]:
        step = self._clamp(step)
        base = step - step % CHECKPOINT_EVERY
        stack = copy.deepcopy(self._checkpoints[base])
        for s in range(base, step + 1):
            _apply(stack, self.trace.events[s])
        return stack

    def output_at(self, step: int) -> str:
        step = self._clamp(step)
        last = step == len(self) - 1
        return "".join(t for s, t in self.trace.output if s <= step or last)

    def state_at(self, step: int) -> Dict[str, Any]:
        step = self._clamp(step)
        ev = self.trace.events[step]
        return {
            "step": step,
            "total": len(self),
            "event": ev["k"],
            "file": ev["f"],
            "line": ev["l"],
            "function": ev["n"],
            "stack": self.stack_at(step),
            "output": self.output_at(step),
        }

    def _clamp(self, step: int) -> int:
        if not self.trace.events:
            raise IndexError("empty trace")
        return max(0, min(int(step), len(self) - 1))

    # ------------------------------------------------------------ history
    def history(self, name: str, function: Optional[str] = None) -> List[Dict[str, Any]]:
        """Every step at which variable `name` got a new value."""
        out = []
        for step, ev in enumerate(self.trace.events):
            if name in ev["c"] and (function is None or ev["n"] == function):
                out.append({"step": step, "value": ev["c"][name], "line": ev["l"], "function": ev["n"]})
        return out

    # ---------------------------------------------------------- call tree
    def call_tree(self) -> List[Dict[str, Any]]:
        roots: List[Dict[str, Any]] = []
        open_nodes: List[Dict[str, Any]] = []
        for step, ev in enumerate(self.trace.events):
            if ev["k"] == "call":
                node = {"name": ev["n"], "file": ev["f"], "line": ev["l"], "start": step, "end": step, "children": []}
                (open_nodes[-1]["children"] if open_nodes else roots).append(node)
                open_nodes.append(node)
            elif ev["k"] == "return" and open_nodes:
                node = open_nodes.pop()
                node["end"] = step
                node["ret"] = ev.get("r")
        for node in open_nodes:  # trace was cut off
            node["end"] = len(self) - 1
        return roots
