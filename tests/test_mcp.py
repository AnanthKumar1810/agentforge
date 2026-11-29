"""Exercise MCP tool dispatch inside the SDK's running event loop."""

import json

import pytest

from agentforge import engine
from agentforge.protocols.mcp_server import create_server


@pytest.mark.asyncio
async def test_mcp_submits_task_and_reads_saved_report(tmp_path, monkeypatch):
    pytest.importorskip("mcp.server.fastmcp", exc_type=ImportError)
    from mcp.shared.memory import create_connected_server_and_client_session

    monkeypatch.setenv("AGENTFORGE_DATA_DIR", str(tmp_path))
    roles = []

    async def scripted_model(role, instructions, prompt, **kwargs):
        roles.append(role)
        return f"Audit fixture response from {role}"

    monkeypatch.setattr(engine, "run_agent", scripted_model)
    async with create_connected_server_and_client_session(create_server()) as session:
        tools = await session.list_tools()
        assert {tool.name for tool in tools.tools} == {"submit_software_task", "read_run_report"}

        result = await session.call_tool("submit_software_task", {"request": "Review a sample task"})
        assert not result.isError, result.content
        report = json.loads(result.content[0].text)
        assert report["status"] == "unverified"
        assert report["error"] is None
        assert roles == ["Supervisor", "Developer", "Reviewer"]

        saved = await session.call_tool("read_run_report", {"run_id": report["run_id"]})
        assert not saved.isError, saved.content
        assert json.loads(saved.content[0].text) == report
