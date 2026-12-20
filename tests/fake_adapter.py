"""A scripted fake DAP adapter (stdio) for testing the recorder without a real debugger.

Reads a JSON script from the file named by $FAKE_SCRIPT:
    {"stops": [{"frames": [{"name", "line", "path"}, ...top first...],
                "vars": {"x": "1"}, "output": "text printed before this stop",
                "containers": {"name": ["child", ...]}, "stall": true}, ...]}
`containers` list with an empty value in the raw listing; asking for one in readable form
(evaluate, context "watch") answers "pretty(N)", or hangs when the stop has "stall" and
pretty-printing is on, like gdb on an unconstructed std::map.
After the last stop the next step request ends the program.
"""
import json
import os
import sys

script = json.load(open(os.environ["FAKE_SCRIPT"]))
stops = script["stops"]
rin, rout = sys.stdin.buffer, sys.stdout.buffer
seq = 0
current = -1
pending_launch = None
stalled = None   # a request we deliberately never answer (until it is cancelled)
pretty = True    # pretty-printing: switched by console commands containing "disable" / "enable"


def send(msg):
    global seq
    seq += 1
    msg["seq"] = seq
    body = json.dumps(msg).encode()
    rout.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
    rout.flush()


def respond(req, body=None):
    send({"type": "response", "request_seq": req["seq"], "command": req["command"], "success": True, "body": body or {}})


def event(name, body=None):
    send({"type": "event", "event": name, "body": body or {}})


def next_stop():
    global current
    current += 1
    if current >= len(stops):
        event("exited", {"exitCode": 0})
        event("terminated")
        return
    if stops[current].get("output"):
        event("output", {"category": "stdout", "output": stops[current]["output"]})
    event("stopped", {"reason": "step", "threadId": 1})


def read():
    length = None
    while True:
        line = rin.readline()
        if not line:
            return None
        line = line.strip()
        if not line:
            break
        k, _, v = line.partition(b":")
        if k.lower() == b"content-length":
            length = int(v)
    return json.loads(rin.read(length))


while True:
    req = read()
    if req is None:
        break
    cmd = req["command"]
    if cmd == "initialize":
        respond(req, {"supportsConfigurationDoneRequest": True})
    elif cmd == "launch":
        pending_launch = req
        event("initialized")
    elif cmd == "configurationDone":
        respond(req)
        respond(pending_launch)
        next_stop()
    elif cmd == "threads":
        respond(req, {"threads": [{"id": 1, "name": "main"}]})
    elif cmd == "stackTrace":
        frames = [{"id": i + 1, "name": f["name"], "line": f["line"], "column": 1,
                   "source": {"path": f["path"]}} for i, f in enumerate(stops[current]["frames"])]
        respond(req, {"stackFrames": frames})
    elif cmd == "scopes":
        respond(req, {"scopes": [{"name": "Locals", "variablesReference": 1, "expensive": False},
                                 {"name": "Globals", "variablesReference": 2, "expensive": True}]})
    elif cmd == "cancel":
        respond(req)
        if stalled:
            send({"type": "response", "request_seq": stalled["seq"], "command": stalled["command"],
                  "success": False, "message": "cancelled"})
            stalled = None
    elif cmd == "evaluate":
        args = req["arguments"]
        containers = stops[current].get("containers", {})
        if args.get("context") == "repl":
            pretty = "disable" not in args["expression"]
            respond(req, {"result": "", "variablesReference": 0})
        elif args["expression"] in containers:
            if stops[current].get("stall") and pretty:
                stalled = req
                continue
            name = args["expression"]
            ref = 100 + list(containers).index(name)
            respond(req, {"result": "pretty(%d)" % len(containers[name]), "variablesReference": ref})
        else:
            respond(req, {"result": stops[current]["vars"].get(args["expression"], ""), "variablesReference": 0})
    elif cmd == "variables":
        ref = req["arguments"]["variablesReference"]
        containers = stops[current].get("containers", {})
        if ref == 1:
            vs = [{"name": k, "value": v, "variablesReference": 0} for k, v in stops[current]["vars"].items()]
            vs += [{"name": k, "value": "", "variablesReference": 100 + i} for i, k in enumerate(containers)]
        elif ref >= 100:
            kids = list(containers.values())[ref - 100]
            vs = [{"name": str(i), "value": v, "variablesReference": 0} for i, v in enumerate(kids)]
        else:
            vs = [{"name": "should_not_be_read", "value": "1", "variablesReference": 0}]
        respond(req, {"variables": vs})
    elif cmd in ("stepIn", "stepOut", "next", "continue"):
        respond(req)
        next_stop()
    elif cmd == "disconnect":
        respond(req)
        break
    else:
        respond(req)
