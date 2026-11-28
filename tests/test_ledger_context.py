"""Deletion across the actual context/model boundary, with synthetic inference."""
from hashlib import sha256
import json
from unittest.mock import patch

import pytest

from core.orchestrator import Orchestrator
from core.project_context import ProjectContext, ProjectContextError
from core.telemetry import TelemetryRecorder
from eaon_kernel import ContinuityKernel
from eaon_memory import MemoryLedger, SourceRecord, FactRecord
from eaon_memory.bridge import BridgeBaseline


@pytest.fixture
def bound(tmp_path):
    kernel = ContinuityKernel.create(tmp_path / "project.db")
    kernel.create_project("p", "LEGACY_TITLE_SECRET", owner_id="owner")
    kernel.set_goal("p", "goal", "LEGACY_GOAL_SECRET")
    kernel.record_memory("p", "legacy", "LEGACY_VALUE_SECRET")
    ledger = MemoryLedger.create(tmp_path / "facts.db")
    context = ProjectContext(kernel.path, "p", ledger_path=ledger.path)
    return kernel, ledger, context


def add(ledger, number, value, *, owner="owner", project="p", key=None,
        since="2000-01-01T00:00:00+00:00", until=None, rank=0, supersedes=None):
    sid, fid = f"src{number}", f"fact{number}"
    ledger.put_source(SourceRecord(sid, owner, project, "fixture://" + sid,
        value, sha256(value.encode()).hexdigest()))
    ledger.put_fact(FactRecord(fid, owner, project, key or f"key{number}", value, sid,
        since, valid_to=until, trust_rank=rank, supersedes=supersedes))
    return fid


def orchestrator(context, tmp_path):
    return Orchestrator(local_only=True, context_session=context,
                        telemetry=TelemetryRecorder(tmp_path / "turns.jsonl"))


def test_ledger_mode_excludes_legacy_fields_and_synapse(bound):
    kernel, ledger, context = bound
    add(ledger, 1, "CURRENT_VALUE")
    text = context.prepare("value").serialized
    assert "CURRENT_VALUE" in text and "LEGACY_" not in text
    assert context.isolates_history
    with pytest.raises(ProjectContextError):
        ProjectContext(kernel.path, "p", ledger_path=ledger.path,
                       synapse_url="http://127.0.0.1:8000", collection_id="collection")
    with pytest.raises(ProjectContextError):
        ProjectContext(kernel.path, "p", ledger_path=ledger.path, required_source_ids=("src",))


def test_no_implicit_ledger_creation(bound, tmp_path):
    kernel, _, _ = bound
    absent = tmp_path / "absent.db"
    with pytest.raises(ProjectContextError, match="context_ledger_unavailable"):
        ProjectContext(kernel.path, "p", ledger_path=absent)
    assert not absent.exists()


def test_deleted_value_does_not_reenter_via_chat_or_context(bound, tmp_path):
    _, ledger, context = bound
    fid = add(ledger, 1, "DELETED_SENTINEL")
    assert "DELETED_SENTINEL" in context.prepare("value").serialized
    ledger.delete_fact(fid, "owner", "p", "user_requested")
    seen = []
    def infer(model, prompt, history, **kwargs):
        seen.append((history, kwargs["project_context"]))
        return "No current evidence"
    with patch("core.orchestrator.ollama_chat", side_effect=infer):
        _, report = orchestrator(context, tmp_path).run("value", source="text",
            history=[{"role": "assistant", "content": "DELETED_SENTINEL"}])
    assert report.ok and seen[0][0] is None
    assert "DELETED_SENTINEL" not in json.dumps(seen)
    assert "DELETED_SENTINEL" not in report.output_text


def test_contradiction_blocks_before_model(bound, tmp_path):
    _, ledger, context = bound
    add(ledger, 1, "left", key="address")
    add(ledger, 2, "right", key="address")
    with patch("core.orchestrator.ollama_chat") as infer:
        _, report = orchestrator(context, tmp_path).run("address")
    assert not report.ok and report.error == "context_ledger_conflict"
    infer.assert_not_called()


def test_mid_inference_deletion_discards_output_origin(bound, tmp_path):
    _, ledger, context = bound
    fid = add(ledger, 1, "RACE_SENTINEL")
    def infer(*args, **kwargs):
        ledger.delete_fact(fid, "owner", "p", "user_requested")
        return "RACE_SENTINEL"
    with patch("core.orchestrator.ollama_chat", side_effect=infer):
        _, report = orchestrator(context, tmp_path).run("value")
    assert not report.ok and report.error == "context_ledger_changed"
    assert report.output_text is None and report.final_output_origin is None


def test_mid_inference_expiry_discards_output_even_without_write(bound, tmp_path, monkeypatch):
    import eaon_memory.ledger as module
    real_stamp = module._stamp
    clock = ["2026-11-20T10:00:00+00:00"]
    monkeypatch.setattr(module, "_stamp", lambda value=None: real_stamp(clock[0] if value is None else value))
    _, ledger, context = bound
    add(ledger, 1, "EXPIRES", until="2026-11-20T10:01:00+00:00")
    version = ledger.revision("owner", "p")
    def infer(*args, **kwargs):
        clock[0] = "2026-11-20T10:01:00+00:00"
        return "EXPIRES"
    with patch("core.orchestrator.ollama_chat", side_effect=infer):
        _, report = orchestrator(context, tmp_path).run("value")
    assert ledger.revision("owner", "p") == version
    assert not report.ok and report.error == "context_ledger_changed"


