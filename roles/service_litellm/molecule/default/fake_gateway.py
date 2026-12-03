# SPDX-License-Identifier: GPL-3.0-or-later
"""A stand-in for the gateway's read-only endpoints, for the read-back gate cases.

Usage: fake_gateway.py <port> <routes.json>. Answers GET <path> with 200 and the JSON body the
routes file maps that path to, and 404 for any other path. The routes file is re-read on every
request, so a case changes what the "gateway" serves by rewriting it.
"""
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

ROUTES = sys.argv[2]


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 (the stdlib's method name)
        with open(ROUTES, encoding="utf-8") as fh:
            routes = json.load(fh)
        path = self.path.split("?", 1)[0]
        if path not in routes:
            self.send_response(404)
            self.end_headers()
            return
        body = json.dumps(routes[path]).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


HTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
