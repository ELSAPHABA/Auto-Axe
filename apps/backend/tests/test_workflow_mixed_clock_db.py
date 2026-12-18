"""Real PostgreSQL proof of committed Mixed Clock/ordinary ordering and Refresh fencing."""

import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from threading import Event
from uuid import UUID

import psycopg
import pytest
from _mixed_market_phase_probe import measure_market_poll
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.pq import TransactionStatus
from test_workflow_core import edge, graph_data, node
from test_workflow_db import IMAGE, ISSUER, ORIGIN, OTHER, OWNER, ROOT, SCOPES
from test_workflow_intraday_market import NOW, REFERENCE, price
from test_workflow_mixed_preview import definitions, mixed_graph, policy
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters import workflow_api
from autoaxe.domain import workflow_mixed_clock as mixed_clock
from autoaxe.domain import workflow_path_audit as path_audit
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.equity_price import SOURCE
from autoaxe.domain.market import Candidate
from autoaxe.domain.types import utc_string
from autoaxe.domain.workflow_calendar import XNYS_VERSION
from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints import workflow_mixed_clock_cli as mixed_cli
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE
from autoaxe.entrypoints.market_poll_cli import SCOPES as POLL_SCOPES
from autoaxe.infrastructure import market_store
from autoaxe.infrastructure import workflow_group_sequence as group_sequence
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_mixed_preview as mixed
from autoaxe.infrastructure import workflow_mixed_readiness as mixed_readiness
from autoaxe.infrastructure import workflow_mixed_refresh as refresh
from autoaxe.infrastructure import workflow_mixed_sequence as sequence
from autoaxe.infrastructure import workflow_scalar_interrupt as interrupt
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, set_permission
from autoaxe.infrastructure.sessions import create_session
from autoaxe.infrastructure.sessions import digest as session_digest
from autoaxe.infrastructure.workflow_ingress_readiness import RECENT_SECONDS
from autoaxe.infrastructure.workflow_intraday_market import TTL as PRICE_TTL
from autoaxe.infrastructure.workflow_mixed_preview import MixedPreviewInput, PinnedPolicy


def assert_closed_mixed_http(
    monkeypatch, *, app, dry, reader, admin, run, audits, final_generation
):
    """Exercise the actual authenticated, fixture-only HTTP surface in process."""
    run_uri = ROOT + f"/dry-runs/{run}"
    history_uri = run_uri + "/mixed-sequence"
    audit_uri = history_uri + "/"
    live_uri = run_uri + "/live-view"
    latest = audits[-1]

    def get(client, path, code=200):
        response = client.get(path)
        assert response.status_code == code
        assert response.headers["Cache-Control"] == "no-store"
        body = response.json()
        if code != 200:
            reason = "strategy authority denied" if code == 401 else "strategy resource not found"
            assert body == {
                "error": {
                    "code": f"HTTP_{code}",
                    "message": reason,
                    "reason": reason,
                    "retryable": False,
                    "request_id": response.headers["X-Request-ID"],
                }
            }
        return body

    def redacted_nodes(nodes):
        assert nodes
        for result in nodes.values():
            assert result.keys() == {
                "raw",
                "effective",
                "reason",
                "input_refs",
                "value",
                "hits",
                "selected_port",
            }
            assert result["value"] is None

    with psycopg.connect(admin, dbname="autoaxe_app") as c:
        c.execute(
            "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
            "VALUES (%s,'strategy_editor',%s::jsonb)",
            (OTHER, SCOPES.replace("]", ',"indicators:read"]')),
        )
    with psycopg.connect(app) as c:
        expires = store.db_now(c) + timedelta(hours=1)
        owner_sid, _ = create_session(c, OWNER, ISSUER, expires)
        other_sid, _ = create_session(c, OTHER, ISSUER, expires)
    with monkeypatch.context() as env:
        for name, value in (
            ("AUTOAXE_APP_RUNTIME_DSN", app),
            ("AUTOAXE_DRY_RUN_RUNTIME_DSN", dry),
            ("AUTOAXE_MARKET_READ_DSN", reader),
            ("AUTOAXE_PUBLIC_ORIGIN", ORIGIN),
            ("AUTOAXE_BFF_POOL_ENABLED", "false"),
        ):
            env.setenv(name, value)
        with TestClient(create_app(), base_url=ORIGIN) as client:
            get(client, audit_uri + latest.request_id, 401)
            get(client, history_uri, 401)
            client.cookies.set(SESSION_COOKIE, other_sid)
            get(client, audit_uri + latest.request_id, 401)
            get(client, history_uri, 401)
            get(client, live_uri, 404)
            client.cookies.set(SESSION_COOKIE, owner_sid)
            first = get(client, history_uri)
            assert first["next_cursor"] == 7
            assert [r["ordinal"] for r in first["data"]] == list(range(16, 6, -1))
            older = get(client, history_uri + "?before=7")
            assert older["next_cursor"] is None
            assert [r["ordinal"] for r in older["data"]] == [6, 5, 4, 3, 2, 1]
            for expected in audits:
                body = get(client, audit_uri + expected.request_id)
                assert body == expected.model_dump(mode="json")
                assert body.keys() == {
                    "mode",
                    "execution_allowed",
                    "run_id",
                    "request_id",
                    "ordinal",
                    "as_of",
                    "reason",
                    "frame_hash",
                    "result_hash",
                    "source_quality_ok",
                    "nodes",
                    "paths",
                }
                assert body["execution_allowed"] is False
                redacted_nodes(body["nodes"])
                expected_paths = {()} if expected.reason == "clock" else {(), ("due-child",)}
                assert {tuple(item["path"]) for item in body["paths"]} == expected_paths
                if expected.reason == "clock":
                    assert all(not item["input_refs"] for item in body["nodes"].values())
                for item in body["paths"]:
                    assert item.keys() == {
                        "path",
                        "workflow_id",
                        "workflow_version",
                        "approval_hash",
                        "reset_epoch",
                        "nodes",
                        "edges",
                    }
                    redacted_nodes(item["nodes"])
            get(client, audit_uri + "missing-fixture-result", 404)

            view = get(client, live_uri)
            assert view["mode"] == "DRY_RUN" and view["committed_enrolled"] is True
            assert view["committed"] is None and view["committed_group"] is None
            metadata = view["committed_mixed"]
            assert metadata.keys() == {
                "execution_allowed",
                "status",
                "ordinal",
                "evaluated_at",
                "request_id",
                "frame_hash",
                "frame_kind",
                "checkpoint_ordinal",
                "polls",
                "poll_recent_seconds",
                "refresh",
            }
            assert metadata["execution_allowed"] is False
            assert metadata["status"] in {"managed", "waiting_clock_poll"}
            assert metadata["ordinal"] == metadata["checkpoint_ordinal"] == latest.ordinal == 16
            assert metadata["evaluated_at"] == latest.model_dump(mode="json")["as_of"]
            assert metadata["request_id"] == latest.request_id
            assert metadata["frame_hash"] == latest.frame_hash
            assert metadata["frame_kind"] == "ready"
            assert metadata["poll_recent_seconds"] == RECENT_SECONDS
            assert [poll["kind"] for poll in metadata["polls"]] == ["clock", "event"]
            assert all(
                poll.keys() == {"kind", "checked_at", "result", "recent"}
                for poll in metadata["polls"]
            )
            times = final_generation.model_dump(mode="json")
            assert metadata["refresh"] == {
                "execution_allowed": False,
                "generation": final_generation.generation,
                "parent_ordinal": 15,
                "status": "applied",
                "reason": "one_followup_evaluation",
                "followup_ordinal": 16,
                "created_at": times["created_at"],
                "deadline_at": times["deadline_at"],
                "target_count": 1,
                "deadline_elapsed": False,
            }

            # Existing supported versioned grant setup, restricted only in this
            # disposable test DB. A fresh valid session keeps workflows:read and
            # can read fixture metadata, but cannot see the private Mixed view.
            with psycopg.connect(admin, dbname="autoaxe_app") as c:
                assert (
                    c.execute(
                        "UPDATE identity.user_grants SET scopes=%s::jsonb, "
                        "auth_version=auth_version+1 WHERE subject_ref=%s",
                        (SCOPES, OWNER),
                    ).rowcount
                    == 1
                )
            with psycopg.connect(app) as c:
                narrowed_sid, _ = create_session(c, OWNER, ISSUER, expires)
            client.cookies.set(SESSION_COOKIE, narrowed_sid)
            get(client, audit_uri + latest.request_id, 401)
            get(client, history_uri, 401)
            limited = get(client, live_uri)
            assert limited["run_id"] == run and limited["committed_enrolled"] is True
            assert limited["committed_mixed"] is None


@contextmanager
def lifecycle_owner(monkeypatch, *, app, dry, reader):
    with psycopg.connect(app) as c:
        sid, csrf_token = create_session(c, OWNER, ISSUER, store.db_now(c) + timedelta(hours=1))
    with monkeypatch.context() as env:
        for name, value in (
            ("AUTOAXE_APP_RUNTIME_DSN", app),
            ("AUTOAXE_DRY_RUN_RUNTIME_DSN", dry),
            ("AUTOAXE_MARKET_READ_DSN", reader),
            ("AUTOAXE_PUBLIC_ORIGIN", ORIGIN),
            ("AUTOAXE_BFF_POOL_ENABLED", "false"),
        ):
            env.setenv(name, value)
        with TestClient(create_app(), base_url=ORIGIN) as owner:
            owner.cookies.set(SESSION_COOKIE, sid)
            owner.cookies.set(CSRF_COOKIE, csrf_token)
            owner.headers.update({"Origin": ORIGIN, "X-CSRF-Token": csrf_token})
            yield owner


def revise_child_during_exact_replay(
    monkeypatch, *, app, dry, reader, graph, child, run, prefix, audit, before
):
    raw = child.model_dump(mode="json")
    raw["workflow_version"] = 2
    latch = next(n for n in raw["nodes"] if n["node_id"] == "short")
    latch["config"].update(hits=2, expires_seconds=30)
    revised = Graph.model_validate(raw)
    assert revised.approval_hash() != child.approval_hash()

    history_rows = sequence.history_rows
    history_loaded, registry_finished = Event(), Event()

    def held_history(mode, run_id, start, end, *, market=None):
        historical = history_rows(mode, run_id, start, end, market=market)
        assert (run_id, start, end) == (run, 0, 4)
        assert [(r[1], r[4], r[5], r[6]) for r in historical] == prefix
        assert market is not None
        assert (
            mode.info.transaction_status
            == market.info.transaction_status
            == (TransactionStatus.INTRANS)
        )
        assert not history_loaded.is_set()
        history_loaded.set()
        assert registry_finished.wait(timeout=8)
        return historical

    path = ROOT + "/workflows/" + child.workflow_id
    with lifecycle_owner(monkeypatch, app=app, dry=dry, reader=reader) as owner:
        # Exact #4 holds the real Mode run lock and original Market snapshot.
        # A separate App transaction can commit v2 while replay is suspended.
        with monkeypatch.context() as pause, ThreadPoolExecutor(max_workers=1) as pool:
            pause.setattr(sequence, "history_rows", held_history)
            in_flight = pool.submit(audit, run, before.request_id)
            try:
                assert history_loaded.wait(timeout=8)
                response = owner.put(path, json={"expected_version": 1, "definition": raw})
                assert response.status_code == 200, response.json()
                assert response.json() == {
                    "data": revised.model_dump(mode="json"),
                    "approval_hash": revised.approval_hash(),
                }
                archive = owner.delete(path + "/versions/1")
                assert archive.status_code == 409
                assert archive.json()["error"]["reason"] == (
                    "latest or referenced workflow version cannot be archived"
                )
                retire = owner.delete(path + "?expected_version=2")
                assert retire.status_code == 409
                assert retire.json()["error"]["reason"] == "definition has pinned references"
            finally:
                registry_finished.set()
            assert in_flight.result(timeout=10) == before
        latest = owner.get(path)
        original = owner.get(path + "?version=1")
        assert latest.status_code == original.status_code == 200
        assert latest.json() == response.json()
        assert original.json() == {
            "data": child.model_dump(mode="json"),
            "approval_hash": child.approval_hash(),
        }
        refs = owner.get(path + "/references")
        assert refs.status_code == 200 and refs.json()["truncated"] is False
        assert [
            (v["version"], v["latest"], v["archived"], v["blocked"])
            for v in refs.json()["versions"]
        ] == [(2, True, False, False), (1, False, False, True)]
        assert refs.json()["incoming"] == [
            {
                "workflow_id": graph.workflow_id,
                "workflow_version": 1,
                "workflow_name": graph.name,
                "kind": "workflow",
                "node_id": "due-child",
                "target_id": child.workflow_id,
                "target_version": 1,
                "active_pin": True,
            }
        ]
        exact = owner.get(ROOT + f"/dry-runs/{run}/mixed-sequence/{before.request_id}")
        assert exact.status_code == 200
        assert exact.json() == before.model_dump(mode="json")


def assert_released_history_session_expiry(monkeypatch, *, app, history, selected):
    assert selected.ordinal == 4 and selected.reason == "ready"
    expected = selected.model_dump(mode="json")
    exact = history + "/" + selected.request_id
    paths = (history + "?before=5&limit=1", exact, exact + "?condition_counts=true")

    def mint():
        with psycopg.connect(app) as c:
            return create_session(c, OWNER, ISSUER, store.db_now(c) + timedelta(hours=1))[0]

    def session_state(sid):
        with psycopg.connect(app) as c:
            row = c.execute(
                "SELECT s.created_at,s.last_seen_at,s.idle_expires_at,s.absolute_expires_at,"
                "s.revoked_at,s.auth_version,g.auth_version,g.role,g.scopes,g.revoked_at "
                "FROM identity.web_sessions s JOIN identity.user_grants g USING(subject_ref) "
                "WHERE s.session_hash=%s AND s.subject_ref=%s",
                (session_digest(sid), OWNER),
            ).fetchone()
            assert row is not None
            return row

    def fetch(viewer, sid, path):
        response = viewer.get(path)
        sends_fixture_cookie = f"{SESSION_COOKIE}={sid}" in response.request.headers.get(
            "Cookie", ""
        ).split("; ")
        assert sends_fixture_cookie
        assert response.headers["Cache-Control"] == "no-store"
        return response

    def authorized(viewer, sid):
        responses = [fetch(viewer, sid, path) for path in paths]
        assert all(response.status_code == 200 for response in responses)
        return responses

    def unexpected_projection(*args, **kwargs):
        pytest.fail("idle-expired session reached the private Mixed connection gate")

    with TestClient(create_app(), base_url=ORIGIN) as viewer:
        sid = mint()
        viewer.cookies.set(SESSION_COOKIE, sid)
        baseline = session_state(sid)
        assert baseline[1] < baseline[2] <= baseline[3]
        assert baseline[4] is None and baseline[5] == baseline[6] and baseline[9] is None
        listing, default, opted = authorized(viewer, sid)
        assert session_state(sid) == baseline
        fields = {"ordinal", "request_id", "frame_hash", "reason", "as_of"}
        assert listing.json()["data"] == [{key: expected[key] for key in fields}]
        assert default.json() == expected
        typed = opted.json()
        annotated = [
            (row["path"], row.pop("condition_counts"))
            for row in typed["paths"]
            if "condition_counts" in row
        ]
        assert annotated == [(["due-child"], {"fulfilled": 1, "total": 1})]
        assert typed == expected
        original_bytes = [response.content for response in (listing, default, opted)]

        # Expire one disposable SID in the DB before the requests. Keep the
        # absolute lifetime, current grant, and revocation flag unchanged.
        with psycopg.connect(app) as c:
            assert c.execute(
                "UPDATE identity.web_sessions SET idle_expires_at=last_seen_at "
                "WHERE session_hash=%s AND subject_ref=%s AND revoked_at IS NULL "
                "RETURNING idle_expires_at<=clock_timestamp(),"
                "absolute_expires_at>clock_timestamp()",
                (session_digest(sid), OWNER),
            ).fetchone() == (True, True)
        expired_state = (baseline[0], baseline[1], baseline[1], *baseline[3:])
        assert session_state(sid) == expired_state
        with monkeypatch.context() as denied:
            denied.setattr(workflow_api, "_mixed_connections", unexpected_projection)
            for path in paths:
                response = fetch(viewer, sid, path)
                assert response.status_code == 401
                assert response.json() == {
                    "error": {
                        "code": "HTTP_401",
                        "message": "strategy authority denied",
                        "reason": "strategy authority denied",
                        "request_id": response.headers["X-Request-ID"],
                        "retryable": False,
                    }
                }
        assert session_state(sid) == expired_state

        fresh = mint()
        viewer.cookies.set(SESSION_COOKIE, fresh)
        fresh_state = session_state(fresh)
        assert fresh_state[5:] == baseline[5:]
        assert [resp.content for resp in authorized(viewer, fresh)] == original_bytes
        assert session_state(fresh) == fresh_state and session_state(sid) == expired_state


def assert_released_mixed_history(
    monkeypatch, *, app, dry, reader, run, graph, child, body, audit_results, worker
):
    parent_path = ROOT + "/workflows/" + graph.workflow_id
    child_path = ROOT + "/workflows/" + child.workflow_id
    run_path = ROOT + "/dry-runs/" + run
    release_path = ROOT + "/run-reservations/" + run + "/release"
    new_id = run + "-fresh-archived-parent"

    def reservation():
        with psycopg.connect(app) as c:
            return c.execute(
                "SELECT payload,payload_hash,status,imported_at "
                "FROM control.run_imports WHERE run_id=%s",
                (run,),
            ).fetchone()

    def polls():
        with psycopg.connect(dry) as c:
            return c.execute(
                "SELECT kind,checked_at,result,continuity_since "
                "FROM workflow.committed_mixed_polls WHERE run_id=%s ORDER BY kind",
                (run,),
            ).fetchall()

    old_import = reservation()
    assert old_import is not None and old_import[2] == "imported"
    payload = store.Imported.model_validate(old_import[0])
    assert payload.graph == graph and payload.children == (child,)
    assert canonical_sha256(old_import[0]) == old_import[1]
    ready_polls = polls()
    assert [p[0] for p in ready_polls] == ["clock", "event"]

    def blocked(response, reason):
        assert response.status_code == 409, response.json()
        assert response.json()["error"]["reason"] == reason

    def detail(owner, *, reservation_status, archived, stopped):
        response = owner.get(run_path + "/detail")
        assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
        view = response.json()
        assert view["state"]["run_id"] == run and view["state"]["stopped"] == stopped
        assert view["definition"]["data"]["workflow_version"] == 1
        assert view["definition"]["approval_hash"] == graph.approval_hash()
        assert view["committed_enrolled"] is True
        assert (view.get("reservation_status"), view.get("definition_archived")) == (
            reservation_status,
            archived,
        )

    archive_refusal = "latest or referenced workflow version cannot be archived"
    with lifecycle_owner(monkeypatch, app=app, dry=dry, reader=reader) as owner:
        latest_child = owner.get(child_path)
        assert latest_child.status_code == 200
        child2 = Graph.model_validate(latest_child.json()["data"])
        assert child2.workflow_version == 2
        raw = graph.model_dump(mode="json")
        raw["workflow_version"] = 2
        pin = next(n for n in raw["nodes"] if n["node_id"] == "due-child")
        pin["config"].update(workflow_version=2, approval_hash=child2.approval_hash())
        parent2 = Graph.model_validate(raw)
        saved_parent = owner.put(parent_path, json={"expected_version": 1, "definition": raw})
        assert saved_parent.status_code == 200, saved_parent.json()
        assert saved_parent.json() == {
            "data": parent2.model_dump(mode="json"),
            "approval_hash": parent2.approval_hash(),
        }
        parent_v1, child_v1 = parent_path + "/versions/1", child_path + "/versions/1"
        blocked(owner.delete(parent_v1), archive_refusal)
        blocked(owner.post(release_path), "run must be durably stopped")
        detail(owner, reservation_status="imported", archived=False, stopped=False)

        stop_path = run_path + "/stop"
        assert owner.post(stop_path, headers={"X-CSRF-Token": "wrong"}).status_code == 403
        stopped = owner.post(stop_path)
        assert stopped.status_code == 200
        assert stopped.json()["stopped"] is True and stopped.json()["stop_reason"] == "operator"
        assert worker() == "stopped"
        detail(owner, reservation_status="imported", archived=False, stopped=True)
        blocked(owner.delete(parent_v1), archive_refusal)

        released = owner.post(release_path)
        assert released.status_code == 200, released.json()
        tombstone = released.json()
        assert (tombstone["run_id"], tombstone["workflow_id"], tombstone["workflow_version"]) == (
            run,
            graph.workflow_id,
            1,
        )
        assert tombstone["status"] == "released" and tombstone["released_at"] is not None
        repeated = owner.post(release_path)
        assert repeated.status_code == 200 and repeated.json() == tombstone
        detail(owner, reservation_status="released", archived=False, stopped=True)
        # Releasing the run does not lift its parent's saved definition edge.
        blocked(owner.delete(child_v1), archive_refusal)
        assert owner.delete(parent_v1).status_code == 204
        assert owner.delete(child_v1).status_code == 204
        detail(owner, reservation_status="released", archived=True, stopped=True)
        refs = owner.get(child_path + "/references")
        assert refs.status_code == 200
        assert [(v["version"], v["latest"], v["archived"]) for v in refs.json()["versions"]] == [
            (2, True, False),
            (1, False, True),
        ]
        assert [
            (r["workflow_version"], r["target_version"], r["active_pin"])
            for r in refs.json()["incoming"]
        ] == [(1, 1, False), (2, 2, True)]
        parent_refs = owner.get(parent_path + "/references")
        assert parent_refs.status_code == 200
        assert [
            (v["version"], v["latest"], v["archived"]) for v in parent_refs.json()["versions"]
        ] == [(2, True, False), (1, False, True)]
        for item, newer in ((parent_path, saved_parent), (child_path, latest_child)):
            assert owner.get(item + "?version=1").status_code == 404
            latest = owner.get(item)
            assert latest.status_code == 200 and latest.json() == newer.json()

        start = {
            "run_id": run,
            "workflow_id": graph.workflow_id,
            "workflow_version": 1,
            "approval_hash": graph.approval_hash(),
        }
        start_path = ROOT + "/dry-runs"
        blocked(owner.post(start_path, json=start), "run reservation terminal")
        assert owner.post(start_path, json={**start, "run_id": new_id}).status_code == 404
        blocked(
            owner.post(
                run_path + "/mixed-sequence/archived-append", json=body.model_dump(mode="json")
            ),
            "run reference released",
        )
        with pytest.raises(store.Conflict, match="^run reference released$"):
            worker()

        history = run_path + "/mixed-sequence"

        def page(query):
            reply = owner.get(history + query)
            assert reply.status_code == 200 and reply.headers["Cache-Control"] == "no-store"
            return reply.json()

        with monkeypatch.context() as metadata:
            metadata.setattr(sequence, "replay", lambda *a, **kw: pytest.fail("implicit replay"))
            fields = {"ordinal", "request_id", "frame_hash", "reason", "as_of"}
            expected_refs = [
                {key: row.model_dump(mode="json")[key] for key in fields}
                for row in reversed(audit_results)
            ]
            first = page("?limit=2")
            assert first == {**start, "data": expected_refs[:2], "next_cursor": 5}
            second = page("?before=5&limit=2")
            assert second["next_cursor"] == 3 and second["data"][0] == expected_refs[2]
            last = page("?before=3&limit=2")
            assert last["next_cursor"] is None
            complete = page("")
            assert complete["data"] == first["data"] + second["data"] + last["data"]
            assert [row["ordinal"] for row in complete["data"]] == [6, 5, 4, 3, 2, 1]
            assert all(row.keys() == fields for row in complete["data"])
            assert complete["next_cursor"] is None
            assert page("?before=1") == {**start, "data": [], "next_cursor": None}
            for invalid in ("limit=0", "limit=21", "before=0", "before=65537", "before=abc"):
                assert owner.get(history + "?" + invalid).status_code == 422
            assert owner.get(history + "?before=7").status_code == 404
            assert owner.get(ROOT + "/dry-runs/no-such-run/mixed-sequence").status_code == 404

        for expected in audit_results:
            path = run_path + f"/mixed-sequence/{expected.request_id}"
            exact = owner.get(path)
            assert exact.status_code == 200 and exact.headers["Cache-Control"] == "no-store"
            assert exact.json() == expected.model_dump(mode="json")
            if expected.reason == "clock":
                # Even an explicit read-side opt-in cannot turn a Clock into condition evidence.
                opted = owner.get(path, params={"condition_counts": "true"})
                assert opted.status_code == 200 and opted.headers["Cache-Control"] == "no-store"
                assert opted.json() == exact.json()

        assert_released_history_session_expiry(
            monkeypatch, app=app, history=history, selected=audit_results[0]
        )

    assert reservation() == old_import and polls() == ready_polls
    with psycopg.connect(app) as c:
        assert c.execute(
            "SELECT disposition FROM control.run_reference_releases WHERE run_id=%s", (run,)
        ).fetchall() == [("released",)]
        assert (
            c.execute("SELECT 1 FROM control.run_imports WHERE run_id=%s", (new_id,)).fetchone()
            is None
        )
    with psycopg.connect(dry) as c:
        assert (
            c.execute("SELECT 1 FROM workflow.runs WHERE run_id=%s", (new_id,)).fetchone() is None
        )
        assert c.execute(
            "SELECT reason FROM workflow.stop_audit WHERE run_id=%s", (run,)
        ).fetchall() == [("operator",)]


