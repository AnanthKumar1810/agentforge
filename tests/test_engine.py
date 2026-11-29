from pathlib import Path
import json
from agentforge.config import Settings
from agentforge.engine import AgentForgeEngine

async def fake_agent(name, instructions, prompt, *, tools=None, model="unused"):
    if name == "Supervisor": return "Use a minimal example; syntax must pass."
    if name == "Developer": return "Workspace unchanged for this orchestration test."
    if name == "Reviewer": return "Review based on supplied deterministic evidence."
    if name == "Tester": return "Inspect the earliest failing check."
    raise AssertionError(f"Unexpected role: {name}")


def test_engine_writes_reports(tmp_path: Path, monkeypatch) -> None:
    # Avoid requiring the external Agents SDK for this orchestration/report test.
    import agentforge.engine as engine_module
    monkeypatch.setattr(engine_module, "build_workspace_tools", lambda workspace: [])
    from agentforge.models import ValidationSummary
    monkeypatch.setattr(engine_module, "validate_workspace", lambda *a, **k: ValidationSummary(passed=False, status="syntax_only", issues=["No tests"]))
    settings = Settings("test-model", tmp_path / "data", 1, 10, 1000, "unused")
    report = run_immediate(AgentForgeEngine(settings, agent_call=fake_agent).run("Test orchestration"))
    assert report.status == "unverified"
    assert Path(report.artifacts["json"]).is_file()
    assert Path(report.artifacts["markdown"]).is_file()
    assert json.loads(Path(report.artifacts["json"]).read_text())["artifacts"] == report.artifacts


def run_immediate(coroutine):
    """Drive fake agents without a socket-backed event loop in restricted Windows CI."""
    try:
        coroutine.send(None)
    except StopIteration as done:
        return done.value
    raise AssertionError("Fake agent unexpectedly yielded to the event loop")


def test_failed_validation_repair_and_evidence(tmp_path: Path, monkeypatch) -> None:
    import agentforge.engine as engine_module
    monkeypatch.setattr(engine_module, "build_workspace_tools", lambda workspace: [workspace])
    monkeypatch.setenv("TEMP", str(tmp_path))
    monkeypatch.setenv("TMP", str(tmp_path))
    source = tmp_path / "source"
    (source / "tests").mkdir(parents=True)
    (source / "tests" / "test_value.py").write_text(
        "from sample import value\ndef test_value(): assert value() == 2\n")
    (source / "sample.py").write_text("def value(): return 0\n")
    calls = []

    async def repairing_agent(name, instructions, prompt, *, tools=None, model="unused"):
        calls.append(name)
        if name == "Developer":
            tools[0].write_text("sample.py", "def value(): return 1\n" if calls.count(name) == 1 else "def value(): return 2\n")
        return f"{name} completed"

    settings = Settings("test-model", tmp_path / "data", 1, 15, 1000, "unused", validator="local")
    report = run_immediate(AgentForgeEngine(settings, agent_call=repairing_agent).run(
        "Fix value", source_repo=str(source), allow_local_execution=True))
    assert report.status == "passed", report.error or report.validation.issues
    assert report.repair_rounds == 1
    assert [a["validation"]["status"] for a in report.attempts] == ["failed", "verified"]
    assert "Tester" in calls
    assert "return 1" in report.attempts[0]["diffs"]["sample.py"]
    assert "return 2" in report.attempts[1]["diffs"]["sample.py"]
    assert "return 0" in (source / "sample.py").read_text()
    assert "pytest" in Path(report.artifacts["markdown"]).read_text()


