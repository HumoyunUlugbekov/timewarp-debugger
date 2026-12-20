"""Tiny local web server (standard library only) for browsing a trace."""

from __future__ import annotations

import json
import os
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .replay import Replay

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


def make_handler(replay: Replay):
    trace = replay.trace

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep the terminal quiet
            pass

        def _send(self, body: bytes, ctype: str, status: int = 200):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, status: int = 200):
            self._send(json.dumps(obj).encode(), "application/json", status)

        def do_GET(self):
            url = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            try:
                if url.path in ("/", "/index.html"):
                    with open(os.path.join(STATIC, "index.html"), "rb") as fh:
                        return self._send(fh.read(), "text/html; charset=utf-8")
                if url.path == "/api/info":
                    return self._json(
                        {
                            "meta": trace.meta,
                            "steps": len(replay),
                            "files": [os.path.basename(f) for f in trace.files],
                        }
                    )
                if url.path == "/api/state":
                    return self._json(replay.state_at(int(q.get("step", 0))))
                if url.path == "/api/source":
                    path = trace.files[int(q["file"])]
                    return self._json({"source": trace.sources.get(path, "")})
                if url.path == "/api/history":
                    return self._json(replay.history(q["name"], q.get("function")))
                if url.path == "/api/calltree":
                    return self._json(replay.call_tree())
                self._json({"error": "not found"}, 404)
            except (KeyError, ValueError, IndexError) as exc:
                self._json({"error": str(exc)}, 400)

    return Handler


def serve(replay: Replay, port: int = 8765, open_browser: bool = True) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(replay))
    url = "http://127.0.0.1:%d/" % server.server_address[1]
    print("timewarp replay at %s  (Ctrl+C to stop)" % url)
    if open_browser:
        threading.Timer(0.3, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
