"""One recording per supported language. Each test skips itself when its toolchain is missing."""
import os
import re
import shutil
import subprocess

import pytest

from timewarp import Replay
from timewarp.cdp import record_node, value_text
from timewarp.dap import DapError, preset, record_dap
from timewarp.jdi import record_java
from timewarp.stackrecorder import StackRecorder

EXAMPLES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "examples")


def example(*parts):
    return os.path.join(EXAMPLES, *parts)


def have(*tools):
    return all(shutil.which(t) for t in tools)


def gdb_dap_usable():
    if not have("gdb"):
        return False
    out = subprocess.run(["gdb", "--version"], capture_output=True, text=True).stdout
    m = re.search(r"(\d+)\.\d+", out.splitlines()[0]) if out else None
    return bool(m) and int(m.group(1)) >= 14


def words(text):
    """Output with punctuation and spacing flattened, so '[1, 2]' and ' 1  2' compare equal."""
    return " ".join(re.sub(r"[\[\],{}]", " ", text).split())


def names(trace):
    return {e["n"] for e in trace.events}


def final_vars(replay):
    return {k: v for f in replay.state_at(len(replay) - 1)["stack"] for k, v in f["vars"].items()}


# ------------------------------------------------ pure logic: always runs
def test_stack_recorder_turns_stops_into_events(tmp_path):
    f = tmp_path / "a.x"
    f.write_text("x")
    rec = StackRecorder(str(tmp_path), 100)
    main = lambda line: {"name": "main", "path": str(f), "line": line}
    sub = lambda line: {"name": "sub", "path": str(f), "line": line}
    rec.record_stop([main(1)], {"a": "1"})
    rec.record_stop([main(2)], {"a": "2"})
    rec.record_stop([main(2), sub(7)], {"b": "9"})   # entered sub
    rec.record_stop([main(3)], {"a": "2"})           # returned
    rec.close_open_frames()
    assert [(e["k"], e["n"], e["d"]) for e in rec.trace.events] == [
        ("call", "main", 1), ("line", "main", 1), ("call", "sub", 2),
        ("return", "sub", 2), ("line", "main", 1), ("return", "main", 1)]
    assert rec.trace.events[1]["c"] == {"a": "2"}  # only what changed


def test_javascript_value_text():
    assert value_text({"type": "number", "value": 5, "description": "5"}) == "5"
    assert value_text({"type": "boolean", "value": True}) == "true"
    assert value_text({"type": "string", "value": "hi"}) == '"hi"'
    assert value_text({"type": "object", "subtype": "null", "value": None}) == "null"
    array = {"type": "object", "subtype": "array", "description": "Array(2)",
             "preview": {"overflow": False, "properties": [{"name": "0", "type": "number", "value": "1"},
                                                          {"name": "1", "type": "string", "value": "a"}]}}
    assert value_text(array) == '[1, "a"]'
    obj = {"type": "object", "description": "Object",
           "preview": {"overflow": True, "properties": [{"name": "x", "type": "number", "value": "1"}]}}
    assert value_text(obj) == "{x: 1, …}"


# ------------------------------------------------------ JavaScript (Node)
@pytest.mark.skipif(not have("node"), reason="node not installed")
def test_javascript_via_node_inspector():
    trace = record_node(example("js", "inventory.js"))
    assert trace.meta["error"] is None
    r = Replay(trace)
    assert {"<module>", "bubbleSort", "fact"} <= names(trace)
    assert max(e["d"] for e in trace.events if e["n"] == "fact") == 5  # module + fact(4..1)
    assert final_vars(r)["stock"] == "{apples: 27, pears: 5}"
    assert final_vars(r)["sorted"] == "[1, 2, 3, 5, 7, 9]"
    assert "sorted: [ 1, 2, 3, 5, 7, 9 ]" in r.output_at(len(r) - 1)


# ------------------------------------------------------------------ Java
@pytest.mark.skipif(not have("javac", "java"), reason="a JDK is not installed")
def test_java_via_jdi():
    trace = record_java(example("java", "Inventory.java"))
    assert trace.meta["error"] is None
    r = Replay(trace)
    assert {"Inventory.main", "Inventory.add", "Inventory.bubbleSort"} <= names(trace)
    lines = {e["l"] for e in trace.events if e["n"] == "Inventory.main"}
    assert {31, 35, 36, 37, 38, 39} <= lines          # no line of main is skipped
    assert final_vars(r)["sizes"] == "[5, 5]"
    assert final_vars(r)["sorted"] == "[1, 2, 3, 5, 7, 9]"
    assert "sorted=[1, 2, 3, 5, 7, 9]" in r.output_at(len(r) - 1)
    assert "JAVA_TOOL_OPTIONS" not in r.output_at(len(r) - 1)


# ------------------------------------------------------------------ Ruby
@pytest.mark.skipif(not have("rdbg"), reason="rdbg (gem install debug) not installed")
def test_ruby_via_rdbg():
    trace = record_dap("ruby", example("ruby", "bubble_sort.rb"))
    assert trace.meta["error"] is None
    r = Replay(trace)
    assert {"<main>", "Object#bubble_sort"} <= names(trace)
    assert "sorted: [1, 2, 3, 5, 7, 9]" in r.output_at(len(r) - 1)
    assert "%self" not in final_vars(r)


# ------------------------------------------- compiled languages through gdb
GDB_CASES = [
    ("rust", "rust/bubble_sort.rs", "rustc", "bubble_sort::bubble_sort"),
    ("fortran", "fortran/bubble_sort.f90", "gfortran", "bubble_sort"),
    ("d", "d/bubble_sort.d", "gdc", "bubble_sort.bubbleSort(int[])"),
    ("pascal", "pascal/bubble_sort.pas", "fpc", "BUBBLESORT"),
    ("ada", "ada/bubble_sort.adb", "gnatmake", "bubble_sort.sort"),
]


@pytest.mark.parametrize("language,path,compiler,function", GDB_CASES, ids=[c[0] for c in GDB_CASES])
def test_compiled_language_through_gdb(language, path, compiler, function):
    if not (gdb_dap_usable() and have(compiler)):
        pytest.skip("needs gdb >= 14 and %s" % compiler)
    trace = record_dap(language, example(*path.split("/")))  # compiles the source with debug info first
    assert trace.meta["error"] is None, trace.meta["error"]
    r = Replay(trace)
    assert function in names(trace)
    assert "1 2 3 5 7 9" in words(r.output_at(len(r) - 1))
    tree = r.call_tree()[0]
    assert any(c["name"] == function for c in tree["children"])


def test_unknown_language_gives_clear_error():
    with pytest.raises(DapError):
        preset("cobol", "x", [], ".")


def test_missing_compiler_gives_clear_error(tmp_path, monkeypatch):
    src = tmp_path / "x.f90"
    src.write_text("program p\nend program p\n")
    monkeypatch.setenv("PATH", str(tmp_path))  # no compiler on the path
    with pytest.raises(DapError, match="gfortran"):
        record_dap("fortran", str(src))
