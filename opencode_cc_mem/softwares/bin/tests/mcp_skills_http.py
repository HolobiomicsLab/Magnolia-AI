"""Loopback OpenCode API fixture for mcp_skills_test.sh."""

import base64
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlsplit

state = Path(sys.argv[1])
password = os.environ["MCP_FIXTURE_PASSWORD"]
auth = "Basic " + base64.b64encode(f"opencode:{password}".encode()).decode()


class Handler(BaseHTTPRequestHandler):
    def respond(self, status, body=None):
        self.send_response(status)
        self.end_headers()
        if body is not None:
            self.wfile.write(json.dumps(body).encode())

    def location(self):
        target = urlsplit(self.path)
        directory = parse_qs(target.query).get("location[directory]", [""])[0]
        with (state / "requests").open("a") as log:
            log.write(f"{self.command} {target.path} {directory}\n")
        return target.path, directory

    def do_GET(self):
        path, directory = self.location()
        if self.headers.get("Authorization") != auth:
            return self.respond(401)
        if directory != (state / "project").read_text():
            return self.respond(400)
        attempt = (state / "requests").read_text().count(f"GET {path} ")
        ready = attempt >= int((state / "ready-after").read_text())
        if path == "/api/mcp":
            data = [{"name": "collegium", "status": {"status": "connected"}}]
        elif path == "/api/skill":
            data = [{"id": "collegium:sample"}]
        else:
            return self.respond(404)
        self.respond(200, {"data": data if ready else []})

    def do_POST(self):
        path, directory = self.location()
        if self.headers.get("Authorization") != auth:
            return self.respond(401)
        if directory != (state / "project").read_text():
            return self.respond(400)
        if path == "/api/experimental/mcp/collegium/connect":
            self.respond(204)
        elif path == "/api/experimental/mcp/absent/connect":
            self.respond(404, {"_tag": "McpServerNotFoundError"})
        else:
            self.respond(404, {"message": "no route"})


with HTTPServer(("127.0.0.1", 0), Handler) as server:
    (state / "port").write_text(str(server.server_port))
    server.serve_forever()
