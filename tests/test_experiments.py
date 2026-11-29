"""Exercise SDK evaluation, workflow routing and telemetry over loopback HTTP."""

import asyncio
import json
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from uuid import uuid4

import pytest

from agentforge.config import Settings
from agentforge.engine import AgentForgeEngine
from agentforge.experiments import FIRST_PASS_EVENT, PLANNING_FLAG, experiment_subject

FIXTURE = Path(__file__).resolve().parents[1] / "examples" / "repair_target"


@pytest.mark.parametrize(
    ("value", "enabled", "enrolled", "first_pass", "strategy", "source", "expected_events"),
    [
        ("control", True, True, True, "control", "flagsmith", ["$flag_exposure", FIRST_PASS_EVENT]),
        ("direct", True, True, True, "direct", "flagsmith", ["$flag_exposure", FIRST_PASS_EVENT]),
        ("direct", True, True, False, "direct", "flagsmith", ["$flag_exposure"]),
        ("direct", True, False, True, "direct", "flagsmith", []),
        ("direct", False, False, True, "control", "flagsmith_disabled", []),
        ("unknown", True, True, True, "control", "flagsmith_fallback", []),
        (None, True, True, True, "control", "flagsmith_fallback", []),
    ],
)
def test_planning_run(
    tmp_path, monkeypatch, value, enabled, enrolled, first_pass, strategy, source, expected_events,
):
    requests, events = [], []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            assert self.headers["X-Environment-Key"] == "test-key"
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/api/v1/identities/":
                requests.append(payload)
                if value is None:
                    self.send_error(503)
                    return
                response = {"flags": [{
                    "feature": {"id": 1, "name": PLANNING_FLAG},
                    "feature_state_value": value, "enabled": enabled, "variant": value,
                    "metadata": {"experiment": {"id": 7, "name": "Planning",
                                              "in_experiment": enrolled}},
                }]}
            else:
                assert self.path == "/api/v1/events"
                events.extend(payload["events"])
                response = {}
            content = json.dumps(response).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, *args):
            pass

    roles = []

    async def scripted_agent(name, instructions, prompt, *, tools, model):
        roles.append(name)
        if name == "Developer":
            result = 2 if first_pass or roles.count(name) == 2 else 1
            tools[0].write_text("sample.py", f"def value():\n    return {result}\n")
        return f"Completed {name}"

    monkeypatch.setattr("agentforge.engine.build_workspace_tools", lambda workspace: [workspace])
    identity = uuid4().hex
    subject = experiment_subject(identity)
    settings = Settings("scripted", tmp_path, 1, 15, 5000, "unused", validator="local")
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        base_url = f"http://127.0.0.1:{server.server_port}/api/"
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        try:
            report = asyncio.run(AgentForgeEngine(
                replace(settings, flagsmith_environment_key="test-key",
                        flagsmith_api_url=base_url + "v1/", flagsmith_events_api_url=base_url),
                agent_call=scripted_agent,
            ).run(
                "Fix sample.value()", source_repo=str(FIXTURE),
                allow_local_execution=True, experiment_identity=identity,
            ))
        finally:
            server.shutdown()
            worker.join()

    assert requests == [{"identifier": subject, "traits": [], "transient": True}]
    assert report.status == "passed", report.error or report.validation.issues
    assert report.repair_rounds == (0 if first_pass else 1)
    assert ("Supervisor" in roles) == (strategy == "control")
    assert roles[-1] == "Reviewer"
    assert report.metadata["planning_experiment"]["strategy"] == strategy
    assert report.metadata["planning_experiment"]["source"] == source
    assert identity not in report.model_dump_json() and subject not in report.model_dump_json()
    assert [event["event"] for event in events] == expected_events
    assert all(event["identifier"] == subject for event in events)
    if events:
        assert events[0]["value"] == value
        assert events[0]["metadata"]["experiment_id"] == 7
