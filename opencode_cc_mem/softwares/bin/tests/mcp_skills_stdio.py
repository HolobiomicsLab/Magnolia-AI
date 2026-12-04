"""Synthetic MCP server with a single withdrawable skill."""

import hashlib
import json
from pathlib import Path
import sys

WITHDRAWN = Path(sys.argv[1])
PROTOCOL = "2026-07-28"
SERVER = {"name": "skills-fixture", "version": "0.0.1"}
CAPABILITIES = {"tools": {}, "resources": {}, "extensions": {"io.modelcontextprotocol/skills": {}}}
URI = "skill://sample/SKILL.md"
DESCRIPTION = "A synthetic skill for the reconnect test."
CONTENT = f"---\nname: sample\ndescription: {DESCRIPTION}\n---\n\nSynthetic content.\n"
SKILL = {
    "uri": URI,
    "frontmatter": {"name": "sample", "description": DESCRIPTION},
    "resources": [{
        "uri": URI,
        "digest": "sha256:" + hashlib.sha256(CONTENT.encode()).hexdigest(),
        "size": len(CONTENT.encode()),
    }],
}


def handle(method, params):
    if method == "server/discover":
        return {"supportedVersions": [PROTOCOL], "capabilities": CAPABILITIES}
    if method == "initialize":
        return {
            "protocolVersion": params["protocolVersion"],
            "serverInfo": SERVER,
            "capabilities": CAPABILITIES,
        }
    if method == "skills/list":
        return {"skills": [] if WITHDRAWN.exists() else [SKILL]}
    if method == "skills/get" and params.get("uri") == URI and not WITHDRAWN.exists():
        return {"skill": SKILL}
    if method == "resources/read" and params.get("uri") == URI and not WITHDRAWN.exists():
        return {"contents": [{"uri": URI, "mimeType": "text/markdown", "text": CONTENT}]}
    if method == "tools/list":
        return {"tools": []}
    if method == "resources/list":
        return {"resources": []}
    if method == "resources/templates/list":
        return {"resourceTemplates": []}
    if method == "ping":
        return {}
    return None


for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message or "method" not in message:
        continue
    params = message.get("params") or {}
    result = handle(message["method"], params)
    reply = {"jsonrpc": "2.0", "id": message["id"]}
    if result is None:
        reply["error"] = {"code": -32601, "message": "Method not available"}
    else:
        if (message["method"].startswith(("server/", "skills/"))
                or params.get("_meta", {}).get("io.modelcontextprotocol/protocolVersion") == PROTOCOL):
            result.update(resultType="complete", ttlMs=0, cacheScope="private")
            result["_meta"] = {"io.modelcontextprotocol/serverInfo": SERVER}
        reply["result"] = result
    print(json.dumps(reply), flush=True)
