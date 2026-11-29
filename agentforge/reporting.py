"""Human- and machine-readable report output."""

from __future__ import annotations
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from agentforge.models import RunReport


def _evidence_lines(check: dict) -> list[str]:
    lines = []
    if reason := check.get("reason"):
        lines.append(f"- Reason: {reason}")
    if counts := check.get("test_outcomes"):
        lines.append(
            f"- Tests: {counts['passed']} passed, {counts['skipped']} skipped or expected to fail, "
            f"{counts['failed']} failed, {counts['errors']} errors"
        )
    if location := check.get("evidence_path"):
        lines.append(f"- JUnit XML: `{location}`")
    return lines


def write_reports(report: RunReport, output_dir: Path) -> dict[str, str]:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "report.json"
    markdown_path = output_dir / "report.md"
    report.artifacts = {"json": str(json_path.resolve()), "markdown": str(markdown_path.resolve())}
    lines = [
        "# AgentForge run report", "", f"- Run ID: {report.run_id}",
        f"- Status: {report.status}", f"- Started: {report.started_at.isoformat()}",
        f"- Finished: {report.finished_at.isoformat()}", f"- Workspace: {report.workspace}",
        f"- Repair rounds: {report.repair_rounds}",
    ]
    if assignment := report.metadata.get("planning_experiment"):
        lines += [
            f"- Planning flag: {assignment['flag']}",
            f"- Planning strategy: {assignment['strategy']}",
            f"- Assignment source: {assignment['source']}",
            f"- Flagsmith experiment ID: {assignment['experiment_id'] or 'none'}",
        ]
        if assignment.get("baseline_status") is not None:
            lines += [
                f"- Baseline validation: {assignment['baseline_status']} "
                f"(pytest exit {assignment['baseline_pytest_exit_code']})",
                f"- Exposure queued: {'yes' if assignment['exposure_queued'] else 'no'}",
            ]
        if assignment.get("first_attempt_seconds") is not None:
            lines.append(f"- Time to first validation: {assignment['first_attempt_seconds']:.3f}s")
    lines += [
        "", "## Request", "", report.request,
        "", "## Plan", "", report.plan or "(No plan output)", "", "## Validation", "",
        f"Overall result: {report.validation.status.upper()} ({'checks passed' if report.validation.passed else 'acceptance not established'})", "",
    ]
    if report.validation.reason:
        lines += [report.validation.reason, ""]
    for check in report.validation.checks:
        label = "PASS" if check.passed else check.reason or "FAIL"
        lines += [f"### {check.name}: {label}", "",
                  f"- Duration: {check.duration_seconds:.3f}s", f"- Exit code: {check.exit_code}",
                  *_evidence_lines(check.model_dump()), "", "Output:", "", check.output or "(no output)", ""]
    if report.validation.issues:
        lines += ["### Issues", ""] + [f"- {item}" for item in report.validation.issues] + [""]
    if report.tester_notes:
        lines += ["## Tester notes", ""] + [f"- {item}" for item in report.tester_notes] + [""]
    lines += ["## Attempts", ""]
    for attempt in report.attempts:
        lines += [f"### Round {attempt['round']}", "", f"Changed: {', '.join(attempt['changed_files']) or 'none'}", "", f"Validation: {attempt['validation']['status']}", ""]
        if reason := attempt["validation"].get("reason"):
            lines += [reason, ""]
        for check in attempt["validation"].get("checks", []):
            label = "PASS" if check["passed"] else check.get("reason") or "FAIL"
            lines += [f"- {check['name']}: {label} (exit {check['exit_code']})",
                      *_evidence_lines(check), "", "```text", check['output'], "```", ""]
        for issue in attempt["validation"].get("issues", []):
            lines += [f"- Issue: {issue}"]
        for path, diff in attempt["diffs"].items():
            lines += [f"#### {path}", "", "```diff", diff, "```", ""]
    lines += ["## Model review (interpretation, not validation evidence)", "", report.review or "(No review output)", ""]
    if report.error:
        lines += ["## Error", "", report.error, ""]
    # Stage both complete files on the same filesystem before publishing either.
    with TemporaryDirectory(prefix=".report-", dir=output_dir) as staging:
        staged = Path(staging)
        staged_json = staged / json_path.name
        staged_markdown = staged / markdown_path.name
        staged_json.write_text(
            json.dumps(report.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        staged_markdown.write_text("\n".join(lines), encoding="utf-8")
        staged_markdown.replace(markdown_path)
        staged_json.replace(json_path)
    return report.artifacts
