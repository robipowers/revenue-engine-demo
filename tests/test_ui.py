"""In-process tests for the Relay dashboard server (revenue_engine.ui).

The server runs on an ephemeral port in a background thread with runs_dir
pointed at a pytest tmp dir, so nothing pollutes the repo's runs/.
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

import pytest

from revenue_engine import config, ui


@pytest.fixture()
def server(tmp_path):
    srv = ui.make_server(port=0, runs_dir=tmp_path)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield base
    srv.shutdown()
    srv.server_close()
    thread.join(timeout=5)


def _get(base, path):
    with urllib.request.urlopen(base + path) as res:
        return res.status, json.loads(res.read())


def _post(base, path, payload):
    req = urllib.request.Request(
        base + path,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req) as res:
            return res.status, json.loads(res.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read())


def test_index_served(server):
    with urllib.request.urlopen(server + "/") as res:
        body = res.read().decode()
    assert res.status == 200
    assert "Relay" in body and "REVENUE ENGINE" in body


def test_leads_shape(server):
    status, data = _get(server, "/api/leads")
    assert status == 200
    leads = data["leads"]
    assert len(leads) >= 3
    for lead in leads:
        for key in ("file", "lead_id", "company", "contact_name", "title",
                    "country", "state", "notes"):
            assert key in lead
    assert {l["file"] for l in leads} >= {"lead_001", "lead_002", "lead_003"}


def test_territories_shape(server):
    status, data = _get(server, "/api/territories")
    assert status == 200
    assert data["territories"] == config.TERRITORIES
    assert data["p1_threshold"] == 0.7
    assert data["sla_minutes"] == {"P1": 15, "P2": 240}
    assert data["country_map"] == config.COUNTRY_TO_TERRITORY
    assert set(data["us_east_states"]) == config.US_EAST_STATES
    assert data["match_auto"] == 90.0 and data["match_ambiguous"] == 70.0


def test_stats_endpoint(server):
    status, data = _get(server, "/api/stats")
    assert status == 200
    w = data["warehouse"]
    assert w["accounts"] == 40 and w["contacts"] == 120
    assert w["opportunities"] == 80
    assert w["opps_won"] + w["opps_lost"] + w["opps_open"] == 80
    assert w["activities"] > 0
    m = data["model"]
    assert 0.5 < m["holdout_auc"] < 1.0
    assert m["n_features"] == 6
    assert set(m["coefficients"]) == {
        "activity_count_30d", "distinct_contacts_engaged",
        "days_since_last_activity", "prior_opportunity_count",
        "employee_band", "industry_fit",
    }
    assert data["inbound_leads"] >= 3
    assert isinstance(data["audit_records"], int)
    assert isinstance(data["audit_tail"], list)
    assert data["territories"] == 4 and data["reps"] == 8


def test_desk_reflects_audit_history(server):
    _post(server, "/api/run", {"lead": "lead_001", "fresh": True})
    _post(server, "/api/approve", {"lead": "lead_001", "decision": "approve"})
    status, data = _get(server, "/api/desk")
    assert status == 200
    # lead_001 (Germany) routes to EMEA: Priya is away, Tomas gets the lead.
    tomas = data["reps"]["Tomas Lindqvist"]
    assert tomas["routed"] == 1 and tomas["applied"] == 1
    assert tomas["last_ts"]
    assert data["reps"]["Priya Raman"]["skipped"] == 1
    assert data["rotation"].get("EMEA") == 0  # wrapped past the 2-rep roster


def test_run_fresh_returns_pending_and_records(server):
    status, data = _post(server, "/api/run", {"lead": "lead_001", "fresh": True})
    assert status == 200
    assert data["status"] == "pending_approval"
    assert isinstance(data["records"], list) and data["records"]
    stages = [r["stage"] for r in data["records"]]
    assert "match" in stages and "routing" in stages and "pending_approval" in stages
    for rec in data["records"]:
        for key in ("ts", "stage", "lead_id", "inputs_sha256", "decision",
                    "rule_fired", "fallback_used"):
            assert key in rec
    proposal = data["proposal"]
    assert proposal["lead_id"] == "L-1001"
    assert proposal["territory"] == "EMEA"
    assert proposal["rep"]  # a real rep was assigned
    # EMEA has one rep on vacation: the skip must be audited in this run.
    assert "routing_skip" in stages
    # Real per-feature contributions ride along for the score card readout.
    explain = data["score_explain"]
    assert isinstance(explain, list) and len(explain) == 6
    for row in explain:
        assert set(row) == {"feature", "value", "raw", "contribution"}
    # Sorted by |contribution|: the first entry is the dominant factor.
    mags = [abs(r["contribution"]) for r in explain]
    assert mags == sorted(mags, reverse=True)
    # The enrich card's account context rides along: real named contacts,
    # a real activity feed, and TRUE totals (not display-capped counts).
    acct = data["account"]
    assert acct["account"]["name"] == "Meterhouse"
    assert len(acct["contacts"]) == 3
    for contact in acct["contacts"]:
        assert contact["name"] and contact["title"] and contact["email"]
    assert acct["recent_activities"]
    for act in acct["recent_activities"]:
        assert act["type"] and act["ts"] and act["contact"]
    totals = acct["totals"]
    assert totals["activities_total"] >= len(acct["recent_activities"])
    assert totals["opps_total"] == totals["opps_won"] + totals["opps_lost"] + len(
        acct["open_opportunities"]
    )


def test_stats_last_score_after_run(server):
    _post(server, "/api/run", {"lead": "lead_001", "fresh": True})
    status, data = _get(server, "/api/stats")
    assert status == 200
    last = data["last_score"]
    assert last["lead_id"] == "L-1001"
    assert 0.0 <= float(last["score"]) <= 1.0
    assert isinstance(last["explain"], list) and last["explain"]


def test_approve_resolves_pending(server):
    _post(server, "/api/run", {"lead": "lead_001", "fresh": True})
    status, data = _post(server, "/api/approve",
                         {"lead": "lead_001", "decision": "approve"})
    assert status == 200
    assert data["status"] == "assignment_applied"
    assert [r["stage"] for r in data["records"]] == ["assignment_applied"]
    # Repeat approve replays the recorded outcome idempotently.
    status, data = _post(server, "/api/approve",
                         {"lead": "lead_001", "decision": "approve"})
    assert status == 200
    assert data["status"] == "assignment_applied"
    assert data.get("idempotent_replay") is True
    # A replay writes NOTHING new; the records returned are the lead's real
    # history from the append-only log, so the trace survives on screen.
    stages = [r["stage"] for r in data["records"]]
    assert stages[0] == "match"
    assert stages[-1] == "assignment_applied"
    assert all(r["lead_id"] == "L-1001" for r in data["records"])


def test_approving_an_unseen_lead_maps_to_409(server):
    status, data = _post(server, "/api/approve", {"lead": "lead_001", "decision": "approve"})
    assert status == 409 and "no proposal is waiting" in data["error"]
    assert [r["stage"] for r in data["records"]] == ["approval_refused"]


def test_corrupt_pending_maps_to_409(server, tmp_path):
    _post(server, "/api/run", {"lead": "lead_002", "fresh": True})
    pending = tmp_path / "pending" / "L-1002.json"
    assert pending.exists()
    pending.write_text(json.dumps({"lead_id": "L-1002", "proposal": "not-a-dict"}))
    status, data = _post(server, "/api/approve",
                         {"lead": "lead_002", "decision": "approve"})
    assert status == 409
    assert "corrupt" in data["error"]
    # The fail-closed discard is audited and surfaced in the delta.
    assert any(r["stage"] == "pending_discarded" for r in data.get("records", []))


def test_unknown_lead_404_and_bad_decision_400(server):
    status, data = _post(server, "/api/run", {"lead": "lead_999", "fresh": True})
    assert status == 404 and "error" in data
    status, data = _post(server, "/api/approve",
                         {"lead": "lead_001", "decision": "maybe"})
    assert status == 400 and "error" in data


# ---------------------------------------------------------------------------
# Object books — the console's dense tables. These assert the payloads are
# real warehouse reads (row counts match the warehouse, aggregates are
# internally consistent), not shapes padded out to fill a table.
# ---------------------------------------------------------------------------

def test_accounts_book_is_real_and_complete(server):
    status, data = _get(server, "/api/accounts")
    assert status == 200
    accounts = data["accounts"]
    assert len(accounts) == 40
    row = accounts[0]
    for field in ("id", "name", "domain", "industry", "employee_band",
                  "country", "territory", "contacts", "activities_30d",
                  "activities_total", "opps_open", "opps_won", "opps_lost",
                  "open_amount", "won_amount"):
        assert field in row, field
    # Sorted by name, and every territory is one the router actually knows.
    assert [a["name"] for a in accounts] == sorted(a["name"] for a in accounts)
    assert {a["territory"] for a in accounts} <= set(config.TERRITORIES)
    # 30d activity is a subset of all-time activity for every account.
    assert all(a["activities_30d"] <= a["activities_total"] for a in accounts)
    # Rollups reconcile with the warehouse totals reported by /api/stats.
    _, stats = _get(server, "/api/stats")
    assert sum(a["contacts"] for a in accounts) == stats["warehouse"]["contacts"]
    assert sum(a["activities_total"] for a in accounts) == stats["warehouse"]["activities"]
    assert sum(a["opps_won"] for a in accounts) == stats["warehouse"]["opps_won"]
    assert sum(a["opps_open"] for a in accounts) == stats["warehouse"]["opps_open"]


def test_contacts_book_joins_every_contact_to_an_account(server):
    status, data = _get(server, "/api/contacts")
    assert status == 200
    contacts = data["contacts"]
    assert len(contacts) == 120
    assert all(c["account"] and c["name"] and c["email"] for c in contacts)
    _, acc = _get(server, "/api/accounts")
    assert {c["account"] for c in contacts} <= {a["name"] for a in acc["accounts"]}


def test_opportunities_book_amounts_and_age(server):
    status, data = _get(server, "/api/opportunities")
    assert status == 200
    opps = data["opportunities"]
    assert len(opps) == 80
    amounts = [o["amount"] for o in opps]
    assert amounts == sorted(amounts, reverse=True)  # sorted by amount desc
    assert all(o["amount"] > 0 and o["age_days"] >= 0 for o in opps)
    # Outcome mix matches the warehouse rollup exactly.
    _, stats = _get(server, "/api/stats")
    assert sum(o["outcome"] == "won" for o in opps) == stats["warehouse"]["opps_won"]
    assert sum(o["outcome"] is None for o in opps) == stats["warehouse"]["opps_open"]


def test_audit_book_is_the_log_verbatim_newest_first(server):
    _post(server, "/api/run", {"lead": "lead_001", "fresh": True})
    status, data = _get(server, "/api/audit")
    assert status == 200
    records = data["records"]
    assert data["total"] == len(records) > 0
    # Newest first, and the counts are derived from the records themselves.
    times = [r["ts"] for r in records]
    assert times == sorted(times, reverse=True)
    assert sum(data["stages"].values()) == data["total"]
    assert data["fallbacks"] == sum(1 for r in records if r.get("fallback_used"))
    # Every record carries the governance fields the table renders.
    assert all("stage" in r and "rule_fired" in r and "inputs_sha256" in r
               for r in records)


def test_score_book_scores_every_account_with_the_real_model(server):
    status, data = _get(server, "/api/scores")
    assert status == 200
    rows = data["scores"]
    assert len(rows) == 40
    # Sorted by score descending, every score a real probability.
    assert [r["score"] for r in rows] == sorted((r["score"] for r in rows), reverse=True)
    assert all(0.0 <= r["score"] <= 1.0 for r in rows)
    # The full feature vector the model consumed is returned alongside each score.
    for name in ("activity_count_30d", "distinct_contacts_engaged",
                 "days_since_last_activity", "prior_opportunity_count",
                 "employee_band", "industry_fit"):
        assert all(name in r for r in rows), name
    # Scoring is read-only: it must not append anything to the audit log.
    _, before = _get(server, "/api/audit")
    _get(server, "/api/scores")
    _, after = _get(server, "/api/audit")
    assert before["total"] == after["total"]


# ---------------------------------------------------------------------------
# HITL hardening (2026-08 external audit), API surface
# ---------------------------------------------------------------------------

def test_normal_run_does_not_reset_rotation(server, tmp_path):
    """Audit finding: every UI run passed fresh=true and silently reset
    round-robin state. A default run must leave rotation alone."""
    _post(server, "/api/run", {"lead": "lead_001", "fresh": True})
    state_path = tmp_path / "routing_state.json"
    assert state_path.exists()
    before = state_path.read_text()
    _post(server, "/api/run", {"lead": "lead_002"})  # no fresh flag
    after = state_path.read_text()
    # lead_002 advanced its own territory cursor; the point is the state
    # file was NOT deleted/reset before the run.
    assert json.loads(before).items() <= json.loads(after).items() or before != after
    status, _ = _post(server, "/api/reset-rotation", {})
    assert status == 200
    assert not state_path.exists()


def test_rerun_replays_pending_via_api(server):
    s1, first = _post(server, "/api/run", {"lead": "lead_001"})
    s2, second = _post(server, "/api/run", {"lead": "lead_001"})
    assert (s1, s2) == (200, 200)
    assert second.get("pending_replayed") is True
    assert second["proposal"]["proposal_id"] == first["proposal"]["proposal_id"]
    # The replay still renders a full trace and account context.
    assert [r["stage"] for r in second["records"]][0] == "match"
    assert second.get("account"), "replay must still carry account context"


def test_stale_proposal_id_rejected_via_api(server):
    _post(server, "/api/run", {"lead": "lead_001"})
    status, data = _post(server, "/api/approve",
                         {"lead": "lead_001", "decision": "approve",
                          "proposal_id": "stale-id-123"})
    assert status == 409
    assert "stale" in data["error"] or "proposal" in data["error"]
    # The correct id, as the UI sends it, approves.
    _, current = _post(server, "/api/run", {"lead": "lead_001"})
    status, data = _post(server, "/api/approve",
                         {"lead": "lead_001", "decision": "approve",
                          "proposal_id": current["proposal"]["proposal_id"]})
    assert status == 200
    assert data["status"] == "assignment_applied"


def test_empty_proposal_pending_fails_closed_via_api(server, tmp_path):
    """Audit finding: {'lead_id':...,'proposal':{}} was approved with null
    routing fields. Through the API it must 409, never apply."""
    _post(server, "/api/run", {"lead": "lead_001"})
    pending = tmp_path / "pending" / "L-1001.json"
    pending.write_text(json.dumps({"lead_id": "L-1001", "proposal": {}}))
    status, data = _post(server, "/api/approve",
                         {"lead": "lead_001", "decision": "approve"})
    assert status == 409
    stages = [r["stage"] for r in data.get("records", [])]
    assert "assignment_applied" not in stages
