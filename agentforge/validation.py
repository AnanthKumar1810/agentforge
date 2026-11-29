"""Deterministic syntax/test checks with bounded execution time."""

from __future__ import annotations

import os
import stat
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory, mkdtemp
from contextlib import nullcontext
import time
import uuid
from xml.etree import ElementTree

from agentforge.models import TestOutcomes, ValidationCheck, ValidationSummary

MAX_OUTPUT_CHARS = 12_000
MAX_JUNIT_BYTES = 8 * 1024 * 1024

# The same program runs locally and inside the read-only validator container.
# Compiling bytes respects Python source encoding declarations and writes no .pyc.
COMPILE_WORKSPACE = """\
from pathlib import Path
import sys

try:
    for path in Path(".").rglob("*.py"):
        compile(path.read_bytes(), str(path), "exec", dont_inherit=True)
except SyntaxError as exc:
    print(f"{exc.filename}, line {exc.lineno}: {type(exc).__name__}: {exc.msg}", file=sys.stderr)
    sys.exit(1)
except OSError as exc:
    print(exc, file=sys.stderr)
    sys.exit(2)
"""


def _safe_env(workspace: Path) -> dict[str, str]:
    allowed = ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE")
    env = {key: os.environ[key] for key in allowed if key in os.environ}
    env.update({"PYTHONPATH": str(workspace), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"})
    return env


def _run_check(name: str, command: list[str], cwd: Path, timeout_seconds: int, *, container_name: str | None = None) -> ValidationCheck:
    started = time.monotonic()
    try:
        proc = subprocess.run(
            command, cwd=cwd, env=_safe_env(cwd), shell=False, timeout=timeout_seconds,
            capture_output=True, text=True, errors="replace", check=False,
        )
        output = (proc.stdout + "\n" + proc.stderr).strip()[-MAX_OUTPUT_CHARS:]
        return ValidationCheck(
            name=name, passed=proc.returncode == 0,
            duration_seconds=round(time.monotonic() - started, 3),
            exit_code=proc.returncode, output=output,
        )
    except subprocess.TimeoutExpired as exc:
        if container_name:
            try:
                subprocess.run(["docker", "rm", "-f", container_name], capture_output=True, timeout=10, check=False)
            except (OSError, subprocess.TimeoutExpired):
                pass
        detail = exc.stdout or ""
        if isinstance(detail, bytes):
            detail = detail.decode("utf-8", errors="replace")
        return ValidationCheck(
            name=name, passed=False, duration_seconds=round(time.monotonic() - started, 3),
            exit_code=None, output=(str(detail) + f"\nTimed out after {timeout_seconds}s")[-MAX_OUTPUT_CHARS:],
        )
    except OSError as exc:
        return ValidationCheck(
            name=name, passed=False, duration_seconds=round(time.monotonic() - started, 3),
            exit_code=None, output=f"Could not start check: {exc}",
        )


def _docker_command(root: Path, arguments: list[str], *, evidence: Path | None = None) -> tuple[list[str], str]:
    name = "agentforge-validation-" + uuid.uuid4().hex[:16]
    evidence_mount = [
        "--mount", f"type=bind,source={evidence},target=/evidence",
    ] if evidence is not None else []
    return ([
        "docker", "run", "--rm", "--pull=never", "--name", name,
        "--network=none", "--read-only", "--cap-drop=ALL",
        "--security-opt=no-new-privileges", "--pids-limit=256", "--memory=512m", "--cpus=1",
        "--user=65534:65534", "--tmpfs=/tmp:rw,nosuid,size=64m",
        "--mount", f"type=bind,source={root},target=/workspace,readonly",
        *evidence_mount,
        "--workdir=/workspace", "--env=PYTHONPATH=/workspace:/workspace/src",
        "--env=PYTHONDONTWRITEBYTECODE=1", "--env=PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
        "agentforge-validator:py313", "python", *arguments,
    ], name)



def _junit_cases(path: Path) -> list[ElementTree.Element]:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_JUNIT_BYTES:
        raise ValueError("expected a regular JUnit file within the size limit")
    with path.open("rb") as report:
        data = report.read(MAX_JUNIT_BYTES + 1)
    if len(data) > MAX_JUNIT_BYTES or b"<!DOCTYPE" in data.upper() or b"\x00" in data:
        raise ValueError("unsupported JUnit XML")
    root = ElementTree.fromstring(data)
    suites = [root] if root.tag == "testsuite" else list(root) if root.tag == "testsuites" else []
    if not suites or any(suite.tag != "testsuite" for suite in suites):
        raise ValueError("expected JUnit test suites")
    collected = []
    for suite in suites:
        cases = suite.findall("testcase")
        expected = {
            "tests": len(cases),
            "errors": sum(case.find("error") is not None for case in cases),
            "failures": sum(case.find("failure") is not None for case in cases),
            "skipped": sum(case.find("skipped") is not None for case in cases),
        }
        if "tests" not in suite.attrib or any(
            int(suite.attrib[label]) != count for label, count in expected.items()
            if label in suite.attrib
        ):
            raise ValueError("JUnit suite counts do not match testcase records")
        collected.extend(cases)
    return collected


def _case_outcome(case: ElementTree.Element) -> str:
    for tag, outcome in (("error", "errors"), ("failure", "failed"), ("skipped", "skipped")):
        if case.find(tag) is not None:
            return outcome
    return "passed"


def _read_junit(path: Path) -> TestOutcomes:
    counts = TestOutcomes()
    for case in _junit_cases(path):
        outcome = _case_outcome(case)
        setattr(counts, outcome, getattr(counts, outcome) + 1)
    return counts


def _evidence_for_suite(validation: ValidationSummary) -> Path | None:
    for check in reversed(validation.checks):
        if check.name in {"pytest", "pytest-full"} and check.evidence_path:
            return Path(check.evidence_path)
    return None


def _regression_tests_passed(before: ValidationSummary, after: ValidationSummary) -> bool:
    """Require each previously failing case to appear as passed in the full suite."""
    baseline = _evidence_for_suite(before)
    repaired = _evidence_for_suite(after)
    if baseline is None or repaired is None:
        return False
    try:
        failed = _junit_ids(baseline, "failed")
        passing = _junit_ids(repaired, "passed")
    except (OSError, KeyError, ValueError, ElementTree.ParseError):
        return False
    return bool(failed) and failed <= passing


def _junit_ids(report: Path, outcome: str) -> set[tuple[str, str]]:
    return {
        (case.get("classname", ""), case.attrib["name"])
        for case in _junit_cases(report) if _case_outcome(case) == outcome
    }


def _run_pytest(
    name: str, root: Path, targets: list[str], timeout_seconds: int,
    runner: str, evidence_dir: Path | None,
) -> tuple[ValidationCheck, str]:
    prefix = f"{name}-"
    directory = (TemporaryDirectory(prefix=prefix) if evidence_dir is None
                 else nullcontext(mkdtemp(prefix=prefix, dir=evidence_dir)))
    with directory as staging:
        folder = Path(staging).resolve()
        result_path = folder / "results.xml"
        if runner == "docker":
            # The validator's unprivileged UID writes only into this fresh bind mount.
            folder.chmod(0o777)
            paths = ["/workspace" if path == "." else "/workspace/" + path for path in targets]
            command, container = _docker_command(
                root, ["-m", "pytest", "-q", "-p", "no:cacheprovider", "--basetemp=/tmp/pytest",
                       "--junitxml=/evidence/results.xml", "--", *paths], evidence=folder,
            )
            try:
                check = _run_check(name, command, root, timeout_seconds, container_name=container)
            finally:
                folder.chmod(0o700)
        else:
            check = _run_check(
                name, [sys.executable, "-m", "pytest", "-q", f"--junitxml={result_path}", "--",
                       *targets], root, timeout_seconds,
            )
        try:
            counts = _read_junit(result_path)
        except (OSError, KeyError, ValueError, ElementTree.ParseError) as exc:
            check.reason = f"Missing or invalid pytest evidence: {exc}"
            check.passed = False
            return check, "error"
        check.test_outcomes = counts
        if evidence_dir is not None:
            check.evidence_path = str(result_path)

    check.passed = False
    total = counts.passed + counts.skipped + counts.failed + counts.errors
    if check.exit_code not in {0, 1, 5} or counts.errors:
        check.reason = "Pytest did not complete successfully or reported test execution errors."
        return check, "error"
    if check.exit_code == 1 and counts.failed:
        check.reason = "One or more tests failed."
        return check, "failed"
    if check.exit_code == 5 and total == counts.skipped:
        check.reason = (
            "No tests were collected. Pytest recorded collection-time skips."
            if counts.skipped else "No tests were collected."
        )
        return check, "unverified"
    if check.exit_code != 0 or counts.failed or total == 0:
        check.reason = "Pytest exit code and test evidence disagree."
        return check, "error"
    if counts.passed == 0:
        check.reason = "All tests were skipped or expected to fail. No tests passed."
        return check, "unverified"
    check.reason = "At least one test passed and no tests failed."
    check.passed = True
    return check, "verified"


def validate_workspace(workspace: Path, *, timeout_seconds: int = 90,
                       selected_tests: list[str] | None = None, runner: str = "local",
                       evidence_dir: Path | None = None,
                       failed_baseline: ValidationSummary | None = None) -> ValidationSummary:
    if runner not in {"local", "docker"}:
        raise ValueError("runner must be local or docker")
    root = workspace.resolve()
    started = time.monotonic()
    syntax = ["-c", COMPILE_WORKSPACE]
    if runner == "docker":
        command, container = _docker_command(root, syntax)
        syntax_check = _run_check("python-syntax", command, root, timeout_seconds, container_name=container)
    else:
        syntax_check = _run_check("python-syntax", [sys.executable, *syntax], root, timeout_seconds)
    checks = [syntax_check]
    targets: list[str] = []
    if not syntax_check.passed:
        status = "failed" if syntax_check.exit_code == 1 else "error"
        detail = syntax_check.output.strip().splitlines()
        reason = "Python compilation failed." if status == "failed" else "Could not complete Python compilation."
        if detail:
            reason += " " + detail[-1]
        syntax_check.reason = reason
    else:
        # Omitting positional paths lets pytest apply the repository's testpaths.
        targets = selected_tests or []
        if evidence_dir is not None:
            evidence_dir.mkdir(parents=True, exist_ok=True)
        results = [_run_pytest("pytest", root, targets, timeout_seconds, runner, evidence_dir)]
        if selected_tests and results[0][1] != "error":
            results.append(_run_pytest("pytest-full", root, [], timeout_seconds, runner, evidence_dir))
        checks.extend(check for check, _ in results)
        priority = {"verified": 0, "unverified": 1, "failed": 2, "error": 3}
        limiting_check, status = max(results, key=lambda result: priority[result[1]])
        reason = limiting_check.reason

    issues = [
        f"{check.name}: {check.reason or status} (exit={check.exit_code}): {check.output[-1800:]}"
        for check in checks if not check.passed
    ]
    summary = ValidationSummary(
        passed=status == "verified", checks=checks, issues=issues, status=status, reason=reason,
        selected_tests=targets, duration_seconds=round(time.monotonic() - started, 3),
    )
    if summary.passed and failed_baseline is not None:
        if not _regression_tests_passed(failed_baseline, summary):
            summary.passed = False
            summary.status = "unverified"
            summary.reason = "Not every testcase that failed on the baseline was recorded as passed."
            summary.issues.append(summary.reason)
    return summary
