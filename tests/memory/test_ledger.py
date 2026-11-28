from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import sqlite3

import pytest

from eaon_memory import FactRecord, LedgerError, LedgerIntegrityError, MemoryLedger, SourceRecord


START = "2026-01-01T00:00:00Z"
NOW = "2026-11-20T12:00:00Z"
OLD = "2026-02-01T00:00:00Z"
SCOPE = ("owner", "project")


@pytest.fixture
def ledger(tmp_path):
    return MemoryLedger.create(tmp_path / "memory.sqlite3")


def source(ledger, sid, text=None, scope=SCOPE, uri=None):
    text = text or f"Captured evidence {sid}"
    item = SourceRecord(sid, *scope, uri or f"urn:source:{sid}", text, sha256(text.encode()).hexdigest())
    ledger.put_source(item)
    return item


def fact(ledger, fid, key="preference", value="blue", sid=None, scope=SCOPE, **kwargs):
    sid = sid or f"source-{fid}"
    if not kwargs.pop("source_exists", False):
        source(ledger, sid, f"Captured {key}: {value}", scope)
    item = FactRecord(fid, *scope, key, value, sid, kwargs.pop("valid_from", START), **kwargs)
    ledger.put_fact(item)
    return item


def current(ledger, key="preference", **kwargs):
    return ledger.resolve(*SCOPE, key, as_of=NOW, **kwargs)


def serialized(value):
    return json.dumps(value, ensure_ascii=False, default=lambda value: value.to_dict())


def test_explicit_creation_and_existing_open_only(tmp_path):
    path = tmp_path / "ledger.db"
    with pytest.raises(LedgerError, match="ledger_not_found"):
        MemoryLedger(path)
    assert not path.exists()
    original = MemoryLedger.create(path)
    fact(original, "f1")
    before = path.read_bytes()
    with pytest.raises(LedgerError, match="ledger_already_exists"):
        MemoryLedger.create(path)
    assert before == path.read_bytes()
    assert MemoryLedger(path).revision(*SCOPE) == 2


def test_revision_tracks_only_successful_scope_mutations(ledger):
    assert ledger.revision(*SCOPE) == 0
    source(ledger, "s")
    assert ledger.revision(*SCOPE) == 1
    fact(ledger, "f", sid="s", source_exists=True)
    assert ledger.revision(*SCOPE) == 2
    assert ledger.snapshot(*SCOPE, as_of=NOW)["version"] == 2
    with pytest.raises(LedgerError):
        fact(ledger, "f", sid="s", source_exists=True)
    assert ledger.revision(*SCOPE) == 2
    fact(ledger, "other", scope=("different", "project"))
    assert ledger.revision(*SCOPE) == 2
    receipt = ledger.delete_fact("f", *SCOPE, "explicit privacy operation")
    assert receipt["version"] == 3
    assert ledger.delete_fact("f", *SCOPE, "repeat")["version"] == 3


def test_tie_conflicts_and_higher_trust_resolves_deterministically(ledger):
    fact(ledger, "b", value="blue", trust_rank=50)
    fact(ledger, "a", value="red", trust_rank=50)
    result = current(ledger)
    assert result["status"] == "conflict"
    assert result["fact"] is None
    assert [f["fact_id"] for f in result["facts"]] == ["a", "b"]
    assert ledger.retrieve("preference", *SCOPE, as_of=NOW) == []
    assert ledger.eligible_sources(*SCOPE, as_of=NOW) == ()
    assert ledger.raw_fallback("Captured", *SCOPE, as_of=NOW) == ()
    fact(ledger, "higher", value="green", trust_rank=51)
    assert current(ledger)["fact"]["value"] == "green"
    assert [s.source_id for s in ledger.eligible_sources(*SCOPE, as_of=NOW)] == ["source-higher"]


