"""Department workers (marketing, operaciones, procurement, training)."""

from .base import WorkerResult, WorkerSchemaError, run_department_worker

__all__ = [
    "WorkerResult",
    "WorkerSchemaError",
    "run_department_worker",
]
