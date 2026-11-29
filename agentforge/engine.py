"""Deterministic build, validate, bounded repair, review, and report lifecycle."""

from __future__ import annotations
import asyncio
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from time import monotonic
import uuid

from agentforge.agents import build_workspace_tools, run_agent
from agentforge.config import Settings
from agentforge.experiments import (
    DIRECT, PLANNING_FLAG, PlanningAssignment, PlanningExperiment, experiment_subject,
)
from agentforge.integrations import run_beeai_risk_review, run_crewai_planning
from agentforge.models import RunReport, ValidationSummary
from agentforge.reporting import write_reports
from agentforge.validation import validate_workspace
from agentforge.workspace import Workspace, PROTECTED_FILES
from agentforge.source import import_source, snapshot_bytes, changed_files
from agentforge.test_policy import select_tests
import difflib

AgentCall = Callable[..., Awaitable[str]]

SUPERVISOR = "Convert the user request into a concise engineering plan, assumptions, acceptance criteria, likely files, and tests. Do not claim to edit files."
DEVELOPER = (
    "Implement the task only with read_file, read_lines, search_files, write_file, replace_text, replace_line, and list_files. Use relative paths; "
    "never attempt shell, network, credential, or outside-workspace access. Write complete, "
    "testable files and summarize changes and remaining risks."
)
TESTER = "Interpret the deterministic validation evidence, rank likely causes, and suggest the smallest fixes. Do not claim to run tests yourself."
REVIEWER = ("Review request, plan, change summary, and validation evidence. "
            "The deterministic validation status is authoritative. Never claim tests passed if status is failed or unverified. "
            "Separate verified facts from assumptions; flag correctness, security, and missing-test risks.")


def _check_repair_baseline(workspace: Path, settings: Settings, evidence_dir: Path) -> ValidationSummary:
    # Some maintained tests write files. Keep those effects out of the repair workspace.
    with TemporaryDirectory(prefix="baseline-", dir=workspace.parent) as temporary:
        copy = Path(temporary) / "source"
        shutil.copytree(workspace, copy)
        return validate_workspace(
            copy, timeout_seconds=settings.validation_timeout_seconds, runner=settings.validator,
            evidence_dir=evidence_dir,
        )