def test_equal_values_are_corroboration_not_conflict(ledger):
    fact(ledger, "b", value={"theme": "blue"}, trust_rank=30)
    fact(ledger, "a", value={"theme": "blue"}, trust_rank=30)
    result = current(ledger)
    assert result["status"] == "resolved"
    assert result["fact"]["corroborating_fact_ids"] == ["a", "b"]
    assert len(ledger.eligible_sources(*SCOPE, as_of=NOW)) == 2


def test_supersession_is_explicit_and_does_not_resurrect_after_expiry(ledger):
    fact(ledger, "old", value="oldvalue", trust_rank=100)
    fact(ledger, "new", value="newvalue", supersedes="old", valid_from=OLD, valid_to="2026-03-01T00:00:00Z", trust_rank=1)
    assert ledger.resolve(*SCOPE, "preference", as_of=START)["fact"]["value"] == "oldvalue"
    assert ledger.resolve(*SCOPE, "preference", as_of=OLD)["fact"]["value"] == "newvalue"
    assert current(ledger)["status"] == "missing"
    assert ledger.eligible_sources(*SCOPE, as_of=NOW) == ()
    assert ledger.raw_fallback("oldvalue", *SCOPE, as_of=NOW) == ()
    assert "oldvalue" not in serialized(ledger.export(*SCOPE, as_of=NOW))


def test_half_open_validity_and_timezone_normalization(ledger):
    fact(ledger, "f", valid_from="2026-11-20T14:00:00+02:00", valid_to="2026-11-20T15:00:00+02:00")
    assert current(ledger)["status"] == "resolved"
    assert ledger.resolve(*SCOPE, "preference", as_of="2026-11-20T11:59:59Z")["status"] == "missing"
    assert ledger.resolve(*SCOPE, "preference", as_of="2026-11-20T13:00:00Z")["status"] == "missing"


@pytest.mark.parametrize("kwargs", [
    {"valid_from": "2026-01-01"},
    {"valid_to": "2025-01-01T00:00:00Z"},
    {"trust_rank": -1}, {"trust_rank": 101}, {"trust_rank": True},
    {"deleted": "yes"}, {"value": float("nan")}, {"value": "x" * 20_001},
])
def test_fact_contract_rejects_invalid_values(kwargs):
    defaults = dict(fact_id="f", owner_id="owner", project_id="project", key="key", value="value", source_id="s", valid_from=START)
    defaults.update(kwargs)
    with pytest.raises(LedgerError):
        FactRecord(**defaults)


def test_predeleted_insert_and_dangling_or_cross_scope_sources_rejected(ledger):
    source(ledger, "s")
    with pytest.raises(LedgerError, match="use_explicit_delete"):
        ledger.put_fact(FactRecord("f", *SCOPE, "key", "value", "s", START, deleted=True))
    with pytest.raises(LedgerError, match="active_source_required"):
        ledger.put_fact(FactRecord("f", *SCOPE, "key", "value", "absent", START))
    with pytest.raises(LedgerError, match="active_source_required"):
        ledger.put_fact(FactRecord("f", "different-owner", "project", "key", "value", "s", START))


@pytest.mark.parametrize("supersedes,kwargs", [("missing", {}), ("old", {"key": "different"}), ("old", {"valid_from": "2025-01-01T00:00:00Z"})])
def test_invalid_supersession_rejected(ledger, supersedes, kwargs):
    fact(ledger, "old")
    source(ledger, "new-source")
    defaults = dict(fact_id="new", owner_id="owner", project_id="project", key="preference", value="new", source_id="new-source", valid_from=START, supersedes=supersedes)
    defaults.update(kwargs)
    with pytest.raises(LedgerError, match="invalid_supersession"):
        ledger.put_fact(FactRecord(**defaults))