def test_baseline_chronology_and_fresh_deletion(bound):
    _, ledger, _ = bound
    fid = add(ledger, 1, "bridge alpha older", since="2000-01-01T00:00:00+00:00")
    add(ledger, 2, "bridge alpha alpha newer", since="2001-01-01T00:00:00+00:00")
    baseline = BridgeBaseline(ledger)
    notes = baseline.query("bridge alpha", "owner", "p")["notes"]
    assert [note["source_id"] for note in notes] == ["src1", "src2"]
    assert notes[1]["previous_note_sha256"] == notes[0]["note_sha256"]
    ledger.delete_fact(fid, "owner", "p", "user_requested")
    assert "older" not in json.dumps(baseline.query("bridge alpha", "owner", "p"))


def test_baseline_excludes_other_scopes_conflicts_expired_and_superseded(bound):
    _, ledger, _ = bound
    old = add(ledger, 1, "bridge OLD", key="k")
    add(ledger, 2, "bridge NEW", key="k", supersedes=old)
    add(ledger, 3, "bridge EXPIRED", until="2001-01-01T00:00:00+00:00")
    add(ledger, 4, "bridge FOREIGN", owner="foreign")
    add(ledger, 5, "bridge CONFLICT_A", key="conflict")
    add(ledger, 6, "bridge CONFLICT_B", key="conflict")
    text = json.dumps(BridgeBaseline(ledger).query("bridge", "owner", "p"))
    assert "NEW" in text
    assert all(marker not in text for marker in ("OLD", "EXPIRED", "FOREIGN", "CONFLICT_A", "CONFLICT_B"))


def test_baseline_race_blocks_mixed_snapshot(bound, monkeypatch):
    _, ledger, _ = bound
    fid = add(ledger, 1, "bridge DATA")
    original = ledger.export
    def racing(*args):
        result = original(*args)
        ledger.delete_fact(fid, "owner", "p", "user_requested")
        return result
    monkeypatch.setattr(ledger, "export", racing)
    with pytest.raises(ValueError, match="ledger_changed"):
        BridgeBaseline(ledger).query("bridge", "owner", "p")


def test_post_model_kernel_change_also_discards_result(bound, tmp_path):
    kernel, _, context = bound
    def infer(*args, **kwargs):
        kernel.record_memory("p", "new", "Concurrent update")
        return "Old answer"
    with patch("core.orchestrator.ollama_chat", side_effect=infer):
        _, report = orchestrator(context, tmp_path).run("hello")
    assert not report.ok and report.error == "context_changed_during_retrieval"


def test_baseline_corroborating_sources_keep_individual_chronology(bound):
    _, ledger, _ = bound
    add(ledger, 1, "bridge SAME", key="shared", since="2000-01-01T00:00:00+00:00")
    add(ledger, 2, "bridge SAME", key="shared", since="2001-01-01T00:00:00+00:00")
    notes = BridgeBaseline(ledger).query("bridge", "owner", "p")["notes"]
    assert [n["source_id"] for n in notes] == ["src1", "src2"]
    assert notes[0]["observed_at"] < notes[1]["observed_at"]


def test_malformed_ledger_is_reported_as_stable_context_error(bound, tmp_path):
    kernel, _, _ = bound
    invalid = tmp_path / "invalid.db"
    invalid.write_bytes(b"not a sqlite database")
    with pytest.raises(ProjectContextError, match="context_ledger_unavailable"):
        ProjectContext(kernel.path, "p", ledger_path=invalid)
    assert invalid.read_bytes() == b"not a sqlite database"


@pytest.mark.parametrize("limit", ["supersession", "fact_limit", "event_limit"])
def test_atomic_entry_rolls_back_raw_evidence_on_failure(bound, monkeypatch, limit):
    import eaon_memory.ledger as module
    _, ledger, _ = bound
    secret = "ATOMIC_PRIVATE_SENTINEL"
    source = SourceRecord("atomic-source", "owner", "p", "fixture://atomic", secret,
                          sha256(secret.encode()).hexdigest())
    fact = FactRecord("atomic-fact", "owner", "p", "new", secret, source.source_id,
        "2000-01-01T00:00:00+00:00", supersedes="absent" if limit == "supersession" else None)
    if limit == "fact_limit":
        monkeypatch.setattr(module, "MAX_FACTS", 0)
    if limit == "event_limit":
        monkeypatch.setattr(module, "MAX_EVENTS", 1)
    before = ledger.revision("owner", "p")
    with pytest.raises(ValueError):
        ledger.put_entry(source, fact)
    assert ledger.revision("owner", "p") == before
    import sqlite3
    with sqlite3.connect(ledger.path) as conn:
        assert secret not in "\n".join(conn.iterdump())
        assert conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 0


def test_raw_fallback_only_when_structured_fact_cannot_match(bound):
    _, ledger, _ = bound
    text = "Current city Berlin; ancillary episode about a bicycle."
    ledger.put_entry(SourceRecord("source", "owner", "p", "fixture://episode", text,
        sha256(text.encode()).hexdigest()), FactRecord("fact", "owner", "p", "city", "Berlin",
        "source", "2000-01-01T00:00:00+00:00"))
    assert ledger.retrieve("city", "owner", "p")
    assert ledger.raw_fallback("city", "owner", "p") == ()
    assert ledger.raw_fallback("bicycle", "owner", "p")[0].text == text
