"""The complete synthetic serving contract, not model-quality tests."""
from hashlib import sha256
import json
from unittest.mock import patch

import pytest

import core.full_stack_replay as module
from core.full_stack_replay import (ActionOracle, FullStackReplay, ReplayError,
    STAGES, fixed_mock_output, parse_action, summarize_replays)
from eaon_memory import FactRecord, MemoryLedger, SourceRecord


SCOPE = ("owner", "project")


@pytest.fixture
def fixture(tmp_path):
    ledger = MemoryLedger.create(tmp_path / "replay.db")
    add(ledger, "original", "SECRET_VALUE", until=None)
    return ledger, FullStackReplay(ledger, *SCOPE)


def add(ledger, fid, value, *, until=None, supersedes=None, scope=SCOPE):
    source = SourceRecord("src-" + fid, *scope, "fixture://" + fid, value,
                          sha256(value.encode()).hexdigest())
    ledger.put_source(source)
    ledger.put_fact(FactRecord(fid, *scope, "preference", value, source.source_id,
        "2000-01-01T00:00:00Z", valid_to=until, supersedes=supersedes))


def output(value="SECRET_VALUE", evidence="original", key="preference"):
    return json.dumps({"intent": "remembered_value", "arguments": {"key": key, "value": value},
                       "evidence_ids": [evidence]})


def test_success_hash_only_linked_full_stack_receipt(fixture):
    _, replay = fixture
    receipt = replay.run("preference", oracle=ActionOracle.remembered_value("preference", "SECRET_VALUE"))
    assert receipt.status == "COMPLETED" and receipt.executed and receipt.correct_intent_arguments
    assert [span.stage for span in receipt.spans] == list(STAGES)
    assert len({span.trace_id for span in receipt.spans}) == 1
    for previous, current in zip(receipt.spans, receipt.spans[1:]):
        assert current.parent_span == previous.span_id
        assert current.input_sha256 == previous.output_sha256
    assert receipt.spans[0].parent_span is None
    assert all(span.schema_version and span.parser_version and span.result_origin == "synthetic_mock"
               for span in receipt.spans)
    body = json.dumps(receipt.to_dict())
    assert "SECRET_VALUE" not in body and "preference" not in body and "fixture://" not in body
    assert len(receipt.contract_sha256) == 64 and len(receipt.environment_sha256) == 64


@pytest.mark.parametrize("raw", ["not-json", "```json\n{}\n```", "[]", "null", "{}",
    '{"intent":"remembered_value","intent":"remembered_value","arguments":{},"evidence_ids":[]}',
    '{"intent":"remembered_value","arguments":{"key":"p","value":NaN},"evidence_ids":["f"]}',
    '{"intent":"remembered_value","arguments":{"key":"p","value":1,"value":2},"evidence_ids":["f"]}',
    json.dumps({"intent": "shell", "arguments": {"key": "p", "value": "x"}, "evidence_ids": ["f"]}),
    json.dumps({"intent": "remembered_value", "arguments": {"key": "p", "value": "x"}, "evidence_ids": ["f", "g"]}),
    json.dumps({"intent": "remembered_value", "arguments": {"key": "p", "value": "x"}, "evidence_ids": "f"}),
    output()[:-1] + ',"tool":"cmd.exe"}',
    output(key=""), output(value="\x00"), output(value="x" * 4001),
    output(value=[[[[[[["deep"]]]]]]]), output(value=[0] * 129),
    output(value={"": "invalid key"}), "x" * 20001, "\ud800", True, 42])
def test_strict_parser_boundary_blocks_executor(fixture, raw):
    _, replay = fixture
    with patch.object(module, "_inert_execute") as execute:
        receipt = replay.run("preference", raw_output=raw)
    assert receipt.status == "BLOCKED" and not receipt.executed
    assert len(receipt.spans) == 6 and receipt.defer_reason
    execute.assert_not_called()


@pytest.mark.parametrize("raw,reason", [(output(value="smuggled"), "arguments_not_supported_by_evidence"),
    (output(evidence="unknown"), "stale_or_unknown_evidence"),
    (output(key="different"), "requested_key_mismatch")])
def test_current_evidence_controls_arguments(fixture, raw, reason):
    _, replay = fixture
    with patch.object(module, "_inert_execute") as execute:
        receipt = replay.run("preference", raw_output=raw)
    assert receipt.defer_reason == reason and receipt.status == "BLOCKED"
    execute.assert_not_called()


def test_superseded_evidence_conflict_and_scope_do_not_gain_authority(fixture):
    ledger, replay = fixture
    add(ledger, "replacement", "NEW_VALUE", supersedes="original")
    assert replay.run("preference", raw_output=output()).status == "BLOCKED"
    add(ledger, "foreign", "FOREIGN_VALUE", scope=("other", "project"))
    assert "FOREIGN_VALUE" not in replay.prepare_prompt("preference").body
    add(ledger, "contender", "CONFLICT_VALUE")
    assert replay.run("preference", oracle=ActionOracle("abstain")).status == "ABSTAIN"
    with patch.object(module, "_inert_execute") as execute:
        receipt = replay.run("preference", raw_output=output(value="NEW_VALUE", evidence="replacement"))
    assert receipt.status == "BLOCKED" and receipt.defer_reason == "current_fact_required"
    execute.assert_not_called()


