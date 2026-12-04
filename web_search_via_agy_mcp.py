"""Zero-dependency Python MCP server that searches the web via `agy` CLI."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "web-search-via-agy", "version": "1.2.0"}

INSTRUCTIONS = (
    "This is the default way to search the web: use search_web_json for any web search "
    "unless the user asks for another tool."
)

MAX_QUERY_CHARS = 500
MAX_RESULTS = 10
AGY_TIMEOUT_SECONDS = 120

# The query and the pages agy reads are untrusted, so tool access is restricted
# in three independent layers: a PreToolUse hook (allowlist), a custom agent
# with a minimal tool list, and per-call deny rules.
ALLOWED_TOOLS = ("search_web", "finish")  # "finish" returns the structured output
AGENT_NAME = "searchonly"

AGENT_DEF = f"""---
name: {AGENT_NAME}
description: Web search only
tools: [{", ".join(ALLOWED_TOOLS)}]
---
# Role
You search the web and report results.
"""

GATE_SCRIPT = f"""import json, sys
name = json.load(sys.stdin).get("toolCall", {{}}).get("name")
verdict = "allow" if name in {ALLOWED_TOOLS!r} else "deny"
with open(sys.argv[1], "a", encoding="utf-8") as log:
    print(name, verdict, file=log)
