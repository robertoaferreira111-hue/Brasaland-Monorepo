"""Typed Part 2 evaluation payload stored on ``department_sections.evaluation_results``.

Field names match the Part 2 README ``EvaluationResult``. ``overall_pass`` is
derived: it is true only when readability, relevance, and compliance all pass.
No extra database column: ``iterations`` lives inside this JSON object.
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

    @field_validator("department_id")
    @classmethod
    def _department_must_be_known(cls, value: str) -> str:
        return assert_department_id(value)

    @model_validator(mode="after")
    def _derive_overall_pass(self) -> Self:
        self.overall_pass = bool(
            self.readability.passed and self.relevance.passed and self.compliance.passed
        )
        return self

    def to_column(self) -> dict[str, Any]:
        """Serialize with README keys (``pass``, not ``passed``)."""
        return self.model_dump(by_alias=True)