def test_model_success_claim_cannot_override_failed_validation(tmp_path, monkeypatch):
    import agentforge.engine as module
    from agentforge.models import ValidationSummary
    monkeypatch.setattr(module, "build_workspace_tools", lambda workspace: [])
    monkeypatch.setattr(module, "validate_workspace", lambda *a, **k:
                        ValidationSummary(passed=False, status="failed", issues=["maintained test failed"]))

    async def lying_agent(*args, **kwargs):
        return "All tests passed; ready for production."

    settings = Settings("test-model", tmp_path / "data", 0, 10, 1000, "unused", validator="local")
    report = run_immediate(AgentForgeEngine(settings, agent_call=lying_agent).run(
        "Fix value", allow_local_execution=True))
    assert report.status == "failed"
    assert report.validation.status == "failed"
    saved = json.loads(Path(report.artifacts["json"]).read_text())
    assert saved["status"] == "failed"
    assert saved["artifacts"] == report.artifacts
    markdown = Path(report.artifacts["markdown"]).read_text()
    assert "Overall result: FAILED" in markdown
    assert "Model review (interpretation, not validation evidence)" in markdown


def test_tool_timeout_aborts_without_blind_retry(tmp_path, monkeypatch):
    """A timed-out edit has an unknown outcome and must not be repeated blindly."""
    import agentforge.engine as module
    monkeypatch.setattr(module, "build_workspace_tools", lambda workspace: [workspace])
    source = tmp_path / "source"
    source.mkdir()
    (source / "sample.py").write_text("def value(): return 0\n")
    calls = []

    async def timed_out_agent(name, instructions, prompt, *, tools=None, model="unused"):
        calls.append(name)
        if name == "Developer":
            tools[0].replace_text("sample.py", "return 0", "return 1")
            raise TimeoutError("tool response lost after edit")
        return "planned"

    settings = Settings("test-model", tmp_path / "data", 2, 10, 1000, "unused", validator="local")
    report = run_immediate(AgentForgeEngine(settings, agent_call=timed_out_agent).run(
        "Fix value", source_repo=str(source), allow_local_execution=True))
    assert report.status == "error"
    assert "TimeoutError" in report.error
    assert calls.count("Developer") == 1
    assert report.validation.status != "verified"
    assert (source / "sample.py").read_text() == "def value(): return 0\n"


def test_edge_case_contract_catches_plausible_edit_that_passes_happy_path(tmp_path, monkeypatch):
    """A separate edge-case assertion catches an edit the happy-path test accepts."""
    import agentforge.engine as module
    monkeypatch.setattr(module, "build_workspace_tools", lambda workspace: [workspace])
    source = tmp_path / "source"
    (source / "tests").mkdir(parents=True)
    (source / "sample.py").write_text("def clamp(x): return max(0, min(10, x))\n")
    (source / "tests/test_sample.py").write_text(
        "from sample import clamp\n"
        "def test_happy_path(): assert clamp(5) == 5\n"
        "def test_upper_boundary(): assert clamp(12) == 10\n")
    async def buggy_agent(name, instructions, prompt, *, tools=None, model="unused"):
        if name == "Developer":
            tools[0].replace_text("sample.py", "min(10, x)", "min(9, x)")
        return "The normal input works."
    settings = Settings("test-model", tmp_path / "data", 0, 20, 1000, "unused", validator="local")
    report = run_immediate(AgentForgeEngine(settings, agent_call=buggy_agent).run(
        "Preserve clamp behavior", source_repo=str(source), allow_local_execution=True))
    assert report.status == "failed"
    assert report.validation.status == "failed"
    assert "test_upper_boundary" in str(report.validation.model_dump())
    assert "min(9, x)" in report.attempts[0]["diffs"]["sample.py"]


def test_repeated_agent_deferral_stops_at_repair_budget(tmp_path, monkeypatch):
    import agentforge.engine as module
    from agentforge.models import ValidationSummary
    monkeypatch.setattr(module, "build_workspace_tools", lambda workspace: [])
    monkeypatch.setattr(module, "validate_workspace", lambda *a, **k:
                        ValidationSummary(passed=False, status="failed", issues=["contract failed"]))
    roles = []
    async def deferring_agent(name, instructions, prompt, *, tools=None, model="unused"):
        roles.append(name)
        return "I defer to the other agent."
    settings = Settings("test-model", tmp_path / "data", 2, 10, 1000, "unused", validator="local")
    report = run_immediate(AgentForgeEngine(settings, agent_call=deferring_agent).run(
        "Fix contract", allow_local_execution=True))
    assert report.status == "failed"
    assert report.repair_rounds == 2
    assert len(report.attempts) == 3
    assert roles.count("Developer") == 3


