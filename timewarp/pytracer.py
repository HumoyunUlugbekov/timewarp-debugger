"""Python recorder built on sys.settrace."""

from __future__ import annotations

import os
import reprlib
import runpy
import sys
import traceback
import types
from typing import Dict, List, Optional

from .trace import Trace

_PKG_DIR = os.path.dirname(os.path.realpath(__file__))
_SKIP_TYPES = (types.ModuleType, types.FunctionType, types.BuiltinFunctionType, type)

_repr = reprlib.Repr()
_repr.maxstring = 80
_repr.maxother = 80
_repr.maxlist = 12
_repr.maxtuple = 12
_repr.maxdict = 12
_repr.maxset = 12
_repr.maxlevel = 3


def short_repr(value) -> str:
    try:
        return _repr.repr(value)
    except Exception:  # a broken __repr__ must never break the recording
        return "<unreprable %s>" % type(value).__name__


class _Tee:
    """Wraps stdout: passes text through and records it with its step."""

    def __init__(self, real, recorder: "Recorder"):
        self._real = real
        self._rec = recorder

    def write(self, text):
        if text:
            self._rec.trace.output.append([len(self._rec.trace.events), text])
        return self._real.write(text)

    def __getattr__(self, name):
        return getattr(self._real, name)


class Recorder:
    def __init__(self, root: str, max_events: int = 500_000):
        self.root = os.path.realpath(root)
        self.max_events = max_events
        self.trace = Trace()
        self.truncated = False
        self._want_cache: Dict[str, bool] = {}
        self._file_idx: Dict[str, int] = {}
        self._frame_ids: Dict[int, int] = {}
        self._snap: Dict[int, Dict[str, str]] = {}
        self._next_fid = 0
        self._depth = 0
        self._stopped = False

    # ------------------------------------------------------------ helpers
    def _want(self, filename: str) -> bool:
        hit = self._want_cache.get(filename)
        if hit is not None:
            return hit
        ok = False
        if filename and not filename.startswith("<"):
            real = os.path.realpath(filename)
            ok = (
                real.startswith(self.root + os.sep)
                and not real.startswith(_PKG_DIR + os.sep)
                and "site-packages" not in real
                and "dist-packages" not in real
            )
        self._want_cache[filename] = ok
        return ok

    def _file_index(self, filename: str) -> int:
        real = os.path.realpath(filename)
        idx = self._file_idx.get(real)
        if idx is None:
            idx = len(self.trace.files)
            self._file_idx[real] = idx
            self.trace.files.append(real)
        return idx

    @staticmethod
    def _snapshot(frame) -> Dict[str, str]:
        out = {}
        for name, value in frame.f_locals.items():
            if name.startswith("__") or isinstance(value, _SKIP_TYPES):
                continue
            out[name] = short_repr(value)
        return out

    def _emit(self, kind: str, frame, c, x=None, r=None):
        if len(self.trace.events) >= self.max_events:
            self.truncated = True
            self._stopped = True
            sys.settrace(None)
            return
        ev = {
            "k": kind,
            "f": self._file_index(frame.f_code.co_filename),
            "l": frame.f_lineno,
            "n": frame.f_code.co_name,
            "i": self._frame_ids.get(id(frame), -1),
            "d": self._depth,
            "c": c,
        }
        if x:
            ev["x"] = x
        if r is not None:
            ev["r"] = r
        self.trace.events.append(ev)

    def _diff(self, fid: int, frame):
        old = self._snap.get(fid, {})
        new = self._snapshot(frame)
        self._snap[fid] = new
        changed = {k: v for k, v in new.items() if old.get(k) != v}
        gone = [k for k in old if k not in new]
        return changed, gone

    # ------------------------------------------------------- trace hooks
    def global_trace(self, frame, event, arg):
        if self._stopped or event != "call" or not self._want(frame.f_code.co_filename):
            return None
        fid = self._next_fid
        self._next_fid += 1
        self._frame_ids[id(frame)] = fid
        self._depth += 1
        snap = self._snapshot(frame)
        self._snap[fid] = snap
        self._emit("call", frame, dict(snap))
        return self.local_trace

    def local_trace(self, frame, event, arg):
        if self._stopped:
            return None
        fid = self._frame_ids.get(id(frame))
        if fid is None:
            return None
        if event == "line":
            changed, gone = self._diff(fid, frame)
            self._emit("line", frame, changed, gone)
        elif event == "exception":
            changed, gone = self._diff(fid, frame)
            exc_type, exc_val, _tb = arg
            self._emit("exception", frame, changed, gone, "%s: %s" % (exc_type.__name__, exc_val))
        elif event == "return":
            changed, gone = self._diff(fid, frame)
            self._emit("return", frame, changed, gone, short_repr(arg))
            self._depth -= 1
            self._frame_ids.pop(id(frame), None)
            self._snap.pop(fid, None)
        return self.local_trace


def record(script: str, args: Optional[List[str]] = None, max_events: int = 500_000) -> Trace:
    """Run `script` and return the recorded trace."""
    script = os.path.realpath(script)
    if not os.path.isfile(script):
        raise FileNotFoundError(script)
    rec = Recorder(os.path.dirname(script), max_events=max_events)

    old_argv, old_path, old_stdout = sys.argv, list(sys.path), sys.stdout
    sys.argv = [script] + list(args or [])
    sys.path.insert(0, os.path.dirname(script))
    sys.stdout = _Tee(old_stdout, rec)
    error = None
    sys.settrace(rec.global_trace)
    try:
        runpy.run_path(script, run_name="__main__")
    except SystemExit:
        pass
    except BaseException:  # the program crashed: keep the trace anyway
        error = traceback.format_exc()
    finally:
        sys.settrace(None)
        sys.stdout = old_stdout
        sys.argv, sys.path[:] = old_argv, old_path

    for path in rec.trace.files:
        try:
            with open(path, encoding="utf-8") as fh:
                rec.trace.sources[path] = fh.read()
        except (OSError, UnicodeDecodeError):
            rec.trace.sources[path] = ""
    rec.trace.meta = {
        "language": "python",
        "script": script,
        "python": sys.version.split()[0],
        "events": len(rec.trace.events),
        "truncated": rec.truncated,
        "error": error,
    }
    return rec.trace
