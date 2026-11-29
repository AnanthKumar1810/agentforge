"""Typed result models shared by runtime, API, and reports."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from pydantic import BaseModel, Field


class TestOutcomes(BaseModel):
    passed: int = 0
    skipped: int = 0
    failed: int = 0
    errors: int = 0


class ValidationCheck(BaseModel):
    name: str
    passed: bool
    duration_seconds: float = 0.0
    exit_code: int | None = None
    output: str = ""
    reason: str | None = None
    test_outcomes: TestOutcomes | None = None
    evidence_path: str | None = None


class ValidationSummary(BaseModel):
    passed: bool
    checks: list[ValidationCheck] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)
    duration_seconds: float = 0.0
    status: Literal["verified", "syntax_only", "unverified", "verification_invalid", "failed", "error"] = "failed"
    reason: str | None = None
    selected_tests: list[str] = Field(default_factory=list)


class RunReport(BaseModel):
    run_id: str
    request: str
    status: Literal["passed", "unverified", "verification_invalid", "failed", "error"]
    started_at: datetime
    finished_at: datetime
    workspace: str
    plan: str = ""
    optional_context: dict[str, str] = Field(default_factory=dict)
    validation: ValidationSummary
    attempts: list[dict[str, Any]] = Field(default_factory=list)
    repair_rounds: int = 0
    tester_notes: list[str] = Field(default_factory=list)
    review: str = ""
    error: str | None = None
    artifacts: dict[str, str] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)
