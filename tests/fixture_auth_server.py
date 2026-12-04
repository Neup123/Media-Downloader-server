"""Disposable media source. Protected paths require a synthetic cookie."""
import functools
import http.server


class Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path.startswith("/protected/"):
            if "fixture_auth=accepted" not in self.headers.get("Cookie", "").split("; "):
                self.send_error(401)
                return
            self.path = self.path[len("/protected"):]
        return super().do_GET()


if __name__ == "__main__":
    handler = functools.partial(Handler, directory="/fixtures")
    http.server.ThreadingHTTPServer(("0.0.0.0", 9000), handler).serve_forever()
