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
- **12 languages**: Python, JavaScript, Java, Go, C, C++, Rust, Ruby, Fortran, D, Pascal and Ada, each verified end to end (table below), plus any other language with a [Debug Adapter Protocol](https://microsoft.github.io/debug-adapter-protocol/) debugger
- **Zero Python dependencies**: standard library only (each language's own debugger is a separate tool)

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

Python uses a fast built-in tracer. Every other language is recorded by single-stepping it under its
own debugger, and the viewer is the same for all of them. For compiled languages you can pass the
**source file**: timewarp compiles it with debug info first.

| `-l` | Language | Driven through | Needs |
|---|---|---|---|
| `python` | Python | built-in `sys.settrace` (or `--dap`: debugpy) | nothing |
| `javascript` | JavaScript | Node's inspector (Chrome DevTools Protocol), built in | Node.js |
| `java` | Java | the JDK's debug interface (JDI), built in | a JDK |
| `go` | Go | Delve (DAP) | Go, `dlv` |
| `ruby` | Ruby | rdbg (DAP) | `gem install debug` |
| `c`, `cpp`, `rust` | C, C++, Rust | gdb (DAP) | gdb 14+ and the compiler |
| `fortran`, `d`, `pascal`, `ada` | Fortran, D, Free Pascal, Ada | gdb (DAP) | gdb 14+ and gfortran / gdc / fpc / gnat |

```bash
timewarp record -l javascript -o js.twt examples/js/inventory.js
timewarp record -l java       -o java.twt examples/java/Inventory.java
timewarp record -l go         -o go.twt examples/go/bubble_sort.go
timewarp record -l rust       -o rs.twt examples/rust/bubble_sort.rs     # compiled with debug info for you
timewarp record -l cpp        -o cpp.twt examples/cpp/inventory.cpp
timewarp record -l ruby       -o rb.twt examples/ruby/bubble_sort.rb
timewarp record -l fortran    -o f90.twt examples/fortran/bubble_sort.f90
timewarp record -l c --root examples/c -o c.twt ./already_compiled_binary   # a binary built with -g works too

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

1. **Recorders**: all of them end in the same trace events.
   - `timewarp/pytracer.py`: hooks `sys.settrace` and emits one event per call, line,
     return and exception. Only code under the script's directory is traced (not the
     standard library or `site-packages`).
   - `timewarp/dap.py`: a Debug Adapter Protocol client. It launches the program under a
     debugger (Delve, gdb, rdbg, debugpy, ...), steps one line at a time, reads the stack and
     local variables at each stop, and steps out of library code (the Go runtime, `fmt`, libc).
   - `timewarp/cdp.py`: drives Node.js over its built-in inspector with a small WebSocket client
     written with the standard library.
   - `timewarp/jdi.py` + `java/JdiTracer.java`: a helper compiled on first use that launches the
     JVM under the JDK's debug interface and prints one JSON object per stop.
   - `timewarp/stackrecorder.py`: shared by the three debugger-based recorders. By comparing the
     call stack before and after a step it works out whether the program called a function,
     returned from one, or moved to the next line. Frames are matched by position and function
     name, because debuggers give frames no stable identity.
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

**Through debuggers**: the bubble-sort / inventory examples in `examples/`, whole run including
the debugger's startup (and compiling, where the source is given):

| Language | Driven through | Events | Time | Speed |
|---|---|---|---|---|
| Pascal | gdb | 83 | 0.6 s | ~140 events/s |
| C | gdb | 99 | 0.7 s | ~140 events/s |
| Go | Delve 1.25 | 71 | 0.9 s | ~80 events/s |
| Ada | gdb | 114 | 1.2 s | ~95 events/s |
| D | gdb | 86 | 2.0 s | ~43 events/s |
| Rust | gdb | 146 | 2.4 s | ~60 events/s |
| Java | JDI | 109 | 2.7 s | ~40 events/s |
| C++ | gdb | 71 | 3.1 s | ~23 events/s |
| Fortran | gdb | 87 | 3.1 s | ~28 events/s |
| Ruby | rdbg | 78 | 3.6 s | ~22 events/s |
| JavaScript | Node inspector | 103 | 4.7 s | ~22 events/s |
| Python | debugpy | 71 | 15 s | ~5 events/s |

Stepping through a debugger costs 3-4 round trips per line, so these recorders are for
small programs and demos, not long runs (default cap: 100,000 events). debugpy is the slow
one: every request to it takes a constant ~44 ms, so for Python the built-in tracer is the
right choice and the DAP path mainly shows that one recorder serves many languages.

## Limits

- Python is recorded by the built-in tracer (main thread only); every other language needs its debugger installed.
- Only the variables of the **top** frame are read at each step (all debugger-based recorders); the lower
  frames of the stack keep the values they had when the program last stopped in them.
  Return values are not captured.
- Variable values are short strings (long containers are abbreviated), not live objects.
- Single-threaded programs only. Java's `toString()` is called on objects to show them, like an IDE does.
- **C++ and uninitialised containers:** gdb's `std::map`/`std::vector` pretty-printers hang
  while a container has not been constructed yet (they read garbage memory). To avoid that,
  timewarp lists the locals with pretty-printing off, then asks for each container's readable
  form separately with a 1 s limit (`std::vector of length 3, capacity 3 = [3, 5, 2]`). A read
  that stalls is cancelled, the plain expansion is shown instead, and that variable is not asked
  again for the next 2, then 4, then 8 steps. This took the C++ example from 26 s to 3 s.
- Language quirks seen in testing: Pascal and Fortran main-program variables are globals, which
  gdb does not list as locals (Pascal shows none; Fortran's appear in the main frame); D slices
  show as `{length=6, ptr=...}`; Rust's `data` disappears from the locals on the last line of
  `main` because that is where its debug info ends its scope.
- Verified versions: Delve 1.25, gdb 15, rdbg 1.13, Node 22, JDK 21, rustc stable, gfortran/gdc/gnat 13, fpc 3.2.
  Other debug adapters (Kotlin/Scala on the JVM, C# netcoredbg, ...) should work through
  `--adapter-cmd` but have **not been tested**.
- Generators (Python) are recorded, but each resume appears as a new call.

## Roadmap

- [x] Language-neutral trace format, Python recorder, replay engine, web UI
- [x] Debug Adapter Protocol recorder, Node.js recorder, JVM recorder
- [x] 12 languages verified (see the table)
- [ ] More languages: PHP, C#, Kotlin, Swift, Zig, TypeScript (through Node)
- [ ] Compare two traces (find the first step where two runs diverge)
- [ ] Multi-thread and `asyncio` support
- [ ] "Why did this change?": jump to the previous write of a variable

## Development

```bash
pip install -e ".[dev]"
pytest
```

The protocol logic is tested against a scripted fake adapter, so the suite runs anywhere.
Each test that records a real language skips itself when that language's tools are missing.
