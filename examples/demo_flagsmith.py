"""Run a checked-in repair fixture against Flagsmith, with a scripted model."""

import argparse
import asyncio
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from agentforge.config import Settings
from agentforge.engine import AgentForgeEngine
from agentforge.experiments import experiment_subject
from agentforge.models import RunReport

FIXTURE = Path(__file__).resolve().parent / "repair_target"


async def demo(settings: Settings, identity: str) -> tuple[RunReport, list[str]]:
    roles: list[str] = []

    async def scripted_agent(name, instructions, prompt, *, tools, model):
        roles.append(name)
        if name == "Developer":
            tools[0].write_text("sample.py", "def value():\n    return 2\n")
        return f"Scripted {name} response"

    # The engine imports the trusted fixture before handing the workspace to the model.
    # The demo supplies scripted model responses, so no model service is needed.
    settings = replace(settings, validator="local", max_repair_rounds=0, model="scripted-demo")
    with patch("agentforge.engine.build_workspace_tools", lambda workspace: [workspace]):
        report = await AgentForgeEngine(settings, agent_call=scripted_agent).run(
            "Make sample.value() return 2", source_repo=str(FIXTURE),
            allow_local_execution=True, experiment_identity=identity,
        )
    return report, roles


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--identity", default=uuid4().hex, help="UUIDv4 as 32 lowercase hex digits")
    parser.add_argument("--print-subject", action="store_true", help="show the Flagsmith identity only")
    args = parser.parse_args()
    if args.print_subject:
        print(experiment_subject(args.identity))
        return
    settings = Settings.from_env()
    if not settings.flagsmith_environment_key:
        parser.error("set FLAGSMITH_ENVIRONMENT_KEY to your demo environment's evaluation key")
    report, roles = asyncio.run(demo(settings, args.identity))
    assignment = report.metadata.get("planning_experiment", {})
    print(f"Planning   {assignment.get('strategy')} ({assignment.get('source')})")
    print(f"Experiment {assignment.get('experiment_id')}")
    print(f"Exposure queued: {bool(assignment.get('exposure_queued'))}")
    print(f"First-pass event eligible: {bool(assignment.get('first_pass_verified'))}")
    print("Warehouse ingestion: unconfirmed. Check the Flagsmith results for this run.")
    print(f"Run ID        {report.run_id}")
    print(f"Model calls   {' → '.join(roles)} [scripted]")
    print(f"Validation    {report.validation.status} [actual maintained pytest]")
    print(f"Attempts      {len(report.attempts)}")
    print(f"Report        {report.artifacts['markdown']}")
    if assignment.get("experiment_id") is None:
        raise SystemExit("NOT ENROLLED — this run did not exercise the experiment.")
    if (report.status != "passed" or not assignment.get("exposure_queued")
            or not assignment.get("first_pass_verified")):
        raise SystemExit("EXPERIMENT INCOMPLETE — expected exposure and first-pass evidence.")



if __name__ == "__main__":
    main()
