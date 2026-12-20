"""Java recorder: drives the JVM through the JDK's own debug interface (JDI).

`java/JdiTracer.java` (compiled on first use with the JDK) launches the program,
steps through every line and prints one JSON object per stop. This module reads
those lines and hands them to `StackRecorder`. Needs a JDK (javac), nothing else.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from typing import List, Optional

from .stackrecorder import StackRecorder
from .trace import Trace

HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "java", "JdiTracer.java")


class JdiError(Exception):
    pass


def _run(cmd: List[str], cwd: Optional[str] = None) -> None:
    done = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)
    if done.returncode != 0:
        raise JdiError("%s failed:\n%s" % (cmd[0], (done.stderr or done.stdout)[-800:]))


class JavaRecorder(StackRecorder):
    def __init__(self, source: str, args: List[str], root: str, max_events: int = 100_000, log=None):
        super().__init__(root, max_events)
        self.source, self.args = os.path.realpath(source), list(args)
        self._log = log or (lambda msg: None)

    def run(self) -> Trace:
        tmp = tempfile.mkdtemp(prefix="timewarp-java-")
        proc = None
        try:
            for tool in ("javac", "java"):
                if not shutil.which(tool):
                    raise JdiError("%s not found (a JDK is needed)" % tool)
            classes = os.path.join(tmp, "classes")
            helper = os.path.join(tmp, "helper")
            os.makedirs(classes)
            os.makedirs(helper)
            _run(["javac", "-g", "-d", classes, self.source])
            _run(["javac", "--add-modules", "jdk.jdi", "-d", helper, HELPER])

            with open(self.source, encoding="utf-8") as fh:
                text = fh.read()
            package = re.search(r"^\s*package\s+([\w.]+)\s*;", text, re.M)
            name = os.path.splitext(os.path.basename(self.source))[0]
            main_class = (package.group(1) + "." if package else "") + name
            source_root = os.path.dirname(self.source)
            if package:  # the root of the package tree is above the file
                for _ in package.group(1).split("."):
                    source_root = os.path.dirname(source_root)

            proc = subprocess.Popen(
                ["java", "--add-modules", "jdk.jdi", "-cp", helper, "JdiTracer", classes, source_root, main_class] + self.args,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            err = []
            threading.Thread(target=lambda: err.append(proc.stderr.read().decode("utf-8", "replace")), daemon=True).start()
            for raw in iter(proc.stdout.readline, b""):
                msg = json.loads(raw)
                if "out" in msg:
                    self.trace.output.append([len(self.trace.events), msg["out"]])
                elif "frames" in msg:
                    if self.full:
                        self.truncated = True
                        break
                    self.record_stop(msg["frames"], msg["vars"], reason=msg.get("reason"), text=msg.get("text"))
                elif msg.get("done"):
                    break
            self.close_open_frames()
            if proc.poll() is None and not self.truncated:
                proc.wait(10)
        except JdiError as exc:
            self.error = str(exc)
        finally:
            if proc and proc.poll() is None:
                proc.kill()
            shutil.rmtree(tmp, ignore_errors=True)
        return self.finish({"language": "java", "script": self.source, "adapter": "JDI"})


def record_java(program: str, args: Optional[List[str]] = None, root: Optional[str] = None,
                max_events: int = 100_000, log=None) -> Trace:
    program = os.path.realpath(program)
    return JavaRecorder(program, list(args or []), root or os.path.dirname(program), max_events, log).run()