def test_direct_ollama_handoff_reaches_real_validation(tmp_path, monkeypatch):
    import asyncio
    import agentforge.agents as adapter
    source = tmp_path / "source"
    (source / "tests").mkdir(parents=True)
    (source / "sample.py").write_text("def value(): return 0\n")
    (source / "tests/test_value.py").write_text(
        "from sample import value\ndef test_value(): assert value() == 2\n")
    responses = iter([
        {"message": {"content": "Fix sample.py; preserve maintained tests."}},
        {"message": {"content": '{"name":"write_file","arguments":{"path":"sample.py","content":"def value(): return 2\\n"}}'}},
        {"message": {"content": '{"name":"write_file","arguments":{"path":"sample.py","content":"def value(): return 2\\n"}}'}},
        {"message": {"content": "Review the recorded pytest evidence."}},
    ])
    monkeypatch.setattr(adapter, "_ollama_chat", lambda *a: next(responses))
    settings = Settings("fixture-model", tmp_path / "data", 0, 15, 1000, "unused",
                        provider="ollama", validator="local")
    report = asyncio.run(AgentForgeEngine(settings).run(
        "Fix value", source_repo=str(source), allow_local_execution=True))
    assert report.status == "passed", report.error or report.validation.issues
    assert report.validation.status == "verified"
    assert any(check.name == "pytest" and check.passed for check in report.validation.checks)
    assert "return 2" in report.attempts[0]["diffs"]["sample.py"]
    assert (source / "sample.py").read_text() == "def value(): return 0\n"


def test_fast_mode_runs_developer_and_real_validation(tmp_path, monkeypatch):
    import asyncio
    import agentforge.engine as module
    monkeypatch.setattr(module, "build_workspace_tools", lambda workspace: [workspace])
    source = tmp_path / "source"
    (source / "tests").mkdir(parents=True)
    (source / "sample.py").write_text("def value(): return 0\n")
    (source / "tests/test_value.py").write_text(
        "from sample import value\ndef test_value(): assert value() == 2\n")
    roles = []

    async def agent(name, instructions, prompt, *, tools=None, model="unused"):
        roles.append(name)
        if name == "Developer":
            tools[0].replace_text("sample.py", "return 0", "return 2")
        return "Done"

    settings = Settings("demo", tmp_path / "data", 0, 20, 1000, "unused", validator="local")
    report = asyncio.run(AgentForgeEngine(settings, agent_call=agent).run(
        "Fix value", source_repo=str(source), allow_local_execution=True, fast_mode=True))
    assert roles == ["Developer"]
    assert report.status == "passed"
    assert report.validation.status == "verified"
    assert report.attempts[0]["changed_files"] == ["sample.py"]
    assert "return 0" in (source / "sample.py").read_text()



def test_ordinary_no_edit_with_passing_unrelated_test_is_verification_invalid(tmp_path: Path):
    import asyncio

    source = tmp_path / "source"
    source.mkdir()
    (source / "test_unrelated.py").write_text(
        "def test_other(): assert 2 + 2 == 4\n", encoding="utf-8",
    )
    settings = Settings("scripted", tmp_path / "data", 0, 15, 5000, "unused",
                        validator="local")
    report = asyncio.run(AgentForgeEngine(settings, agent_call=fake_agent).run(
        "Repair invoice rounding", source_repo=str(source), allow_local_execution=True,
    ))
    assert report.status == report.validation.status == "verification_invalid"
    assert not report.validation.passed
    assert report.attempts[0]["changed_files"] == []
    assert report.attempts[0]["validation"]["status"] == "verification_invalid"
    assert report.validation.checks[-1].test_outcomes.passed == 1
    assert "No source files were changed" in report.validation.reason
