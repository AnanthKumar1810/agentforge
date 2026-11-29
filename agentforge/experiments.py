"""Flagsmith rollout and measurement for the repair planning strategy."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID

from flagsmith import EventProcessorConfig, Flagsmith
from flagsmith.exceptions import FlagsmithClientError
from requests.exceptions import RequestException
from urllib3.util import Retry

from agentforge.config import Settings

PLANNING_FLAG = "agentforge_repair_planning"
FIRST_PASS_EVENT = "agentforge_first_pass_verified"
CONTROL = "control"
DIRECT = "direct"
logger = logging.getLogger(__name__)


def experiment_subject(value: str) -> str:
    """Accept only an opaque UUIDv4, then namespace and hash it before sending."""
    try:
        subject = UUID(value)
        if subject.version == 4 and subject.hex == value:
            return "agentforge-" + sha256(subject.bytes).hexdigest()
    except ValueError:
        pass
    raise ValueError("Experiment identity must be a UUIDv4 as 32 lowercase hex digits")


@dataclass(frozen=True)
class PlanningAssignment:
    strategy: str = CONTROL
    source: str = "default"
    experiment_id: int | None = None


class PlanningExperiment:
    """One SDK client per opted-in run, with bounded shutdown for event delivery."""

    def __init__(self, settings: Settings, subject: str) -> None:
        self.subject = subject
        events = EventProcessorConfig()
        if settings.flagsmith_events_api_url:
            events.events_api_url = settings.flagsmith_events_api_url
        self.settings = settings
        self.events = events
        self.client: Flagsmith | None = None

    def resolve(self) -> PlanningAssignment:
        if self.settings.flagsmith_api_url and not self.settings.flagsmith_events_api_url:
            logger.warning("Set FLAGSMITH_EVENTS_API_URL when overriding FLAGSMITH_API_URL")
            return PlanningAssignment(source="flagsmith_fallback")
        try:
            self.client = Flagsmith(
                environment_key=self.settings.flagsmith_environment_key,
                api_url=self.settings.flagsmith_api_url,
                enable_events=True,
                event_processor_config=self.events,
                request_timeout_seconds=2,
                retries=Retry(total=0),
            )
            flag = self.client.get_identity_flags(self.subject, transient=True).get_flag(
                PLANNING_FLAG
            )
            if not flag.enabled:
                return PlanningAssignment(source="flagsmith_disabled")
            if flag.value not in (CONTROL, DIRECT):
                logger.warning("Flagsmith returned an invalid repair planning value")
                return PlanningAssignment(source="flagsmith_fallback")
        except (FlagsmithClientError, RequestException, KeyError, TypeError, ValueError, RuntimeError) as exc:
            logger.warning("Flagsmith planning lookup failed (%s)", type(exc).__name__)
            return PlanningAssignment(source="flagsmith_fallback")

        experiment_id = None
        if flag.experiment and flag.experiment.in_experiment and flag.variant == flag.value:
            experiment_id = flag.experiment.id
        return PlanningAssignment(flag.value, "flagsmith", experiment_id)

    def expose(self, assignment: PlanningAssignment) -> bool:
        if self.client is None or assignment.experiment_id is None:
            return False
        try:
            self.client.track_exposure_event(
                feature_name=PLANNING_FLAG,
                identifier=self.subject,
                value=assignment.strategy,
                metadata={"experiment_id": assignment.experiment_id},
            )
            return True
        except (ValueError, RuntimeError) as exc:
            logger.warning("Flagsmith planning exposure could not be queued (%s)", type(exc).__name__)
            return False

    def finish(self, first_pass_verified: bool) -> None:
        if self.client is None:
            return
        try:
            if first_pass_verified:
                self.client.track_event(FIRST_PASS_EVENT, identifier=self.subject)
        except (ValueError, RuntimeError) as exc:
            logger.warning("Flagsmith repair conversion could not be queued (%s)", type(exc).__name__)
        try:
            self.client.close(timeout_seconds=2)
        except (ValueError, RuntimeError) as exc:
            logger.warning("Flagsmith events could not be closed (%s)", type(exc).__name__)