class AgentForgeEngine:
    def __init__(self, settings: Settings | None = None, *, agent_call: AgentCall | None = None):
        self.settings = settings or Settings.from_env()
        self.agent_call = agent_call or run_agent

    async def _ask(self, name: str, instructions: str, prompt: str, tools: list[Any] | None = None) -> str:
        if self.agent_call is run_agent:
            return await self.agent_call(name, instructions, prompt, tools=tools or [], model=self.settings.model,
                                         provider=self.settings.provider, ollama_base_url=self.settings.ollama_base_url)
        return await self.agent_call(name, instructions, prompt, tools=tools or [], model=self.settings.model)

    async def run(
        self, request: str, *, use_crewai: bool = False, use_beeai: bool = False,
        max_repair_rounds: int | None = None, source_repo: str | None = None,
        test_manifest: str | None = None, generate_tests: bool = False,
        allow_local_execution: bool = False,
        fast_mode: bool = False,
        experiment_identity: str | None = None,
    ) -> RunReport:
        if not request or not request.strip():
            raise ValueError("request cannot be empty")
        if len(request) > 20_000:
            raise ValueError("request is too long (maximum 20,000 characters)")
        repair_limit = self.settings.max_repair_rounds if max_repair_rounds is None else max_repair_rounds
        if not isinstance(repair_limit, int) or not 0 <= repair_limit <= 5:
            raise ValueError("max_repair_rounds must be an integer from 0 to 5")

        subject = experiment_subject(experiment_identity) if experiment_identity is not None else None
        assignment = PlanningAssignment()
        experiment = None
        exposed = False
        baseline_check = None
        failed_baseline = None
        baseline_pytest_exit_code = None
        first_attempt_seconds = None
        first_pass_verified = False

        run_id = uuid.uuid4().hex
        started = datetime.now(timezone.utc)
        run_dir = (self.settings.data_dir / "runs" / run_id).resolve()
        workspace_path = run_dir / "workspace"
        workspace = Workspace(workspace_path, max_file_bytes=self.settings.max_file_bytes)
        output_dir = run_dir / "artifacts"
        plan, review, changes_summary, error = "", "", "", None
        optional_context: dict[str, str] = {}
        attempts: list[dict[str, Any]] = []
        baseline: dict[str, bytes] = {}
        tester_notes: list[str] = []
        repair_rounds = 0
        validation = ValidationSummary(passed=False, issues=["Validation has not run"])

        try:
            if source_repo:
                optional_context.update(import_source(source_repo, workspace_path))
            baseline = snapshot_bytes(workspace_path)
            if (
                subject and self.settings.flagsmith_environment_key
                and source_repo and allow_local_execution and not fast_mode
            ):
                experiment = PlanningExperiment(self.settings, subject)
                assignment = await asyncio.to_thread(experiment.resolve)
                if assignment.experiment_id is not None:
                    baseline_check = await asyncio.to_thread(
                        _check_repair_baseline, workspace_path, self.settings, output_dir / "validation" / "baseline",
                    )
                    baseline_pytest_exit_code = next((
                        check.exit_code for check in baseline_check.checks if check.name == "pytest"
                    ), None)
                    if baseline_check.status == "failed" and baseline_pytest_exit_code == 1:
                        failed_baseline = baseline_check
                        exposed = experiment.expose(assignment)
            attempt_started = monotonic()
            if fast_mode or assignment.strategy == DIRECT:
                plan = "Direct repair: apply the requested change and run maintained tests."
            else:
                planning_prompt = f"User request:\n{request}"
                if baseline:
                    paths = "\n".join(sorted(baseline)[:40])[:2400]
                    planning_prompt += f"\n\nRepository paths (partial inventory):\n{paths}"
                plan = await self._ask("Supervisor", SUPERVISOR, planning_prompt)
            if use_crewai:
                optional_context["crewai_plan"] = await run_crewai_planning(request, self.settings.model)
            if use_beeai:
                optional_context["beeai_risk_review"] = await run_beeai_risk_review(request, plan, self.settings.beeai_model)
            tools = [workspace] if self.settings.provider == "ollama" and self.agent_call is run_agent else build_workspace_tools(workspace)
            changes_summary = await self._ask(
                "Developer", DEVELOPER,
                f"USER REQUEST\n{request}\n\nPLAN\n{plan}\n\nOPTIONAL CONTEXT\n{optional_context or '(none)'}"
                "\n\nInspect existing files before editing them. Implement the task and preserve tests "
                "and test configuration.",
                tools=tools,
            )
            for attempt in range(repair_limit + 1):
                current = snapshot_bytes(workspace_path)
                changed = changed_files(baseline, current)
                protected = [path for path in changed if path in baseline and (
                    path.startswith("tests/") or path.startswith(".github/")
                    or Path(path).name.lower() in PROTECTED_FILES
                    or Path(path).name.lower().startswith("requirements") and path.endswith(".txt")
                    or path.startswith(".env") or path.endswith("_test.py")
                    or Path(path).name.startswith("test_") and path.endswith(".py")
                )]
                if protected:
                    validation = ValidationSummary(passed=False, status="failed",
                        reason="Maintained or protected files changed.",
                        issues=["Maintained or protected files changed: " + ", ".join(protected)],
                    )
                elif not allow_local_execution:
                    validation = ValidationSummary(passed=False, status="syntax_only",
                        reason="Test execution was disabled for this run.", issues=[
                        "Code execution disabled. Review the workspace, then rerun with --allow-local-execution only in a trusted or isolated environment."])
                else:
                    selected = select_tests(workspace_path, changed, test_manifest)
                    validation = validate_workspace(
                        workspace_path, timeout_seconds=self.settings.validation_timeout_seconds,
                        selected_tests=selected, runner=self.settings.validator,
                        evidence_dir=output_dir / "validation" / f"attempt-{attempt}",
                        failed_baseline=failed_baseline,
                    )
                if validation.status == "verified" and not changed:
                    validation.status = "verification_invalid"
                    validation.passed = False
                    validation.reason = "No source files were changed by this repair. Passing tests cannot verify it."
                    validation.issues.append(validation.reason)
                if attempt == 0:
                    first_attempt_seconds = round(monotonic() - attempt_started, 3)
                diffs = {}
                for path in changed:
                    old = baseline.get(path, b"").decode("utf-8", "replace").splitlines(keepends=True)
                    new = current.get(path, b"").decode("utf-8", "replace").splitlines(keepends=True)
                    diffs[path] = "".join(difflib.unified_diff(old, new, fromfile="baseline/" + path, tofile="workspace/" + path))[:20000]
                attempts.append({"round": attempt, "changed_files": changed, "diffs": diffs, "validation": validation.model_dump(mode="json")})
                if validation.status != "failed" or protected or attempt >= repair_limit:
                    break
                repair_rounds += 1
                tester_note = ("Use the recorded validation failure to guide the next repair."
                               if fast_mode else await self._ask(
                    "Tester", TESTER,
                    f"Task: {request}\n\nValidation evidence:\n{validation.model_dump_json(indent=2)}",
                ))
                tester_notes.append(tester_note)
                changes_summary = await self._ask(
                    "Developer", DEVELOPER,
                    f"Original task:\n{request}\n\nPrevious change summary:\n{changes_summary}\n\n"
                    f"Validation evidence:\n{validation.model_dump_json(indent=2)}\n\nTester diagnosis:\n{tester_note}\n\n"
                    "Make the smallest justified repair with workspace tools. Do not weaken or delete tests to make validation green.",
                    tools=tools,
                )
            if generate_tests and validation.status != "verified":
                optional_context["proposed_tests"] = await self._ask(
                    "TestDesigner", "Propose tests for uncovered acceptance criteria. Do not edit files or claim they ran.",
                    f"Request: {request}\nValidation: {validation.model_dump_json()}\nChanged: {changed}",
                )
            review = ("Demo mode: deterministic validation is the source of truth. "
                      f"Final status: {validation.status}." if fast_mode else await self._ask(
                "Reviewer", REVIEWER,
                f"Request:\n{request}\n\nPlan:\n{plan}\n\nChange summary:\n{changes_summary}\n\n"
                f"Validation evidence:\n{validation.model_dump_json(indent=2)}\n\nFiles and sizes:\n{workspace.snapshot()!r}",
            ))
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        finally:
            if experiment is not None:
                first_pass_verified = (
                    exposed and bool(attempts) and bool(attempts[0]["changed_files"])
                    and attempts[0]["validation"]["status"] == "verified"
                )
                await asyncio.to_thread(experiment.finish, first_pass_verified)

        status = "error" if error else {
            "verified": "passed",
            "syntax_only": "unverified",
            "verification_invalid": "verification_invalid",
            "unverified": "unverified",
            "failed": "failed",
            "error": "error",
        }[validation.status]
        report = RunReport(
            run_id=run_id, request=request, status=status, started_at=started,
            finished_at=datetime.now(timezone.utc), workspace=str(workspace_path.resolve()),
            plan=plan, optional_context=optional_context, validation=validation,
            repair_rounds=repair_rounds, attempts=attempts, tester_notes=tester_notes, review=review, error=error,
            metadata={"model": self.settings.model, "provider": self.settings.provider, "validator": self.settings.validator, "max_repair_rounds": repair_limit, "change_summary": changes_summary, "allow_local_execution": allow_local_execution, "fast_mode": fast_mode},
        )
        if experiment is not None:
            report.metadata["planning_experiment"] = {
                "flag": PLANNING_FLAG,
                "strategy": assignment.strategy,
                "source": assignment.source,
                "experiment_id": assignment.experiment_id,
                "baseline_status": baseline_check.status if baseline_check is not None else None,
                "baseline_pytest_exit_code": baseline_pytest_exit_code,
                "exposure_queued": exposed,
                "first_pass_verified": first_pass_verified,
                "first_attempt_seconds": first_attempt_seconds,
            }
        report.artifacts = write_reports(report, output_dir)
        return report

