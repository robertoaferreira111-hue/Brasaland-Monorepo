"""Typed Part 2 evaluation payload stored on ``department_sections.evaluation_results``.

Field names match the Part 2 README ``EvaluationResult``. ``overall_pass`` is
derived: it is true only when readability, relevance, and compliance all pass.
No extra database column: ``iterations``, ``final``, ``needs_human_review``,
and ``attempts`` live inside this JSON object.
"""

from __future__ import annotations

from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from data.pipelines.rfp_intake.constants import assert_department_id


class ReadabilityResult(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    passed: bool = Field(alias="pass")
    score: float | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class RelevanceResult(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    passed: bool = Field(alias="pass")
    missing_aspects: list[str] = Field(default_factory=list)
    unsupported_claims: list[str] = Field(default_factory=list)
    findings: list[str] = Field(default_factory=list)


class ComplianceResult(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    passed: bool = Field(alias="pass")
    rule_ids: list[str] = Field(default_factory=list)
    violations: list[str] = Field(default_factory=list)


class AttemptRecord(BaseModel):
    """One evaluation round in the generator-evaluator loop."""

    model_config = ConfigDict(populate_by_name=True)

    round: int = Field(ge=1)
    overall_pass: bool = False
    readability_pass: bool = False
    relevance_pass: bool = False
    compliance_pass: bool = False
    rule_ids: list[str] = Field(default_factory=list)
    missing_aspects: list[str] = Field(default_factory=list)
    unsupported_claims: list[str] = Field(default_factory=list)
    flesch_kincaid_grade: float | None = None
    gunning_fog_score: float | None = None
    feedback_for_generator: str = ""


class EvaluationResult(BaseModel):
    """One department section's evaluation, ready for the JSONB column."""

    model_config = ConfigDict(populate_by_name=True)

    department_id: str
    readability: ReadabilityResult
    relevance: RelevanceResult
    compliance: ComplianceResult
    overall_pass: bool = False
    feedback_for_generator: str = ""
    iterations: int = Field(default=0, ge=0)
    final: bool = False
    needs_human_review: bool = False
    infrastructure_error: str | None = None
    attempts: list[AttemptRecord] = Field(default_factory=list)

    @field_validator("department_id")
    @classmethod
    def _department_must_be_known(cls, value: str) -> str:
        return assert_department_id(value)

    @model_validator(mode="after")
    def _derive_overall_pass(self) -> Self:
        if self.infrastructure_error:
            self.overall_pass = False
        else:
            self.overall_pass = bool(
                self.readability.passed
                and self.relevance.passed
                and self.compliance.passed
            )
        return self

    def to_column(self) -> dict[str, Any]:
        """Serialize with README keys (``pass``, not ``passed``)."""
        return self.model_dump(by_alias=True)

    def attempt_snapshot(self, round_number: int) -> AttemptRecord:
        details = self.readability.details or {}
        fk = details.get("flesch_kincaid_grade")
        fog = details.get("gunning_fog_score")
        return AttemptRecord(
            round=round_number,
            overall_pass=self.overall_pass,
            readability_pass=self.readability.passed,
            relevance_pass=self.relevance.passed,
            compliance_pass=self.compliance.passed,
            rule_ids=list(self.compliance.rule_ids),
            missing_aspects=list(self.relevance.missing_aspects),
            unsupported_claims=list(self.relevance.unsupported_claims),
            flesch_kincaid_grade=float(fk) if isinstance(fk, (int, float)) else None,
            gunning_fog_score=float(fog) if isinstance(fog, (int, float)) else None,
            feedback_for_generator=self.feedback_for_generator or "",
        )
