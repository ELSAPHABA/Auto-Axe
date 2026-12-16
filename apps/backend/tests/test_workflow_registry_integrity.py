"""Reject internally hashed definitions that disagree with their registry keys."""

from unittest.mock import Mock

import pytest
from test_workflow_core import child_graph, edge, group_definition, group_inputs, node

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_core import Graph
from autoaxe.infrastructure import workflow_store as store


def connection(*rows):
    conn = Mock()
    conn.execute.side_effect = [Mock(fetchone=Mock(return_value=row)) for row in rows]
    return conn


@pytest.mark.parametrize("kind", ["workflow", "group"])
@pytest.mark.parametrize("mismatch", ["id", "version", "none"])
@pytest.mark.parametrize("requested_version", [None, 1])
def test_definition_identity_matches_selected_registry_key(kind, mismatch, requested_version):
    if kind == "workflow":
        definition = child_graph()
        id_field, version_field = "workflow_id", "workflow_version"
    else:
        definition = group_definition()
        id_field, version_field = "group_id", "version"
    requested_id = getattr(definition, id_field)
    if mismatch == "id":
        definition = definition.model_copy(update={id_field: "other-definition"})
    elif mismatch == "version":
        definition = definition.model_copy(update={version_field: 2})
    digest = definition.approval_hash() if kind == "workflow" else definition.checksum()
    conn = connection(
        ("autoaxe_app", "autoaxe_app_runtime"),
        (definition.model_dump(mode="json"), digest, 1),
        None,  # no archive marker for the selected workflow version
    )

    if mismatch == "none":
        assert (
            store.get_definition(conn, "owner", kind, requested_id, requested_version) == definition
        )
    else:
        with pytest.raises(store.Conflict, match="definition identity mismatch"):
            store.get_definition(conn, "owner", kind, requested_id, requested_version)


@pytest.mark.parametrize("mismatch", ["id", "version", "none"])
def test_reserved_run_retry_binds_payload_to_pinned_registry_key(mismatch):
    graph = child_graph()
    if mismatch == "id":
        payload_graph = graph.model_copy(update={"workflow_id": "other-workflow"})
    elif mismatch == "version":
        payload_graph = graph.model_copy(update={"workflow_version": 2})
    else:
        payload_graph = graph
    payload = store.Imported(graph=payload_graph, groups=())
    value = payload.model_dump(mode="json")
    conn = connection(
        ("autoaxe_app", "autoaxe_app_runtime"),
        None,  # registry lock
        None,  # run lock
        None,  # workflow lock
        ("owner", graph.workflow_id, 1, value, canonical_sha256(value)),
        None,  # no reference release
    )

    if mismatch == "none":
        assert (
            store.reserve_run(conn, "owner", "run", graph.workflow_id, 1, graph.approval_hash())
            == payload
        )
    else:
        with pytest.raises(store.Conflict, match="reservation integrity mismatch"):
            store.reserve_run(
                conn, "owner", "run", graph.workflow_id, 1, payload_graph.approval_hash()
            )


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("mismatch", [False, True])
def test_fresh_reservation_checks_pinned_group_checksum(monkeypatch, nested, mismatch):
    group = group_definition()
    policy, _ = group_inputs(group)
    leaf = Graph.model_validate(
        {
            **child_graph().model_dump(mode="json"),
            "nodes": [
                node(
                    "g",
                    "group_condition",
                    group_id=group.group_id,
                    group_version=group.version,
                    group_checksum=group.checksum(),
                    policy_checksum=policy.checksum(),
                    metric="GROUP_AVG_RETURN",
                    threshold="1",
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("g", "out")],
        }
    )
    root = (
        Graph.model_validate(
            {
                **child_graph().model_dump(mode="json"),
                "workflow_id": "parent",
                "nodes": [
                    node(
                        "sub",
                        "workflow_condition",
                        workflow_id=leaf.workflow_id,
                        workflow_version=leaf.workflow_version,
                        approval_hash=leaf.approval_hash(),
                    ),
                    node("out", "condition_result"),
                ],
                "edges": [edge("sub", "out")],
            }
        )
        if nested
        else leaf
    )
    stored_group = group.model_copy(update={"name": "Substituted"}) if mismatch else group
    # Each returned definition has already passed get_definition's own identity
    # and body-checksum validation. The graph's independent pin must agree too.
    definitions = {
        ("workflow", leaf.workflow_id, leaf.workflow_version): leaf,
        ("workflow", root.workflow_id, root.workflow_version): root,
        ("group", group.group_id, group.version): stored_group,
    }
    monkeypatch.setattr(
        store,
        "get_definition",
        lambda conn, owner, kind, id_, version: definitions[kind, id_, version],
    )
    conn = connection(("autoaxe_app", "autoaxe_app_runtime"), None, None, None, None, None)
    if mismatch:
        with pytest.raises(store.Conflict, match="group reference checksum mismatch"):
            store.reserve_run(conn, "owner", "run", root.workflow_id, 1, root.approval_hash())
        assert not any(
            "INSERT INTO control.run_imports" in call.args[0]
            for call in conn.execute.call_args_list
        )
    else:
        payload = store.reserve_run(conn, "owner", "run", root.workflow_id, 1, root.approval_hash())
        assert payload.graph == root and payload.groups == (group,)
        assert payload.children == ((leaf,) if nested else ())
        assert any(
            "INSERT INTO control.run_imports" in call.args[0]
            for call in conn.execute.call_args_list
        )


@pytest.mark.parametrize("defect", ["missing", "duplicate", "wrong_hash", "extra", "none"])
def test_retry_and_mode_read_require_exact_pinned_child_closure(defect):
    child = child_graph()
    root = Graph.model_validate(
        {
            **child.model_dump(mode="json"),
            "workflow_id": "parent",
            "nodes": [
                node(
                    "sub",
                    "workflow_condition",
                    workflow_id=child.workflow_id,
                    workflow_version=1,
                    approval_hash=child.approval_hash(),
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("sub", "out")],
        }
    )
    children = {
        "missing": (),
        "duplicate": (child, child),
        "wrong_hash": (child.model_copy(update={"name": "wrong"}),),
        "extra": (child, child.model_copy(update={"workflow_id": "unreferenced"})),
        "none": (child,),
    }[defect]
    payload = store.Imported(graph=root, groups=(), children=children)
    value = payload.model_dump(mode="json")
    digest = canonical_sha256(value)
    retry = connection(
        ("autoaxe_app", "autoaxe_app_runtime"),
        None,
        None,
        None,
        ("owner", root.workflow_id, 1, value, digest),
        None,
    )
    state = store.RunState(run_id="run")
    mode = connection(
        ("autoaxe_dry_run", "autoaxe_dry_run_runtime"),
        (value, state.model_dump(mode="json"), 0, False),
    )
    if defect == "none":
        assert (
            store.reserve_run(retry, "owner", "run", root.workflow_id, 1, root.approval_hash())
            == payload
        )
        assert store._run(mode, "owner", "run", digest) == (payload, state)
    else:
        with pytest.raises(store.Conflict, match="imported reference integrity mismatch"):
            store.reserve_run(retry, "owner", "run", root.workflow_id, 1, root.approval_hash())
        with pytest.raises(store.Conflict, match="imported reference integrity mismatch"):
            store._run(mode, "owner", "run", digest)
