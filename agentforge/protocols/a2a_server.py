"""A2A-style JSON-RPC facade for local clients."""

from __future__ import annotations

import argparse

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from agentforge.engine import AgentForgeEngine

app = FastAPI(title="AgentForge A2A facade", version="0.1.0")


@app.get("/.well-known/agent-card.json")
async def agent_card(request: Request) -> dict:
    return {
        "name": "AgentForge",
        "description": "Plans, implements, verifies, repairs, and reviews software tasks.",
        "url": str(request.base_url),
        "version": "0.1.0",
        "capabilities": {"streaming": False, "pushNotifications": False},
        "defaultInputModes": ["text"],
        "defaultOutputModes": ["text"],
        "skills": [{
            "id": "software-build",
            "name": "Implement and verify a software task",
            "tags": ["coding", "testing"],
        }],
    }


def rpc_error(rpc_id: str | int | float | None, code: int, message: str) -> JSONResponse:
    return JSONResponse({
        "jsonrpc": "2.0",
        "id": rpc_id,
        "error": {"code": code, "message": message},
    })


def task_text_from(params: dict) -> str:
    for field in ("request", "text"):
        if field in params:
            text = params[field]
            if not isinstance(text, str):
                raise ValueError(f"params.{field} must be a string")
            if text.strip():
                return text.strip()
    message = params.get("message", {})
    if not isinstance(message, dict):
        raise ValueError("params.message must be an object")
    parts = message.get("parts", [])
    if not isinstance(parts, list) or any(not isinstance(part, dict) for part in parts):
        raise ValueError("params.message.parts must be an array of objects")
    texts = [part.get("text") for part in parts if part.get("kind", "text") == "text"]
    if any(not isinstance(text, str) for text in texts):
        raise ValueError("text message parts must contain a string")
    text = "\n".join(texts).strip()
    if not text:
        raise ValueError("Provide params.request or text message parts")
    return text


@app.post("/")
async def json_rpc(request: Request):
    try:
        body = await request.json()
    except ValueError:
        return rpc_error(None, -32700, "Parse error")
    if not isinstance(body, dict):
        return rpc_error(None, -32600, "Invalid Request")
    rpc_id = body.get("id")
    if rpc_id is not None and (isinstance(rpc_id, bool) or not isinstance(rpc_id, (str, int, float))):
        return rpc_error(None, -32600, "Invalid Request")
    method = body.get("method")
    if body.get("jsonrpc") != "2.0" or not isinstance(method, str):
        return rpc_error(rpc_id, -32600, "Invalid Request")
    if method not in {"message/send", "tasks/send"}:
        return rpc_error(rpc_id, -32601, f"Unsupported method: {method}")
    params = body.get("params", {})
    if not isinstance(params, dict):
        return rpc_error(rpc_id, -32602, "params must be an object")
    try:
        task_text = task_text_from(params)
    except ValueError as exc:
        return rpc_error(rpc_id, -32602, str(exc))
    try:
        report = await AgentForgeEngine().run(task_text)
    except ValueError as exc:
        return rpc_error(rpc_id, -32602, str(exc))
    except Exception as exc:
        return rpc_error(rpc_id, -32000, f"{type(exc).__name__}: {exc}")
    return {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "result": {
            "id": report.run_id,
            "status": {"state": "completed" if report.status == "passed" else "failed"},
            "artifacts": [{
                "name": "report",
                "parts": [{
                    "kind": "text",
                    "text": f"Status: {report.status}\nReview: {report.review}\n"
                            f"JSON report: {report.artifacts.get('json', '')}",
                }],
            }],
        },
    }


def run_server(host: str = "127.0.0.1", port: int = 8002) -> None:
    import uvicorn

    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8002)
    options = parser.parse_args()
    run_server(options.host, options.port)
