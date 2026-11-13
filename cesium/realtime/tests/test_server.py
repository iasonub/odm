import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from realtime.server import make_server
from realtime.state import State


class ServerTests(unittest.TestCase):
    def test_poll_static_and_invalid_cursor(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "hello.txt").write_text("hello", encoding="utf-8")
            state = State("test", Path(directory, "session"))
            state.publish(dict(id="one", status="prior", rev=0))
            server = make_server(directory, state, 0)
            self.assertEqual(server.server_address[0], "127.0.0.1")
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            base = "http://127.0.0.1:" + str(server.server_port)
            try:
                with urllib.request.urlopen(base + "/api/overlays?since=0") as response:
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                    snapshot = json.load(response)
                self.assertEqual(snapshot["items"][0]["id"], "one")
                with urllib.request.urlopen(base + "/api/overlays?since=1") as response:
                    self.assertEqual(json.load(response)["items"], [])
                with urllib.request.urlopen(base + "/api/status") as response:
                    self.assertEqual(json.load(response)["total"], 1)
                with urllib.request.urlopen(base + "/hello.txt") as response:
                    self.assertEqual(response.read(), b"hello")
                with self.assertRaises(urllib.error.HTTPError) as err:
                    urllib.request.urlopen(base + "/api/overlays?since=nope")
                self.assertEqual(err.exception.code, 400)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()
