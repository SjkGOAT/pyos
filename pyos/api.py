import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psutil

from . import disk, monitor, network, system
from .common import __version__, port

ROUTES = {
    "/system/info": system.info,
    "/system/uptime": system.uptime,
    "/system/memory": system.memory,
    "/system/battery": system.battery,
    "/disk/usage": lambda: disk.usage(Path.cwd()),
    "/network/status": network.status,
    "/monitor": lambda: monitor.sample(0.25, Path.cwd()),
}


class Handler(BaseHTTPRequestHandler):
    timeout = 5

    def do_GET(self):
        if self.path == "/":
            self.respond(200, {"version": __version__, "routes": list(ROUTES)})
            return
        reader = ROUTES.get(self.path)
        if reader is None:
            self.respond(404, {"error": "Unknown route."})
            return
        try:
            result = reader()
        except (psutil.Error, OSError, ValueError, NotImplementedError):
            self.respond(503, {"error": "Measurement unavailable."})
            return
        self.respond(200, result)

    do_HEAD = do_GET

    def send_error(self, code, message=None, explain=None):
        if code == 501:
            self.respond(405, {"error": "Only GET and HEAD are supported."})
        else:
            self.respond(code, {"error": "Invalid request."})

    def respond(self, status, data):
        payload = json.dumps(data, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        if status == 405:
            self.send_header("Allow", "GET, HEAD")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def log_message(self, format, *args):
        pass


def register(commands):
    group = commands.add_parser("api", help="Serve read-only system metrics on localhost.")
    actions = group.add_subparsers(required=True)
    serve = actions.add_parser("serve", help="Start the local JSON API until interrupted.")
    serve.add_argument("--port", type=port, default=8765, help="Local port (default 8765).")
    serve.set_defaults(func=run)


def run(args):
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(json.dumps({"url": url}) if args.json else f"Serving {url} until Ctrl+C", flush=True)
        server.serve_forever()
