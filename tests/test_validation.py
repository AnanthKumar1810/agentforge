from pathlib import Path
import pytest

from agentforge.validation import validate_workspace


def test_compile_failure_is_reported(tmp_path: Path) -> None:
    root = tmp_path / "workspace"; root.mkdir()
    (root / "broken.py").write_text("def broken(:\n", encoding="utf-8")
    result = validate_workspace(root, timeout_seconds=10)
    assert not result.passed
    assert any(check.name == "python-syntax" and not check.passed for check in result.checks)


def test_valid_python_compiles(tmp_path: Path) -> None:
    root = tmp_path / "workspace"; root.mkdir()
    (root / "example.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    result = validate_workspace(root, timeout_seconds=10)
    check = next(check for check in result.checks if check.name == "python-syntax")
    assert check.passed
    assert result.status == "syntax_only"


def test_syntax_failure_skips_test_execution(tmp_path: Path) -> None:
    (tmp_path / "broken.py").write_text("def broken(:\n", encoding="utf-8")
    marker = tmp_path / "pytest-ran"
    (tmp_path / "test_sentinel.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).touch()\n", encoding="utf-8",
    )

    result = validate_workspace(tmp_path, timeout_seconds=10)

    assert result.status == "failed"
    assert [check.name for check in result.checks] == ["python-syntax"]
    assert not marker.exists()


def test_junit_evidence_keeps_passing_and_skipped_cases_separate(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "test_sample.py").write_text(
        "import pytest\ndef test_pass(): assert True\n"
        "@pytest.mark.skip(reason='fixture unavailable')\ndef test_skip(): assert False\n",
        encoding="utf-8",
    )
    evidence = tmp_path / "evidence"
    first = validate_workspace(root, evidence_dir=evidence)
    second = validate_workspace(root, evidence_dir=evidence)
    assert first.status == second.status == "verified"
    check = first.checks[-1]
    assert check.test_outcomes.model_dump() == {"passed": 1, "skipped": 1, "failed": 0, "errors": 0}
    assert Path(check.evidence_path).is_file()
    assert first.checks[-1].evidence_path != second.checks[-1].evidence_path


@pytest.mark.parametrize(
    ("body", "status", "reason"),
    [
        ("import pytest\ndef test_skip(): pytest.skip('missing fixture')\n",
         "unverified", "No tests passed."),
        ("import pytest\n@pytest.mark.xfail\ndef test_xfail(): assert False\n",
         "unverified", "No tests passed."),
        ("# No tests are defined\n", "unverified", "No tests were collected."),
        ("import pytest\npytest.skip('missing fixture', allow_module_level=True)\n",
         "unverified", "Pytest recorded collection-time skips."),
        ("def test_fail(): assert False\n", "failed", "One or more tests failed."),
        ("import pytest\n@pytest.fixture\ndef f(): raise RuntimeError()\ndef test_error(f): pass\n",
         "error", "reported test execution errors."),
    ],
)
def test_pytest_outcomes(tmp_path: Path, body: str, status: str, reason: str) -> None:
    (tmp_path / "test_sample.py").write_text(body, encoding="utf-8")
    result = validate_workspace(tmp_path)
    assert result.status == status
    assert not result.passed
    assert reason in result.reason


@pytest.mark.parametrize("xml", [
    None, "<broken", '<testsuite tests="1"/>',
    '<testsuite tests="1" failures="1"><testcase name="contradictory"/></testsuite>',
])
def test_missing_or_invalid_junit_never_verifies(tmp_path: Path, monkeypatch, xml) -> None:
    from agentforge import validation
    from agentforge.models import ValidationCheck

    (tmp_path / "test_sample.py").touch()
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    (evidence / "results.xml").write_text(
        '<testsuite tests="1"><testcase name="stale"/></testsuite>', encoding="utf-8",
    )

    def check(name, command, *args, **kwargs):
        if name == "pytest" and xml is not None:
            filename = next(arg.split("=", 1)[1] for arg in command if arg.startswith("--junitxml="))
            Path(filename).write_text(xml, encoding="utf-8")
        return ValidationCheck(name=name, passed=True, exit_code=0)

    monkeypatch.setattr(validation, "_run_check", check)
    result = validate_workspace(tmp_path, evidence_dir=evidence)
    assert result.status == "error"
    assert "Missing or invalid pytest evidence" in result.reason
    assert not result.passed


def test_timeout_cannot_verify_even_with_junit(tmp_path: Path, monkeypatch) -> None:
    from agentforge import validation
    from agentforge.models import ValidationCheck

    (tmp_path / "test_sample.py").touch()

    def check(name, command, *args, **kwargs):
        if name == "python-syntax":
            return ValidationCheck(name=name, passed=True, exit_code=0)
        filename = next(arg.split("=", 1)[1] for arg in command if arg.startswith("--junitxml="))
        Path(filename).write_text(
            '<testsuite tests="1"><testcase name="partial"/></testsuite>', encoding="utf-8",
        )
        return ValidationCheck(name=name, passed=False, output="Timed out after 1s")

    monkeypatch.setattr(validation, "_run_check", check)
    result = validate_workspace(tmp_path)
    assert result.status == "error"
    assert not result.passed
    assert "Timed out after 1s" in result.issues[0]


def test_docker_passes_junit_through_a_separate_mount(tmp_path: Path, monkeypatch) -> None:
    from agentforge import validation
    from agentforge.models import ValidationCheck

    root = tmp_path / "source"
    root.mkdir()
    (root / "test_sample.py").touch()

    def check(name, command, *args, **kwargs):
        assert f"type=bind,source={root},target=/workspace,readonly" in command
        if name == "pytest":
            mount = next(arg for arg in command if arg.endswith(",target=/evidence"))
            host_dir = Path(mount.removeprefix("type=bind,source=").removesuffix(",target=/evidence"))
            assert not host_dir.is_relative_to(root)
            assert "--junitxml=/evidence/results.xml" in command
            (host_dir / "results.xml").write_text(
                '<testsuites><testsuite tests="1"><testcase name="test_sample"/></testsuite></testsuites>',
                encoding="utf-8",
            )
        return ValidationCheck(name=name, passed=True, exit_code=0)

    monkeypatch.setattr(validation, "_run_check", check)
    result = validate_workspace(root, runner="docker", evidence_dir=tmp_path / "evidence")
    assert result.status == "verified"
    assert Path(result.checks[-1].evidence_path).is_file()
