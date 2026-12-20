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
- **Multiple languages**: Python, Go, C and C++ are verified end to end; any other language with a [Debug Adapter Protocol](https://microsoft.github.io/debug-adapter-protocol/) debugger can be plugged in
- **Zero dependencies**: standard library only (the debug adapters are separate tools)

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

### Other languages

Python uses a fast built-in tracer. Every other language goes through a debug adapter,
which timewarp drives automatically (it single-steps the program and records every stop):

```bash
# Go: needs Go and Delve (go install github.com/go-delve/delve/cmd/dlv@latest)
timewarp record -l go -o go.twt examples/go/bubble_sort.go

# C: needs gdb 14+; compile with -g
gcc -g -O0 -o bubble_sort examples/c/bubble_sort.c
timewarp record -l c --root examples/c -o c.twt ./bubble_sort

# C++: same, with classes, methods and the standard library
g++ -g -O0 -o inventory examples/cpp/inventory.cpp
timewarp record -l cpp --root examples/cpp -o cpp.twt ./inventory

# Python through debugpy instead of the built-in tracer (pip install debugpy)
timewarp record --dap -o py.twt examples/fib.py

# Any other DAP adapter: give its command and its launch arguments
timewarp record --adapter-cmd 'my-adapter --port {port}' --launch-json '{"mode": "debug"}' prog
```

`timewarp replay x.twt` then works the same for every language. Here is a **Go** program in the same viewer:

![timewarp replaying a Go bubble sort, recorded through Delve](docs/screenshot-go.png)

## How it works

```
 program ──▶ recorder ──▶ trace (.twt) ──▶ replay engine ──▶ web UI
            (per language)  language-neutral   rebuilds state     slider, variables,
                            delta-encoded      at any step        history, call tree
```

1. **Recorders**
   - `timewarp/pytracer.py`: hooks `sys.settrace` and emits one event per call, line,
     return and exception. Only code under the script's directory is traced (not the
     standard library or `site-packages`).
   - `timewarp/dap.py`: a Debug Adapter Protocol client. It launches the program under a
     debugger, steps one line at a time, reads the stack and local variables at each stop,
     and turns them into the same events. Frames are matched by position and function
     name, so a call or a return is detected by comparing the stack before and after a
     step. Steps that land in library code (the Go runtime, `fmt`, libc) are stepped out of.
2. **Trace format** (`timewarp/trace.py`): events are **delta-encoded**. Each stores only
   the variables that changed in its frame since the previous event, and the file is
   gzip-compressed JSON lines. The format contains nothing Python-specific.
3. **Replay engine** (`timewarp/replay.py`): rebuilds the call stack at any step from the
   nearest checkpoint (one every 256 events), so jumping to a step never replays the
   whole run.
4. **Viewer** (`timewarp/server.py` + `static/index.html`): a small local HTTP API and a
   single-page UI.

## Measured numbers

**Built-in Python tracer**: a loop of 30,000 iterations (60,008 events), on a cloud container:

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

**Through debug adapters**: the bubble-sort examples, whole run including adapter startup:

| Language | Adapter | Events | Time | Speed |
|---|---|---|---|---|
| Go | Delve 1.25 | 71 | 0.9 s | ~80 events/s |
| C | gdb 15 | 99 | 0.7 s | ~140 events/s |
| C++ | gdb 15 | 71 | 26 s | ~3 events/s (see the limit below) |
| Python | debugpy 1.8 | 71 | 15 s | ~5 events/s |

Stepping through a debugger costs 3-4 protocol round trips per line, so this path is for
small programs and demos, not long runs (default cap: 100,000 events). debugpy is the slow
one: every request to it takes a constant ~44 ms, so for Python the built-in tracer is the
right choice and the DAP path mainly shows that one recorder serves many languages.

## Limits

- Python is recorded by the built-in tracer (main thread only); Go, C and anything else needs its debug adapter installed.
- Through DAP, only the variables of the **top** frame are read at each step; the lower
  frames of the stack keep the values they had when the program last stopped in them.
  Return values are not captured.
- Variable values are short strings (long containers are abbreviated), not live objects.
- **C++ and uninitialised containers:** gdb's `std::map`/`std::vector` pretty-printers hang
  while a container has not been constructed yet (it reads garbage memory). timewarp gives
  every variable read a 3 s limit, cancels a stalled read, turns the pretty-printers off for
  that one step and turns them back on at the next. Containers show as
  `std::map with 2 elements` normally and as raw internals during those steps, and each such
  step costs ~3 s. That is why the C++ example is slow. Compiling with `-O0 -g` avoids most surprises.
- Go, C and C++ were verified with Delve 1.25 and gdb 15. Other adapters (js-debug, Java, ...)
  should work through `--adapter-cmd` but have **not been tested** yet.
- Generators are recorded, but each resume appears as a new call.

## Roadmap

- [x] Language-neutral trace format, Python recorder, replay engine, web UI
- [x] Other languages through the Debug Adapter Protocol (Go, C and C++ verified)
- [ ] Verify more adapters: JavaScript (js-debug), Java, Rust
- [ ] Faster C++ recording: remember which variables stall instead of retrying each step
- [ ] Compare two traces (find the first step where two runs diverge)
- [ ] Multi-thread and `asyncio` support
- [ ] "Why did this change?": jump to the previous write of a variable

## Development

```bash
pip install -e ".[dev]"
pytest
```

The protocol logic is tested against a scripted fake adapter, so the suite runs anywhere.
The tests that drive real debuggers (debugpy, Delve, gdb) skip themselves when the tool is missing.