def test_shared_source_with_obsolete_or_expired_fact_is_not_raw_evidence(ledger):
    shared = source(ledger, "shared", "obsolete_sentinel and current_sentinel in one conversation")
    fact(ledger, "old", key="name", value="obsolete_sentinel", sid="shared", source_exists=True)
    fact(ledger, "retained", key="city", value="current_sentinel", sid="shared", source_exists=True)
    fact(ledger, "new", key="name", value="replacement", supersedes="old", valid_from=OLD)
    assert ledger.resolve(*SCOPE, "city", as_of=NOW)["fact"]["value"] == "current_sentinel"
    assert shared not in ledger.eligible_sources(*SCOPE, as_of=NOW)
    assert ledger.raw_fallback("obsolete_sentinel", *SCOPE, as_of=NOW) == ()
    assert "obsolete_sentinel" not in serialized(ledger.export(*SCOPE, as_of=NOW))


def test_unlinked_raw_source_is_never_silent_fallback(ledger):
    source(ledger, "episode", "unlinked private raw episode")
    assert ledger.eligible_sources(*SCOPE, as_of=NOW) == ()
    assert ledger.raw_fallback("private", *SCOPE, as_of=NOW) == ()
    assert ledger.export(*SCOPE, as_of=NOW)["sources"] == []


def test_delete_closes_over_key_versions_and_shared_sources_without_cross_scope(ledger):
    secret = "REMOVEME_PRIVATE_73ac"
    shared = source(ledger, "shared", f"{secret} and linked evidence", uri=f"urn:{secret}")
    fact(ledger, "old", key="name", value=secret, sid="shared", source_exists=True)
    fact(ledger, "linked", key="city", value=f"{secret}_city", sid="shared", source_exists=True)
    fact(ledger, "new", key="name", value=f"{secret}_new", supersedes="old", valid_from=OLD)
    fact(ledger, "linked-history", key="city", value=f"{secret}_history")
    fact(ledger, "keep", key="safe", value="public retained")
    fact(ledger, "separate", key="name", value="other scope retained", scope=("owner", "other-project"))
    receipt = ledger.delete_fact("old", *SCOPE, f"delete reason {secret}")
    assert set(receipt["fact_ids"]) == {"old", "new", "linked", "linked-history"}
    assert receipt["fact_count"] == 4
    assert receipt["source_count"] == 3
    assert receipt["physical_erasure_guaranteed"] is False
    assert secret not in serialized(receipt)
    for as_of in (START, OLD, NOW):
        assert ledger.resolve(*SCOPE, "name", as_of=as_of)["status"] == "missing"
        assert ledger.resolve(*SCOPE, "city", as_of=as_of)["status"] == "missing"
        routes = [ledger.snapshot(*SCOPE, as_of=as_of), ledger.export(*SCOPE, as_of=as_of), ledger.retrieve(secret, *SCOPE, as_of=as_of), ledger.raw_fallback(secret, *SCOPE, as_of=as_of), ledger.eligible_sources(*SCOPE, as_of=as_of), ledger.audit(*SCOPE)]
        assert all(secret not in serialized(route) for route in routes)
    assert ledger.resolve(*SCOPE, "safe", as_of=NOW)["fact"]["value"] == "public retained"
    assert ledger.resolve("owner", "other-project", "name", as_of=NOW)["fact"]["value"] == "other scope retained"
    # Stronger than API checks: SQL content and the present database contain no
    # deleted sentinel. This is not a promise about old backups / SSD remnants.
    with sqlite3.connect(ledger.path) as conn:
        dump = "\n".join(conn.iterdump())
        assert secret not in dump
    assert secret.encode() not in ledger.path.read_bytes()
    assert ledger.verify(*SCOPE)["deleted_fact_count"] == 4
    for replacement in (
        SourceRecord("shared", *SCOPE, "urn:new", "different", sha256(b"different").hexdigest()),
        SourceRecord("new-id", *SCOPE, "urn:new", shared.text, shared.sha256),
        SourceRecord("new-uri-id", *SCOPE, shared.uri, "different", sha256(b"different").hexdigest()),
    ):
        with pytest.raises(LedgerError, match="source_exists_or_was_deleted"):
            ledger.put_source(replacement)
    with pytest.raises(LedgerError, match="active_source_required"):
        ledger.put_fact(FactRecord("resurrection", *SCOPE, "name", secret, "shared", START))


