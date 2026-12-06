"""Dedicated rfp_intake LangGraph (separate from the CX/support agent graph).

Flow: intake_processing → classifier → (END | orchestrator → workers →
synthesizer) → END.
"""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from .nodes import (
    classifier_node,
    intake_processing,
    orchestrator_node,
    route_after_classifier,
    synthesizer_node,
    workers_node,
)
from .state import RfpIntakeState

_GRAPH = None


def build_rfp_intake_graph():
    builder = StateGraph(RfpIntakeState)
    builder.add_node("intake_processing", intake_processing)
    builder.add_node("classifier", classifier_node)
    builder.add_node("orchestrator", orchestrator_node)
    builder.add_node("workers", workers_node)
    builder.add_node("synthesizer", synthesizer_node)
    builder.add_edge(START, "intake_processing")
    builder.add_edge("intake_processing", "classifier")
    builder.add_conditional_edges(
        "classifier",
        route_after_classifier,
        {"orchestrator": "orchestrator", "__end__": END},
    )
    builder.add_edge("orchestrator", "workers")
    builder.add_edge("workers", "synthesizer")
    builder.add_edge("synthesizer", END)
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
