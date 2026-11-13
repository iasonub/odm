import functools
import json
import urllib.parse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer


def make_server(directory, state, port=8080):
    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            if url.path not in ("/api/overlays", "/api/status"):
                return super().do_GET()
            try:
                if url.path == "/api/overlays":
                    since = int(urllib.parse.parse_qs(url.query).get("since", ["0"])[0])
                    if since < 0:
                        raise ValueError("since must be nonnegative")
                    data = state.snapshot_since(since)
                else:
                    data = state.status()
                payload, code = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8"), 200
            except ValueError as exc:
                payload, code = json.dumps({"error": str(exc)}).encode("utf-8"), 400
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", port), functools.partial(Handler, directory=str(directory)))
    server.daemon_threads = True
    return server
