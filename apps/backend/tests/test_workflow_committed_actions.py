"""Pure intent admission tests; no provider approval is granted by these fixtures."""

from datetime import timedelta
from decimal import Decimal

import pytest
from test_workflow_core import edge, graph_data, node
from test_workflow_intraday_market import NOW

from autoaxe.domain import workflow_committed_actions as action
from autoaxe.domain.workflow_calendar import XNYS_VERSION
from autoaxe.domain.workflow_core import Graph, IntentNode, NodeResult, Truth


def graph():
    return Graph.model_validate(
        {
            **graph_data(),
            "workflow_id": "committed-action",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "execution_policy": "repeat_per_activation",
            "risk": {
                "instrument_ids": ["XNAS:NVDA:equity"],
                "max_quantity": "2",
                "max_notional_usd": "300",
                "max_intents": 2,
                "price_freshness_seconds": 10,
            },
            "nodes": [
                node("c", "indicator", series_id="UST_10Y", unit="percent", threshold="4"),
                node("halt", "indicator", series_id="UST_5Y", unit="percent", threshold="5"),
                node(
                    "order",
                    "intent",
                    instrument_id="XNAS:NVDA:equity",
                    price_series_id="NVDA_REGULAR_PRICE",
                    side="BUY",
                    quantity="1",
                ),
                node("stop", "stop"),
            ],
            "edges": [edge("c", "order"), edge("halt", "stop")],
        }
    )


def test_independent_intent_risk_and_deterministic_identity():
    g = graph()
    n = next(n for n in g.nodes if isinstance(n, IntentNode))
    a = action.Activation(
        activation_id="a" * 64,
        node_id=n.node_id,
        epoch=1,
        trigger_refs_hash="b" * 64,
        generation="c" * 64,
        parent_ordinal=4,
    )
    price = action.PriceEvidence(
        instrument_id=n.config.instrument_id,
        series_id=n.config.price_series_id,
        observation_id="quote",
        value="150",
        source_event_at=NOW - timedelta(seconds=1),
        available_at=NOW,
        ingested_at=NOW,
    )
    condition = NodeResult(
        raw=Truth.TRUE, effective=Truth.TRUE, reason="test", input_refs=("signal",)
    )
    options = dict(
        epoch=1,
        at=NOW,
        deadline=NOW + timedelta(seconds=5),
        source_quality_ok=True,
        refresh_completed=True,
        stopped=False,
        stop_clear=True,
        source_authorized=True,
        price=price,
        prior_count=0,
        prior_notional=Decimal("0"),
    )

    def admit(**overrides):
        return action.admit(g, n, "run", a, condition, **(options | overrides))

    intent, reason = admit()
    assert intent and reason == "dry_run_intent"
    assert intent.notional_usd == "150" and intent.external_order_allowed is False
    assert intent.action_ordinal == 0 and intent.activation_id == a.activation_id
    assert admit()[0] == intent
    assert admit(prior_count=1, prior_notional=Decimal("151")) == (None, "notional_limit")
    assert admit(prior_count=2) == (None, "risk_limit")
    assert admit(source_authorized=False) == (None, "source_trading_denied")
    assert admit(stopped=True) == (None, "stop_gate")
    assert admit(stop_clear=False) == (None, "stop_gate")
    assert admit(refresh_completed=False) == (None, "refresh_gate")
    assert admit(epoch=2) == (None, "refresh_gate")
    assert admit(deadline=NOW) == (None, "refresh_gate")
    assert admit(source_quality_ok=False) == (None, "condition_or_quality_gate")
    assert admit(price=price.model_copy(update={"series_id": "QLD_REGULAR_PRICE"})) == (
        None,
        "price_gate",
    )
    stale = price.model_copy(update={"source_event_at": NOW - timedelta(seconds=11)})
    assert admit(price=stale) == (None, "price_gate")
    assert action.mapped_symbol(n) == "NVDA"
    with pytest.raises(ValueError, match="price mapping"):
        action.mapped_symbol(
            n.model_copy(
                update={
                    "config": n.config.model_copy(
                        update={"price_series_id": "QLD_REGULAR_PRICE"},
                    )
                }
            )
        )


def test_projection_preserves_original_action_pin_and_independent_stop():
    g = graph()
    original = g.approval_hash()
    projected = action.condition_graph(g)
    assert g.approval_hash() == original
    assert projected.approval_hash() != original
    assert not action.has_actions(projected)
    assert {n.node_id for n in action.stop_graphs(g)["stop"].nodes} == {"halt", "stop"}
    changed = g.model_copy(
        update={
            "nodes": tuple(
                n.model_copy(update={"config": n.config.model_copy(update={"trigger": "cross_up"})})
                if n.node_id == "halt"
                else n
                for n in g.nodes
            )
        }
    )
    with pytest.raises(ValueError, match="stateless"):
        action.stop_graphs(changed)
