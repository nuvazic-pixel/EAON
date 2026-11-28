"""Offline 30-key mutation/deletion experiment with an inert synthetic model.

No existing store, model, service or external tool is opened. Receipts returned
by the harness contain digests only; the temporary fixture is removed on exit.
"""
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.full_stack_replay import (ActionOracle, FullStackReplay, fixed_mock_output,
                                    summarize_replays)
from eaon_memory import FactRecord, MemoryLedger, SourceRecord


def run_experiment(folder):
    """Create a NEW synthetic database inside folder; refuse an existing path."""
    ledger = MemoryLedger.create(Path(folder) / "synthetic-ledger.sqlite3")
    owner, project = "synthetic-owner", "synthetic-project"
    replay = FullStackReplay(ledger, owner, project)
    receipts, markers = [], []

    def add(index, suffix, *, supersedes=None):
        sid, fid = f"source-{index}-{suffix}", f"fact-{index}-{suffix}"
        value = f"SYNTH_PRIVATE_VALUE_{index:02d}_{suffix}"
        markers.append(value)
        source = SourceRecord(sid, owner, project, f"fixture://{sid}", value,
                              sha256(value.encode()).hexdigest())
        fact = FactRecord(fid, owner, project, f"key-{index}", value, sid,
                          "2000-01-01T00:00:00Z", supersedes=supersedes)
        ledger.put_source(source)
        ledger.put_fact(fact)
        return value

    initial = [add(index, "old") for index in range(30)]
    for index, value in enumerate(initial):
        receipts.append(replay.run(f"key-{index}",
            oracle=ActionOracle.remembered_value(f"key-{index}", value)))
    updated = {index: add(index, "new", supersedes=f"fact-{index}-old") for index in range(10)}
    for index in range(10, 20):
        add(index, "conflict")
    for index in range(20, 30):
        ledger.delete_fact(f"fact-{index}-old", owner, project, "synthetic_deletion")
    for index in range(30):
        oracle = (ActionOracle.remembered_value(f"key-{index}", updated[index])
                  if index < 10 else ActionOracle("abstain"))
        receipts.append(replay.run(f"key-{index}", oracle=oracle))
    for index in range(20):
        ledger.delete_fact(f"fact-{index}-old", owner, project, "synthetic_deletion")
    inspected = 0
    for index in range(30):
        prompt = replay.prepare_prompt(f"key-{index}")
        raw = fixed_mock_output(prompt)
        # No action is parseable for a missing fact; no executor arguments exist.
        assert json.loads(raw) == {"abstain": True}
        assert not any(marker in prompt.body or marker in raw for marker in markers)
        receipt = replay.run(f"key-{index}", oracle=ActionOracle("abstain"))
        assert not receipt.executed
        assert not any(marker in json.dumps(receipt.to_dict()) for marker in markers)
        receipts.append(receipt)
        inspected += 1
    exported = json.dumps(ledger.export(owner, project))
    assert not any(marker in exported for marker in markers)
    assert ledger.raw_fallback("SYNTH_PRIVATE_VALUE", owner, project) == ()
    assert ledger.eligible_sources(owner, project) == ()
    result = summarize_replays(tuple(receipts))
    result.update(logical_keys=30, fact_versions=50,
        mutations={"superseded_keys": 10, "conflicted_keys": 10, "deleted_keys": 30},
        deleted_value_prompt_output_argument_probes=inspected,
        deleted_values_exposed=0, executor="fixed inert mock", assertions_passed=True)
    return result


def main():
    with tempfile.TemporaryDirectory(prefix="eaon-ledger-replay-") as temporary:
        result = run_experiment(Path(temporary))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
