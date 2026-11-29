"""Exercise SDK evaluation, workflow routing and telemetry over loopback HTTP."""

import asyncio
import json
import shutil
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
    ("value", "enabled", "enrolled", "scenario", "strategy", "source", "expected_events"),
    [
        ("control", True, True, "fixed", "control", "flagsmith",
         ["$flag_exposure", FIRST_PASS_EVENT]),
        ("direct", True, True, "fixed", "direct", "flagsmith",
         ["$flag_exposure", FIRST_PASS_EVENT]),
        ("direct", True, True, "retry", "direct", "flagsmith", ["$flag_exposure"]),
        ("direct", True, True, "all_skipped", "direct", "flagsmith", ["$flag_exposure"]),
        ("direct", True, True, "regression_skipped", "direct", "flagsmith", ["$flag_exposure"]),
        ("direct", True, True, "new_test", "direct", "flagsmith", ["$flag_exposure"]),
        ("direct", True, True, "already_green", "direct", "flagsmith", []),
        ("direct", True, True, "no_edit", "direct", "flagsmith", []),
        ("direct", True, True, "reverted", "direct", "flagsmith", []),
        ("direct", True, True, "missing_tests", "direct", "flagsmith", []),
        ("direct", True, False, "fixed", "direct", "flagsmith", []),
        ("direct", False, False, "fixed", "control", "flagsmith_disabled", []),
        ("unknown", True, True, "fixed", "control", "flagsmith_fallback", []),
        (None, True, True, "fixed", "control", "flagsmith_fallback", []),
    ],
)
def test_planning_run(
    tmp_path, monkeypatch, value, enabled, enrolled, scenario, strategy, source, expected_events,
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
        if name == "Developer" and scenario != "no_edit":
            result = 1 if scenario == "retry" and roles.count(name) == 1 else 2
            tools[0].write_text("sample.py", f"def value():\n    return {result}\n")
            if scenario == "reverted":
                tools[0].write_text("sample.py", (fixture / "sample.py").read_text(encoding="utf-8"))
            if scenario == "new_test":
                tools[0].write_text("test_added.py", "def test_new(): assert True\n")
        if name == "Supervisor":
            assert "Repository paths" in prompt and "sample.py" in prompt
        return f"Completed {name}"

    monkeypatch.setattr("agentforge.engine.build_workspace_tools", lambda workspace: [workspace])
    identity = uuid4().hex
    subject = experiment_subject(identity)
    settings = Settings("scripted", tmp_path / "data", 1, 15, 5000, "unused", validator="local")
    fixture = tmp_path / "fixture"
    shutil.copytree(FIXTURE, fixture)
    if scenario == "already_green":
        (fixture / "sample.py").write_text("def value():\n    return 2\n")
    if scenario == "missing_tests":
        shutil.rmtree(fixture / "tests")
    if scenario in {"no_edit", "reverted"}:
        (fixture / "tests" / "test_sample.py").write_text(
            "def test_unrelated(): assert 2 + 2 == 4\n", encoding="utf-8",
        )
    if scenario in {"all_skipped", "regression_skipped"}:
        test_path = fixture / "tests" / "test_sample.py"
        test_path.write_text(
            "import pytest\nfrom sample import value\ndef test_value():\n"
            "    if value() == 2: pytest.skip('fixture unavailable')\n    assert value() == 2\n"
            + ("def test_unrelated(): assert True\n" if scenario == "regression_skipped" else ""),
            encoding="utf-8",
        )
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
                "Fix sample.value()", source_repo=str(fixture),
                allow_local_execution=True, experiment_identity=identity,
            ))
        finally:
            server.shutdown()
            worker.join()

    assert requests == [{"identifier": subject, "traits": [], "transient": True}]
    expected_status = {
        "new_test": "error", "missing_tests": "unverified", "all_skipped": "unverified",
        "regression_skipped": "unverified", "already_green": "verification_invalid",
        "no_edit": "verification_invalid", "reverted": "verification_invalid",
    }
    assert report.status == expected_status.get(scenario, "passed"), report.error or report.validation.issues
    if scenario in {"already_green", "no_edit", "reverted"}:
        assert report.attempts[0]["changed_files"] == []
        assert report.attempts[0]["validation"]["status"] == "verification_invalid"
        assert report.validation.status == "verification_invalid"
        assert not report.validation.passed
        assert report.validation.checks[-1].passed
        assert report.validation.checks[-1].test_outcomes.passed == 1
        assert "No source files were changed" in report.validation.reason
    if scenario == "fixed":
        assert report.attempts[0]["changed_files"] == ["sample.py"]
        assert report.validation.status == "verified"
        assert report.validation.checks[-1].test_outcomes.passed == 1
    assert report.repair_rounds == int(scenario == "retry")
    assert ("Supervisor" in roles) == (strategy == "control")
    assert roles[-1] == ("Developer" if scenario == "new_test" else "Reviewer")
    assignment = report.metadata["planning_experiment"]
    assert assignment["strategy"] == strategy
    assert assignment["source"] == source
    assert assignment["exposure_queued"] is bool(expected_events)
    assert assignment["first_pass_verified"] is (FIRST_PASS_EVENT in expected_events)
    if scenario in {"fixed", "all_skipped", "regression_skipped"}:
        markdown = Path(report.artifacts["markdown"]).read_text(encoding="utf-8")
        assert "JUnit XML" in markdown
    if scenario == "all_skipped":
        assert "No tests passed" in report.validation.reason
        assert report.validation.checks[-1].test_outcomes.passed == 0
    if scenario == "regression_skipped":
        assert report.validation.checks[-1].test_outcomes.passed == 1
        assert "failed on the baseline" in report.validation.reason
    if scenario == "new_test":
        assert "Protected test" in report.error
        assert assignment["first_attempt_seconds"] is None
    else:
        assert assignment["first_attempt_seconds"] >= 0
    if scenario == "already_green":
        assert assignment["baseline_status"] == "verified"
        assert assignment["baseline_pytest_exit_code"] == 0
    if scenario == "missing_tests":
        assert assignment["baseline_status"] == "unverified"
        assert assignment["baseline_pytest_exit_code"] == 5
    if expected_events:
        assert assignment["baseline_pytest_exit_code"] == 1
    assert identity not in report.model_dump_json() and subject not in report.model_dump_json()
    assert [event["event"] for event in events] == expected_events
    assert all(event["identifier"] == subject for event in events)
    if events:
        assert events[0]["value"] == value
        assert events[0]["metadata"]["experiment_id"] == 7
