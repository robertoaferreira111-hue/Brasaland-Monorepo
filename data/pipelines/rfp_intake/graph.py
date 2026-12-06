"""Dedicated rfp_intake LangGraph (separate from the CX/support agent graph).

Flow: intake_processing → classifier → (discard END | orchestrator) → END.
Workers and synthesizer are Phase 4b.
"""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from .nodes import (
    classifier_node,
    intake_processing,
    orchestrator_node,
    route_after_classifier,
)
from .state import RfpIntakeState

_GRAPH = None


def build_rfp_intake_graph():
    builder = StateGraph(RfpIntakeState)
    builder.add_node("intake_processing", intake_processing)
    builder.add_node("classifier", classifier_node)
    builder.add_node("orchestrator", orchestrator_node)
    builder.add_edge(START, "intake_processing")
    builder.add_edge("intake_processing", "classifier")
    builder.add_conditional_edges(
        "classifier",
        route_after_classifier,
        {"orchestrator": "orchestrator", "__end__": END},
    )
    builder.add_edge("orchestrator", END)
    return builder.compile()


def get_rfp_intake_graph():
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_rfp_intake_graph()
    return _GRAPH


def reset_rfp_intake_graph() -> None:
    """Test helper: drop the cached compiled graph."""
    global _GRAPH
    _GRAPH = None
