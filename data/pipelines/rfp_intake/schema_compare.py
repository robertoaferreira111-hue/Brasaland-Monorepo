"""Compare SQLModel metadata to the live ``rfp_intake`` Postgres schema."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import inspect as sa_inspect
from sqlalchemy.engine import Engine

from data.pipelines.rfp_approval.models import (
    ApprovalDecision,
    ApprovalTrace,
    ArbitrationRecord,
    FinalDocument,
    ManualAnnualValueRow,
    SectionFact,
)

from .models import DepartmentSection, RfpMetadata, Ticket

_MODELS = (
    Ticket,
    RfpMetadata,
    DepartmentSection,
    ApprovalDecision,
    ApprovalTrace,
    FinalDocument,
    ManualAnnualValueRow,
    SectionFact,
    ArbitrationRecord,
)

# SQLAlchemy/SQLModel type names → information_schema.data_type values.
_TYPE_MAP = {
    "UUID": {"uuid"},
    "TEXT": {"text"},
    "BOOLEAN": {"boolean"},
    "INTEGER": {"integer"},
    "FLOAT": {"double precision", "real"},
    "DOUBLE_PRECISION": {"double precision"},
    "JSONB": {"jsonb"},
    "JSON": {"json", "jsonb"},
    "DATETIME": {"timestamp with time zone", "timestamp without time zone"},
    "TIMESTAMP": {"timestamp with time zone", "timestamp without time zone"},
    "NUMERIC": {"numeric"},
}


@dataclass(frozen=True)
class ColumnDrift:
    table: str
    column: str
    detail: str


def _sa_nullability(column: Any) -> bool:
    return bool(column.nullable)


def _sa_type_key(column: Any) -> str:
    return type(column.type).__name__.upper()


def model_columns() -> dict[str, dict[str, dict[str, Any]]]:
    """Return {table: {column: {nullable, type_key}}} from SQLModel metadata."""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for model in _MODELS:
        table = model.__tablename__
        out[table] = {}
        for column in model.__table__.columns:
            out[table][column.name] = {
                "nullable": _sa_nullability(column),
                "type_key": _sa_type_key(column),
            }
    return out


def live_columns(engine: Engine) -> dict[str, dict[str, dict[str, Any]]]:
    """Return {table: {column: {nullable, data_type}}} from information_schema."""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    with engine.connect() as conn:
        rows = conn.exec_driver_sql(
            """
            SELECT table_name, column_name, data_type, is_nullable
            FROM information_schema.columns
            WHERE table_schema = 'rfp_intake'
            ORDER BY table_name, ordinal_position
            """
        ).all()
    for table_name, column_name, data_type, is_nullable in rows:
        out.setdefault(table_name, {})[column_name] = {
            "nullable": is_nullable == "YES",
            "data_type": data_type,
        }
    return out


def compare_schema(engine: Engine) -> list[ColumnDrift]:
    """Return drift entries; empty list means models match the live schema."""
    expected = model_columns()
    actual = live_columns(engine)
    drifts: list[ColumnDrift] = []

    for table, cols in expected.items():
        if table not in actual:
            drifts.append(ColumnDrift(table, "*", "missing table in database"))
            continue
        for name, meta in cols.items():
            if name not in actual[table]:
                drifts.append(ColumnDrift(table, name, "missing column in database"))
                continue
            live = actual[table][name]
            if meta["nullable"] != live["nullable"]:
                drifts.append(
                    ColumnDrift(
                        table,
                        name,
                        f"nullability model={meta['nullable']} db={live['nullable']}",
                    )
                )
            allowed = _TYPE_MAP.get(meta["type_key"], {meta["type_key"].lower()})
            if live["data_type"] not in allowed:
                drifts.append(
                    ColumnDrift(
                        table,
                        name,
                        f"type model={meta['type_key']} db={live['data_type']}",
                    )
                )

    for table, cols in actual.items():
        if table not in expected:
            drifts.append(ColumnDrift(table, "*", "extra table in database"))
            continue
        for name in cols:
            if name not in expected[table]:
                drifts.append(ColumnDrift(table, name, "extra column in database"))

    # Constraint spot-checks that SQLModel encodes via validators / table args.
    inspector = sa_inspect(engine)
    section_checks = {
        c["name"] for c in inspector.get_check_constraints("department_sections", schema="rfp_intake")
    }
    ticket_checks = {
        c["name"] for c in inspector.get_check_constraints("tickets", schema="rfp_intake")
    }
    if "department_sections_department_id_check" not in section_checks:
        drifts.append(
            ColumnDrift(
                "department_sections",
                "department_id",
                "missing department_id check constraint",
            )
        )
    if "tickets_status_check" not in ticket_checks:
        drifts.append(
            ColumnDrift("tickets", "status", "missing status check constraint")
        )

    uniques = {
        u["name"]
        for u in inspector.get_unique_constraints(
            "department_sections", schema="rfp_intake"
        )
    }
    if "department_sections_ticket_department_key" not in uniques:
        drifts.append(
            ColumnDrift(
                "department_sections",
                "ticket_id+department_id",
                "missing unique constraint",
            )
        )

    return drifts
