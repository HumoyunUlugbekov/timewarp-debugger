"""Language-independent trace format.

A trace is a flat list of events. Every event stores only what *changed*
in its frame since the previous event of that frame (delta encoding), so
traces stay small even when a program runs for a long time.

Event keys (short, to keep files compact):

    k  kind: "call" | "line" | "return" | "exception"
    f  index into Trace.files
    l  line number
    n  function name
    i  frame id (unique per call)
    d  call depth (1 = top level)
    c  variables that changed: {name: repr}
    x  names that disappeared (optional)
    r  return value / exception text (optional)

Nothing here knows about Python. Other language recorders only have to
produce the same events.
"""

from __future__ import annotations

import gzip
import json
from dataclasses import dataclass, field
from typing import Any, Dict, List

FORMAT_VERSION = 1


@dataclass
class Trace:
    files: List[str] = field(default_factory=list)
    sources: Dict[str, str] = field(default_factory=dict)
    events: List[Dict[str, Any]] = field(default_factory=list)
    # [step, text]: text written to stdout right before event `step`
    output: List[List[Any]] = field(default_factory=list)
    meta: Dict[str, Any] = field(default_factory=dict)

    def __len__(self) -> int:
        return len(self.events)

    # ------------------------------------------------------------------ io
    def save(self, path: str) -> int:
        """Write a gzip-compressed JSON-lines file. Returns bytes written."""
        header = {
            "version": FORMAT_VERSION,
            "files": self.files,
            "sources": self.sources,
            "meta": self.meta,
        }
        with gzip.open(path, "wt", encoding="utf-8") as fh:
            fh.write(json.dumps(header, separators=(",", ":")) + "\n")
            for ev in self.events:
                fh.write(json.dumps(ev, separators=(",", ":")) + "\n")
            fh.write(json.dumps({"output": self.output}, separators=(",", ":")) + "\n")
        import os

        return os.path.getsize(path)

    @classmethod
    def load(cls, path: str) -> "Trace":
        trace = cls()
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            header = json.loads(fh.readline())
            if header.get("version") != FORMAT_VERSION:
                raise ValueError("unsupported trace version: %r" % header.get("version"))
            trace.files = header["files"]
            trace.sources = header["sources"]
            trace.meta = header["meta"]
            for line in fh:
                obj = json.loads(line)
                if "k" in obj:
                    trace.events.append(obj)
                elif "output" in obj:
                    trace.output = obj["output"]
        return trace
