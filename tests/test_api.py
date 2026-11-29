from fastapi.testclient import TestClient
from agentforge.api import app


def test_api_requires_token(monkeypatch):
    client = TestClient(app)
    assert client.get("/health").status_code == 200
    monkeypatch.delenv("AGENTFORGE_API_TOKEN", raising=False)
    assert client.post("/runs", json={"request": "Example"}).status_code == 503
    monkeypatch.setenv("AGENTFORGE_API_TOKEN", "example-secret")
    assert client.post("/runs", json={"request": "Example"}).status_code == 401
    auth = {"Authorization": "Bearer example-secret"}
    assert client.get("/runs/not-a-run", headers=auth).status_code == 422


def test_dashboard_submits_and_displays_job_result(monkeypatch, tmp_path):
    import time
    from datetime import datetime, timezone
    import agentforge.api as api
    from agentforge.models import RunReport, ValidationSummary
    monkeypatch.setenv("AGENTFORGE_API_TOKEN", "demo-token")
    monkeypatch.setenv("AGENTFORGE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("AGENTFORGE_PROVIDER", "ollama")
    class FakeEngine:
        async def run(self, request, **kwargs):
            assert request == "Fix sample.value()"
            assert kwargs["source_repo"] == "examples/repair_target"
            assert kwargs["allow_local_execution"] is True
            now = datetime.now(timezone.utc)
            return RunReport(run_id="a" * 32, request=request, status="passed",
                             started_at=now, finished_at=now, workspace=str(tmp_path),
                             validation=ValidationSummary(passed=True, status="verified"))
    monkeypatch.setattr(api, "AgentForgeEngine", FakeEngine)
    client = TestClient(app)
    page = client.get("/")
    assert page.status_code == 200 and "Start repair" in page.text
    assert "Guided Ollama repairs verified" in page.text
    headers = {"Authorization": "Bearer demo-token"}
    assert client.get("/configuration", headers=headers).json()["provider"] == "ollama"
    assert client.post("/jobs", json={"request": "Fix sample.value()"}).status_code == 401
    submitted = client.post("/jobs", headers=headers, json={
        "request": "Fix sample.value()", "source_repo": "examples/repair_target",
        "allow_local_execution": True})
    assert submitted.status_code == 202
    job_id = submitted.json()["job_id"]
    for _ in range(100):
        result = client.get(f"/jobs/{job_id}", headers=headers).json()
        if result["status"] == "completed":
            break
        time.sleep(.01)
    assert result["status"] == "completed"
    assert result["report"]["validation"]["status"] == "verified"


def test_saved_run_history_and_report_download(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from agentforge.models import RunReport, ValidationSummary
    from agentforge.reporting import write_reports
    monkeypatch.setenv("AGENTFORGE_API_TOKEN", "history-token")
    monkeypatch.setenv("AGENTFORGE_DATA_DIR", str(tmp_path))
    now = datetime.now(timezone.utc)
    run_id = "b" * 32
    report = RunReport(run_id=run_id, request="Fix sample.value()", status="passed",
                       started_at=now, finished_at=now, workspace=str(tmp_path),
                       validation=ValidationSummary(passed=True, status="verified"),
                       metadata={"model": "qwen2.5-coder:7b"})
    write_reports(report, tmp_path / "runs" / run_id / "artifacts")
    client = TestClient(app)
    assert client.get("/history").status_code == 401
    auth = {"Authorization": "Bearer history-token"}
    listing = client.get("/history", headers=auth)
    assert listing.status_code == 200
    assert listing.json()[0]["run_id"] == run_id
    assert listing.json()[0]["validation"] == "verified"
    assert client.get(f"/runs/{run_id}", headers=auth).json()["request"] == "Fix sample.value()"
    download = client.get(f"/runs/{run_id}/report.md", headers=auth)
    assert download.status_code == 200
    assert "AgentForge run report" in download.text
    assert client.get("/runs/../report.md", headers=auth).status_code != 200


def test_history_keeps_corrupt_report_and_atomic_staging_preserves_good_report(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from pathlib import Path

    import pytest

    from agentforge.models import RunReport, ValidationSummary
    from agentforge.reporting import write_reports

    monkeypatch.setenv("AGENTFORGE_API_TOKEN", "audit-token")
    monkeypatch.setenv("AGENTFORGE_DATA_DIR", str(tmp_path))
    now = datetime.now(timezone.utc)
    good, corrupt = "a" * 32, "b" * 32
    output = tmp_path / "runs" / good / "artifacts"
    report = RunReport(run_id=good, request="Saved report", status="unverified",
                       started_at=now, finished_at=now, workspace=str(tmp_path),
                       validation=ValidationSummary(passed=False, status="unverified"))
    artifacts = write_reports(report, output)
    originals = {Path(path): Path(path).read_bytes() for path in artifacts.values()}
    broken = tmp_path / "runs" / corrupt / "artifacts" / "report.json"
    broken.parent.mkdir(parents=True)
    broken.write_text("{", encoding="utf-8")

    original_write = Path.write_text

    def interrupted_write(path, data, *args, **kwargs):
        if path.name == "report.md" and path.parent.name.startswith(".report-"):
            original_write(path, data[:10], *args, **kwargs)
            raise OSError("simulated interrupted write")
        return original_write(path, data, *args, **kwargs)

    report.request = "Update interrupted"
    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_text", interrupted_write)
        with pytest.raises(OSError, match="simulated interrupted write"):
            write_reports(report, output)
    assert {path: path.read_bytes() for path in originals} == originals
    assert sorted(p.name for p in output.iterdir()) == ["report.json", "report.md"]

    client = TestClient(app)
    headers = {"Authorization": "Bearer audit-token"}
    history = client.get("/history", headers=headers)
    assert history.status_code == 200
    by_id = {row["run_id"]: row for row in history.json()}
    assert by_id[good]["request"] == "Saved report"
    assert by_id[corrupt]["status"] == "unreadable"
    response = client.get(f"/runs/{corrupt}", headers=headers)
    assert response.status_code == 409 and response.json() == {"detail": "Saved run report is unreadable"}
    assert client.get(f"/runs/{good}/report.md", headers=headers).content == originals[output / "report.md"]