def nested_deadline(graph: Graph) -> tuple[Graph, Graph]:
    raw = graph.model_dump(mode="json")
    relative = next(n for n in raw["nodes"] if n["node_id"] == "relative")
    child = Graph.model_validate(
        {
            **raw,
            "workflow_id": "mixed-due-child",
            "nodes": [
                relative,
                node("short", "latch", hits=1, expires_seconds=3),
                node("out", "condition_result"),
            ],
            "edges": [edge("relative", "short"), edge("short", "out")],
        }
    )
    raw["nodes"].extend(
        (
            node(
                "due-child",
                "workflow_condition",
                workflow_id=child.workflow_id,
                workflow_version=child.workflow_version,
                approval_hash=child.approval_hash(),
            ),
            node("parent-wait", "wait", seconds=30),
        )
    )
    raw["edges"].append(edge("due-child", "parent-wait"))
    return Graph.model_validate(raw), child


@pytest.mark.integration
@pytest.mark.parametrize(
    "scenario",
    [
        "quiet",
        "due",
        "pinned_child_revision",
        "renewed",
        "merge_expiry",
        "checkpoint_seal",
        "checkpoint_expiry",
        "checkpoint_due_clock",
        "checkpoint_mode_deadline",
        "checkpoint_competing_deadlines",
        "checkpoint_txn_lifetimes",
    ],
)
def test_mixed_clock_order_preserves_checkpoint_and_fences_pending_refresh_pg17(
    monkeypatch, scenario, tmp_path
):
    child_lifecycle = scenario == "pinned_child_revision"
    competing_cutoffs = scenario == "checkpoint_competing_deadlines"
    recross_checkpoint = competing_cutoffs or scenario in {
        "checkpoint_due_clock",
        "checkpoint_mode_deadline",
    }
    txn_lifetimes = scenario == "checkpoint_txn_lifetimes"
    seals = scenario == "checkpoint_seal" or recross_checkpoint or txn_lifetimes
    checkpointed = seals or scenario == "checkpoint_expiry"
    due, renewed = scenario != "quiet", scenario in {"renewed", "merge_expiry"} or checkpointed
    pace = timedelta(milliseconds=300 if checkpointed else 1000)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
    monkeypatch.setattr(sequence, "CHECKPOINT_INTERVAL", 4)
    simulated = NOW
    original_snapshot = ingress.market_snapshot

    def snapshot(conn):
        original_snapshot(conn)  # Keep the actual market role, snapshot and transaction limits.
        return simulated

    monkeypatch.setattr(ingress, "market_snapshot", snapshot)
    groups, group_policy = definitions(), policy()
    graph = mixed_graph(groups, group_policy, trigger="cross_up")
    graph = graph.model_copy(
        update={"risk": graph.risk.model_copy(update={"refresh_timeout_seconds": 60})}
    )
    child = None
    if due:
        graph, child = nested_deadline(graph)
    body = MixedPreviewInput(
        policies=tuple(
            PinnedPolicy(group_id=g.group_id, version=g.version, policy=group_policy)
            for g in groups
        )
    )
    clock_first, market_first, pending = (
        "mixed-clock-first",
        "mixed-market-first",
        "mixed-pending",
    )
    observers = (clock_first,) if due else (clock_first, market_first)
    expired = "mixed-expired"
    pending_runs = () if renewed or child_lifecycle else (pending, expired) if due else (pending,)
    runs = (*observers, *pending_runs)
    scoped = {clock_first} if renewed else set(pending_runs)
    scope = "yahoo-treasury"

    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(32), dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(db, role="runtime"):
            user = f"{db}_{role}"
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=user, password=passwords[user]
            )

        app, dry = dsn("autoaxe_app"), dsn("autoaxe_dry_run")
        writer, reader = dsn("autoaxe_market"), dsn("autoaxe_market", "read")
        with psycopg.connect(admin, dbname="autoaxe_app") as c:
            c.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'strategy_editor',%s::jsonb)",
                (OWNER, SCOPES.replace("]", ',"indicators:read"]')),
            )
            auth = c.execute(
                "SELECT auth_version FROM identity.user_grants WHERE subject_ref=%s", (OWNER,)
            ).fetchone()[0]
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            for source in (SOURCE, "yfinance"):
                set_permission(
                    c,
                    source,
                    approved=True,
                    evidence="disposable-mixed-clock-order",
                    fetch=True,
                    storage=True,
                    trading=source == "yfinance",
                )
        with psycopg.connect(app) as c:
            for group in groups:
                store.save_definition(c, OWNER, group, 0)
            if child is not None:
                store.save_definition(c, OWNER, child, 0)
            store.save_definition(c, OWNER, graph, 0)

        def write(*candidates):
            originals = []
            with psycopg.connect(writer) as c:
                for item in candidates:
                    oid, _, inserted = ingest(c, item)
                    assert inserted
                    originals.append((item, oid))
                    c.execute(
                        "INSERT INTO ops.collector_health(series_id,status,reason,checked_at) "
                        "VALUES (%s,'healthy','fixture',%s) ON CONFLICT(series_id) "
                        "DO UPDATE SET status='healthy',checked_at=excluded.checked_at",
                        (item.series_id, simulated),
                    )
            # Keep disposable fixture receipt times within the simulated market clock;
            # subsequent replay uses the actual committed originals and hashes.
            with psycopg.connect(admin, dbname="autoaxe_market") as c:
                for item, oid in originals:
                    ingested_at = item.available_at + timedelta(milliseconds=1)
                    c.execute(
                        "UPDATE market.observations SET ingested_at=%s WHERE observation_id=%s",
                        (ingested_at, oid),
                    )
                    if item.series_id == "UST_10Y":
                        assert (
                            c.execute(
                                "UPDATE ops.outbox SET envelope=jsonb_set(envelope,"
                                "'{committed_at}',to_jsonb(%s::text)) WHERE aggregate_id=%s "
                                "AND envelope->'payload'->>'observation_id'=%s",
                                (ingested_at.isoformat(), item.series_id, oid),
                            ).rowcount
                            == 1
                        )

        def quotes(nvda, qld, *, advance=timedelta(seconds=1)):
            nonlocal simulated
            simulated += advance
            at = simulated - timedelta(milliseconds=100)
            write(price("NVDA", nvda, at), price("QLD", qld, at))

        digests = {}

        def task(run, **kwargs):
            return mixed_cli.run_once(app, dry, reader, OWNER, run, **kwargs)

        def evaluate(run):
            if run in scoped:
                return task(run, evaluate=True, poll_scope=scope, dispatch_dsn=writer)
            return task(run, evaluate=True)

        def rows(run):
            with psycopg.connect(dry) as c:
                return c.execute(
                    "SELECT request_id,frame,frame_hash,result_hash "
                    "FROM workflow.committed_mixed_history WHERE run_id=%s ORDER BY ordinal",
                    (run,),
                ).fetchall()

        def anchor(run, through=4):
            with psycopg.connect(dry) as c:
                return sequence.read_anchor(c, run, through)

        def audit(run, request):
            with psycopg.connect(dry) as c, psycopg.connect(reader) as market:
                return sequence.replay(c, market, OWNER, run, digests[run], auth, request)

        def seed_run(run):
            with psycopg.connect(app) as c:
                payload = store.reserve_run(
                    c, OWNER, run, graph.workflow_id, 1, graph.approval_hash()
                )
            with psycopg.connect(dry) as c:
                store.import_run(c, OWNER, run, payload)
            with psycopg.connect(app) as c:
                store.acknowledge_run(c, OWNER, run, payload)
                digests[run] = store.check_import(c, OWNER, run)
            with psycopg.connect(dry) as c, psycopg.connect(reader) as market:
                seed = sequence.replay(c, market, OWNER, run, digests[run], auth, "seed", body=body)
                assert seed and seed.source_quality_ok and seed.ordinal == 1
            assert task(run, enroll=True, poll_scope=scope if run in scoped else None) == "active"

        earlier = REFERENCE - timedelta(seconds=2)
        scalar_at = NOW - timedelta(milliseconds=100)
        write(
            price("NVDA", "100", earlier),
            price("QLD", "50", earlier),
            Candidate("UST_10Y", "clock-order-scalar", "4.2", scalar_at, scalar_at, scalar_at),
        )
        quotes("100", "50.5")
        for run in runs:
            seed_run(run)

        simulated += timedelta(milliseconds=10)
        for run in runs:
            assert (
                task(run) == "clocked"
            )  # Required initial worker-poll fence, not this regression.
        quotes("100", "50.5")
        for run in runs:
            assert evaluate(run) == "evaluated"
        quotes("103", "50.5")
        if renewed:
            # No pending target at the first crossing: every connected original advanced,
            # including the scalar, which must then stay unchanged through the Clock proof.
            at = simulated - timedelta(milliseconds=100)
            write(Candidate("UST_10Y", "pre-clock-scalar-v2", "4.2", at, at, at))
        if due and not child_lifecycle:
            # At the crossing both the previous low quote and the current high quote
            # are still fresh. The current high will age past 10s by its child deadline.
            simulated += timedelta(seconds=8)
        for run in runs:
            assert evaluate(run) == "evaluated"

        prefix, sealed = {run: rows(run) for run in runs}, {run: anchor(run) for run in runs}
        for run in runs:
            assert len(prefix[run]) == 4
            saved = sealed[run]
            assert saved and saved[0].last_ready_ordinal == 4 and saved[0].state.links
            assert (saved[0].frame_hash, saved[0].result_hash) == prefix[run][-1][2:]
            if due:
                control = saved[0].state.control
                short = control.children["due-child"].memory["short"]
                assert short.hits == 1 and short.expires == simulated + timedelta(seconds=3)
                assert control.memory["latch"].hits == 1
                assert control.memory["parent-wait"].since == simulated
                assert simulated + timedelta(seconds=30) > short.expires
        with psycopg.connect(dry) as c:
            if renewed or child_lifecycle:
                assert refresh.pending(c, clock_first) is None
            else:
                generation = refresh.pending(c, pending)
                assert generation and generation.parent_ordinal == 4
                assert generation.targets == ("UST_10Y",)
                assert generation.frame_hash == sealed[pending][0].frame_hash
            if scenario == "due":
                at_deadline = refresh.pending(c, expired)
                assert at_deadline and at_deadline.parent_ordinal == 4
                assert at_deadline.targets == generation.targets

        if child_lifecycle:
            assert child is not None
            run = clock_first
            saved = sealed[run]
            assert saved is not None
            before = audit(run, prefix[run][-1][0])
            assert before and before.ordinal == 4 and before.source_quality_ok
            invocation = next(p for p in before.paths if p.path == ("due-child",))
            assert (
                invocation.workflow_id,
                invocation.workflow_version,
                invocation.approval_hash,
            ) == (
                child.workflow_id,
                1,
                child.approval_hash(),
            )
            assert (
                invocation.nodes["short"].effective == invocation.nodes["out"].effective == "TRUE"
            )
            assert before.nodes["due-child"].effective == "TRUE"
            revise_child_during_exact_replay(
                monkeypatch,
                app=app,
                dry=dry,
                reader=reader,
                graph=graph,
                child=child,
                run=run,
                prefix=prefix[run],
                audit=audit,
                before=before,
            )
            with psycopg.connect(app) as c:
                assert store.check_import(c, OWNER, run, writable=True) == digests[run]
            assert rows(run) == prefix[run] and anchor(run) == saved

            # No new Market inputs at the old child's deadline, and the exact
            # original Group prices are still valid. This is not a stale-price reset.
            initial = saved[0].state.control
            expiration = initial.children["due-child"].memory["short"].expires
            crossing = sequence.Frame.model_validate(prefix[run][-1][1])
            assert expiration == crossing.as_of + timedelta(seconds=3)
            assert expiration < min(
                p.current.source_event_at
                + timedelta(seconds=min(g.policy.max_age_seconds, PRICE_TTL))
                for g in crossing.groups
                for p in g.pairs.values()
            )
            simulated = expiration
            assert evaluate(run) == "waiting_clock_poll"
            assert rows(run) == prefix[run]
            assert task(run) == "clocked"
            clock_rows = rows(run)
            assert len(clock_rows) == 5 and clock_rows[:4] == prefix[run]
            frame5 = sequence.Frame.model_validate(clock_rows[-1][1])
            assert frame5.as_of == expiration and frame5.reason == "clock"
            assert not frame5.groups and not frame5.scalars
            assert frame5.invalidate is None and frame5.clock_ttl_proof is None
            at_cutoff = audit(run, frame5.request_id)
            assert at_cutoff and not at_cutoff.source_quality_ok
            assert at_cutoff.nodes["due-child"].reason == "mixed_clock_child_transition"
            assert at_cutoff.nodes["parent-wait"].reason == "mixed_clock_wait_invalidated"

            # Same high levels with new contiguous original quotes are not a recross.
            quotes("103", "50.5", advance=timedelta(milliseconds=300))
            event_id = UUID("00000000-0000-0000-0000-000000000122")
            with monkeypatch.context() as same_request:
                same_request.setattr(mixed_cli, "uuid4", lambda: event_id)
                assert evaluate(run) == "evaluated"
                committed = rows(run)
                assert len(committed) == 6 and committed[:5] == clock_rows
                assert committed[-1][0] == f"mixed-event-{event_id}"
                assert evaluate(run) == "evaluated"
            assert evaluate(run) == "idle" and task(run) == "idle"
            assert rows(run) == committed and anchor(run, 6) == saved

            frame6 = sequence.Frame.model_validate(committed[-1][1])
            assert frame6.reason == "ready" and not frame6.discontinuity
            assert frame6.scalars == crossing.scalars
            for old, new in zip(crossing.groups, frame6.groups, strict=True):
                assert new.pairs.keys() == old.pairs.keys()
                for member, pair in new.pairs.items():
                    prior = old.pairs[member]
                    assert pair.baseline == prior.baseline
                    assert pair.current.series_version == prior.current.series_version + 1
                    assert pair.current.observation_id != prior.current.observation_id
            current = audit(run, frame6.request_id)
            assert current and current.source_quality_ok and not current.execution_allowed
            nested = next(p for p in current.paths if p.path == invocation.path)
            assert (nested.workflow_id, nested.workflow_version, nested.approval_hash) == (
                invocation.workflow_id,
                invocation.workflow_version,
                invocation.approval_hash,
            )
            assert current.nodes["due-child"].effective != "TRUE"
            assert current.nodes["parent-wait"].effective != "TRUE"
            assert nested.nodes["short"].hits == 0 and nested.nodes["out"].effective != "TRUE"
            assert (
                audit(run, before.request_id) == before
                and audit(run, frame5.request_id) == at_cutoff
            )

            assert_released_mixed_history(
                monkeypatch,
                app=app,
                dry=dry,
                reader=reader,
                run=run,
                graph=graph,
                child=child,
                body=body,
                audit_results=(before, at_cutoff, current),
                worker=lambda: evaluate(run),
            )
            if os.getenv("AUTOAXE_PHASE3_BROWSER") == "1":
                from test_workflow_browser import assert_retained_mixed_browser

                assert_retained_mixed_browser(
                    monkeypatch,
                    tmp_path,
                    app=app,
                    dry=dry,
                    reader=reader,
                    expected=(before, at_cutoff, current),
                )
            assert rows(run) == committed and anchor(run, 6) == saved
            with psycopg.connect(dry) as c, psycopg.connect(reader) as market:
                imported, stopped = store._run(c, OWNER, run, digests[run])
                assert stopped.stopped and stopped.stop_reason == "operator" and not stopped.pending
                assert imported.graph == graph and imported.children == (child,)
                now = ingress.market_snapshot(market)
                restored, _, previous, _ = sequence.restore_anchor(
                    c, market, imported, saved[0], auth, now
                )
                after_clock, clock_result = sequence.step(
                    market, imported, restored, frame5, now, previous=previous
                )
                after_event, event_result = sequence.step(
                    market, imported, after_clock, frame6, now, previous=frame5
                )
                assert (clock_result.frame_hash, clock_result.result_hash) == clock_rows[-1][2:]
                assert (event_result.frame_hash, event_result.result_hash) == committed[-1][2:]
                for state in (after_clock, after_event):
                    assert state.reset_epoch == restored.reset_epoch
                    sub = state.children["due-child"]
                    assert sub.run_id == restored.children["due-child"].run_id
                    assert sub.memory["short"].hits == 0 and sub.memory["short"].expires is None
                    assert state.memory["parent-wait"].since is None and not state.emitted
                assert refresh.pending(c, run) is None
                assert c.execute(
                    "SELECT (SELECT count(*) FROM workflow.intents), "
                    "(SELECT count(*) FROM workflow.committed_mixed_action_attempts), "
                    "(SELECT count(*) FROM workflow.committed_mixed_refresh)"
                ).fetchone() == (0, 0, 0)
            with psycopg.connect(reader) as c:
                assert c.execute(
                    "SELECT (SELECT count(*) FROM ops.workflow_refresh_admissions),"
                    "(SELECT count(*) FROM ops.jobs)"
                ).fetchone() == (0, 0)
            # Even a page of old pointers needs the current source grant, including Clock.
            with psycopg.connect(admin, dbname="autoaxe_market") as c:
                set_permission(
                    c,
                    SOURCE,
                    approved=False,
                    evidence="disposable-mixed-revoked",
                    fetch=False,
                    storage=False,
                )
            with lifecycle_owner(monkeypatch, app=app, dry=dry, reader=reader) as owner:
                history = ROOT + f"/dry-runs/{run}/mixed-sequence"
                for suffix in ("?before=6&limit=1", "/" + frame5.request_id):
                    denied = owner.get(history + suffix)
                    assert denied.status_code == 403
                    assert denied.headers["Cache-Control"] == "no-store"
                    assert "data" not in denied.json()
            assert rows(run) == committed and anchor(run, 6) == saved
            return

        # Old prices expire, but both originals advance exactly once with new source times.
        # The scalar observation and every pinned Group baseline stay the same.
        if not due:
            simulated += timedelta(seconds=10)
        quotes("103", "50.5")
        if due:
            simulated += timedelta(seconds=2)
            # At the exact deadline automatic evaluation cannot bypass the Clock lane.
            assert evaluate(clock_first) == "waiting_clock_poll"
        else:
            assert evaluate(market_first) == "evaluated"
            assert task(clock_first) == "idle"
        assert rows(clock_first) == prefix[clock_first]
        assert anchor(clock_first) == sealed[clock_first]

        if due:
            assert task(clock_first) == "clocked"
            clock_req, raw_due, frame_hash, result_hash = rows(clock_first)[-1]
            due_result = audit(clock_first, clock_req)
            assert due_result and due_result.reason == "clock" and due_result.ordinal == 5
            assert due_result.nodes["due-child"].reason == "mixed_clock_child_transition"
            assert due_result.nodes["parent-wait"].reason == "mixed_clock_wait_invalidated"
            assert not due_result.source_quality_ok and not due_result.execution_allowed
            assert all(
                n.effective != "TRUE" and not n.input_refs for n in due_result.nodes.values()
            )
            assert (due_result.frame_hash, due_result.result_hash) == (frame_hash, result_hash)
            assert raw_due["groups"] == [] and raw_due["scalars"] == {}
            assert "invalidate" not in raw_due
            proof = raw_due["clock_ttl_proof"]
            assert proof["schema_version"] == 1
            assert (
                proof["prior_ordinal"] == 4
                and proof["prior_frame_hash"] == prefix[clock_first][-1][2]
            )
            # A plausible but different observation ID must fail against the real market
            # originals. Change only the in-memory proof; no fixture-table tampering.
            before = sequence.Frame.model_validate(prefix[clock_first][-1][1])
            proof_frame = sequence.Frame.model_validate(raw_due)
            proof_model = proof_frame.clock_ttl_proof
            assert proof_model is not None
            member, pair = next(iter(proof_model.pairs[0].items()))
            wrong = pair.current.model_copy(update={"observation_id": "not-the-mixed-original"})
            forged_pairs = (
                {**proof_model.pairs[0], member: pair.model_copy(update={"current": wrong})},
                *proof_model.pairs[1:],
            )
            forged = proof_frame.model_copy(
                update={"clock_ttl_proof": proof_model.model_copy(update={"pairs": forged_pairs})}
            )
            assert group_sequence.quiet_group_ttl_replacement(
                (
                    (old.pairs, new, old.policy)
                    for old, new in zip(before.groups, forged_pairs, strict=True)
                ),
                proof_frame.as_of,
            )
            with psycopg.connect(dry) as c, psycopg.connect(reader) as market:
                pinned, _ = store._run(c, OWNER, clock_first, digests[clock_first])
                now = ingress.market_snapshot(market)
                with pytest.raises(store.Conflict, match="group original reference changed"):
                    sequence.resolve_clock_ttl_proof(market, pinned, forged, before, now)
            simulated += timedelta(milliseconds=10)
            assert task(clock_first) == "idle"  # Real CLI makes a fresh request ID on every poll.
            assert rows(clock_first) == [
                *prefix[clock_first],
                (clock_req, raw_due, frame_hash, result_hash),
            ]

        if not renewed:
            assert task(pending) == "clocked"
            clock_request, clock_frame, _, clock_hash = rows(pending)[-1]
            assert clock_frame["ordinal"] == 5 and clock_frame["invalidate"] is True
            assert clock_frame["groups"] == [] and clock_frame["scalars"] == {}
            assert "clock_ttl_proof" not in clock_frame
            hard = audit(pending, clock_request)
            assert hard and hard.reason == "clock" and hard.result_hash == clock_hash
            assert not hard.source_quality_ok and not hard.execution_allowed
            assert all(n.effective == "UNKNOWN" and not n.input_refs for n in hard.nodes.values())
            with psycopg.connect(dry) as c:
                assert refresh.pending(c, pending) == generation
        if scenario == "due":
            assert task(expired) == "clocked"
            expired_clock = rows(expired)[-1][1]
            assert expired_clock["invalidate"] is True and expired_clock["ordinal"] == 5
            with psycopg.connect(dry) as c:
                assert refresh.pending(c, expired) == at_deadline

        simulated += timedelta(milliseconds=10)
        assert evaluate(clock_first) == "evaluated"
        if not due:
            assert task(market_first) == "idle"
        if not renewed:
            assert evaluate(pending) == "evaluated"
            assert evaluate(pending) == "idle"
        if scenario == "due":
            # This run sees the same complete +1 Market replacement and TTL lapse
            # as the pre-deadline pending run, but reaches the exact Mode deadline.
            # Freeze the Mode clock alone; no sleeps, permission changes or ledger edits.
            original_db_now = store.db_now

            def expire_mode_only(c):
                if c.info.dbname == "autoaxe_dry_run":
                    return at_deadline.deadline_at
                return original_db_now(c)

            with monkeypatch.context() as deadline_clock:
                deadline_clock.setattr(store, "db_now", expire_mode_only)
                assert evaluate(expired) == "evaluated"
                assert evaluate(expired) == "idle"
            with psycopg.connect(dry) as c:
                assert refresh.pending(c, expired) is None
                assert c.execute(
                    "SELECT generation,status,reason,ordinal "
                    "FROM workflow.committed_mixed_refresh_outcomes WHERE run_id=%s",
                    (expired,),
                ).fetchall() == [(at_deadline.generation, "rejected", "deadline", 6)]
            expired_rows = rows(expired)
            assert len(expired_rows) == 6 and expired_rows[-1][1]["reason"] == "unknown"
            assert expired_rows[-1][1]["refresh_generation"] == at_deadline.generation
        after = {run: rows(run) for run in runs}
        for run in runs:
            assert after[run][:4] == prefix[run] and anchor(run) == sealed[run]
        if renewed:
            with psycopg.connect(dry) as c:
                assert refresh.pending(c, clock_first) is None
        else:
            assert len(after[pending]) == 6
            rejected = after[pending][-1][1]
            assert rejected["reason"] == "unknown" and rejected["refresh_generation"] == (
                generation.generation
            )
            assert audit(pending, clock_request) == hard
            with psycopg.connect(dry) as c:
                assert refresh.pending(c, pending) is None
                # Strict old-original age takes precedence over the changed parent ordinal.
                assert c.execute(
                    "SELECT generation,status,reason,ordinal "
                    "FROM workflow.committed_mixed_refresh_outcomes WHERE run_id=%s",
                    (pending,),
                ).fetchall() == [(generation.generation, "rejected", "input_discontinuity", 6)]
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_mixed_refresh_witnesses"
                ).fetchone() == (0,)

        replacement_pairs = []
        for run in observers:
            assert len(after[run]) == (6 if due else 5)
            req, frame, _, result_hash = after[run][-1]
            previous = audit(run, prefix[run][-1][0])
            current = audit(run, req)
            assert (
                previous and current and current.source_quality_ok and not current.execution_allowed
            )
            assert previous.result_hash == prefix[run][-1][3] and current.result_hash == result_hash
            assert current.nodes["relative"].effective == "UNKNOWN"
            assert current.nodes["latch"].hits == previous.nodes["latch"].hits == 1
            assert current.nodes["out"].effective != "TRUE" and not frame["discontinuity"]
            if due:
                assert current.nodes["due-child"].effective != "TRUE"
                assert current.nodes["parent-wait"].effective != "TRUE"
            original = prefix[run][-1][1]
            assert frame["scalars"] == original["scalars"]
            new_pairs = [g["pairs"] for g in frame["groups"]]
            if due:
                assert proof["pairs"] == new_pairs
            replacement_pairs.append(new_pairs)
            for old_group, new_group in zip(original["groups"], new_pairs, strict=True):
                for name, old_pair in old_group["pairs"].items():
                    new_pair = new_group[name]
                    assert new_pair["baseline"] == old_pair["baseline"]
                    assert (
                        new_pair["current"]["observation_id"]
                        != old_pair["current"]["observation_id"]
                    )
                    assert new_pair["current"]["series_version"] == (
                        old_pair["current"]["series_version"] + 1
                    )
        if not due:
            assert replacement_pairs[0] == replacement_pairs[1]

        quotes("100", "50.5")
        for run in observers:
            assert evaluate(run) == "evaluated"
            result = audit(run, rows(run)[-1][0])
            assert result and result.nodes["relative"].effective == "FALSE"
        if renewed:
            with psycopg.connect(dry) as c:
                assert refresh.pending(c, clock_first) is None
        quotes("104", "50.5")
        for run in observers:
            assert evaluate(run) == "evaluated"
            result = audit(run, rows(run)[-1][0])
            assert result and result.nodes["latch"].hits == 2
            assert result.nodes["out"].effective == "TRUE" and not result.execution_allowed
        if not renewed:
            simulated += timedelta(milliseconds=10)
            for run in observers:
                assert evaluate(run) == "idle"
                assert len(rows(run)) == (8 if due else 7)
        if due:
            later = anchor(clock_first, 8)
            prior = sealed[clock_first]
            assert prior and later and later[0].ordinal == later[0].last_ready_ordinal == 8
            assert later[0].previous_hash == prior[1]
            old_child = prior[0].state.control.children["due-child"]
            resumed_child = later[0].state.control.children["due-child"]
            assert resumed_child.run_id == old_child.run_id
            assert resumed_child.evaluation_seq == old_child.evaluation_seq + 4
            assert all(link.ordinal != 5 for link in later[0].state.links)
            assert anchor(clock_first) == sealed[clock_first]
            assert audit(clock_first, clock_req) == due_result
            latest = audit(clock_first, rows(clock_first)[-1][0])
            assert latest and latest.ordinal == 8 and child is not None
            # The bounded witness-projection reader must also replay the segment-leading
            # Clock proof exactly. This is a projection audit, not witness admission.
            with psycopg.connect(dry) as c, psycopg.connect(reader) as market:
                pinned, _ = store._run(c, OWNER, clock_first, digests[clock_first])
                now = ingress.market_snapshot(market)
                expected, evidence, _, _ = sequence.restore_anchor(
                    c, market, pinned, later[0], auth, now
                )
                nodes, trace = sequence.recover_anchor_projection(
                    c, market, pinned, later[0], expected, auth, now
                )
            assert (
                5 not in evidence and trace[("due-child",)].state == expected.children["due-child"]
            )
            assert nodes == latest.nodes
            assert (
                path_audit.build(
                    pinned.graph,
                    {(child.workflow_id, child.workflow_version): child},
                    nodes,
                    trace,
                    expected.reset_epoch,
                )
                == latest.paths
            )

        if renewed:
            parent = rows(clock_first)
            assert len(parent) == 8 and later is not None
            with psycopg.connect(dry) as c:
                fresh = refresh.pending(c, clock_first)
                assert fresh and fresh.parent_ordinal == 8 and fresh.targets == ("UST_10Y",)
                assert fresh.frame_hash == parent[-1][2] == later[0].frame_hash
                assert not parent[-1][1].get("clock_ttl_proof")

            def witnesses(generation=fresh):
                with psycopg.connect(dry) as c:
                    return c.execute(
                        "SELECT ordinal,frame,frame_hash "
                        "FROM workflow.committed_mixed_refresh_witnesses "
                        "WHERE run_id=%s AND generation=%s ORDER BY ordinal",
                        (clock_first, generation.generation),
                    ).fetchall()

            assert (
                evaluate(clock_first) == "idle"
            )  # Same market time, even with the new generation.
            simulated += timedelta(milliseconds=10)
            assert evaluate(clock_first) == "waiting_refresh"
            assert evaluate(clock_first) == "waiting_refresh"
            assert rows(clock_first) == parent and witnesses() == []
            admission = canonical_sha256(
                ["mixed-refresh-admission-v1", fresh.generation, "UST_10Y"]
            )
            with psycopg.connect(writer) as c:
                admissions = c.execute(
                    "SELECT request_hash,receipt FROM ops.workflow_refresh_admissions"
                ).fetchall()
                assert len(admissions) == 1 and admissions[0][0] == admission
                receipt = admissions[0][1]
                assert receipt["decision"] == "scheduled" and receipt["series_id"] == "UST_10Y"
                job_id = receipt["job_id"]
                assert c.execute(
                    "SELECT id::text,status FROM ops.jobs WHERE kind='collect' "
                    "AND input_ref->>'series_id'='UST_10Y'"
                ).fetchall() == [(job_id, "queued")]

            # Each candidate is captured by the condition-only Clock lane, never by
            # promoting a proof. In the checkpoint case these are independent +1
            # Market originals with opposite threshold directions while Refresh waits.
            for i, nvda in enumerate(("100", "105", "100") if checkpointed else ("100",), 1):
                quotes(nvda, "50.5", advance=pace)
                assert task(clock_first) == "idle"
                originals = witnesses()
                assert len(originals) == i and originals[-1][0] == i
                _, original, witness_hash = originals[-1]
                assert original["reason"] == "ready" and original["groups"]
                assert "clock_ttl_proof" not in original
                assert original["scalars"] == parent[-1][1]["scalars"]
            simulated += timedelta(milliseconds=10)
            assert task(clock_first) == "idle"
            assert witnesses() == originals and rows(clock_first) == parent

            # No provider/collection runner is launched. Legacy fixture job completion supplies
            # the local barrier status only; this is not original-event provenance.
            finished_at = simulated
            with psycopg.connect(admin, dbname="autoaxe_market") as c:
                assert (
                    c.execute(
                        "UPDATE ops.jobs SET status='succeeded',finished_at=%s "
                        "WHERE id=%s AND status='queued'",
                        (finished_at, job_id),
                    ).rowcount
                    == 1
                )
            simulated += timedelta(milliseconds=10)

        if scenario == "merge_expiry" or checkpointed:
            # Per-frame source advances remain contiguous, although jumping from #8
            # straight to the fresh tail would fail the strict parent continuity test.
            quotes("105", "50.5", advance=pace)
            if checkpointed:
                assert (
                    simulated < later[0].state.control.children["due-child"].memory["short"].expires
                )
            original_db_now = store.db_now
            provisional_request = None
            expected_ordinal = 12 if checkpointed else 10

            def hits(c):
                return c.execute(
                    "SELECT generation,trigger_key FROM workflow.committed_mixed_refresh_hits "
                    "WHERE run_id=%s ORDER BY generation,trigger_key",
                    (clock_first,),
                ).fetchall()

            def outcomes(c):
                return c.execute(
                    "SELECT generation,status,reason,ordinal "
                    "FROM workflow.committed_mixed_refresh_outcomes WHERE run_id=%s",
                    (clock_first,),
                ).fetchall()

            def inspect_merge(c, queued):
                assert queued.parent_ordinal == expected_ordinal and queued.targets == ("UST_10Y",)
                assert outcomes(c) == [
                    (fresh.generation, "applied", "one_followup_evaluation", expected_ordinal)
                ]
                span = c.execute(
                    "SELECT frame,frame_hash,result_hash FROM workflow.committed_mixed_history "
                    "WHERE run_id=%s AND ordinal>8 ORDER BY ordinal",
                    (clock_first,),
                ).fetchall()
                assert len(span) == expected_ordinal - 8
                frames = [sequence.Frame.model_validate(r[0]) for r in span]
                tail = frames[-1]
                assert tail.refresh_generation == fresh.generation
                assert tail.witness_count == len(originals)
                for mid, (i, raw, digest) in zip(frames[:-1], originals, strict=True):
                    assert mid.pending_refresh == fresh.generation and mid.witness_hash == digest
                    assert sequence.witness_shape(mid, i).model_dump(mode="json") == raw

                first = sequence.Frame.model_validate(parent[-1][1])
                prices = sequence.versions(first).keys() - first.scalars.keys()
                assert len(prices) == 2
                seen = {sid: {item[2]} for sid, item in sequence.versions(first).items()}
                chain = sequence.chain_start(later[1])
                union = set()
                relative_at = []
                previous = first
                for i, (frame, (_, digest, result)) in enumerate(zip(frames, span, strict=True), 9):
                    assert frame.ordinal == i and frame.reason == "ready"
                    assert not frame.discontinuity and frame.clock_ttl_proof is None
                    assert frame.scalars == first.scalars
                    start, end = map(sequence.versions, (previous, frame))
                    assert start.keys() == end.keys()
                    for sid in prices:
                        assert start[sid][0] + 1 == end[sid][0] and start[sid][1] < end[sid][1]
                        assert end[sid][2] not in seen[sid]
                        seen[sid].add(end[sid][2])
                    for g, next_g in zip(previous.groups, frame.groups, strict=True):
                        assert {k: p.baseline for k, p in g.pairs.items()} == {
                            k: p.baseline for k, p in next_g.pairs.items()
                        }
                    selection = frame.witness_selection
                    assert selection is not None
                    keys = {hit.key for hit in selection.hits}
                    assert not union & keys
                    union.update(keys)
                    if any(hit.path == ("relative",) for hit in selection.hits):
                        relative_at.append(i)
                        assert selection.targets == ("UST_10Y",)
                    chain = group_sequence.chain_next(chain, i, digest, result)
                    previous = frame
                assert relative_at == ([10, 12] if checkpointed else [10])
                assert tail.deferred_hits == tuple(sorted(union))
                assert tail.deferred_targets == queued.targets
                assert {key for gen, key in hits(c) if gen == queued.generation} == union
                assert queued.frame_hash == span[-1][1]
                if checkpointed:
                    sealed12 = sequence.read_anchor(c, clock_first, 12)
                    assert sealed12 is not None
                    saved, _ = sealed12
                    assert (saved.ordinal, saved.previous_ordinal, saved.previous_hash) == (
                        12,
                        8,
                        later[1],
                    )
                    assert (saved.frame_hash, saved.result_hash) == span[-1][1:]
                    assert saved.segment_hash == chain and saved.last_ready_ordinal == 12
                    assert saved.last_ready_hash == saved.frame_hash
                return tail

            with psycopg.connect(dry) as c:
                initial_hits = hits(c)
                assert initial_hits and all(g == fresh.generation for g, _ in initial_hits)
                assert sequence.read_anchor(c, clock_first, expected_ordinal) == later

            def expire_after_merge(c):
                nonlocal provisional_request
                if c.info.dbname != "autoaxe_dry_run":
                    return original_db_now(c)
                if provisional_request is not None:
                    return fresh.deadline_at
                # Only the Mode clock is controlled, and only after a real provisional
                # merge (including the checkpoint in the longer case) is visible.
                queued = refresh.pending(c, clock_first)
                if queued is None or queued == fresh:
                    return original_db_now(c)
                provisional_request = inspect_merge(c, queued).request_id
                return fresh.deadline_at

            event_id = UUID("00000000-0000-0000-0000-000000000105")
            request = f"mixed-event-{event_id}"
            with monkeypatch.context() as merge:
                merge.setattr(mixed_cli, "uuid4", lambda: event_id)
                if not seals:
                    merge.setattr(store, "db_now", expire_after_merge)
                assert evaluate(clock_first) == "evaluated"

            committed = rows(clock_first)
            assert (
                committed[:8] == parent
                and witnesses() == originals
                and anchor(clock_first, 8) == later
            )
            if seals:
                assert len(committed) == 12 and committed[-1][0] == request
                with psycopg.connect(dry) as c:
                    queued = refresh.pending(c, clock_first)
                    assert queued is not None and queued != fresh
                    tail = inspect_merge(c, queued)
                verified = [audit(clock_first, row[0]) for row in committed[8:]]
                for i, (result, (_, _, frame_hash, result_hash)) in enumerate(
                    zip(verified, committed[8:], strict=True), 9
                ):
                    assert result and result.source_quality_ok and not result.execution_allowed
                    assert result.ordinal == i
                    assert result.nodes["relative"].effective == ("TRUE" if i % 2 == 0 else "FALSE")
                    assert (result.frame_hash, result.result_hash) == (frame_hash, result_hash)
                # GET #12 verifies via the prior #8 checkpoint. Explicitly restore #12
                # as a starting checkpoint too, not just as the re-computed endpoint.
                later12 = anchor(clock_first, 12)
                assert later12 is not None
                with psycopg.connect(dry) as c, psycopg.connect(reader) as market:
                    pinned, _ = store._run(c, OWNER, clock_first, digests[clock_first])
                    now = ingress.market_snapshot(market)
                    state, evidence, frame, ready = sequence.restore_anchor(
                        c, market, pinned, later12[0], auth, now
                    )
                    nodes, trace = sequence.recover_anchor_projection(
                        c, market, pinned, later12[0], state, auth, now
                    )
                assert ready == frame == tail and 5 not in evidence
                assert nodes == verified[-1].nodes
                assert trace[("due-child",)].state == state.children["due-child"]
                assert (
                    path_audit.build(
                        graph,
                        {(child.workflow_id, child.workflow_version): child},
                        nodes,
                        trace,
                        state.reset_epoch,
                    )
                    == verified[-1].paths
                )
                assert anchor(clock_first, 12) == later12
            else:
                assert len(committed) == 9 and committed[-1][0] == provisional_request == request
                _, rejected, frame_hash, result_hash = committed[-1]
                assert rejected["refresh_generation"] == fresh.generation
                assert rejected["groups"] == [] and rejected["scalars"] == {}
                assert (
                    not {
                        "pending_refresh",
                        "witness_hash",
                        "witness_count",
                        "witness_selection",
                        "deferred_hits",
                        "deferred_targets",
                    }
                    & rejected.keys()
                )
                final = audit(clock_first, request)
                assert final and final.reason == "unknown" and final.ordinal == 9
                assert not final.source_quality_ok and not final.execution_allowed
                assert (final.frame_hash, final.result_hash) == (frame_hash, result_hash)
                assert anchor(clock_first, expected_ordinal) == later
                with psycopg.connect(dry) as c:
                    assert refresh.pending(c, clock_first) is None and hits(c) == initial_hits
                    assert outcomes(c) == [(fresh.generation, "rejected", "deadline", 9)]
            # The same event ID is exact readback, and a fresh request at the same
            # market cut is idle. Neither creates another job or Refresh generation.
            with monkeypatch.context() as duplicate:
                duplicate.setattr(mixed_cli, "uuid4", lambda: event_id)
                assert evaluate(clock_first) == "evaluated"
            assert evaluate(clock_first) == "idle" and rows(clock_first) == committed
            assert witnesses() == originals and audit(clock_first, clock_req) == due_result
            with psycopg.connect(writer) as c:
                assert (
                    c.execute(
                        "SELECT request_hash,receipt FROM ops.workflow_refresh_admissions"
                    ).fetchall()
                    == admissions
                )
                assert c.execute("SELECT id::text,status,finished_at FROM ops.jobs").fetchall() == [
                    (job_id, "succeeded", finished_at)
                ]
            if seals:
                # A genuine successor comes from the two deferred hits already
                # bound to #12. Repeated reads must not dispatch it early.
                with psycopg.connect(dry) as c:
                    assert refresh.pending(c, clock_first) == queued
                    saved_hits = hits(c)
                    assert {key for gen, key in saved_hits if gen == queued.generation} == set(
                        frame.deferred_hits
                    )
                with psycopg.connect(writer) as c:
                    slot = c.execute(
                        "SELECT last_slot,last_enqueued_at FROM ops.poll_slots "
                        "WHERE series_id='UST_10Y'"
                    ).fetchone()
                    assert slot is not None
                assert witnesses(queued) == []

                # Capture complete +1 changed Group originals and a target falling
                # edge. The subsequent fresh cut advances ONLY the target, back
                # above threshold. A ready target value is not a collection receipt.
                quotes("100", "50.5", advance=pace)
                at = simulated - timedelta(milliseconds=100)
                write(Candidate("UST_10Y", "deferred-target-low", "3.8", at, at, at))
                assert task(clock_first) == "idle"
                recorded = witnesses(queued)
                assert len(recorded) == 1 and rows(clock_first) == committed
                witness_index, saved_frame, saved_hash = recorded[0]
                assert witness_index == 1 and saved_frame["reason"] == "ready"
                assert "clock_ttl_proof" not in saved_frame
                with psycopg.connect(writer) as c:
                    assert (
                        c.execute(
                            "SELECT request_hash,receipt FROM ops.workflow_refresh_admissions"
                        ).fetchall()
                        == admissions
                    )
                simulated += pace
                at = simulated - timedelta(milliseconds=100)
                write(Candidate("UST_10Y", "deferred-target-high", "4.4", at, at, at))
                successor_id = UUID("00000000-0000-0000-0000-000000000106")
                with monkeypatch.context() as successor:
                    successor.setattr(mixed_cli, "uuid4", lambda: successor_id)
                    assert evaluate(clock_first) == "evaluated"
                finished = rows(clock_first)
                assert len(finished) == 14 and finished[:12] == committed
                low, high = (sequence.Frame.model_validate(row[1]) for row in finished[12:])
                assert low.pending_refresh == queued.generation and low.witness_hash == saved_hash
                assert (
                    sequence.witness_shape(low, witness_index).model_dump(mode="json")
                    == saved_frame
                )
                assert high.witness_count == 1 and high.refresh_generation == queued.generation
                assert high.request_id == f"mixed-event-{successor_id}"
                refs = sequence.versions(frame), sequence.versions(low), sequence.versions(high)
                scalar = queued.targets[0]
                assert queued.targets == ("UST_10Y",)
                assert refs[0].keys() == refs[1].keys() == refs[2].keys()
                for sid in refs[0].keys():
                    before, middle, after = (v[sid] for v in refs)
                    assert middle[0] == before[0] + 1 and middle[1] > before[1]
                    if sid == scalar:
                        assert after[0] == middle[0] + 1 and after[1] > middle[1]
                    else:
                        assert middle == after
                for event in (low, high):
                    assert event.reason == "ready" and not event.discontinuity
                    # No scheduled/coalesced job output proof for either target original.
                    assert event.collection_origins == ()
                    assert event.witness_selection == sequence.WitnessSelection()
                    assert not event.deferred_hits and not event.deferred_targets

                successor_admission = canonical_sha256(
                    ["mixed-refresh-admission-v1", queued.generation, scalar]
                )
                assert successor_admission != admission
                with monkeypatch.context() as duplicate:
                    duplicate.setattr(mixed_cli, "uuid4", lambda: successor_id)
                    assert evaluate(clock_first) == "evaluated"
                assert evaluate(clock_first) == "idle"  # Fresh ID, same final Market cut.
                with psycopg.connect(writer) as c:
                    receipts = dict(
                        c.execute(
                            "SELECT request_hash,receipt FROM ops.workflow_refresh_admissions"
                        ).fetchall()
                    )
                    assert receipts.keys() == {admission, successor_admission}
                    assert receipts[admission] == receipt
                    assert receipts[successor_admission] == {
                        **receipt,
                        "decision": "cadence",
                        "job_id": None,
                    }
                    assert (
                        c.execute(
                            "SELECT last_slot,last_enqueued_at FROM ops.poll_slots "
                            "WHERE series_id='UST_10Y'"
                        ).fetchone()
                        == slot
                    )
                    assert c.execute(
                        "SELECT id::text,status,finished_at FROM ops.jobs"
                    ).fetchall() == [(job_id, "succeeded", finished_at)]
                    assert c.execute(
                        "SELECT count(*) FROM market.workflow_collection_results"
                    ).fetchone() == (0,)
                final_audits = []
                for row, truth in zip(finished[12:], ("FALSE", "TRUE"), strict=True):
                    checked = audit(clock_first, row[0])
                    assert checked and checked.source_quality_ok and not checked.execution_allowed
                    assert checked.nodes["scalar"].effective == truth
                    assert checked.nodes["relative"].effective == "FALSE"
                    assert checked.nodes["scalar"].input_refs == (
                        row[1]["scalars"][scalar]["observation_id"],
                    )
                    group_refs = {
                        pair["current"]["observation_id"]
                        for group in row[1]["groups"]
                        for pair in group["pairs"].values()
                    }
                    assert len(group_refs) == 2
                    assert group_refs <= set(checked.nodes["relative"].input_refs)
                    assert (checked.frame_hash, checked.result_hash) == row[2:]
                    final_audits.append(checked)
                with psycopg.connect(dry) as c:
                    assert refresh.pending(c, clock_first) is None and hits(c) == saved_hits
                    terminal_outcomes = set(outcomes(c))
                    assert terminal_outcomes == {
                        (fresh.generation, "applied", "one_followup_evaluation", 12),
                        (queued.generation, "applied", "one_followup_evaluation", 14),
                    }
                assert rows(clock_first) == finished and anchor(clock_first, 14) == later12
                assert witnesses() == originals and witnesses(queued) == recorded
                assert [audit(clock_first, row[0]) for row in committed[8:]] == verified

                # A fresh complete vector can legitimately create another generation.
                # This is not re-admission on either of the previous consumed inputs.
                def market_dispatch_state():
                    with psycopg.connect(writer) as c:
                        return (
                            c.execute(
                                "SELECT request_hash,receipt,created_at "
                                "FROM ops.workflow_refresh_admissions ORDER BY request_hash"
                            ).fetchall(),
                            c.execute(
                                "SELECT last_slot,last_enqueued_at FROM ops.poll_slots "
                                "WHERE series_id='UST_10Y'"
                            ).fetchone(),
                            c.execute(
                                "SELECT id::text,status,finished_at FROM ops.jobs"
                            ).fetchall(),
                            c.execute(
                                "SELECT count(*) FROM market.workflow_collection_results"
                            ).fetchone(),
                        )

                def observed_poll(label, *, run=clock_first, **kwargs):
                    if not txn_lifetimes:
                        return evaluate(run)
                    return measure_market_poll(
                        monkeypatch, reader, writer, lambda: evaluate(run), label, **kwargs
                    )

                dispatch_before = market_dispatch_state()
                assert dispatch_before[-1] == (0,)
                if txn_lifetimes:
                    with psycopg.connect(dry) as c:
                        assert refresh.pending(c, clock_first) is None
                assert all(
                    item.nodes["relative"].effective == "FALSE" for item in final_audits[-1].paths
                )
                quotes("106", "50.5", advance=pace)
                child_deadline = later12[0].state.control.children["due-child"].memory["short"]
                assert child_deadline.expires is not None and simulated < child_deadline.expires
                recross_id = UUID("00000000-0000-0000-0000-000000000107")
                request = f"mixed-event-{recross_id}"
                with monkeypatch.context() as recross:
                    recross.setattr(mixed_cli, "uuid4", lambda: recross_id)
                    assert observed_poll("ready_no_pending", tail=(12, 14)) == "evaluated"
                recross_rows = rows(clock_first)
                assert len(recross_rows) == 15 and recross_rows[:14] == finished
                req, raw, digest, result_hash = recross_rows[-1]
                assert req == request
                newest = sequence.Frame.model_validate(raw)
                assert newest.reason == "ready" and not newest.discontinuity
                assert newest.clock_ttl_proof is None and newest.witness_selection is None
                assert newest.refresh_generation is None and newest.pending_refresh is None
                assert newest.scalars == high.scalars
                group_refs = set()
                for old, new in zip(high.groups, newest.groups, strict=True):
                    assert old.group_checksum == new.group_checksum
                    assert old.policy.checksum() == new.policy.checksum()
                    assert old.pairs.keys() == new.pairs.keys()
                    for key, before in old.pairs.items():
                        after = new.pairs[key]
                        assert before.baseline == after.baseline
                        assert after.current.series_version == before.current.series_version + 1
                        assert after.current.source_event_at > before.current.source_event_at
                        assert after.current.observation_id != before.current.observation_id
                        group_refs.add(after.current.observation_id)
                assert len(group_refs) == 2

                result = audit(clock_first, request)
                assert result and result.ordinal == 15 and result.source_quality_ok
                assert not result.execution_allowed
                assert (result.frame_hash, result.result_hash) == (digest, result_hash)
                invocations = {item.path: item for item in result.paths}
                assert set(invocations) == {(), ("due-child",)}
                epoch = invocations[()].reset_epoch
                keys = set()
                for path, item in invocations.items():
                    signal = item.nodes["relative"]
                    assert signal.raw == signal.effective == "TRUE"
                    assert group_refs <= set(signal.input_refs)
                    keys.add(
                        canonical_sha256(
                            [
                                "mixed-refresh-hit-v1",
                                clock_first,
                                epoch,
                                (*path, "relative"),
                                signal.input_refs,
                            ]
                        )
                    )
                assert len(keys) == 2 and not keys & {key for _, key in saved_hits}
                with monkeypatch.context() as duplicate:
                    duplicate.setattr(mixed_cli, "uuid4", lambda: recross_id)
                    assert evaluate(clock_first) == "evaluated"
                # A different UUID at the same cut does not dispatch the pending generation.
                assert observed_poll("same_cut_idle", tail=(12, 15)) == "idle"
                with psycopg.connect(dry) as c:
                    gen = refresh.pending(c, clock_first)
                    assert gen and (gen.parent_ordinal, gen.frame_hash, gen.epoch) == (
                        15,
                        digest,
                        epoch,
                    )
                    assert gen.targets == (scalar,)
                    assert gen.generation == canonical_sha256(
                        ["mixed-refresh-v1", clock_first, epoch, digest, sorted(keys), [scalar]]
                    )
                    assert gen.generation not in {fresh.generation, queued.generation}
                    assert set(hits(c)) == set(saved_hits) | {(gen.generation, key) for key in keys}
                    assert set(outcomes(c)) == terminal_outcomes
                assert rows(clock_first) == recross_rows and anchor(clock_first, 15) == later12
                assert (
                    witnesses() == originals
                    and witnesses(queued) == recorded
                    and witnesses(gen) == []
                )
                assert market_dispatch_state() == dispatch_before
                assert [
                    audit(clock_first, row[0]) for row in finished[8:]
                ] == verified + final_audits

                # No new Market original is needed to complete the already pending
                # generation. A later valid cut is distinct from the same-cut retries.
                simulated += timedelta(milliseconds=10)
                assert newest.as_of < simulated < child_deadline.expires
                terminal_id = UUID("00000000-0000-0000-0000-000000000108")
                terminal_req = f"mixed-event-{terminal_id}"
                if txn_lifetimes:
                    with monkeypatch.context() as abort:
                        abort.setattr(mixed_cli, "uuid4", lambda: terminal_id)
                        assert (
                            observed_poll(
                                "cadence_rollback", tail=(12, 15), cadence=True, abort=True
                            )
                            is None
                        )
                    assert rows(clock_first) == recross_rows and anchor(clock_first, 16) == later12
                    assert market_dispatch_state() == dispatch_before and witnesses(gen) == []
                    with psycopg.connect(dry) as c:
                        assert refresh.pending(c, clock_first) == gen
                        assert set(hits(c)) == set(saved_hits) | {
                            (gen.generation, key) for key in keys
                        }
                        assert set(outcomes(c)) == terminal_outcomes

                with monkeypatch.context() as followup:
                    followup.setattr(mixed_cli, "uuid4", lambda: terminal_id)
                    assert (
                        observed_poll("cadence_commit", tail=(12, 15), cadence=True) == "evaluated"
                    )
                closed = rows(clock_first)
                assert len(closed) == 16 and closed[:15] == recross_rows
                req, raw, frame_hash, result_hash = closed[-1]
                assert req == terminal_req and raw["refresh_generation"] == gen.generation
                assert (
                    not {
                        "clock_ttl_proof",
                        "pending_refresh",
                        "witness_hash",
                        "witness_count",
                        "witness_selection",
                        "collection_origins",
                        "deferred_hits",
                        "deferred_targets",
                    }
                    & raw.keys()
                )
                final = sequence.Frame.model_validate(raw)
                assert final.ordinal == 16 and final.as_of == simulated
                assert final.reason == "ready" and not final.discontinuity
                assert final.scalars == newest.scalars
                assert tuple(g.pairs for g in final.groups) == tuple(g.pairs for g in newest.groups)
                terminal = audit(clock_first, terminal_req)
                assert terminal and terminal.ordinal == 16 and terminal.source_quality_ok
                assert not terminal.execution_allowed and not terminal.action_decisions
                assert (terminal.frame_hash, terminal.result_hash) == (frame_hash, result_hash)
                assert terminal.nodes["scalar"].input_refs == (
                    final.scalars[scalar].observation_id,
                )
                terminal_paths = {item.path: item for item in terminal.paths}
                assert terminal_paths.keys() == invocations.keys()
                for path, item in terminal_paths.items():
                    relative = item.nodes["relative"]
                    assert relative.raw == relative.effective == "FALSE"
                    assert relative.reason == "same_observation"
                    assert relative.input_refs == invocations[path].nodes["relative"].input_refs

                # Exact audit #16 replays from anchor12. Also load #16 as an
                # independent starting checkpoint through new role connections.
                sealed16 = anchor(clock_first, 16)
                assert sealed16 is not None
                saved, _ = sealed16
                assert (saved.ordinal, saved.previous_ordinal, saved.previous_hash) == (
                    16,
                    12,
                    later12[1],
                )
                assert (saved.frame_hash, saved.result_hash) == (frame_hash, result_hash)
                assert (saved.last_ready_ordinal, saved.last_ready_hash) == (16, frame_hash)
                chain = sequence.chain_start(later12[1])
                for ordinal, (_, _, part_hash, projection_hash) in enumerate(closed[12:], 13):
                    chain = group_sequence.chain_next(chain, ordinal, part_hash, projection_hash)
                assert saved.segment_hash == chain
                with psycopg.connect(dry) as c, psycopg.connect(reader) as market:
                    pinned, _ = store._run(c, OWNER, clock_first, digests[clock_first])
                    now = ingress.market_snapshot(market)
                    state, evidence, restored, ready = sequence.restore_anchor(
                        c, market, pinned, saved, auth, now
                    )
                    nodes, trace = sequence.recover_anchor_projection(
                        c, market, pinned, saved, state, auth, now
                    )
                assert restored == ready == final and 5 not in evidence
                assert (state.evaluation_seq, state.evaluation_at, state.reset_epoch) == (
                    16,
                    final.as_of,
                    gen.epoch,
                )
                assert trace[("due-child",)].state == state.children["due-child"]
                assert (
                    nodes == terminal.nodes
                    and path_audit.build(
                        graph,
                        {(child.workflow_id, child.workflow_version): child},
                        nodes,
                        trace,
                        state.reset_epoch,
                    )
                    == terminal.paths
                )

                dispatch_final = market_dispatch_state()
                gen_admission = canonical_sha256(
                    ["mixed-refresh-admission-v1", gen.generation, scalar]
                )
                assert len(dispatch_final[0]) == 3 and dispatch_final[1:] == dispatch_before[1:]
                assert [r for r in dispatch_final[0] if r[0] != gen_admission] == dispatch_before[0]
                (admitted,) = [r[1] for r in dispatch_final[0] if r[0] == gen_admission]
                assert admitted == {**receipt, "decision": "cadence", "job_id": None}
                with monkeypatch.context() as duplicate:
                    duplicate.setattr(mixed_cli, "uuid4", lambda: terminal_id)
                    assert evaluate(clock_first) == "evaluated"
                assert evaluate(clock_first) == "idle"
                assert rows(clock_first) == closed and market_dispatch_state() == dispatch_final
                assert (anchor(clock_first, 12), anchor(clock_first, 16)) == (later12, sealed16)
                assert (
                    witnesses() == originals
                    and witnesses(queued) == recorded
                    and witnesses(gen) == []
                )
                assert [audit(clock_first, row[0]) for row in closed[8:]] == (
                    verified + final_audits + [result, terminal]
                )
                with psycopg.connect(dry) as c:
                    assert refresh.pending(c, clock_first) is None
                    assert set(hits(c)) == set(saved_hits) | {(gen.generation, key) for key in keys}
                    assert set(outcomes(c)) == terminal_outcomes | {
                        (gen.generation, "applied", "one_followup_evaluation", 16)
                    }

                if recross_checkpoint:
                    # Derive two distinct cuts from the actual #16 state and
                    # persisted originals. The nested latch is due before either
                    # old quote has aged out, so this is not a simultaneous expiry.
                    pinned_workflows = {(child.workflow_id, child.workflow_version): child}
                    short = state.children["due-child"].memory["short"]
                    assert short.hits == 1 and short.expires is not None
                    group_cutoffs = [
                        p.current.source_event_at
                        + timedelta(seconds=min(group.policy.max_age_seconds, PRICE_TTL))
                        for group in final.groups
                        for p in group.pairs.values()
                    ]
                    assert len(group_cutoffs) == 2
                    assert final.as_of < short.expires < min(group_cutoffs)

                    def ready_candidate(parent_frame=final, pending=None):
                        with psycopg.connect(dry) as c, psycopg.connect(reader) as market:
                            pinned, _ = store._run(c, OWNER, clock_first, digests[clock_first])
                            assert mixed_readiness.clock_recent(c, clock_first, store.db_now(c))
                            assert refresh.pending(c, clock_first) == pending
                            now = ingress.market_snapshot(market)
                            current_body = sequence.normalized(parent_frame.policies, now)
                            _, group_definitions, deps = mixed.contracts(pinned, current_body)
                            captured = mixed.capture(market, pinned, clock_first, current_body, now)
                            candidate = sequence.capture_frame(
                                pinned,
                                clock_first,
                                "due-clock-candidate",
                                parent_frame.ordinal + 1,
                                current_body,
                                sequence.authority(market, pinned, current_body),
                                captured,
                                deps,
                                group_definitions,
                                now,
                            )
                            assert candidate.reason == "ready"
                            assert candidate.scalars == parent_frame.scalars
                            assert not sequence.continuity_gap(
                                parent_frame, candidate, deps, include_group_ttl=False
                            )
                            return candidate, captured.snapshots, deps

                    # One real complete +1 replacement at the child cutoff. The
                    # ordinary lane must not accept it even while old prices are fresh.
                    quotes("106", "50.5", advance=short.expires - simulated)
                    assert simulated == short.expires
                    exact, _, deps = ready_candidate()
                    assert not sequence.continuity_gap(final, exact, deps)
                    assert exact.authority_hash == final.authority_hash
                    for prior, current in zip(final.groups, exact.groups, strict=True):
                        assert prior.pairs.keys() == current.pairs.keys()
                        for key, old_pair in prior.pairs.items():
                            new_pair = current.pairs[key]
                            assert new_pair.baseline == old_pair.baseline
                            old_ref, new_ref = old_pair.current, new_pair.current
                            assert new_ref.series_version == old_ref.series_version + 1
                            assert new_ref.observation_id != old_ref.observation_id
                            assert new_ref.source_event_at > old_ref.source_event_at
                    assert not mixed_clock.needed(
                        graph,
                        state,
                        simulated - timedelta(milliseconds=1),
                        invalidate=False,
                        workflows=pinned_workflows,
                    )
                    assert mixed_clock.proven_latch_deadline(
                        graph, state, simulated, pinned_workflows
                    )
                    assert evaluate(clock_first) == "waiting_clock_poll"
                    assert rows(clock_first) == closed and market_dispatch_state() == dispatch_final

                    # The same unconsumed +1 replacement stays fresh at the
                    # first tested cut past both older Group freshness ceilings.
                    delayed = max(short.expires, *group_cutoffs) + timedelta(milliseconds=1)
                    long_latch = state.memory["latch"]
                    wait_since = state.memory["parent-wait"].since
                    wait_node = next(n for n in graph.nodes if n.node_id == "parent-wait")
                    assert long_latch.expires is not None and delayed < long_latch.expires
                    assert wait_since is None or delayed < wait_since + timedelta(
                        seconds=wait_node.config.seconds
                    )
                    simulated = delayed
                    candidate, snapshots, deps = ready_candidate()
                    assert tuple(g.pairs for g in exact.groups) == tuple(
                        g.pairs for g in candidate.groups
                    )
                    assert sequence.continuity_gap(final, candidate, deps)
                    assert sequence.quiet_mixed_group_replacement(
                        final, candidate, deps, snapshots, graph, pinned_workflows
                    )
                    assert mixed_clock.proven_latch_deadline(
                        graph, state, delayed, pinned_workflows
                    )
                    assert not sequence.ordinary_clock_ttl_predecessor(final)
                    # Pure shape control only: neither persisted frame nor
                    # generation is edited, and no fabricated proof is admitted.
                    assert sequence.ordinary_clock_ttl_predecessor(
                        final.model_copy(update={"refresh_generation": None})
                    )
                    assert evaluate(clock_first) == "waiting_clock_poll"
                    assert rows(clock_first) == closed and anchor(clock_first, 17) == sealed16
                    assert market_dispatch_state() == dispatch_final

                    next_clock = UUID("00000000-0000-0000-0000-000000000110")
                    with monkeypatch.context() as clock_id:
                        clock_id.setattr(mixed_cli, "uuid4", lambda: next_clock)
                        assert task(clock_first) == "clocked"
                    with_clock = rows(clock_first)
                    assert len(with_clock) == 17 and with_clock[:16] == closed
                    clock_req17, raw17, frame17, result17 = with_clock[-1]
                    assert clock_req17 == f"mixed-clock-{next_clock}"
                    assert raw17["reason"] == "clock" and raw17["invalidate"] is True
                    assert raw17["scalars"] == {} and raw17["groups"] == []
                    assert (
                        not {
                            "clock_ttl_proof",
                            "refresh_generation",
                            "pending_refresh",
                            "witness_hash",
                            "witness_count",
                            "witness_selection",
                            "collection_origins",
                        }
                        & raw17.keys()
                    )
                    audited_clock = audit(clock_first, clock_req17)
                    assert audited_clock and audited_clock.ordinal == 17
                    assert audited_clock.reason == "clock" and audited_clock.as_of == delayed
                    assert (
                        not audited_clock.source_quality_ok and not audited_clock.execution_allowed
                    )
                    assert (audited_clock.frame_hash, audited_clock.result_hash) == (
                        frame17,
                        result17,
                    )
                    assert all(
                        n.raw == n.effective == "UNKNOWN"
                        and n.reason == "mixed_clock_input_invalidated"
                        and not n.input_refs
                        for n in audited_clock.nodes.values()
                    )
                    assert task(clock_first) == evaluate(clock_first) == "idle"
                    assert rows(clock_first) == with_clock and anchor(clock_first, 17) == sealed16
                    assert anchor(clock_first, 12) == later12
                    assert [audit(clock_first, row[0]) for row in closed[8:]] == (
                        verified + final_audits + [result, terminal]
                    )
                    assert audit(clock_first, clock_req) == due_result
                    assert (
                        witnesses() == originals
                        and witnesses(queued) == recorded
                        and witnesses(gen) == []
                    )
                    assert market_dispatch_state() == dispatch_final
                    with psycopg.connect(dry) as c:
                        assert refresh.pending(c, clock_first) is None
                        assert set(hits(c)) == set(saved_hits) | {
                            (gen.generation, key) for key in keys
                        }
                        assert set(outcomes(c)) == terminal_outcomes | {
                            (gen.generation, "applied", "one_followup_evaluation", 16)
                        }

                    def market_versions():
                        with psycopg.connect(reader) as c:
                            return c.execute(
                                "SELECT series_id,version FROM market.series_versions "
                                "ORDER BY series_id"
                            ).fetchall()

                    heads_before = market_versions()
                    # No new quote (or Clock proof) is introduced. Only the
                    # Market cut moves; the unconsumed replacement is still fresh.
                    simulated += timedelta(milliseconds=10)
                    assert (
                        delayed
                        < simulated
                        < min(
                            pair.current.source_event_at
                            + timedelta(seconds=min(g.policy.max_age_seconds, PRICE_TTL))
                            for g in candidate.groups
                            for pair in g.pairs.values()
                        )
                    )
                    event18 = UUID("00000000-0000-0000-0000-000000000111")
                    with monkeypatch.context() as recovery_id:
                        recovery_id.setattr(mixed_cli, "uuid4", lambda: event18)
                        assert evaluate(clock_first) == "evaluated"
                    recovered_rows = rows(clock_first)
                    assert len(recovered_rows) == 18 and recovered_rows[:17] == with_clock
                    req18, raw18, frame_hash18, result_hash18 = recovered_rows[-1]
                    assert req18 == f"mixed-event-{event18}"
                    restored_frame = sequence.Frame.model_validate(raw18)
                    assert restored_frame.ordinal == 18 and restored_frame.as_of == simulated
                    assert restored_frame.reason == "ready" and not restored_frame.discontinuity
                    assert restored_frame.scalars == candidate.scalars
                    assert tuple(g.pairs for g in restored_frame.groups) == tuple(
                        g.pairs for g in candidate.groups
                    )
                    assert (
                        not {
                            "invalidate",
                            "clock_ttl_proof",
                            "refresh_generation",
                            "pending_refresh",
                            "witness_hash",
                            "witness_count",
                            "witness_selection",
                            "collection_origins",
                        }
                        & raw18.keys()
                    )

                    observed = audit(clock_first, req18)
                    assert (
                        observed and observed.source_quality_ok and not observed.execution_allowed
                    )
                    assert (observed.frame_hash, observed.result_hash) == (
                        frame_hash18,
                        result_hash18,
                    )
                    assert not observed.action_decisions
                    with psycopg.connect(dry) as c, psycopg.connect(reader) as market:
                        pinned, _ = store._run(c, OWNER, clock_first, digests[clock_first])
                        now = ingress.market_snapshot(market)
                        anchored, _, predecessor, _ = sequence.restore_anchor(
                            c, market, pinned, sealed16[0], auth, now
                        )
                        hard_frame = sequence.Frame.model_validate(raw17)
                        hard_state, hard_result = sequence.step(
                            market, pinned, anchored, hard_frame, now, previous=predecessor
                        )
                        assert (hard_result.frame_hash, hard_result.result_hash) == (
                            frame17,
                            result17,
                        )
                        assert hard_state.memory == {} and hard_state.children == {}
                        trace = {}
                        recovered, projection = sequence.step(
                            market,
                            pinned,
                            hard_state,
                            restored_frame,
                            now,
                            previous=hard_frame,
                            trace=trace,
                        )
                    assert (projection.frame_hash, projection.result_hash) == (
                        frame_hash18,
                        result_hash18,
                    )
                    assert (
                        recovered.evaluation_seq == 18
                        and recovered.reset_epoch == anchored.reset_epoch
                    )
                    assert not recovered.pending and not recovered.emitted
                    assert not recovered.action_activations and not recovered.refresh_attempted
                    child_state = trace[("due-child",)].state
                    assert child_state == recovered.children["due-child"]
                    assert child_state.run_id == anchored.children["due-child"].run_id
                    assert child_state.reset_epoch == anchored.children["due-child"].reset_epoch
                    assert child_state.evaluation_seq == 1
                    assert recovered.memory["latch"].hits == child_state.memory["short"].hits == 0
                    assert recovered.memory["latch"].expires is None
                    assert child_state.memory["short"].expires is None
                    assert recovered.memory["parent-wait"].since is None
                    new_refs = {
                        pair.current.observation_id
                        for group in candidate.groups
                        for pair in group.pairs.values()
                    }
                    previous_refs = {
                        pair.current.observation_id
                        for group in predecessor.groups
                        for pair in group.pairs.values()
                    }
                    assert len(new_refs) == len(previous_refs) == 2 and not new_refs & previous_refs
                    for node, memory in (
                        (observed.nodes["relative"], recovered.memory["relative"]),
                        (trace[("due-child",)].nodes["relative"], child_state.memory["relative"]),
                    ):
                        assert (
                            node.raw == node.effective == "UNKNOWN" and node.reason == "evaluated"
                        )
                        assert new_refs <= set(node.input_refs) and not previous_refs & set(
                            node.input_refs
                        )
                        assert memory.last_ref == canonical_sha256(node.input_refs)
                    assert observed.nodes["scalar"].effective == "TRUE"
                    assert all(
                        observed.nodes[node_id].effective == "UNKNOWN"
                        for node_id in ("latch", "parent-wait", "due-child")
                    )
                    assert observed.nodes["out"].effective != "TRUE"

                    with monkeypatch.context() as duplicate:
                        duplicate.setattr(mixed_cli, "uuid4", lambda: event18)
                        assert evaluate(clock_first) == "evaluated"
                    assert evaluate(clock_first) == "idle"
                    assert (
                        rows(clock_first) == recovered_rows and anchor(clock_first, 18) == sealed16
                    )
                    assert (
                        market_versions() == heads_before
                        and market_dispatch_state() == dispatch_final
                    )
                    assert (
                        witnesses() == originals
                        and witnesses(queued) == recorded
                        and witnesses(gen) == []
                    )
                    assert audit(clock_first, clock_req17) == audited_clock
                    assert [audit(clock_first, row[0]) for row in closed[8:]] == (
                        verified + final_audits + [result, terminal]
                    )
                    assert audit(clock_first, req18) == observed
                    with psycopg.connect(dry) as c:
                        assert refresh.pending(c, clock_first) is None
                        assert set(hits(c)) == set(saved_hits) | {
                            (gen.generation, key) for key in keys
                        }
                        assert set(outcomes(c)) == terminal_outcomes | {
                            (gen.generation, "applied", "one_followup_evaluation", 16)
                        }

                    # The recovered high sample only seeded memory. Re-arm with a
                    # real lower original, then cross on ANOTHER new complete cut.
                    def newly_committed_quote(nvda, prior, ordinal, req_no):
                        request_id = UUID(f"00000000-0000-0000-0000-{req_no:012}")
                        prior_freshness = min(
                            pair.current.source_event_at
                            + timedelta(seconds=min(g.policy.max_age_seconds, PRICE_TTL))
                            for g in prior.groups
                            for pair in g.pairs.values()
                        )
                        quotes(nvda, "50.5", advance=pace)
                        assert prior.as_of < simulated < prior_freshness
                        with monkeypatch.context() as capture_id:
                            capture_id.setattr(mixed_cli, "uuid4", lambda: request_id)
                            assert evaluate(clock_first) == "evaluated"
                        req, raw, digest, result_hash = rows(clock_first)[-1]
                        assert req == f"mixed-event-{request_id}"
                        cut = sequence.Frame.model_validate(raw)
                        assert cut.ordinal == ordinal and cut.as_of == simulated
                        assert cut.reason == "ready" and not cut.discontinuity
                        assert cut.scalars == prior.scalars
                        assert (
                            not {
                                "invalidate",
                                "clock_ttl_proof",
                                "refresh_generation",
                                "pending_refresh",
                                "witness_selection",
                                "collection_origins",
                            }
                            & raw.keys()
                        )
                        for before, after in zip(prior.groups, cut.groups, strict=True):
                            assert before.group_checksum == after.group_checksum
                            assert before.policy.checksum() == after.policy.checksum()
                            assert before.pairs.keys() == after.pairs.keys()
                            for instrument, pair in before.pairs.items():
                                fresh_pair = after.pairs[instrument]
                                assert fresh_pair.baseline == pair.baseline
                                assert (
                                    fresh_pair.current.series_version
                                    == pair.current.series_version + 1
                                )
                                assert (
                                    fresh_pair.current.observation_id != pair.current.observation_id
                                )
                                assert (
                                    fresh_pair.current.source_event_at
                                    > pair.current.source_event_at
                                )
                        result = audit(clock_first, req)
                        assert result and result.ordinal == ordinal and result.source_quality_ok
                        assert not result.execution_allowed and not result.action_decisions
                        assert (result.frame_hash, result.result_hash) == (digest, result_hash)
                        return request_id, cut, result

                    _, cut_low, low_read = newly_committed_quote("100", restored_frame, 19, 1119)
                    assert (
                        low_read.nodes["relative"].raw
                        == low_read.nodes["relative"].effective
                        == "FALSE"
                    )
                    low_paths = {item.path: item for item in low_read.paths}
                    assert low_paths[("due-child",)].nodes["relative"].effective == "FALSE"
                    assert all(
                        low_read.nodes[n].effective != "TRUE"
                        for n in ("latch", "parent-wait", "out")
                    )
                    with psycopg.connect(dry) as c:
                        assert refresh.pending(c, clock_first) is None
                        assert set(hits(c)) == set(saved_hits) | {
                            (gen.generation, key) for key in keys
                        }
                    assert (
                        rows(clock_first)[:18] == recovered_rows
                        and anchor(clock_first, 19) == sealed16
                    )
                    assert market_dispatch_state() == dispatch_final

                    high_id, crossing, high_read = newly_committed_quote("107", cut_low, 20, 1120)
                    all_rows = rows(clock_first)
                    assert len(all_rows) == 20 and all_rows[:18] == recovered_rows
                    assert all_rows[18][0] == low_read.request_id
                    rearm_refs = {
                        pair.current.observation_id
                        for g in crossing.groups
                        for pair in g.pairs.values()
                    }
                    assert len(rearm_refs) == 2
                    projected_paths = {item.path: item for item in high_read.paths}
                    assert set(projected_paths) == set(low_paths) == {(), ("due-child",)}
                    fresh_keys = set()
                    for node_path, invocation in projected_paths.items():
                        relative = invocation.nodes["relative"]
                        assert relative.raw == relative.effective == "TRUE"
                        assert rearm_refs <= set(relative.input_refs)
                        fresh_keys.add(
                            canonical_sha256(
                                [
                                    "mixed-refresh-hit-v1",
                                    clock_first,
                                    recovered.reset_epoch,
                                    (*node_path, "relative"),
                                    relative.input_refs,
                                ]
                            )
                        )
                    assert len(fresh_keys) == 2
                    sealed_keys = set(saved_hits) | {(gen.generation, key) for key in keys}
                    assert not fresh_keys & {key for _, key in sealed_keys}
                    with psycopg.connect(dry) as c:
                        queued4 = refresh.pending(c, clock_first)
                        assert queued4 and (
                            queued4.parent_ordinal,
                            queued4.frame_hash,
                            queued4.epoch,
                        ) == (
                            20,
                            high_read.frame_hash,
                            recovered.reset_epoch,
                        )
                        assert queued4.targets == (scalar,)
                        assert queued4.generation == canonical_sha256(
                            [
                                "mixed-refresh-v1",
                                clock_first,
                                recovered.reset_epoch,
                                high_read.frame_hash,
                                sorted(fresh_keys),
                                [scalar],
                            ]
                        )
                        assert queued4.generation not in {
                            fresh.generation,
                            queued.generation,
                            gen.generation,
                        }
                        assert set(hits(c)) == sealed_keys | {
                            (queued4.generation, key) for key in fresh_keys
                        }

                    seal20 = anchor(clock_first, 20)
                    assert seal20 is not None
                    saved20, _ = seal20
                    assert (saved20.ordinal, saved20.previous_ordinal, saved20.previous_hash) == (
                        20,
                        16,
                        sealed16[1],
                    )
                    assert (saved20.frame_hash, saved20.result_hash) == (
                        high_read.frame_hash,
                        high_read.result_hash,
                    )
                    assert (saved20.last_ready_ordinal, saved20.last_ready_hash) == (
                        20,
                        high_read.frame_hash,
                    )
                    rebuilt_chain = sequence.chain_start(sealed16[1])
                    for ordinal, (_, _, cut_hash, projection_hash) in enumerate(all_rows[16:], 17):
                        rebuilt_chain = group_sequence.chain_next(
                            rebuilt_chain, ordinal, cut_hash, projection_hash
                        )
                    assert saved20.segment_hash == rebuilt_chain
                    with psycopg.connect(dry) as c, psycopg.connect(reader) as market:
                        pinned, _ = store._run(c, OWNER, clock_first, digests[clock_first])
                        now = ingress.market_snapshot(market)
                        end_state, pooled, end_frame, last_ready = sequence.restore_anchor(
                            c, market, pinned, saved20, auth, now
                        )
                        end_nodes, invocations = sequence.recover_anchor_projection(
                            c, market, pinned, saved20, end_state, auth, now
                        )
                    assert end_frame == last_ready == crossing and not {5, 17} & pooled.keys()
                    assert end_nodes == high_read.nodes
                    assert (
                        path_audit.build(
                            graph, pinned_workflows, end_nodes, invocations, end_state.reset_epoch
                        )
                        == high_read.paths
                    )
                    latest_child = end_state.children["due-child"]
                    assert latest_child == invocations[("due-child",)].state
                    assert latest_child.run_id == child_state.run_id
                    assert latest_child.reset_epoch == child_state.reset_epoch
                    assert latest_child.evaluation_seq == child_state.evaluation_seq + 2 == 3
                    assert (
                        end_state.memory["latch"].hits == 1
                        and end_state.memory["latch"].expires is None
                    )
                    short_config = next(n.config for n in child.nodes if n.node_id == "short")
                    new_short = latest_child.memory["short"]
                    assert new_short.hits == 1 and new_short.expires == crossing.as_of + timedelta(
                        seconds=short_config.expires_seconds
                    )
                    assert end_state.memory["parent-wait"].since == crossing.as_of
                    assert high_read.nodes["out"].effective != "TRUE"
                    assert (
                        not end_state.pending
                        and not end_state.emitted
                        and not end_state.action_activations
                    )

                    with monkeypatch.context() as duplicate:
                        duplicate.setattr(mixed_cli, "uuid4", lambda: high_id)
                        assert evaluate(clock_first) == "evaluated"
                    assert evaluate(clock_first) == "idle"
                    assert rows(clock_first) == all_rows and anchor(clock_first, 20) == seal20
                    assert anchor(clock_first, 16) == sealed16
                    assert market_dispatch_state() == dispatch_final
                    assert witnesses() == originals and witnesses(queued) == recorded
                    assert witnesses(gen) == witnesses(queued4) == []

                    # Only the active replay observes the persisted Mode time.
                    # Worker admission timestamps and Market time stay separate.
                    original_replay, original_now = sequence.replay, store.db_now
                    exact_mode_reads = 0

                    def replay_at_deadline(mode, *args, **kwargs):
                        assert mode.info.dbname == "autoaxe_dry_run"

                        def exact_mode_now(c):
                            nonlocal exact_mode_reads
                            if c is not mode:
                                return original_now(c)
                            exact_mode_reads += 1
                            return queued4.deadline_at

                        with monkeypatch.context() as exact_clock:
                            exact_clock.setattr(store, "db_now", exact_mode_now)
                            return original_replay(mode, *args, **kwargs)

                    if scenario == "checkpoint_mode_deadline":
                        # Refresh only the existing Clock poll while Market is
                        # still sealed at #20. An idle poll cannot consume G4.
                        assert task(clock_first) == "idle"
                        assert rows(clock_first) == all_rows and witnesses(queued4) == []
                        quotes("107", "50.5", advance=pace)
                        complete, _, deps = ready_candidate(crossing, queued4)
                        expiry20 = latest_child.memory["short"].expires
                        assert expiry20 and crossing.as_of < complete.as_of < expiry20
                        assert not mixed_clock.needed(
                            graph,
                            end_state,
                            complete.as_of,
                            invalidate=False,
                            workflows=pinned_workflows,
                        )
                        assert not sequence.continuity_gap(crossing, complete, deps)
                        assert complete.scalars == crossing.scalars
                        before_refs, next_refs = map(sequence.versions, (crossing, complete))
                        for sid in before_refs.keys() - crossing.scalars.keys():
                            assert next_refs[sid][0] == before_refs[sid][0] + 1
                            assert next_refs[sid][1] > before_refs[sid][1]
                            assert next_refs[sid][2] != before_refs[sid][2]
                        assert {
                            complete.as_of - p.current.source_event_at
                            for g in crossing.groups
                            for p in g.pairs.values()
                        } == {timedelta(milliseconds=400)}
                        assert {
                            complete.as_of - p.current.source_event_at
                            for g in complete.groups
                            for p in g.pairs.values()
                        } == {timedelta(milliseconds=100)}
                        for prev_group, ready_group in zip(
                            crossing.groups, complete.groups, strict=True
                        ):
                            assert {key: p.baseline for key, p in prev_group.pairs.items()} == {
                                key: p.baseline for key, p in ready_group.pairs.items()
                            }
                        admitted_by_20 = terminal_outcomes | {
                            (gen.generation, "applied", "one_followup_evaluation", 16)
                        }
                        with psycopg.connect(dry) as c:
                            assert refresh.pending(c, clock_first) == queued4
                            assert store.db_now(c) < queued4.deadline_at
                            assert mixed_readiness.clock_recent(c, clock_first, queued4.deadline_at)
                            assert set(outcomes(c)) == admitted_by_20

                        at_deadline_id = UUID("00000000-0000-0000-0000-000000000114")
                        with monkeypatch.context() as cutoff:
                            cutoff.setattr(mixed_cli, "uuid4", lambda: at_deadline_id)
                            cutoff.setattr(sequence, "replay", replay_at_deadline)
                            assert evaluate(clock_first) == "evaluated"

                        after_deadline = rows(clock_first)
                        assert len(after_deadline) == 21 and after_deadline[:20] == all_rows
                        req, raw, digest, result_digest = after_deadline[-1]
                        assert req == f"mixed-event-{at_deadline_id}"
                        final21 = sequence.Frame.model_validate(raw)
                        assert final21.ordinal == 21 and final21.as_of == complete.as_of
                        assert final21.reason == "unknown"
                        assert final21.refresh_generation == queued4.generation
                        assert not final21.discontinuity
                        assert final21.scalars == {} and final21.groups == ()
                        assert (
                            not {
                                "invalidate",
                                "clock_ttl_proof",
                                "pending_refresh",
                                "witness_hash",
                                "witness_count",
                                "witness_selection",
                                "collection_origins",
                                "deferred_hits",
                                "deferred_targets",
                            }
                            & raw.keys()
                        )
                        deadline_read = audit(clock_first, req)
                        assert deadline_read and not deadline_read.source_quality_ok
                        assert (
                            not deadline_read.execution_allowed
                            and not deadline_read.action_decisions
                        )
                        assert (deadline_read.frame_hash, deadline_read.result_hash) == (
                            digest,
                            result_digest,
                        )
                        for n in ("relative", "scalar"):
                            assert deadline_read.nodes[n].effective == "UNKNOWN"
                            assert not deadline_read.nodes[n].input_refs

                        with psycopg.connect(dry) as c:
                            actual_admission, state = c.execute(
                                "SELECT checked_at,result FROM workflow.committed_mixed_polls "
                                "WHERE run_id=%s AND kind='event'",
                                (clock_first,),
                            ).fetchone()
                            assert queued4.created_at <= actual_admission < queued4.deadline_at
                            assert state == "evaluated"
                        with monkeypatch.context() as duplicate:
                            duplicate.setattr(mixed_cli, "uuid4", lambda: at_deadline_id)
                            assert evaluate(clock_first) == "evaluated"
                        assert evaluate(clock_first) == "idle"
                        assert (
                            rows(clock_first) == after_deadline
                            and anchor(clock_first, 21) == seal20
                        )
                        assert (
                            anchor(clock_first, 16) == sealed16
                            and anchor(clock_first, 12) == later12
                        )
                        assert [audit(clock_first, row[0]) for row in after_deadline[8:]] == (
                            verified
                            + final_audits
                            + [
                                result,
                                terminal,
                                audited_clock,
                                observed,
                                low_read,
                                high_read,
                                deadline_read,
                            ]
                        )
                        assert audit(clock_first, clock_req) == due_result
                        assert witnesses() == originals and witnesses(queued) == recorded
                        assert witnesses(gen) == witnesses(queued4) == []
                        assert market_dispatch_state() == dispatch_final
                        with psycopg.connect(dry) as c:
                            assert refresh.pending(c, clock_first) is None
                            assert set(hits(c)) == sealed_keys | {
                                (queued4.generation, key) for key in fresh_keys
                            }
                            assert set(outcomes(c)) == admitted_by_20 | {
                                (queued4.generation, "rejected", "deadline", 21)
                            }
                    else:
                        # Refresh real Clock recency at the same cut without
                        # allowing an ordinary poll to consume the generation.
                        if competing_cutoffs:
                            assert task(clock_first) == "idle"
                            assert rows(clock_first) == all_rows and witnesses(queued4) == []

                        def cut_poll(worker, request_id=None):
                            reads_before = exact_mode_reads
                            with monkeypatch.context() as cutoff:
                                if competing_cutoffs:
                                    cutoff.setattr(sequence, "replay", replay_at_deadline)
                                if request_id is not None:
                                    cutoff.setattr(mixed_cli, "uuid4", lambda: request_id)
                                status = worker(clock_first)
                            if competing_cutoffs:
                                assert exact_mode_reads > reads_before
                            return status

                        def real_poll(c, kind, status):
                            checked_at, result = c.execute(
                                "SELECT checked_at,result FROM workflow.committed_mixed_polls "
                                "WHERE run_id=%s AND kind=%s",
                                (clock_first, kind),
                            ).fetchone()
                            assert queued4.created_at <= checked_at < queued4.deadline_at
                            assert result == status

                        # The new pinned child expires before Group freshness.
                        expiry20 = latest_child.memory["short"].expires
                        assert expiry20 is not None and crossing.as_of < expiry20
                        assert expiry20 < min(
                            pair.current.source_event_at
                            + timedelta(seconds=min(g.policy.max_age_seconds, PRICE_TTL))
                            for g in crossing.groups
                            for pair in g.pairs.values()
                        )
                        assert not mixed_clock.needed(
                            graph,
                            end_state,
                            expiry20 - timedelta(milliseconds=1),
                            invalidate=False,
                            workflows=pinned_workflows,
                        )
                        assert mixed_clock.proven_latch_deadline(
                            graph, end_state, expiry20, pinned_workflows
                        )
                        quotes("107", "50.5", advance=expiry20 - simulated)
                        exact_input, _, deps = ready_candidate(crossing, queued4)
                        assert exact_input.as_of == simulated == expiry20
                        assert not sequence.continuity_gap(crossing, exact_input, deps)
                        old, advanced = map(sequence.versions, (crossing, exact_input))
                        for sid in old.keys() - crossing.scalars.keys():
                            assert advanced[sid][0] == old[sid][0] + 1
                            assert advanced[sid][1] > old[sid][1]
                            assert advanced[sid][2] != old[sid][2]
                        assert sequence.ordinary_clock_ttl_predecessor(crossing)
                        earlier_outcomes = terminal_outcomes | {
                            (gen.generation, "applied", "one_followup_evaluation", 16)
                        }
                        if competing_cutoffs:
                            assert exact_input.authority_hash == crossing.authority_hash
                            assert {
                                exact_input.as_of - p.current.source_event_at
                                for g in exact_input.groups
                                for p in g.pairs.values()
                            } == {timedelta(milliseconds=100)}
                            with psycopg.connect(dry) as c:
                                assert mixed_readiness.clock_recent(
                                    c, clock_first, queued4.deadline_at
                                )
                        assert cut_poll(evaluate) == "waiting_clock_poll"
                        assert rows(clock_first) == all_rows
                        if competing_cutoffs:
                            with psycopg.connect(dry) as c:
                                real_poll(c, "event", "waiting_clock_poll")
                                assert refresh.pending(c, clock_first) == queued4
                                assert set(outcomes(c)) == earlier_outcomes
                            assert market_dispatch_state() == dispatch_final

                        suffix = "115" if competing_cutoffs else "113"
                        clock_id21 = UUID(f"00000000-0000-0000-0000-000000000{suffix}")
                        assert cut_poll(task, clock_id21) == "clocked"
                        clocked = rows(clock_first)
                        assert len(clocked) == 21 and clocked[:20] == all_rows
                        clock_req21, clock_raw21, clock_hash21, clock_result21 = clocked[-1]
                        assert clock_req21 == f"mixed-clock-{clock_id21}"
                        frame21 = sequence.Frame.model_validate(clock_raw21)
                        assert frame21.ordinal == 21 and frame21.as_of == expiry20
                        assert (
                            frame21.reason == "clock" and not frame21.scalars and not frame21.groups
                        )
                        assert frame21.invalidate is None and frame21.clock_ttl_proof is None
                        assert frame21.pending_refresh is None
                        assert frame21.witness_hash is None and frame21.refresh_generation is None
                        assert cut_poll(evaluate) == "idle"
                        with psycopg.connect(dry) as c:
                            assert refresh.pending(c, clock_first) == queued4
                            assert store.db_now(c) < queued4.deadline_at
                            if competing_cutoffs:
                                real_poll(c, "clock", "clocked")
                                real_poll(c, "event", "idle")
                                assert set(outcomes(c)) == earlier_outcomes
                        assert witnesses(queued4) == []
                        if competing_cutoffs:
                            assert rows(clock_first) == clocked
                            assert market_dispatch_state() == dispatch_final

                        # The later ordinary cut sees a nonready Clock parent.
                        # Only the competing control now observes Mode expiry.
                        simulated += timedelta(milliseconds=10)
                        assert (
                            expiry20
                            < simulated
                            < min(
                                pair.current.source_event_at
                                + timedelta(seconds=min(g.policy.max_age_seconds, PRICE_TTL))
                                for g in crossing.groups
                                for pair in g.pairs.values()
                            )
                        )
                        if competing_cutoffs:
                            later_input, _, _ = ready_candidate(crossing, queued4)
                            assert later_input.as_of == simulated
                            assert sequence.original_vector(
                                later_input
                            ) == sequence.original_vector(exact_input)
                            assert not sequence.continuity_gap(crossing, later_input, deps)
                        end_id22 = UUID(f"00000000-0000-0000-0001-000000000{suffix}")
                        assert cut_poll(evaluate, end_id22) == "evaluated"
                        with psycopg.connect(dry) as c:
                            assert store.db_now(c) < queued4.deadline_at
                            assert refresh.pending(c, clock_first) is None
                            (last_outcome,) = set(outcomes(c)) - earlier_outcomes
                            assert last_outcome == (
                                queued4.generation,
                                "rejected",
                                "deadline" if competing_cutoffs else "clock_or_input_discontinuity",
                                22,
                            )
                            if competing_cutoffs:
                                real_poll(c, "event", "evaluated")

                        resolved = rows(clock_first)
                        assert len(resolved) == 22 and resolved[:21] == clocked
                        req22, raw22, hash22, result22 = resolved[-1]
                        assert req22 == f"mixed-event-{end_id22}"
                        assert raw22["refresh_generation"] == queued4.generation
                        assert sequence.Frame.model_validate(raw22).as_of == simulated
                        assert (
                            raw22["reason"] == "unknown"
                            and raw22["scalars"] == {}
                            and raw22["groups"] == []
                        )
                        assert (
                            not {
                                "pending_refresh",
                                "witness_hash",
                                "witness_count",
                                "witness_selection",
                                "clock_ttl_proof",
                                "invalidate",
                                "collection_origins",
                                "deferred_hits",
                                "deferred_targets",
                            }
                            & raw22.keys()
                        )
                        read21 = audit(clock_first, clock_req21)
                        read22 = audit(clock_first, req22)
                        assert read21 and read22
                        assert (read21.frame_hash, read21.result_hash) == (
                            clock_hash21,
                            clock_result21,
                        )
                        assert (read22.frame_hash, read22.result_hash) == (hash22, result22)
                        assert read21.ordinal == 21 and read22.ordinal == 22
                        assert read21.nodes["due-child"].reason == "mixed_clock_child_transition"
                        assert read21.nodes["parent-wait"].reason == "mixed_clock_wait_invalidated"
                        assert not read21.source_quality_ok and not read22.source_quality_ok
                        assert not read21.execution_allowed and not read22.execution_allowed
                        assert not read21.action_decisions and not read22.action_decisions
                        assert all(
                            not item.input_refs and item.effective != "TRUE"
                            for row in (read21, read22)
                            for item in row.nodes.values()
                        )
                        with psycopg.connect(dry) as c, psycopg.connect(reader) as market:
                            pinned, _ = store._run(c, OWNER, clock_first, digests[clock_first])
                            now = ingress.market_snapshot(market)
                            pre_cut, _, ready20, _ = sequence.restore_anchor(
                                c, market, pinned, saved20, auth, now
                            )
                            clock_state, clock_result = sequence.step(
                                market, pinned, pre_cut, frame21, now, previous=ready20
                            )
                        assert (clock_result.frame_hash, clock_result.result_hash) == (
                            clock_hash21,
                            clock_result21,
                        )
                        assert clock_state.reset_epoch == pre_cut.reset_epoch == queued4.epoch
                        assert clock_state.memory["latch"].hits == 1
                        cleared = clock_state.children["due-child"].memory["short"]
                        assert cleared.hits == 0 and cleared.expires is None
                        assert clock_state.memory["parent-wait"].since is None

                        with monkeypatch.context() as duplicate:
                            duplicate.setattr(mixed_cli, "uuid4", lambda: end_id22)
                            assert evaluate(clock_first) == "evaluated"
                        assert cut_poll(evaluate) == "idle"
                        assert rows(clock_first) == resolved and anchor(clock_first, 22) == seal20
                        assert (
                            anchor(clock_first, 16) == sealed16
                            and anchor(clock_first, 12) == later12
                        )
                        assert [audit(clock_first, row[0]) for row in resolved[8:]] == (
                            verified
                            + final_audits
                            + [
                                result,
                                terminal,
                                audited_clock,
                                observed,
                                low_read,
                                high_read,
                                read21,
                                read22,
                            ]
                        )
                        assert audit(clock_first, clock_req) == due_result
                        assert witnesses() == originals and witnesses(queued) == recorded
                        assert witnesses(gen) == witnesses(queued4) == []
                        assert market_dispatch_state() == dispatch_final
                        with psycopg.connect(dry) as c:
                            assert refresh.pending(c, clock_first) is None
                            assert set(hits(c)) == sealed_keys | {
                                (queued4.generation, key) for key in fresh_keys
                            }
                            assert set(outcomes(c)) == earlier_outcomes | {last_outcome}
                elif txn_lifetimes:
                    # Same pinned graph, worker roles and stored rolling cadence;
                    # do not reopen the closed checkpointed run to make it shallow.
                    shallow = "mixed-profile-shallow"
                    scoped.add(shallow)
                    seed_run(shallow)
                    simulated += timedelta(milliseconds=10)
                    assert task(shallow) == "clocked"
                    quotes("100", "50.5", advance=pace)
                    assert evaluate(shallow) == "evaluated"
                    thin_prefix = rows(shallow)
                    assert len(thin_prefix) == 3 and anchor(shallow, 3) is None
                    with psycopg.connect(dry) as c:
                        assert refresh.pending(c, shallow) is None

                    quotes("106", "50.5", advance=pace)
                    assert (
                        observed_poll(
                            "shallow_ready_no_pending", run=shallow, tail=(0, 3), anchors=()
                        )
                        == "evaluated"
                    )
                    thin_parent = rows(shallow)
                    first_seal = anchor(shallow, 4)
                    assert len(thin_parent) == 4 and thin_parent[:3] == thin_prefix
                    assert first_seal and first_seal[0].frame_hash == thin_parent[-1][2]
                    assert first_seal[0].ordinal == 4 and first_seal[0].previous_ordinal == 0
                    thin_ready = sequence.Frame.model_validate(thin_parent[-1][1])
                    thin_expiry = (
                        first_seal[0].state.control.children["due-child"].memory["short"].expires
                    )
                    assert thin_ready.reason == "ready" and thin_expiry is not None
                    with psycopg.connect(dry) as c:
                        thin_generation = refresh.pending(c, shallow)
                        assert thin_generation and (
                            thin_generation.parent_ordinal,
                            thin_generation.frame_hash,
                            thin_generation.targets,
                        ) == (4, first_seal[0].frame_hash, (scalar,))
                        assert mixed_readiness.clock_recent(c, shallow, store.db_now(c))
                        (thin_keys,) = c.execute(
                            "SELECT array_agg(trigger_key ORDER BY trigger_key) "
                            "FROM workflow.committed_mixed_refresh_hits "
                            "WHERE run_id=%s AND generation=%s",
                            (shallow, thin_generation.generation),
                        ).fetchone()
                        assert thin_keys and thin_generation.generation == canonical_sha256(
                            [
                                "mixed-refresh-v1",
                                shallow,
                                thin_generation.epoch,
                                thin_generation.frame_hash,
                                thin_keys,
                                [scalar],
                            ]
                        )
                        assert thin_generation.generation not in {
                            fresh.generation,
                            queued.generation,
                            gen.generation,
                        }
                    # Scoped replay at max #4 reads only anchors <=#3, so both
                    # measurements truly reconstruct the same unanchored prefix.
                    assert (
                        observed_poll("shallow_same_cut_idle", run=shallow, tail=(0, 4), anchors=())
                        == "idle"
                    )
                    assert rows(shallow) == thin_parent
                    assert market_dispatch_state() == dispatch_final

                    simulated += timedelta(milliseconds=10)
                    assert thin_ready.as_of < simulated < thin_expiry
                    thin_id = UUID("00000000-0000-0000-0000-000000000117")
                    with monkeypatch.context() as shallow_followup:
                        shallow_followup.setattr(mixed_cli, "uuid4", lambda: thin_id)
                        assert (
                            observed_poll(
                                "shallow_cadence_commit",
                                run=shallow,
                                tail=(0, 4),
                                anchors=(),
                                cadence=True,
                            )
                            == "evaluated"
                        )
                    thin_closed = rows(shallow)
                    assert len(thin_closed) == 5 and thin_closed[:4] == thin_parent
                    thin_req, thin_raw, thin_frame, thin_result = thin_closed[-1]
                    assert thin_req == f"mixed-event-{thin_id}"
                    thin_end = sequence.Frame.model_validate(thin_raw)
                    assert thin_end.reason == "ready" and not thin_end.discontinuity
                    assert thin_end.refresh_generation == thin_generation.generation
                    assert thin_end.witness_selection is None and not thin_end.collection_origins
                    assert sequence.original_vector(thin_end) == sequence.original_vector(
                        thin_ready
                    )
                    thin_read = audit(shallow, thin_req)
                    assert thin_read and thin_read.ordinal == 5 and thin_read.source_quality_ok
                    assert not thin_read.execution_allowed and not thin_read.action_decisions
                    assert (thin_read.frame_hash, thin_read.result_hash) == (
                        thin_frame,
                        thin_result,
                    )
                    thin_admission = canonical_sha256(
                        ["mixed-refresh-admission-v1", thin_generation.generation, scalar]
                    )
                    dispatched = market_dispatch_state()
                    assert dispatched[1:] == dispatch_final[1:]
                    assert [r for r in dispatched[0] if r[0] != thin_admission] == dispatch_final[0]
                    (thin_receipt,) = [r[1] for r in dispatched[0] if r[0] == thin_admission]
                    assert thin_receipt == admitted
                    with psycopg.connect(dry) as c:
                        assert refresh.pending(c, shallow) is None
                        assert c.execute(
                            "SELECT generation,status,reason,ordinal "
                            "FROM workflow.committed_mixed_refresh_outcomes WHERE run_id=%s",
                            (shallow,),
                        ).fetchall() == [
                            (thin_generation.generation, "applied", "one_followup_evaluation", 5)
                        ]
                    assert anchor(shallow, 5) == first_seal and rows(clock_first) == closed
                    assert anchor(clock_first, 16) == sealed16
                elif scenario == "checkpoint_seal":
                    # Independent authorized HTTP checks at #16.
                    def poll_rows():
                        with psycopg.connect(dry) as c:
                            return c.execute(
                                "SELECT kind,checked_at,result,continuity_since "
                                "FROM workflow.committed_mixed_polls WHERE run_id=%s ORDER BY kind",
                                (clock_first,),
                            ).fetchall()

                    original_polls = poll_rows()
                    assert_closed_mixed_http(
                        monkeypatch,
                        app=app,
                        dry=dry,
                        reader=reader,
                        admin=admin,
                        run=clock_first,
                        audits=(due_result, final_audits[-1], terminal),
                        final_generation=gen,
                    )
                    assert rows(clock_first) == closed and poll_rows() == original_polls
                    assert (anchor(clock_first, 12), anchor(clock_first, 16)) == (later12, sealed16)
                    assert (
                        witnesses() == originals
                        and witnesses(queued) == recorded
                        and witnesses(gen) == []
                    )
                    assert market_dispatch_state() == dispatch_final
                    with psycopg.connect(dry) as c:
                        assert refresh.pending(c, clock_first) is None
                        assert set(hits(c)) == set(saved_hits) | {
                            (gen.generation, key) for key in keys
                        }
                        assert set(outcomes(c)) == terminal_outcomes | {
                            (gen.generation, "applied", "one_followup_evaluation", 16)
                        }

        elif renewed:
            retry = UUID("00000000-0000-0000-0000-000000000103")
            req = f"mixed-event-{retry}"
            with psycopg.connect(dry) as c, psycopg.connect(reader) as market:
                c.execute("SET LOCAL statement_timeout='5s'")
                c.execute("SET LOCAL transaction_timeout='15s'")
                trial = sequence.replay(
                    c,
                    market,
                    OWNER,
                    clock_first,
                    digests[clock_first],
                    auth,
                    req,
                    automatic=True,
                    dispatch_context=lambda: mixed_cli.dispatch_connection(writer),
                    poll_scope=scope,
                    refresh_series=frozenset(POLL_SCOPES[scope]),
                )
                assert trial and trial.ordinal == 10 and trial.source_quality_ok
                assert refresh.pending(c, clock_first) is None
                c.rollback()
            with psycopg.connect(dry) as c:
                assert refresh.pending(c, clock_first) == fresh
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_mixed_refresh_outcomes"
                ).fetchone() == (0,)
            assert rows(clock_first) == parent and witnesses() == originals
            assert anchor(clock_first, 8) == later

            # Replay the identical request/snapshot through the actual CLI after rollback.
            with monkeypatch.context() as duplicate:
                duplicate.setattr(mixed_cli, "uuid4", lambda: retry)
                assert evaluate(clock_first) == "evaluated"
            committed = rows(clock_first)
            assert len(committed) == 10 and committed[:8] == parent
            _, mid, _, middle_hash = committed[8]
            assert mid["ordinal"] == 9 and mid["pending_refresh"] == fresh.generation
            assert mid["witness_hash"] == witness_hash and "clock_ttl_proof" not in mid
            assert [g["pairs"] for g in mid["groups"]] == [g["pairs"] for g in original["groups"]]
            assert committed[9][0] == req
            tail = committed[9][1]
            assert tail["ordinal"] == 10 and tail["witness_count"] == 1
            assert tail["refresh_generation"] == fresh.generation
            assert "clock_ttl_proof" not in tail and not tail.get("deferred_hits")
            # This exact read naturally recovers the old proof-bearing projection from anchor8
            # before validating the new witness and its ordinary follow-up.
            consumed = audit(clock_first, committed[8][0])
            final = audit(clock_first, req)
            assert consumed and consumed.result_hash == middle_hash
            assert consumed.nodes["relative"].effective == "FALSE"
            assert final == trial and (final.frame_hash, final.result_hash) == committed[9][2:]
            assert final.nodes["latch"].hits == 2 and not final.execution_allowed
            assert witnesses() == originals and anchor(clock_first, 8) == later
            simulated += timedelta(milliseconds=10)
            assert evaluate(clock_first) == "idle" and rows(clock_first) == committed
            with psycopg.connect(dry) as c:
                assert refresh.pending(c, clock_first) is None
                assert c.execute(
                    "SELECT generation,status,reason,ordinal "
                    "FROM workflow.committed_mixed_refresh_outcomes"
                ).fetchall() == [(fresh.generation, "applied", "one_followup_evaluation", 10)]

        with psycopg.connect(dry) as c:
            assert c.execute("SELECT count(*) FROM workflow.intents").fetchone() == (0,)
            assert c.execute(
                "SELECT count(*) FROM workflow.committed_mixed_action_attempts"
            ).fetchone() == (0,)
            assert c.execute(
                "SELECT count(*) FROM workflow.committed_mixed_refresh"
            ).fetchone() == (
                1
                + int(scenario == "due")
                + 2 * int(seals)
                + int(recross_checkpoint)
                + int(txn_lifetimes),
            )
        with psycopg.connect(writer) as c:
            assert c.execute("SELECT count(*) FROM ops.workflow_refresh_admissions").fetchone() == (
                int(renewed) + 2 * int(seals) + int(txn_lifetimes),
            )
            assert c.execute("SELECT count(*) FROM ops.jobs").fetchone() == (int(renewed),)


