"""Reject internally hashed definitions that disagree with their registry keys."""

from unittest.mock import Mock

import pytest
from test_workflow_core import child_graph, group_definition

from autoaxe.domain.canonical import canonical_sha256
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
