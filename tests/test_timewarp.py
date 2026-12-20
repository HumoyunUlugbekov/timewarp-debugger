import os
import textwrap
import threading
import json
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from timewarp import Replay, Trace
from timewarp.pytracer import record
from timewarp.server import make_handler

SCRIPT = textwrap.dedent(
    """\
    def double(x):
        y = x * 2
        return y

    total = 0
    for i in range(3):
        total = total + double(i)
    print("total", total)
    """
)


@pytest.fixture
def script(tmp_path):
    path = tmp_path / "prog.py"
    path.write_text(SCRIPT)
    return str(path)


@pytest.fixture
def trace(script):
    return record(script)


def test_records_calls_lines_and_returns(trace):
    kinds = {e["k"] for e in trace.events}
    assert {"call", "line", "return"} <= kinds
    assert sum(1 for e in trace.events if e["k"] == "call" and e["n"] == "double") == 3
    assert trace.meta["language"] == "python"
    assert trace.meta["error"] is None


def test_events_are_delta_encoded(trace):
    lines = [e for e in trace.events if e["k"] == "line" and e["n"] == "<module>"]
    # a line event must not repeat variables that did not change
    assert any(e["c"] == {} for e in lines)


def test_output_is_captured(trace):
    r = Replay(trace)
    assert r.output_at(0) == ""
    assert r.output_at(len(r) - 1) == "total 6\n"


def test_state_reconstruction(trace):
    r = Replay(trace)
    last = r.state_at(len(r) - 1)
    module = last["stack"][0]
    assert module["vars"]["total"] == "6"
    # step into the first call of double(): it is on top of the stack
    first_call = next(i for i, e in enumerate(trace.events) if e["k"] == "call" and e["n"] == "double")
    state = r.state_at(first_call + 2)
    assert [f["name"] for f in state["stack"]] == ["<module>", "double"]
    assert state["stack"][-1]["vars"]["x"] == "0"


def test_checkpoints_match_replay_from_start(tmp_path):
    path = tmp_path / "long.py"
    path.write_text("s = 0\nfor i in range(400):\n    s += i\n")
    t = record(str(path))
    assert len(t) > 600  # crosses several checkpoints
    r = Replay(t)
    stack = []
    from timewarp.replay import _apply

    for step, ev in enumerate(t.events):
        _apply(stack, ev)
        if step % 97 == 0:
            assert r.stack_at(step) == stack


def test_variable_history(trace):
    r = Replay(trace)
    hist = r.history("total", "<module>")
    values = [h["value"] for h in hist]
    assert values[0] == "0" and values[-1] == "6"
    assert [h["step"] for h in hist] == sorted(h["step"] for h in hist)


def test_call_tree(trace):
    tree = Replay(trace).call_tree()
    assert len(tree) == 1 and tree[0]["name"] == "<module>"
    kids = tree[0]["children"]
    assert [k["name"] for k in kids] == ["double"] * 3
    assert [k["ret"] for k in kids] == ["0", "2", "4"]


def test_crash_is_recorded(tmp_path):
    path = tmp_path / "boom.py"
    path.write_text("def f():\n    return 1 / 0\nf()\n")
    t = record(str(path))
    assert "ZeroDivisionError" in t.meta["error"]
    assert any(e["k"] == "exception" for e in t.events)


def test_max_events_truncates(tmp_path):
    path = tmp_path / "loop.py"
    path.write_text("for i in range(1000):\n    pass\n")
    t = record(str(path), max_events=50)
    assert len(t) == 50 and t.meta["truncated"] is True


def test_save_and_load_roundtrip(trace, tmp_path):
    out = str(tmp_path / "t.twt")
    trace.save(out)
    loaded = Trace.load(out)
    assert loaded.events == trace.events
    assert loaded.output == trace.output
    assert loaded.sources == trace.sources


def test_files_outside_script_dir_are_ignored(tmp_path):
    path = tmp_path / "uses_stdlib.py"
    path.write_text("import json\njson.dumps({'a': 1})\n")
    t = record(str(path))
    assert [os.path.basename(f) for f in t.files] == ["uses_stdlib.py"]


def test_http_api(trace):
    replay = Replay(trace)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(replay))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % server.server_address[1]
    try:
        get = lambda p: json.load(urllib.request.urlopen(base + p))
        assert get("/api/info")["steps"] == len(trace)
        assert get("/api/state?step=3")["step"] == 3
        assert get("/api/history?name=total&function=%3Cmodule%3E")
        assert get("/api/calltree")[0]["name"] == "<module>"
        assert "def double" in get("/api/source?file=0")["source"]
    finally:
        server.shutdown()
