# timewarp

A **time-travel debugger**. Record a program once, then drag a slider to move
backward and forward through its execution and inspect every variable at every
step, without re-running anything.

![timewarp replaying a bubble sort: source, call stack, variables, history of "items", call tree](docs/screenshot.png)

## Features

- **Timeline slider** over every executed line (keyboard: `←` `→`, `Shift` for ×10, `Home`/`End`)
- **Call stack and variables** at any step; values that just changed are highlighted
- **Variable history**: click a variable to see every value it ever had and jump to that step
- **Call tree** with return values; click a call to jump to it
- **Captured output**: `print` output appears at the step that produced it
- **Crash analysis**: if the program raises, the trace is kept up to the crash, so you can step backward from the exception
- **Self-contained traces**: a `.twt` file embeds the source code, so you can replay it on another machine
- **Zero dependencies**: standard library only

## Quick start

```bash
pip install -e .
timewarp record -o bubble.twt examples/bubble_sort.py
timewarp replay bubble.twt          # opens http://127.0.0.1:8765
timewarp info bubble.twt            # event count, file size, bytes per event
```

Options go **before** the script name; everything after it is passed to your
script: `timewarp record -o out.twt script.py --its --own --flags`.

Try `examples/crash.py` to see the crash workflow.

## How it works

```
 program ──▶ recorder ──▶ trace (.twt) ──▶ replay engine ──▶ web UI
            (per language)  language-neutral   rebuilds state     slider, variables,
                            delta-encoded      at any step        history, call tree
```

1. **Recorder** (`timewarp/pytracer.py`): hooks `sys.settrace` and emits one event per
   call, line, return and exception. Only code under the script's directory is traced
   (not the standard library or `site-packages`).
2. **Trace format** (`timewarp/trace.py`): events are **delta-encoded**. Each stores only
   the variables that changed in its frame since the previous event, and the file is
   gzip-compressed JSON lines. The format contains nothing Python-specific.
3. **Replay engine** (`timewarp/replay.py`): rebuilds the call stack at any step from the
   nearest checkpoint (one every 256 events), so jumping to a step never replays the
   whole run.
4. **Viewer** (`timewarp/server.py` + `static/index.html`): a small local HTTP API and a
   single-page UI.

## Measured numbers

Measured on a loop of 30,000 iterations (60,008 events), on a cloud container:

| | |
|---|---|
| Trace size | ~5 bytes per event after compression (302 KB for 60k events) |
| Index build | 0.04 s for 60k events |
| Jump to any step | ~0.09 ms on average |
| Recording speed | ~73,000 events/s |
| Recording overhead | **~190× slower** than running normally on this worst case (a tight loop where every line is trivial). Programs that spend their time in C code or I/O slow down much less |

Recording is deliberately heavy: it snapshots the locals at every line. That cost is what
makes jumping to any step instant afterwards. Long runs are cut off at `--max-events`
(default 500,000) and the trace says so.

## Limits

- Only **Python** has a recorder today. Only the main thread is recorded.
- Variable values are stored as short `repr` strings (long containers are abbreviated),
  not as live objects, so changes deep inside a very large structure may not show up.
- Generators are recorded, but each resume appears as a new call.

## Roadmap

- [x] Language-neutral trace format, Python recorder, replay engine, web UI
- [ ] **Other languages through the [Debug Adapter Protocol](https://microsoft.github.io/debug-adapter-protocol/)**:
      one recorder that auto-steps any DAP debugger (JavaScript, Go, Java, C/C++, ...) and
      writes the same trace format, so the viewer works unchanged
- [ ] Compare two traces (find the first step where two runs diverge)
- [ ] Multi-thread and `asyncio` support
- [ ] "Why did this change?": jump to the previous write of a variable

## Development

```bash
pip install -e ".[dev]"
pytest
```
