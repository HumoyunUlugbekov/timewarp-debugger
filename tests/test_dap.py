import json
import os
import re
import shutil
import subprocess
import sys

import pytest

from timewarp import Replay
from timewarp.dap import Adapter, DapError, preset, record_dap

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
EXAMPLES = os.path.join(ROOT, "examples")


# ------------------------------------------------- fake adapter: always runs
def _fake_trace(tmp_path, stops):
    src = tmp_path / "prog.py"
    src.write_text("\n".join("line %d" % i for i in range(1, 20)) + "\n")
    script = tmp_path / "script.json"
    for stop in stops:
        for frame in stop["frames"]:
            frame["path"] = frame.get("path") or str(src)
    script.write_text(json.dumps({"stops": stops}))
    os.environ["FAKE_SCRIPT"] = str(script)
    adapter = Adapter("fake", [sys.executable, os.path.join(HERE, "fake_adapter.py")],
                      {"program": str(src)})
    return record_dap("fake", str(src), adapter=adapter, root=str(tmp_path))


def test_fake_adapter_call_return_and_output(tmp_path):
    main = lambda line: {"name": "main", "line": line}
    func = lambda line: {"name": "f", "line": line}
    trace = _fake_trace(tmp_path, [
        {"frames": [main(10)], "vars": {"x": "1"}},
        {"frames": [main(11)], "vars": {"x": "2"}},
        {"frames": [{"name": "lib", "line": 1, "path": "/usr/lib/lib.py"}, main(11)], "vars": {}},
        {"frames": [func(3), main(11)], "vars": {"a": "2"}, "output": "hi\n"},
        {"frames": [func(4), main(11)], "vars": {"a": "3"}},
        {"frames": [main(12)], "vars": {"x": "3"}},
    ])
    assert trace.meta["error"] is None
    shape = [(e["k"], e["n"], e["l"]) for e in trace.events]
    assert shape == [
        ("call", "main", 10), ("line", "main", 11),   # the library stop is skipped
        ("call", "f", 3), ("line", "f", 4),
        ("return", "f", 4), ("line", "main", 12),
        ("return", "main", 12),                       # open frames are closed at the end
    ]
    assert trace.events[0]["c"] == {"x": "1"}
    assert trace.events[1]["c"] == {"x": "2"}         # delta against the previous stop
    assert "should_not_be_read" not in json.dumps(trace.events)  # Globals scope ignored

    r = Replay(trace)
    assert [n["name"] for n in r.call_tree()[0]["children"]] == ["f"]
    assert r.state_at(3)["stack"][-1]["vars"] == {"a": "3"}
    assert r.output_at(len(r) - 1) == "hi\n"


def test_fake_adapter_recursion_depth(tmp_path):
    fib = lambda line: {"name": "fib", "line": line}
    trace = _fake_trace(tmp_path, [
        {"frames": [fib(1)], "vars": {"n": "2"}},
        {"frames": [fib(1), fib(2)], "vars": {"n": "1"}},
        {"frames": [fib(2)], "vars": {"n": "2"}},
    ])
    kinds = [(e["k"], e["d"]) for e in trace.events]
    assert kinds == [("call", 1), ("call", 2), ("return", 2), ("line", 1), ("return", 1)]


def test_max_events_truncates(tmp_path):
    stops = [{"frames": [{"name": "main", "line": 1 + i % 5}], "vars": {"i": str(i)}} for i in range(30)]
    src = tmp_path / "prog.py"
    src.write_text("x\n" * 20)
    script = tmp_path / "script.json"
    for s in stops:
        s["frames"][0]["path"] = str(src)
    script.write_text(json.dumps({"stops": stops}))
    os.environ["FAKE_SCRIPT"] = str(script)
    adapter = Adapter("fake", [sys.executable, os.path.join(HERE, "fake_adapter.py")], {"program": str(src)})
    trace = record_dap("fake", str(src), adapter=adapter, root=str(tmp_path), max_events=5)
    assert trace.meta["truncated"] is True
    assert len([e for e in trace.events if e["k"] != "return"]) == 5


def test_missing_adapter_gives_clear_error(tmp_path):
    adapter = Adapter("nope", [str(tmp_path / "does-not-exist")], {})
    with pytest.raises((DapError, OSError)):
        record_dap("nope", __file__, adapter=adapter)


# ------------------------------------------------------ real adapters: skip if absent
def _names(replay):
    tree = replay.call_tree()
    return [tree[0]["name"]] + [c["name"] for c in tree[0]["children"]]


def _final_vars(replay):
    return {k: v for f in replay.state_at(len(replay) - 1)["stack"] for k, v in f["vars"].items()}


def _has_debugpy():
    try:
        import debugpy  # noqa: F401
        return True
    except ImportError:
        return False


@pytest.mark.skipif(not _has_debugpy(), reason="debugpy not installed")
def test_python_via_debugpy(tmp_path):
    prog = tmp_path / "p.py"
    prog.write_text("def sq(n):\n    r = n * n\n    return r\n\nanswer = sq(7)\nprint(answer)\n")
    trace = record_dap("python", str(prog))
    assert trace.meta["error"] is None
    r = Replay(trace)
    assert _names(r) == ["<module>", "sq"]
    assert _final_vars(r)["answer"] == "49"
    assert r.output_at(len(r) - 1).strip() == "49"


def _dlv_usable():
    try:
        preset("go", "x.go", [], ".")
    except DapError:
        return False
    return bool(shutil.which("go"))


@pytest.mark.skipif(not _dlv_usable(), reason="go and Delve (dlv) not installed")
def test_go_via_delve():
    trace = record_dap("go", os.path.join(EXAMPLES, "go", "bubble_sort.go"))
    if trace.meta["error"] and "too old" in trace.meta["error"]:
        pytest.skip("Delve does not support this Go version")
    assert trace.meta["error"] is None
    r = Replay(trace)
    assert _names(r) == ["main.main", "main.bubbleSort"]
    assert re.search(r"\[1,\s*2,\s*3,\s*5,\s*7,\s*9\]", _final_vars(r).get("result", "") + r.output_at(len(r) - 1).replace(" ", ","))


def _gdb_dap_usable():
    gdb, gcc = shutil.which("gdb"), shutil.which("gcc")
    if not (gdb and gcc):
        return False
    out = subprocess.run([gdb, "--version"], capture_output=True, text=True).stdout
    m = re.search(r"(\d+)\.\d+", out.splitlines()[0]) if out else None
    return bool(m) and int(m.group(1)) >= 14


@pytest.mark.skipif(not _gdb_dap_usable(), reason="gcc and gdb >= 14 (DAP) not installed")
def test_c_via_gdb(tmp_path):
    exe = str(tmp_path / "bubble_sort")
    subprocess.run(["gcc", "-g", "-O0", "-o", exe, os.path.join(EXAMPLES, "c", "bubble_sort.c")], check=True)
    trace = record_dap("c", exe, root=os.path.join(EXAMPLES, "c"))
    assert trace.meta["error"] is None
    r = Replay(trace)
    assert _names(r) == ["main", "bubble_sort"]
    assert r.output_at(len(r) - 1).strip() == "1 2 3 5 7 9"
    assert "[1, 2, 3, 5, 7, 9]" in _final_vars(r)["items"]