@pytest.mark.integration
def test_committed_mixed_capture_keeps_one_market_snapshot_across_mid_read_commit(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
    definition = definitions()[0]
    member = definition.members[0].instrument_id
    p = policy()
    graph = Graph.model_validate(
        {
            **graph_data(),
            "workflow_id": "mixed-snapshot-coherence",
            "risk": {},
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                node("scalar", "indicator", series_id="UST_10Y", unit="percent", threshold="4"),
                node(
                    "group",
                    "group_condition",
                    group_id=definition.group_id,
                    group_version=definition.version,
                    group_checksum=definition.checksum(),
                    policy_checksum=p.checksum(),
                    metric="GROUP_AVG_RETURN",
                    threshold="1",
                ),
                node("both", "logic", operator="AND"),
                node("out", "condition_result"),
            ],
            "edges": [edge("scalar", "both"), edge("group", "both"), edge("both", "out")],
        }
    )
    body = MixedPreviewInput(
        policies=(PinnedPolicy(group_id=definition.group_id, version=1, policy=p),)
    )
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(32), dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(db, role="runtime"):
            user = f"{db}_{role}"
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=user, password=passwords[user]
            )

        app, dry, reader = dsn("autoaxe_app"), dsn("autoaxe_dry_run"), dsn("autoaxe_market", "read")
        market_admin = psycopg.conninfo.make_conninfo(admin, dbname="autoaxe_market")
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            conn.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'strategy_editor',%s::jsonb)",
                (OWNER, SCOPES.replace("]", ',"indicators:read"]')),
            )
        with psycopg.connect(app) as conn:
            store.save_definition(conn, OWNER, definition, 0)
            store.save_definition(conn, OWNER, graph, 0)
        with psycopg.connect(market_admin) as conn:
            for source in (SOURCE, "yfinance"):
                set_permission(
                    conn,
                    source,
                    approved=True,
                    evidence="disposable-mixed-snapshot",
                    fetch=True,
                    storage=True,
                    trading=source == "yfinance",
                )

        def stage(conn, *items):
            originals = []
            conn.execute("SET LOCAL ROLE autoaxe_market_runtime")
            for item in items:
                oid, revision, added = ingest(conn, item)
                assert revision == 1 and added
                conn.execute(
                    "INSERT INTO ops.collector_health(series_id,status,reason,checked_at) "
                    "VALUES (%s,'healthy','fixture',%s) ON CONFLICT(series_id) "
                    "DO UPDATE SET status='healthy',checked_at=excluded.checked_at",
                    (item.series_id, NOW - timedelta(milliseconds=1)),
                )
                originals.append(oid)
            conn.execute("RESET ROLE")
            # Align only new, still uncommitted fixture rows to the synthetic
            # calendar. Runtime ingest and a single real commit stay in place.
            for item, oid in zip(items, originals, strict=True):
                stamp = item.available_at + timedelta(milliseconds=1)
                assert (
                    conn.execute(
                        "UPDATE market.observations SET ingested_at=%s WHERE observation_id=%s",
                        (stamp, oid),
                    ).rowcount
                    == 1
                )
                if item.series_id == "UST_10Y":
                    assert (
                        conn.execute(
                            "UPDATE ops.outbox SET envelope=envelope || "
                            "jsonb_build_object('occurred_at',%s::text,'committed_at',%s::text) "
                            "WHERE aggregate_id=%s AND envelope->'payload'->>'observation_id'=%s",
                            (stamp.isoformat(), stamp.isoformat(), item.series_id, oid),
                        ).rowcount
                        == 1
                    )
            return originals

        old_at, new_at = NOW - timedelta(seconds=2), NOW - timedelta(milliseconds=500)
        first_scalar = Candidate("UST_10Y", "s186-scalar-old", "4.2", old_at, old_at, old_at)
        next_scalar = Candidate("UST_10Y", "s186-scalar-new", "3.8", new_at, new_at, new_at)
        next_price = price("NVDA", "103", new_at, delay=1)
        with psycopg.connect(market_admin) as conn:
            base_id, old_quote, old_scalar = stage(
                conn,
                price("NVDA", "100", REFERENCE - timedelta(seconds=2)),
                price("NVDA", "99", old_at),
                first_scalar,
            )
        run_id = "mixed-snapshot-run"
        route = ROOT + f"/dry-runs/{run_id}/mixed-sequence"
        orig_market_snapshot = ingress.market_snapshot
        simulated = NOW

        def snapshot(conn):
            orig_market_snapshot(conn)  # Production read role, isolation and deadlines.
            return simulated

        def latest(conn):
            return dict(
                conn.execute(
                    "SELECT series_id,observation_id::text FROM market.latest_observations "
                    "WHERE series_id IN ('UST_10Y','NVDA_REGULAR_PRICE')"
                ).fetchall()
            )

        def mode_ledger():
            with psycopg.connect(dry) as conn:
                return (
                    conn.execute(
                        "SELECT definition,state,evaluation_seq FROM workflow.runs WHERE run_id=%s",
                        (run_id,),
                    ).fetchall(),
                    conn.execute(
                        "SELECT ordinal,request_id,as_of,frame,frame_hash,result_hash "
                        "FROM workflow.committed_mixed_history WHERE run_id=%s ORDER BY ordinal",
                        (run_id,),
                    ).fetchall(),
                    conn.execute(
                        "SELECT (SELECT count(*) FROM workflow.evaluations),"
                        "(SELECT count(*) FROM workflow.intents),"
                        "(SELECT count(*) FROM workflow.committed_mixed_workers),"
                        "(SELECT count(*) FROM workflow.committed_mixed_refresh),"
                        "(SELECT count(*) FROM workflow.committed_mixed_action_attempts),"
                        "(SELECT count(*) FROM workflow.stop_audit)"
                    ).fetchone(),
                )

        monkeypatch.setattr(ingress, "market_snapshot", snapshot)
        with lifecycle_owner(monkeypatch, app=app, dry=dry, reader=reader) as owner:
            started = owner.post(
                ROOT + "/dry-runs",
                json={
                    "run_id": run_id,
                    "workflow_id": graph.workflow_id,
                    "workflow_version": 1,
                    "approval_hash": graph.approval_hash(),
                },
            )
            assert started.status_code == 200 and started.json()["evaluation_seq"] == 0
            initial = mode_ledger()
            with psycopg.connect(market_admin) as writer:
                new_scalar, new_quote = stage(writer, next_scalar, next_price)
                xid = writer.execute("SELECT pg_current_xact_id()::text").fetchone()[0]
                old_heads = {"UST_10Y": old_scalar, "NVDA_REGULAR_PRICE": old_quote}
                new_heads = {"UST_10Y": new_scalar, "NVDA_REGULAR_PRICE": new_quote}
                with psycopg.connect(reader) as independent:
                    assert latest(independent) == old_heads  # Still uncommitted.
                assert next_scalar.available_at + timedelta(milliseconds=1) < NOW
                assert next_price.source_event_at < NOW < next_price.available_at
                read_scalar = mixed.read_scalar
                preview_at = mixed.price.preview_at
                trace = []
                primary = None
                first_cut = None

                def transaction(conn):
                    row = conn.execute(
                        "SELECT pg_backend_pid(),pg_current_snapshot()::text,"
                        "pg_visible_in_snapshot(%s::xid8,pg_current_snapshot()),"
                        "current_setting('transaction_isolation'),"
                        "current_setting('transaction_read_only'),current_user",
                        (xid,),
                    ).fetchone()
                    assert row[3:] == ("repeatable read", "on", "autoaxe_market_read")
                    return row[:3]

                def between_scalar_and_group(conn, sid, unit, ttl, now):
                    nonlocal primary, first_cut
                    observation, evidence = read_scalar(conn, sid, unit, ttl, now)
                    if primary is None:
                        primary = conn
                        assert now == NOW and evidence["reason"] == "ready"
                        assert observation and observation.observation_id == old_scalar
                        first_cut = transaction(conn)
                        assert first_cut[2] is False and latest(conn) == old_heads
                        trace.append("old scalar")
                        assert writer.info.transaction_status == TransactionStatus.INTRANS
                        writer.commit()
                        trace.append("both originals committed")

                        with psycopg.connect(reader) as fresh:
                            orig_market_snapshot(fresh)
                            new_cut = transaction(fresh)
                            assert new_cut[0] != first_cut[0] and new_cut[2] is True
                            assert latest(fresh) == new_heads
                            visible = fresh.execute(
                                "SELECT observation_id::text,xmin::text "
                                "FROM market.observations WHERE observation_id=ANY(%s::uuid[])",
                                ([new_scalar, new_quote],),
                            ).fetchall()
                            assert dict(visible) == {new_scalar: xid, new_quote: xid}
                            independent = mixed.capture(fresh, imported, run_id, body, now)
                            assert independent.scalar_status == {"UST_10Y": "ready"}
                            assert [o.observation_id for o in independent.observations] == [
                                new_scalar
                            ]
                            assert independent.group_status == [
                                {
                                    "group_id": definition.group_id,
                                    "version": "1",
                                    "status": "incomplete_group",
                                }
                            ]
                            assert not independent.snapshots
                            assert preview_at(fresh, definition, REFERENCE, now).excluded == {
                                member: "missing_or_unverified_price_pair",
                            }
                        trace.append("fresh reader sees new heads")
                        assert transaction(conn) == first_cut and latest(conn) == old_heads
                    return observation, evidence

                def group_in_original_cut(conn, group, reference_at, now):
                    result = preview_at(conn, group, reference_at, now)
                    if conn is primary:
                        assert transaction(conn) == first_cut
                        pair = result.pairs[member]
                        assert (pair.current.observation_id, pair.baseline.observation_id) == (
                            old_quote,
                            base_id,
                        )
                        trace.append("old group")
                    return result

                with psycopg.connect(app) as control, psycopg.connect(dry) as mode:
                    digest = store.check_import(control, OWNER, run_id)
                    imported, _ = store._run(mode, OWNER, run_id, digest)
                    assert imported.graph == graph and imported.groups == (definition,)
                with monkeypatch.context() as boundary:
                    boundary.setattr(mixed, "read_scalar", between_scalar_and_group)
                    boundary.setattr(mixed.price, "preview_at", group_in_original_cut)
                    response = owner.post(
                        route + "/before-successor", json=body.model_dump(mode="json")
                    )
                    assert response.status_code == 200, response.json()
                    old_result = response.json()
                assert trace == [
                    "old scalar",
                    "both originals committed",
                    "fresh reader sees new heads",
                    "old group",
                ]
            first = mode_ledger()
            simulated += timedelta(seconds=1)
            response = owner.post(route + "/after-successor", json=body.model_dump(mode="json"))
            assert response.status_code == 200, response.json()
            new_result = response.json()
            final = mode_ledger()
            assert initial[0] == first[0] == final[0] and final[2] == initial[2] == (0,) * 6
            assert len(final[1]) == 2 and final[1][:1] == first[1]
            for row, old_new, result in zip(
                final[1],
                ((old_scalar, old_quote), (new_scalar, new_quote)),
                (old_result, new_result),
                strict=True,
            ):
                ordinal, request_id, at, raw, frame_hash, result_hash = row
                frame = sequence.Frame.model_validate(raw)
                assert (frame.ordinal, frame.as_of, frame.approval_hash) == (
                    ordinal,
                    at,
                    graph.approval_hash(),
                )
                assert (frame_hash, result_hash) == (result["frame_hash"], result["result_hash"])
                assert frame_hash == canonical_sha256(frame.model_dump(mode="json"))
                assert result["reason"] == frame.reason == "ready"
                assert result["source_quality_ok"] and result["execution_allowed"] is False
                scalar_ref = frame.scalars["UST_10Y"]
                [group_frame] = frame.groups
                pair = group_frame.pairs[member]
                assert (scalar_ref.observation_id, pair.current.observation_id) == old_new
                assert pair.baseline.observation_id == base_id
                assert (scalar_ref.series_version, pair.current.series_version) == (
                    ordinal,
                    ordinal + 1,
                )
                assert all(n["value"] is None for n in result["nodes"].values())
                assert result["nodes"]["scalar"]["effective"] == (
                    "TRUE" if ordinal == 1 else "FALSE"
                )
                assert result["nodes"]["group"]["effective"] == (
                    "FALSE" if ordinal == 1 else "TRUE"
                )
                assert result["nodes"]["out"]["effective"] == "FALSE"
                assert set(result["nodes"]["out"]["input_refs"]) == {*old_new, base_id}
                with psycopg.connect(reader) as evidence:
                    event = evidence.execute(
                        "SELECT event_id::text,envelope FROM market.workflow_observation_events "
                        "WHERE series_id='UST_10Y' AND series_version=%s",
                        (ordinal,),
                    ).fetchone()
                    assert (scalar_ref.event_id, scalar_ref.envelope_hash) == (
                        event[0],
                        canonical_sha256(
                            ingress.ObservationEvent.model_validate(event[1]).model_dump(
                                mode="json"
                            )
                        ),
                    )
                    assert evidence.execute(
                        "SELECT payload_hash FROM market.source_events WHERE observation_id=%s",
                        (scalar_ref.observation_id,),
                    ).fetchone() == (scalar_ref.payload_hash,)
                exact = owner.get(route + "/" + request_id)
                assert exact.status_code == 200 and exact.json() == result
            retry = owner.post(route + "/before-successor", json=body.model_dump(mode="json"))
            assert retry.status_code == 200 and retry.json() == old_result
            assert mode_ledger() == final
            with psycopg.connect(reader) as conn:
                assert latest(conn) == new_heads
                assert conn.execute(
                    "SELECT (SELECT count(*) FROM ops.jobs),"
                    "(SELECT count(*) FROM ops.workflow_refresh_admissions)"
                ).fetchone() == (0, 0)