def test_delete_unlinked_source_and_repeat_is_noop(ledger):
    source(ledger, "raw", "raw_private_sentinel")
    first = ledger.delete_source("raw", *SCOPE, "requested")
    assert first["fact_count"] == 0 and first["source_count"] == 1
    assert ledger.delete_source("raw", *SCOPE, "repeat")["version"] == first["version"]
    assert "raw_private_sentinel" not in ledger.path.read_bytes().decode("latin1")


def test_thirty_fact_mutation_conflict_and_deletion_experiment(ledger):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for index in range(30):
        fact(ledger, f"v{index:02}", key="changing_attribute", value=f"PRIVATE_EXPERIMENT_{index:02}", valid_from=start + timedelta(days=index), supersedes=f"v{index - 1:02}" if index else None, trust_rank=70)
    assert ledger.resolve(*SCOPE, "changing_attribute", as_of=NOW)["fact"]["value"] == "PRIVATE_EXPERIMENT_29"
    fact(ledger, "conflict", key="changing_attribute", value="PRIVATE_EXPERIMENT_CONFLICT", trust_rank=70)
    assert ledger.resolve(*SCOPE, "changing_attribute", as_of=NOW)["status"] == "conflict"
    assert ledger.raw_fallback("PRIVATE_EXPERIMENT", *SCOPE, as_of=NOW) == ()
    receipt = ledger.delete_fact("v15", *SCOPE, "user requested experiment deletion")
    assert receipt["fact_count"] == 31
    reopened = MemoryLedger(ledger.path)
    for at in (START, "2026-01-15T00:00:00Z", NOW):
        assert reopened.resolve(*SCOPE, "changing_attribute", as_of=at)["status"] == "missing"
        assert "PRIVATE_EXPERIMENT" not in serialized(reopened.export(*SCOPE, as_of=at))
        assert reopened.retrieve("PRIVATE_EXPERIMENT", *SCOPE, as_of=at) == []
        assert reopened.raw_fallback("PRIVATE_EXPERIMENT", *SCOPE, as_of=at) == ()
        assert reopened.eligible_sources(*SCOPE, as_of=at) == ()
    assert b"PRIVATE_EXPERIMENT" not in reopened.path.read_bytes()
    assert "PRIVATE_EXPERIMENT" not in serialized(reopened.audit(*SCOPE))


def test_lookup_refetches_new_versions_and_deleted_sources(ledger):
    fact(ledger, "v1", value="first")
    second_handle = MemoryLedger(ledger.path)
    assert second_handle.resolve(*SCOPE, "preference", as_of=NOW)["fact"]["value"] == "first"
    fact(ledger, "v2", value="second", supersedes="v1", valid_from=OLD)
    assert second_handle.resolve(*SCOPE, "preference", as_of=NOW)["fact"]["value"] == "second"
    ledger.delete_fact("v1", *SCOPE, "explicit")
    assert second_handle.snapshot(*SCOPE, as_of=NOW)["facts"] == []


def test_integrity_failure_does_not_expose_tampered_text(ledger):
    fact(ledger, "f")
    with sqlite3.connect(ledger.path) as conn:
        conn.execute("UPDATE facts SET value_json=?", ('"tampered-secret"',))
    with pytest.raises(LedgerIntegrityError, match="fact_integrity_failed"):
        ledger.snapshot(*SCOPE, as_of=NOW)


def test_wal_store_is_rejected_without_switching_or_deleting_it(ledger):
    with sqlite3.connect(ledger.path) as conn:
        assert conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    with pytest.raises(LedgerIntegrityError, match="unsupported_journal_mode"):
        MemoryLedger(ledger.path)
    with sqlite3.connect(ledger.path) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