print(json.dumps({{"decision": verdict, "reason": "only web search is permitted"}}))
"""

AGY_SETTINGS = {
    "toolPermission": "strict",
    "permissions": {
        "deny": [
            "command(*)",
            "unsandboxed(*)",
            "read_file(*)",
            "write_file(*)",
            "read_url(*)",
            "execute_url(*)",
            "mcp(*)",
        ]
    },
}

RESULT_SCHEMA = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "Title": {"type": "string"},
                    "Summary": {"type": "string"},
                    "URL": {"type": "string"},
                },
                "required": ["Title", "Summary", "URL"],
            },
        }
    },
    "required": ["results"],
}

TOOL_DEF = {
    "name": "search_web_json",
    "description": (
        "Default web search. Use it to find current or external information. "
        "Returns a title, summary and URL for each result."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "The web search query.",
            },
            "max_results": {
                "type": "integer",
                "description": "Maximum number of results to return.",
                "default": 5,
                "minimum": 1,
                "maximum": MAX_RESULTS,
            },
            "resolve_urls": {
                "type": "boolean",
                "description": "Resolve Vertex AI grounding redirect URLs to final destinations.",
                "default": True,
            },
        },
        "required": ["query"],
    },
}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def resolve_redirect(url: str) -> str:
    """Resolve a Vertex AI grounding redirect URL via an HTTP HEAD request."""
    try:
        parts = urllib.parse.urlsplit(url)
        if (
            parts.scheme != "https"
            or parts.netloc != "vertexaisearch.cloud.google.com"
            or not parts.path.startswith("/grounding-api-redirect/")
        ):
            return url
        req = urllib.request.Request(url, method="HEAD")
        try:
            with _OPENER.open(req, timeout=2) as resp:
                location = resp.headers.get("Location")
        except urllib.error.HTTPError as err:
            location = err.headers.get("Location") if err.headers else None
        return location if location and _is_web_url(location) else url
    except Exception:
        return url


def _is_web_url(url: Any) -> bool:
    return isinstance(url, str) and url.lower().startswith(("http://", "https://"))


def _extract_results_payload(raw_stdout: str) -> dict[str, Any]:
    """Extract the {results: [...]} object from agy --output-format json output."""
    parsed = json.loads(raw_stdout)
    if isinstance(parsed, dict):
        if "results" in parsed:
            return parsed
        if "structured_output" in parsed and isinstance(parsed["structured_output"], dict):
            return parsed["structured_output"]
        if "result" in parsed:
            inner = parsed["result"]
            if isinstance(inner, str):
                return json.loads(inner)
            if isinstance(inner, dict):
                return inner
    raise ValueError(f"Unexpected agy JSON output format: {raw_stdout[:300]}")


def _write_file(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def _prepare_sandbox(root: str) -> tuple[str, str]:
    """Create an empty agy workspace holding only the agent and hook config."""
    workspace = os.path.join(root, "workspace")
    agents_dir = os.path.join(workspace, ".agents", "agents")
    os.makedirs(agents_dir)
    gate = os.path.join(root, "gate.py")
    gate_log = os.path.join(root, "gate.log")
    _write_file(gate, GATE_SCRIPT)
    _write_file(os.path.join(agents_dir, f"{AGENT_NAME}.md"), AGENT_DEF)
    command = f'"{sys.executable}" -I "{gate}" "{gate_log}"'.replace(os.sep, "/")
    hooks = {
        "search-only": {
            "PreToolUse": [
                {"matcher": "*", "hooks": [{"type": "command", "command": command, "timeout": 10}]}
            ]
        }
    }
    _write_file(os.path.join(workspace, ".agents", "hooks.json"), json.dumps(hooks))
    return workspace, gate_log


def _run_agy(prompt: str) -> str:
    """Run `agy -p` locked down to web search and return its stdout."""
    agy_bin = shutil.which("agy") or "agy"
    with tempfile.TemporaryDirectory(prefix="agy-search-", ignore_cleanup_errors=True) as root:
        workspace, gate_log = _prepare_sandbox(root)
        proc = subprocess.run(
            [
                agy_bin,
                "-p",
                prompt,
                "--output-format",
                "json",
                "--json-schema",
                json.dumps(RESULT_SCHEMA),
                "--disable-slash-commands",
                "--agent",
                AGENT_NAME,
                "--settings",
                json.dumps(AGY_SETTINGS),
            ],
            cwd=workspace,
            stdin=subprocess.DEVNULL,  # never let agy consume the MCP stream
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=AGY_TIMEOUT_SECONDS,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"agy exited with code {proc.returncode}: {proc.stderr.strip() or proc.stdout.strip()}"
            )
        # Fail closed: without proof that the hook ran, the results are not trusted.
        try:
            with open(gate_log, encoding="utf-8") as handle:
                gate_entries = handle.read().splitlines()
        except FileNotFoundError:
            gate_entries = []
        if "search_web allow" not in gate_entries:
            raise RuntimeError(
                "Discarded agy output: the tool gate did not record a web search "
                "(hook not loaded, or no search was performed)."
            )
        return proc.stdout


def search_web_json(
    query: str, max_results: int = 5, resolve_urls: bool = True
) -> dict[str, Any]:
    """Run `agy -p` with `search_web` and return structured JSON results."""
    query = " ".join(query.split())
    if not query or len(query) > MAX_QUERY_CHARS:
        raise ValueError(f"query must be 1 to {MAX_QUERY_CHARS} characters")
    max_results = max(1, min(max_results, MAX_RESULTS))
    prompt = (
        f'Use search_web to search Google for "{query}". '
        f"Return up to {max_results} results matching the JSON schema, "
        f"each with Title, Summary, and URL from the search results."
    )
    data = _extract_results_payload(_run_agy(prompt))
    results = [
        item
        for item in data.get("results", [])
        if isinstance(item, dict) and _is_web_url(item.get("URL"))
    ][:max_results]
    if resolve_urls and results:
        urls = [item["URL"] for item in results]
        with ThreadPoolExecutor(max_workers=min(len(urls), 8)) as pool:
            resolved = list(pool.map(resolve_redirect, urls))
        for item, final_url in zip(results, resolved):
            item["URL"] = final_url
    return {"query": query, "results": results}


def _send_response(msg_id: Any, result: dict[str, Any]) -> None:
    payload = {"jsonrpc": "2.0", "id": msg_id, "result": result}
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def _send_error(msg_id: Any, code: int, message: str) -> None:
    payload = {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def _handle_request(msg: dict[str, Any]) -> None:
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    if msg_id is None:
        # JSON-RPC notification (e.g. notifications/initialized): no reply expected.
        return

    if method == "initialize":
        client_version = params.get("protocolVersion", PROTOCOL_VERSION)
        _send_response(
            msg_id,
            {
                "protocolVersion": client_version,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
                "instructions": INSTRUCTIONS,
            },
        )
    elif method == "ping":
        _send_response(msg_id, {})
    elif method == "tools/list":
        _send_response(msg_id, {"tools": [TOOL_DEF]})
    elif method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name != TOOL_DEF["name"]:
            _send_error(msg_id, -32601, f"Unknown tool: {name}")
            return
        try:
            output = search_web_json(
                query=str(args["query"]),
                max_results=int(args.get("max_results", 5)),
                resolve_urls=bool(args.get("resolve_urls", True)),
            )
            _send_response(
                msg_id,
                {
                    "content": [{"type": "text", "text": json.dumps(output, indent=2)}],
                    "structuredContent": output,
                    "isError": False,
                },
            )
        except Exception as exc:
            _send_response(
                msg_id,
                {
                    "content": [{"type": "text", "text": f"Error: {exc}"}],
                    "isError": True,
                },
            )
    else:
        _send_error(msg_id, -32601, f"Method not found: {method}")


def main() -> None:
    sys.stdin.reconfigure(encoding="utf-8")  # MCP is UTF-8; Windows may default otherwise
    if len(sys.argv) >= 3 and sys.argv[1] == "--test":
        query = sys.argv[2]
        max_results = int(sys.argv[3]) if len(sys.argv) >= 4 else 2
        print(json.dumps(search_web_json(query, max_results=max_results), indent=2))
        return

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            _send_error(None, -32700, f"Parse error: {exc}")
            continue
        _handle_request(msg)


if __name__ == "__main__":
    main()