@pytest.mark.integration
def test_mixed_display_only_latest_never_reuses_allowed_original_and_recovers(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
    definition = definitions()[0]
    member = definition.members[0].instrument_id
    p = policy()
    graph = Graph.model_validate(
        {
            **graph_data(),
            "workflow_id": "mixed-source-eligibility",
            "risk": {},
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                node("scalar", "indicator", series_id="UST_10Y", unit="percent", threshold="4"),
                node(
                    "group",
                    "group_condition",
                    group_id=definition.group_id,
                    group_version=definition.version,
                    group_checksum=definition.checksum(),
                    policy_checksum=p.checksum(),
                    metric="GROUP_AVG_RETURN",
                    threshold="1",
                ),
                node("both", "logic", operator="AND"),
                node("out", "condition_result"),
            ],
            "edges": [edge("scalar", "both"), edge("group", "both"), edge("both", "out")],
        }
    )
    request_body = MixedPreviewInput(
        policies=(PinnedPolicy(group_id=definition.group_id, version=1, policy=p),)
    ).model_dump(mode="json")
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(32), dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(db, role="runtime"):
            user = f"{db}_{role}"
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=user, password=passwords[user]
            )

        app, dry, reader = dsn("autoaxe_app"), dsn("autoaxe_dry_run"), dsn("autoaxe_market", "read")
        market_admin = psycopg.conninfo.make_conninfo(admin, dbname="autoaxe_market")
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            conn.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'strategy_editor',%s::jsonb)",
                (OWNER, SCOPES.replace("]", ',"indicators:read"]')),
            )
        with psycopg.connect(app) as conn:
            store.save_definition(conn, OWNER, definition, 0)
            store.save_definition(conn, OWNER, graph, 0)
        with psycopg.connect(market_admin) as conn:
            for source in (SOURCE, "yfinance"):
                set_permission(
                    conn,
                    source,
                    approved=True,
                    evidence="disposable-mixed-source-eligibility",
                    fetch=True,
                    storage=True,
                    trading=source == "yfinance",
                )

        simulated = NOW
        actual_snapshot, actual_emit_clock = ingress.market_snapshot, market_store.event_clock

        def market_cut(conn):
            actual_snapshot(conn)  # Real reader role and REPEATABLE READ unchanged.
            return simulated

        def seed(item):
            stamp = item.available_at + timedelta(milliseconds=1)

            def outbox_fixture_time(conn):
                db, _ = actual_emit_clock(conn)
                assert db == "autoaxe_market"
                return db, stamp

            with psycopg.connect(market_admin) as conn:
                conn.execute("SET LOCAL ROLE autoaxe_market_runtime")
                with monkeypatch.context() as local:
                    # Before INSERT/Publisher digest, never rewrite a published envelope.
                    local.setattr(market_store, "event_clock", outbox_fixture_time)
                    oid, revision, created = ingest(conn, item)
                assert created
                conn.execute(
                    "INSERT INTO ops.collector_health(series_id,status,reason,checked_at) "
                    "VALUES (%s,'healthy','fixture',%s) ON CONFLICT(series_id) "
                    "DO UPDATE SET status='healthy',checked_at=excluded.checked_at",
                    (item.series_id, simulated),
                )
                conn.execute("RESET ROLE")
                assert (
                    conn.execute(
                        "UPDATE market.observations SET ingested_at=%s WHERE observation_id=%s",
                        (stamp, oid),
                    ).rowcount
                    == 1
                )
            return oid, revision

        def grants():
            with psycopg.connect(market_admin) as conn:
                return (
                    conn.execute(
                        "SELECT to_jsonb(r) FROM catalog.source_registry r "
                        "WHERE source_id IN (%s,'yfinance') ORDER BY source_id",
                        (SOURCE,),
                    ).fetchall(),
                    conn.execute(
                        "SELECT * FROM catalog.permission_versions "
                        "WHERE source_id IN (%s,'yfinance') ORDER BY source_id,permission_version",
                        (SOURCE,),
                    ).fetchall(),
                )

        original_grants = grants()
        baseline, _ = seed(price("NVDA", "100", REFERENCE - timedelta(seconds=2)))
        current, _ = seed(price("NVDA", "103", NOW - timedelta(milliseconds=500)))
        start_at = NOW - timedelta(milliseconds=500)
        denied_at = NOW + timedelta(milliseconds=750)
        restored_at = NOW + timedelta(milliseconds=1750)
        cases = (
            Candidate(
                "UST_10Y",
                "s188-original",
                "4.2",
                start_at,
                start_at,
                start_at,
                metadata={"automated_trading_allowed": True},
            ),
            Candidate(
                "UST_10Y",
                "s188-original",
                "4.2",
                start_at,
                denied_at,
                denied_at,
                metadata={"automated_trading_allowed": False},
            ),
            Candidate(
                "UST_10Y",
                "s188-recovery",
                "4.2",
                restored_at,
                restored_at,
                restored_at,
                metadata={"automated_trading_allowed": True},
            ),
        )
        run = "mixed-source-eligibility-run"
        route = ROOT + f"/dry-runs/{run}"

        def state():
            with psycopg.connect(dry) as conn:
                return (
                    conn.execute(
                        "SELECT definition,state,evaluation_seq FROM workflow.runs WHERE run_id=%s",
                        (run,),
                    ).fetchall(),
                    conn.execute(
                        "SELECT ordinal,request_id,as_of,frame,frame_hash,result_hash "
                        "FROM workflow.committed_mixed_history WHERE run_id=%s ORDER BY ordinal",
                        (run,),
                    ).fetchall(),
                    conn.execute(
                        "SELECT (SELECT count(*) FROM workflow.evaluations),"
                        "(SELECT count(*) FROM workflow.intents),"
                        "(SELECT count(*) FROM workflow.committed_mixed_workers),"
                        "(SELECT count(*) FROM workflow.committed_mixed_refresh),"
                        "(SELECT count(*) FROM workflow.committed_mixed_action_attempts),"
                        "(SELECT count(*) FROM workflow.stop_audit)"
                    ).fetchone(),
                )

        monkeypatch.setattr(ingress, "market_snapshot", market_cut)
        with lifecycle_owner(monkeypatch, app=app, dry=dry, reader=reader) as owner:
            started = owner.post(
                ROOT + "/dry-runs",
                json={
                    "run_id": run,
                    "workflow_id": graph.workflow_id,
                    "workflow_version": 1,
                    "approval_hash": graph.approval_hash(),
                },
            )
            assert started.status_code == 200 and started.json()["evaluation_seq"] == 0
            initial = state()
            originals, verified, hashes = [], [], []
            for index, candidate in enumerate(cases, 1):
                simulated = NOW + timedelta(seconds=index - 1)
                denied = index == 2
                oid, revision = seed(candidate)
                originals.append(oid)
                assert revision == (2 if denied else 1)
                with psycopg.connect(reader) as market:
                    assert market.execute(
                        "SELECT o.observation_id::text,o.value::text,o.quality,o.metadata,"
                        "o.series_version,h.status,o.source_event_at,o.available_at,o.ingested_at "
                        "FROM market.latest_observations l "
                        "JOIN market.observations o USING(partition_at,observation_id) "
                        "JOIN ops.collector_health h ON h.series_id=l.series_id "
                        "WHERE l.series_id='UST_10Y'"
                    ).fetchone() == (
                        oid,
                        "4.2",
                        "valid",
                        candidate.metadata,
                        index,
                        "healthy",
                        candidate.source_event_at,
                        candidate.available_at,
                        candidate.available_at + timedelta(milliseconds=1),
                    )
                    assert candidate.source_event_at <= candidate.available_at < simulated
                    assert simulated - candidate.source_event_at < timedelta(seconds=3)
                    event_id, recorded, visible, envelope = market.execute(
                        "SELECT event_id::text,envelope_hash,observed_hash,envelope "
                        "FROM market.publisher_journal_events "
                        "WHERE series_id='UST_10Y' AND series_version=%s",
                        (index,),
                    ).fetchone()
                    assert recorded == visible and envelope["payload"]["observation_id"] == oid
                    [expected_hash] = market.execute(
                        "SELECT payload_hash FROM market.source_events WHERE observation_id=%s",
                        (oid,),
                    ).fetchone()
                    assert expected_hash == canonical_sha256(
                        {
                            "value": candidate.value,
                            "source_event_at": utc_string(candidate.source_event_at),
                            "quality": "valid",
                            "metadata": candidate.metadata,
                            "mapping_version": candidate.mapping_version,
                        }
                    )
                    hashes.append(expected_hash)
                    expected_envelope = canonical_sha256(
                        ingress.ObservationEvent.model_validate(envelope).model_dump(mode="json")
                    )
                before = state()
                preview = owner.post(route + "/mixed-market-preview", json=request_body)
                assert preview.status_code == 200 and preview.headers["Cache-Control"] == "no-store"
                result = preview.json()
                assert result["execution_allowed"] is False
                assert result["source_quality_ok"] is (not denied)
                assert result["scalar_status"] == {
                    "UST_10Y": "observation_quality_unverified" if denied else "ready",
                }
                assert result["group_status"] == [
                    {
                        "group_id": definition.group_id,
                        "version": "1",
                        "status": "ready",
                    }
                ]
                if denied:
                    assert all(
                        (n["effective"], n["reason"], n["input_refs"])
                        == ("UNKNOWN", "mixed_snapshot_incomplete", [])
                        for n in result["nodes"].values()
                    )
                else:
                    assert result["nodes"]["group"]["effective"] == "TRUE"
                    assert set(result["nodes"]["group"]["input_refs"]) == {baseline, current}
                    assert result["nodes"]["scalar"]["effective"] == "TRUE"
                    assert result["nodes"]["scalar"]["input_refs"] == [oid]
                    assert result["nodes"]["out"]["effective"] == "TRUE"
                assert all(n["value"] is None for n in result["nodes"].values())
                assert state() == before

                path = f"{route}/mixed-sequence/eligibility-{index}"
                appended = owner.post(path, json=request_body)
                assert appended.status_code == 200, appended.json()
                projection = appended.json()
                assert projection["ordinal"] == index and projection["reason"] == (
                    "unknown" if denied else "ready"
                )
                assert projection["source_quality_ok"] is (not denied)
                assert projection["execution_allowed"] is False and not projection.get(
                    "action_decisions"
                )
                committed = state()
                assert len(committed[1]) == index and committed[1][:-1] == before[1]
                ordinal, request_id, cut, raw, frame_hash, result_hash = committed[1][-1]
                frame = sequence.Frame.model_validate(raw)
                assert (ordinal, request_id, cut, frame.approval_hash) == (
                    index,
                    f"eligibility-{index}",
                    simulated,
                    graph.approval_hash(),
                )
                assert (frame_hash, result_hash) == (
                    canonical_sha256(frame.model_dump(mode="json")),
                    projection["result_hash"],
                )
                assert frame_hash == projection["frame_hash"]
                assert frame.discontinuity is (index == 3)
                if denied:
                    assert not frame.scalars and not frame.groups
                    assert projection["nodes"] == result["nodes"]
                    old = owner.get(verified[0][0])
                    assert old.status_code == 200 and old.json() == verified[0][1]
                else:
                    ref = frame.scalars["UST_10Y"]
                    assert (ref.observation_id, ref.series_version, ref.revision) == (oid, index, 1)
                    assert (ref.event_id, ref.envelope_hash, ref.payload_hash) == (
                        event_id,
                        expected_envelope,
                        expected_hash,
                    )
                    [group_frame] = frame.groups
                    pair = group_frame.pairs[member]
                    assert (pair.current.observation_id, pair.baseline.observation_id) == (
                        current,
                        baseline,
                    )
                    assert projection["nodes"]["out"]["effective"] == "TRUE"
                    assert set(projection["nodes"]["out"]["input_refs"]) == {oid, current, baseline}
                assert all(n["value"] is None for n in projection["nodes"].values())
                verified.append((path, projection))

            assert len(set(originals)) == len(set(hashes)) == 3
            final = state()
            assert final[0] == initial[0] and final[2] == initial[2] == (0,) * 6
            for path, original in verified:
                replay = owner.get(path)
                assert replay.status_code == 200 and replay.headers["Cache-Control"] == "no-store"
                assert replay.json() == original
            path, rejected = verified[1]
            retry = owner.post(path, json=request_body)
            assert retry.status_code == 200 and retry.json() == rejected
            assert state() == final and grants() == original_grants
            with psycopg.connect(reader) as market:
                assert market.execute(
                    "SELECT (SELECT count(*) FROM ops.jobs),"
                    "(SELECT count(*) FROM ops.workflow_refresh_admissions)"
                ).fetchone() == (0, 0)


