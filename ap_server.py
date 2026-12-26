"""Start the local Writ accounts payable comparison. No cloud account needed."""
import argparse
import json
from http.server import ThreadingHTTPServer
from pathlib import Path
import secrets
import urllib.request
from urllib.parse import urlsplit
import webbrowser

from demo import HTTP
from payables import Payables

ROOT = Path(__file__).resolve().parent
APP = "Writ payables sandbox v1"
ASSETS = {"/": "payables.html", "/ap.css": "ap.css", "/ap.js": "ap.js",
          "/mark.svg": "mark.svg", "/icons.svg": "icons.svg"}
TYPES = {".html": "text/html", ".css": "text/css", ".js": "text/javascript",
         ".svg": "image/svg+xml"}


class PayablesHTTP(HTTP):
    server_version = "Payables/1.0"

    def do_GET(self):
        if not self.permitted():
            return self.respond(403, {"error": "Loopback requests only."})
        path = urlsplit(self.path).path
        if path in ASSETS:
            asset = ROOT / "web" / ASSETS[path]
            return self.respond(200, asset.read_bytes(), TYPES[asset.suffix])
        app = self.server.demo
        with app.lock:
            if path == "/api/state":
                return self.respond(200, dict(app.state(), token=self.server.token))
            if path == "/api/export":
                return self.respond(200, app.bundle(), name=f"payables-{app.run}.json")
            if path == "/api/health":
                return self.respond(200, {"application": APP})
        self.respond(404, {"error": "Not found."})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8815)
    parser.add_argument("--open", action="store_true")
    parser.add_argument("--data", type=Path, default=ROOT / ".runs" / "payables")
    args = parser.parse_args()
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), PayablesHTTP)
    except OSError:
        if args.open:
            url = f"http://127.0.0.1:{args.port}/"
            try:
                with urllib.request.urlopen(url + "api/health", timeout=1) as r:
                    if json.load(r).get("application") == APP:
                        webbrowser.open(url)
                        return
            except (OSError, ValueError):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), PayablesHTTP)
    server.demo = Payables(args.data)
    server.token = secrets.token_urlsafe(24)
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"Local Writ payables demo running at {url}", flush=True)
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        server.demo.close()


if __name__ == "__main__":
    main()