def test_delete_at_parser_boundary_blocks_executor_and_next_prompt(fixture):
    ledger, replay = fixture
    original_parse = module.parse_action
    def racing(raw):
        action = original_parse(raw)
        ledger.delete_fact("original", *SCOPE, "user_requested")
        return action
    with patch.object(module, "parse_action", side_effect=racing), patch.object(module, "_inert_execute") as execute:
        receipt = replay.run("preference")
    assert receipt.status == "BLOCKED" and not receipt.executed
    execute.assert_not_called()
    assert "SECRET_VALUE" not in replay.prepare_prompt("preference").body
    assert replay.run("preference", raw_output=output()).status == "BLOCKED"


def test_delete_during_inert_executor_discards_result(fixture):
    ledger, replay = fixture
    original = module._inert_execute
    def racing(action):
        result = original(action)
        ledger.delete_fact("original", *SCOPE, "user_requested")
        return result
    with patch.object(module, "_inert_execute", side_effect=racing):
        receipt = replay.run("preference", oracle=ActionOracle.remembered_value("preference", "SECRET_VALUE"))
    assert receipt.status == "BLOCKED" and receipt.executed and receipt.correct_intent_arguments is False
    assert receipt.spans[-1].status == "blocked"
    assert "SECRET_VALUE" not in json.dumps(receipt.to_dict())


def test_expiry_without_write_is_checked_before_and_after_execution(tmp_path, monkeypatch):
    import eaon_memory.ledger as ledger_module
    original_stamp = ledger_module._stamp
    clock = ["2026-11-20T10:00:00Z"]
    monkeypatch.setattr(ledger_module, "_stamp", lambda value=None: original_stamp(clock[0] if value is None else value))
    ledger = MemoryLedger.create(tmp_path / "expiry.db")
    add(ledger, "original", "SECRET_VALUE", until="2026-11-20T10:01:00Z")
    replay = FullStackReplay(ledger, *SCOPE)
    version = ledger.revision(*SCOPE)
    original_parse = module.parse_action
    def parse_then_expire(raw):
        parsed = original_parse(raw)
        clock[0] = "2026-11-20T10:01:00Z"
        return parsed
    with patch.object(module, "parse_action", side_effect=parse_then_expire), patch.object(module, "_inert_execute") as execute:
        receipt = replay.run("preference")
    assert receipt.status == "BLOCKED" and not receipt.executed
    execute.assert_not_called()
    clock[0] = "2026-11-20T10:00:00Z"
    original_execute = module._inert_execute
    def execute_then_expire(action):
        result = original_execute(action)
        clock[0] = "2026-11-20T10:01:00Z"
        return result
    with patch.object(module, "_inert_execute", side_effect=execute_then_expire):
        receipt = replay.run("preference")
    assert receipt.status == "BLOCKED" and receipt.executed
    assert ledger.revision(*SCOPE) == version


def test_abstention_rechecks_time_activated_fact(tmp_path, monkeypatch):
    import eaon_memory.ledger as ledger_module
    original_stamp = ledger_module._stamp
    clock = ["2026-11-20T10:00:00Z"]
    monkeypatch.setattr(ledger_module, "_stamp", lambda value=None: original_stamp(clock[0] if value is None else value))
    ledger = MemoryLedger.create(tmp_path / "activation.db")
    body = "scheduled value"
    ledger.put_source(SourceRecord("s", *SCOPE, "fixture://s", body, sha256(body.encode()).hexdigest()))
    ledger.put_fact(FactRecord("f", *SCOPE, "preference", body, "s", "2026-11-20T10:01:00Z"))
    replay = FullStackReplay(ledger, *SCOPE)
    original = module.fixed_mock_output
    def advance(prompt):
        result = original(prompt)
        clock[0] = "2026-11-20T10:01:00Z"
        return result
    with patch.object(module, "fixed_mock_output", side_effect=advance):
        receipt = replay.run("preference", oracle=ActionOracle("abstain"))
    assert receipt.status == "BLOCKED" and receipt.defer_reason == "current_evidence_changed"


def test_metric_scores_arguments_and_blocked_cases_not_just_retrieval(fixture):
    _, replay = fixture
    correct = replay.run("preference", oracle=ActionOracle.remembered_value("preference", "SECRET_VALUE"))
    wrong_oracle = replay.run("preference", oracle=ActionOracle.remembered_value("preference", "different"))
    malformed = replay.run("preference", raw_output="broken", oracle=ActionOracle.remembered_value("preference", "SECRET_VALUE"))
    unscored = replay.run("preference")
    summary = summarize_replays((correct, wrong_oracle, malformed, unscored))
    assert summary["scored"] == 3 and summary["memory_enabled_action_accuracy"] == 1 / 3
    assert summary["failures"] == 2 and summary["live_integration_verified"] is False
    assert summarize_replays(())["memory_enabled_action_accuracy"] is None
    with pytest.raises(ReplayError):
        summarize_replays([correct])


def test_full_30_key_mutation_deletion_experiment(tmp_path):
    from scripts.replay_memory_ledger import run_experiment
    report = run_experiment(tmp_path)
    assert report["logical_keys"] == 30 and report["fact_versions"] == 50
    assert report["scored"] == 90 and report["memory_enabled_action_accuracy"] == 1
    assert report["deleted_values_exposed"] == 0 and report["deleted_value_prompt_output_argument_probes"] == 30
    assert report["assertions_passed"] is True