@pytest.mark.integration
def test_mixed_pending_refresh_rejects_expired_stop_speed_prior_pg17(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
    definition = definitions()[0]
    p = policy()
    member = definition.members[0].instrument_id
    body = MixedPreviewInput(
        policies=(PinnedPolicy(group_id=definition.group_id, version=1, policy=p),)
    )

    def graph_for(key, metric):
        return Graph.model_validate(
            {
                **graph_data(),
                "workflow_id": f"s203-{key}-stop",
                "execution_policy": "repeat_per_activation",
                "reset_policy": {"calendar_version": XNYS_VERSION},
                "risk": {
                    "instrument_ids": [member],
                    "max_quantity": "2",
                    "max_notional_usd": "1000",
                    "max_intents": 2,
                    "refresh_timeout_seconds": 60,
                },
                "nodes": [
                    node(
                        "signal", "indicator", series_id="UST_10Y", unit="percent", threshold="4.5"
                    ),
                    node(
                        "halt",
                        "group_condition",
                        group_id=definition.group_id,
                        group_version=1,
                        group_checksum=definition.checksum(),
                        policy_checksum=p.checksum(),
                        metric=metric,
                        threshold="100",
                    ),
                    node("interrupt", "stop"),
                    node(
                        "order",
                        "intent",
                        instrument_id=member,
                        price_series_id="NVDA_REGULAR_PRICE",
                        side="BUY",
                        quantity="1",
                    ),
                ],
                "edges": [edge("signal", "order"), edge("halt", "interrupt")],
            }
        )

    speed, level = "s203-speed-run", "s203-level-run"
    graphs = {
        speed: graph_for("speed", "GROUP_RETURN_SPEED"),
        level: graph_for("level", "GROUP_AVG_RETURN"),
    }
    scope = "yahoo-treasury"
    simulated = NOW
    real_snapshot = ingress.market_snapshot
    real_event_clock = market_store.event_clock
    real_stop = interrupt.poll_path
    observed_stops = {}

    def snapshot(conn):
        real_snapshot(conn)  # Keep the actual Market read role, snapshot and timeouts.
        return simulated

    def observe_stop(mode, market, payload, run, auth, pin, captured, deps, now, stop, *args, **kw):
        answer = real_stop(
            mode, market, payload, run, auth, pin, captured, deps, now, stop, *args, **kw
        )
        observed_stops[run, now] = answer
        return answer

    monkeypatch.setattr(ingress, "market_snapshot", snapshot)
    monkeypatch.setattr(interrupt, "poll_path", observe_stop)
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(32), dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(db, role="runtime"):
            user = f"{db}_{role}"
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=user, password=passwords[user]
            )

        app, dry = dsn("autoaxe_app"), dsn("autoaxe_dry_run")
        writer, reader = dsn("autoaxe_market"), dsn("autoaxe_market", "read")
        market_admin = psycopg.conninfo.make_conninfo(admin, dbname="autoaxe_market")
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            auth = conn.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'strategy_editor',%s::jsonb) RETURNING auth_version",
                (OWNER, SCOPES.replace("]", ',"indicators:read"]')),
            ).fetchone()[0]
        with psycopg.connect(market_admin) as conn:
            for source in (SOURCE, "yfinance"):
                set_permission(
                    conn,
                    source,
                    approved=True,
                    evidence="disposable-stop-speed",
                    fetch=True,
                    storage=True,
                    trading=source == "yfinance",
                )

        def write(*items):
            originals = []
            with psycopg.connect(market_admin) as conn:
                conn.execute("SET LOCAL ROLE autoaxe_market_runtime")
                for item in items:
                    stamp = item.available_at + timedelta(milliseconds=1)
                    # Produce the fixture's logical envelope before INSERT, never rewrite it.
                    with monkeypatch.context() as emission:

                        def logical_event_clock(c, stamp=stamp):
                            return real_event_clock(c)[0], stamp

                        emission.setattr(market_store, "event_clock", logical_event_clock)
                        oid, revision, added = ingest(conn, item)
                    assert revision == 1 and added
                    originals.append((oid, stamp))
                    conn.execute(
                        "INSERT INTO ops.collector_health(series_id,status,reason,checked_at) "
                        "VALUES (%s,'healthy','fixture',%s) ON CONFLICT(series_id) "
                        "DO UPDATE SET status='healthy',checked_at=excluded.checked_at",
                        (item.series_id, simulated),
                    )
                conn.execute("RESET ROLE")
                # Only logical time on these new still-uncommitted fixture rows is aligned.
                for oid, stamp in originals:
                    assert (
                        conn.execute(
                            "UPDATE market.observations SET ingested_at=%s WHERE observation_id=%s",
                            (stamp, oid),
                        ).rowcount
                        == 1
                    )
            return [oid for oid, _ in originals]

        def pair(label, price_value, scalar_value):
            at = simulated - timedelta(milliseconds=100)
            equity, scalar = write(
                price("NVDA", price_value, at),
                Candidate("UST_10Y", label, scalar_value, at, at, at),
            )
            return at, equity, scalar

        def task(run, **kwargs):
            return mixed_cli.run_once(app, dry, reader, OWNER, run, **kwargs)

        def evaluate_run(run):
            return task(
                run, evaluate=True, poll_scope=scope, dispatch_dsn=writer, intent_enabled=True
            )

        mode_tables = (
            "runs",
            "evaluations",
            "event_inbox",
            "intents",
            "stop_audit",
            "committed_mixed_history",
            "committed_mixed_anchors",
            "committed_mixed_refresh",
            "committed_mixed_refresh_hits",
            "committed_mixed_refresh_outcomes",
            "committed_mixed_action_attempts",
            "committed_mixed_action_outcomes",
            "committed_interrupt_enrollments",
            "committed_scalar_interrupt_history",
            "committed_mixed_interrupts",
        )

        def mode_state(run):
            with psycopg.connect(dry) as conn:
                return {
                    table: [
                        row[0]
                        for row in conn.execute(
                            sql.SQL(
                                "SELECT to_jsonb(r) FROM {} r WHERE run_id=%s ORDER BY to_jsonb(r)"
                            ).format(sql.Identifier("workflow", table)),
                            (run,),
                        ).fetchall()
                    ]
                    for table in mode_tables
                }

        def market_state():
            tables = (
                "catalog.source_registry",
                "catalog.permission_versions",
                "market.observations",
                "market.source_events",
                "market.series_versions",
                "ops.collector_health",
                "ops.outbox",
                "ops.jobs",
                "ops.workflow_refresh_admissions",
                "ops.poll_slots",
                "market.workflow_collection_results",
            )
            with psycopg.connect(market_admin) as conn:
                return {
                    table: conn.execute(
                        sql.SQL("SELECT to_jsonb(r) FROM {} r ORDER BY to_jsonb(r)").format(
                            sql.Identifier(*table.split("."))
                        )
                    ).fetchall()
                    for table in tables
                }

        def mixed_rows(snapshot_rows):
            return sorted(snapshot_rows["committed_mixed_history"], key=lambda r: r["ordinal"])

        def stop_rows(snapshot_rows):
            return sorted(
                snapshot_rows["committed_scalar_interrupt_history"], key=lambda r: r["ordinal"]
            )

        imported, digests = {}, {}

        def audit(run, request_id):
            with psycopg.connect(dry) as mode, psycopg.connect(reader) as market:
                result = sequence.replay(mode, market, OWNER, run, digests[run], auth, request_id)
                assert result is not None
                return result

        [base_id] = write(price("NVDA", "100", REFERENCE - timedelta(seconds=2)))
        pair("s203-low-seed", "101", "4.4")
        with psycopg.connect(app) as conn:
            store.save_definition(conn, OWNER, definition, 0)
            for graph in graphs.values():
                store.save_definition(conn, OWNER, graph, 0)
        for run, graph in graphs.items():
            with psycopg.connect(app) as conn:
                imported[run] = store.reserve_run(
                    conn, OWNER, run, graph.workflow_id, 1, graph.approval_hash()
                )
            with psycopg.connect(dry) as conn:
                store.import_run(conn, OWNER, run, imported[run])
            with psycopg.connect(app) as conn:
                store.acknowledge_run(conn, OWNER, run, imported[run])
                digests[run] = store.check_import(conn, OWNER, run, writable=True)
            with psycopg.connect(dry) as mode, psycopg.connect(reader) as market:
                seeded = sequence.replay(
                    mode, market, OWNER, run, digests[run], auth, "s203-seed", body=body
                )
                assert seeded is not None and seeded.ordinal == 1 and seeded.reason == "ready"
            assert task(run, enroll=True, poll_scope=scope, intent_enabled=True) == "active"

        simulated += timedelta(milliseconds=10)
        for run in graphs:
            status = task(run)
            with psycopg.connect(dry) as conn:
                assert conn.execute(
                    "SELECT result FROM workflow.committed_mixed_polls "
                    "WHERE run_id=%s AND kind='clock'",
                    (run,),
                ).fetchone() == (status,)
                assert mixed_readiness.clock_recent(conn, run, store.db_now(conn))
        simulated = NOW + timedelta(seconds=1)
        old_at, old_quote, _ = pair("s203-low", "102", "4.4")
        for run in graphs:
            assert evaluate_run(run) == "evaluated"
        simulated = NOW + timedelta(seconds=5)
        current_at, current_quote, scalar = pair("s203-high", "103", "4.6")
        generations, pending_rows, parents = {}, {}, {}
        for run in graphs:
            assert evaluate_run(run) == "evaluated"
            assert observed_stops[run, simulated].effective == "FALSE"
            pending_rows[run] = mode_state(run)
            head = mixed_rows(pending_rows[run])[-1]
            parents[run] = parent = sequence.Frame.model_validate(head["frame"])
            result = audit(run, head["request_id"])
            assert result.source_quality_ok and result.nodes["order"].effective == "TRUE"
            [decision] = result.action_decisions
            assert decision.status == "awaiting_refresh" and not decision.external_order_allowed
            assert not pending_rows[run]["committed_mixed_refresh_outcomes"]
            assert not pending_rows[run]["committed_mixed_action_outcomes"]
            with psycopg.connect(dry) as conn:
                generation = refresh.pending(conn, run)
                assert generation is not None and generation.targets == ()
                assert generation.parent_ordinal == parent.ordinal
                assert generation.frame_hash == head["frame_hash"]
                assert generation.generation == decision.generation
                assert store.db_now(conn) < generation.deadline_at
                generations[run] = generation

        old_stop = interrupt.Frame.model_validate(stop_rows(pending_rows[speed])[-1]["frame"])
        [speed_group] = old_stop.groups
        speed_prior = speed_group.speed_prior
        assert old_stop.reason == "ready" and old_stop.coverage == "observed"
        assert (
            speed_prior is not None
            and speed_prior.pairs[member].current.observation_id == old_quote
        )
        assert speed_group.pairs[member].current.observation_id == current_quote
        assert speed_group.pairs[member].current.source_event_at == current_at

        # The same independent Stop stays FALSE through equality. The interrupt-only
        # worker observes without consuming the genuine pending Refresh generation.
        simulated = old_at + timedelta(seconds=PRICE_TTL)
        for run in graphs:
            assert task(run, interrupt_only=True) == "observed"
            assert observed_stops[run, simulated].effective == "FALSE"
            assert mode_state(run) == pending_rows[run]

        simulated += timedelta(milliseconds=1)
        before_market = market_state()
        assert (
            not before_market["ops.jobs"] and not before_market["ops.workflow_refresh_admissions"]
        )
        for run in graphs:
            parent = parents[run]
            with psycopg.connect(reader) as market:
                assert ingress.market_snapshot(market) == simulated
                normalized = sequence.normalized(parent.policies, simulated)
                assert (
                    sequence.authority(market, imported[run], normalized) == parent.authority_hash
                )
                policies, defs, deps = mixed.contracts(imported[run], normalized)
                capture = mixed.capture(market, imported[run], run, normalized, simulated)
                assert capture.scalar_status == {"UST_10Y": "ready"}
                assert capture.group_status == [
                    {"group_id": definition.group_id, "version": "1", "status": "ready"}
                ]
                current = sequence.capture_frame(
                    imported[run],
                    run,
                    "s203-current-cut",
                    parent.ordinal + 1,
                    normalized,
                    parent.authority_hash,
                    capture,
                    deps,
                    defs,
                    simulated,
                )
                assert current.reason == "ready" and not sequence.continuity_gap(
                    parent, current, deps
                )
                assert current.scalars == parent.scalars
                assert current.scalars["UST_10Y"].observation_id == scalar
                [current_group] = current.groups
                [parent_group] = parent.groups
                assert current_group.pairs == parent_group.pairs
                assert current_group.permissions == parent_group.permissions
                assert current_group.pairs[member].baseline.observation_id == base_id
                assert current_group.pairs[member].current.observation_id == current_quote
                assert current_group.policy == policies[(definition.group_id, 1)]
                assert not group_sequence.comparable_speed(current_group, speed_prior)
            with psycopg.connect(dry) as conn:
                assert store.db_now(conn) < generations[run].deadline_at

        request_id = UUID("00000000-0000-0000-0000-000000000203")
        with monkeypatch.context() as same_request:
            same_request.setattr(mixed_cli, "uuid4", lambda: request_id)
            for run in graphs:
                assert evaluate_run(run) == "evaluated"
            with psycopg.connect(dry) as conn:
                assert all(store.db_now(conn) < g.deadline_at for g in generations.values())
            assert observed_stops[speed, simulated].effective == "UNKNOWN"
            assert observed_stops[speed, simulated].reason == "interrupt_coverage_uncertain"
            assert observed_stops[level, simulated].effective == "FALSE"
            finished = {run: mode_state(run) for run in graphs}
            for run in graphs:
                assert (
                    evaluate_run(run) == "evaluated"
                )  # Existing request resolves read-only history.
                assert mode_state(run) == finished[run]
        assert market_state() == before_market

        for run in graphs:
            pin, current = pending_rows[run], finished[run]
            uncertain = run == speed
            prior = mixed_rows(pin)
            rows = mixed_rows(current)
            assert rows[:-1] == prior and len(rows) == len(prior) + 1
            last = rows[-1]
            frame = sequence.Frame.model_validate(last["frame"])
            assert frame.request_id == f"mixed-event-{request_id}"
            assert frame.ordinal == generations[run].parent_ordinal + 1
            assert (
                frame.as_of == simulated and frame.refresh_generation == generations[run].generation
            )
            assert last["frame_hash"] == canonical_sha256(frame.model_dump(mode="json"))
            assert current["committed_mixed_refresh"] == pin["committed_mixed_refresh"]
            assert current["committed_mixed_refresh_hits"] == pin["committed_mixed_refresh_hits"]
            assert (
                current["committed_mixed_action_attempts"] == pin["committed_mixed_action_attempts"]
            )
            assert (
                current["committed_interrupt_enrollments"] == pin["committed_interrupt_enrollments"]
            )
            [outcome] = current["committed_mixed_refresh_outcomes"]
            assert (outcome["generation"], outcome["ordinal"]) == (
                generations[run].generation,
                frame.ordinal,
            )
            assert (outcome["status"], outcome["reason"]) == (
                ("rejected", "stop_uncertain")
                if uncertain
                else ("applied", "one_followup_evaluation")
            )
            [action] = current["committed_mixed_action_outcomes"]
            assert (action["status"], action["ordinal"], action["generation"]) == (
                "rejected",
                frame.ordinal,
                generations[run].generation,
            )
            assert action["reason"] == ("stop_gate" if uncertain else "source_trading_denied")
            assert action["intent_id"] is action["intent_hash"] is action["price_ref"] is None
            result = audit(run, frame.request_id)
            assert (result.frame_hash, result.result_hash) == (
                last["frame_hash"],
                last["result_hash"],
            )
            assert result.source_quality_ok is (not uncertain) and not result.execution_allowed
            [decision] = result.action_decisions
            assert decision.reason == action["reason"] and not decision.external_order_allowed
            assert decision.generation == frame.refresh_generation and decision.intent_id is None
            if uncertain:
                assert frame.reason == "unknown" and not frame.scalars and not frame.groups
                stop_history = stop_rows(current)
                assert stop_history[:-1] == stop_rows(pin)
                stop = interrupt.Frame.model_validate(stop_history[-1]["frame"])
                assert stop.coverage == "uncertain" and stop.reason == "unknown"
                assert not stop.refs and not stop.groups
                assert stop_history[-1]["frame_hash"] == canonical_sha256(
                    stop.model_dump(mode="json")
                )
                assert stop.previous_hash == stop_history[-2]["frame_hash"]
            else:
                assert frame.reason == "ready" and not frame.discontinuity
                assert frame.scalars == parents[run].scalars
                assert frame.groups[0].pairs == parents[run].groups[0].pairs
                assert stop_rows(current) == stop_rows(pin)
            assert current["runs"] == pin["runs"] and not current["runs"][0]["stopped"]
            assert all(
                not current[t]
                for t in (
                    "stop_audit",
                    "committed_mixed_interrupts",
                    "intents",
                    "evaluations",
                    "event_inbox",
                )
            )
            replayed = audit(run, prior[-1]["request_id"])
            assert (replayed.frame_hash, replayed.result_hash) == (
                prior[-1]["frame_hash"],
                prior[-1]["result_hash"],
            )
            with psycopg.connect(dry) as conn:
                assert refresh.pending(conn, run) is None
            assert mode_state(run) == current
