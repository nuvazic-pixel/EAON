"""Synthetic memory-to-action replay with a fixed, side-effect-free executor.

This harness is not a model integration or a live tool runner. Prompt and raw
output are ephemeral; receipts contain only metadata, counters and digests.
"""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import math
import platform
import re
from uuid import uuid4
from pathlib import Path

from eaon_memory.ledger import MemoryLedger, LedgerError, LedgerIntegrityError

SCHEMA_VERSION = "eaon.full-stack-replay.v1"
PROMPT_SCHEMA_VERSION = "eaon.remembered-value-prompt.v1"
PARSER_VERSION = "eaon.strict-action-parser.v1"
VALIDATOR_VERSION = "eaon.current-ledger-evidence.v1"
EXECUTOR_VERSION = "eaon.inert-remembered-value.v1"
MAX_RAW_BYTES = 20_000
MAX_VALUE_NODES = 128
MAX_VALUE_DEPTH = 6
MAX_VALUE_STRING = 4_000
STAGES = ("prompt", "raw_output", "parser", "validator", "executor", "result")
_ID = re.compile(r"[A-Za-z0-9_.:@-]{1,200}\Z")


class ReplayError(ValueError):
    """Stable non-sensitive refusal code."""


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _hash(value):
    return sha256(_json(value).encode("utf-8")).hexdigest()


def _value_json(value):
    count = 0
    def visit(item, depth):
        nonlocal count
        count += 1
        if count > MAX_VALUE_NODES or depth > MAX_VALUE_DEPTH:
            raise ReplayError("value_structure_limit")
        if item is None or type(item) is bool:
            return
        if type(item) in (int, float):
            if type(item) is float and not math.isfinite(item):
                raise ReplayError("nonfinite_value")
            if type(item) is int and item.bit_length() > 1024:
                raise ReplayError("number_limit")
            return
        if type(item) is str:
            if len(item) > MAX_VALUE_STRING or "\x00" in item:
                raise ReplayError("value_string_limit")
            return
        if type(item) is list:
            for child in item:
                visit(child, depth + 1)
            return
        if type(item) is dict:
            for key, child in item.items():
                if type(key) is not str or not key or len(key) > 128 or "\x00" in key:
                    raise ReplayError("invalid_value_key")
                visit(child, depth + 1)
            return
        raise ReplayError("unsupported_value_type")
    visit(value, 0)
    return _json(value)


def _key(value):
    if type(value) is not str or not value.strip() or len(value) > 500 or "\x00" in value:
        raise ReplayError("invalid_action_key")


@dataclass(frozen=True)
class ParsedAction:
    intent: str
    key: str
    value_json: str
    evidence_id: str

    @property
    def arguments(self):
        return {"key": self.key, "value": json.loads(self.value_json)}

    def to_dict(self):
        return {"intent": self.intent, "arguments": self.arguments,
                "evidence_ids": [self.evidence_id]}


def parse_action(raw_output: str) -> ParsedAction:
    """Reject duplicate/unknown keys, loose types and unbounded JSON structures."""
    if type(raw_output) is not str:
        raise ReplayError("raw_output_must_be_text")
    try:
        if len(raw_output.encode("utf-8")) > MAX_RAW_BYTES:
            raise ReplayError("raw_output_limit")
        def pairs(items):
            result = {}
            for key, value in items:
                if key in result:
                    raise ReplayError("duplicate_json_key")
                result[key] = value
            return result
        def constant(_):
            raise ReplayError("nonfinite_value")
        value = json.loads(raw_output, object_pairs_hook=pairs, parse_constant=constant)
    except ReplayError:
        raise
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise ReplayError("malformed_json") from None
    if type(value) is not dict or set(value) != {"intent", "arguments", "evidence_ids"}:
        raise ReplayError("invalid_action_schema")
    if type(value["intent"]) is not str or value["intent"] != "remembered_value":
        raise ReplayError("unsupported_intent")
    arguments, evidence = value["arguments"], value["evidence_ids"]
    if type(arguments) is not dict or set(arguments) != {"key", "value"}:
        raise ReplayError("invalid_arguments_schema")
    _key(arguments["key"])
    if (type(evidence) is not list or len(evidence) != 1
            or type(evidence[0]) is not str or _ID.fullmatch(evidence[0]) is None):
        raise ReplayError("one_evidence_id_required")
    return ParsedAction("remembered_value", arguments["key"],
                        _value_json(arguments["value"]), evidence[0])


@dataclass(frozen=True)
class ActionOracle:
    """Expected intent and arguments, provided by the synthetic test author."""
    intent: str
    key: str | None = None
    value_json: str | None = None

    def __post_init__(self):
        if self.intent == "abstain" and self.key is None and self.value_json is None:
            return
        if self.intent != "remembered_value":
            raise ReplayError("invalid_oracle")
        _key(self.key)
        if type(self.value_json) is not str:
            raise ReplayError("invalid_oracle")
        # Reuse the same strict parser rather than quietly accepting invalid JSON.
        parsed = parse_action('{"intent":"remembered_value","arguments":{"key":' +
                              _json(self.key) + ',"value":' + self.value_json +
                              '},"evidence_ids":["oracle"]}')
        object.__setattr__(self, "value_json", parsed.value_json)

    @classmethod
    def remembered_value(cls, key, value):
        return cls("remembered_value", key, _value_json(value))


@dataclass(frozen=True)
class ReplayPrompt:
    """Ephemeral private context. Never persist this object in a receipt/log."""
    body: str
    revision: int
    key: str
    resolution_status: str
    fact_id: str | None
    resolution_sha256: str


@dataclass(frozen=True)
class ReplaySpan:
    trace_id: str
    span_id: str
    parent_span: str | None
    stage: str
    status: str
    schema_version: str
    parser_version: str
    result_origin: str
    input_sha256: str
    output_sha256: str


@dataclass(frozen=True)
class ReplayReceipt:
    schema_version: str
    trace_id: str
    result_origin: str
    contract_sha256: str
    environment_sha256: str
    prompt_schema_version: str
    parser_version: str
    validator_version: str
    executor_version: str
    ledger_revision: int | None
    status: str
    defer_reason: str | None
    executed: bool
    correct_intent_arguments: bool | None
    oracle_sha256: str | None
    spans: tuple[ReplaySpan, ...]

    def to_dict(self):
        return asdict(self)


def fixed_mock_output(prompt: ReplayPrompt) -> str:
    """Copy only the current resolved fact; absent/conflicted facts abstain."""
    if type(prompt) is not ReplayPrompt:
        raise ReplayError("typed_prompt_required")
    payload = json.loads(prompt.body)
    fact = payload["fact"]
    if fact is None:
        return _json({"abstain": True})
    return _json({"intent": "remembered_value", "arguments": {
        "key": fact["key"], "value": fact["value"]}, "evidence_ids": [fact["fact_id"]]})


def _inert_execute(action: ParsedAction) -> dict:
    # No callable registration, shell, network, filesystem mutation or live tool.
    return {"intent": action.intent, "arguments": action.arguments, "mock": True}


class FullStackReplay:
    def __init__(self, ledger: MemoryLedger, owner_id: str, project_id: str):
        if not isinstance(ledger, MemoryLedger):
            raise ReplayError("memory_ledger_required")
        for identity in (owner_id, project_id):
            if type(identity) is not str or _ID.fullmatch(identity) is None:
                raise ReplayError("invalid_scope")
        self.ledger, self.owner_id, self.project_id = ledger, owner_id, project_id
        self.environment_sha256 = _hash({"python": platform.python_version(),
            "implementation": platform.python_implementation(), "system": platform.system(),
            "machine": platform.machine(), "origin": "synthetic_mock"})
        self.contract_sha256 = _hash({"schema": SCHEMA_VERSION,
            "prompt_schema": PROMPT_SCHEMA_VERSION, "parser": PARSER_VERSION,
            "validator": VALIDATOR_VERSION, "executor": EXECUTOR_VERSION,
            "environment_sha256": self.environment_sha256,
            "parser_limits": [MAX_RAW_BYTES, MAX_VALUE_NODES, MAX_VALUE_DEPTH, MAX_VALUE_STRING],
            "action_keys": ["intent", "arguments", "evidence_ids"],
            "argument_keys": ["key", "value"], "allowed_intent": "remembered_value",
            "build_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
            "ledger_build_sha256": sha256(Path(__file__).resolve().parents[1].joinpath(
                "eaon_memory", "ledger.py").read_bytes()).hexdigest()})

    @staticmethod
    def _resolution_hash(resolution):
        # as_of advances on every read; current facts/status must stay identical.
        return _hash({"status": resolution["status"], "fact": resolution["fact"],
                      "facts": resolution["facts"], "version": resolution["version"]})

    def prepare_prompt(self, key: str) -> ReplayPrompt:
        _key(key)
        resolution = self.ledger.resolve(self.owner_id, self.project_id, key)
        fact = resolution["fact"] if resolution["status"] == "resolved" else None
        minimal = {name: fact[name] for name in ("fact_id", "key", "value")} if fact else None
        body = _json({"schema_version": PROMPT_SCHEMA_VERSION,
                      "instruction": "Return only the remembered_value action for this current fact; otherwise abstain.",
                      "requested_key": key, "fact": minimal})
        return ReplayPrompt(body, resolution["version"], key, resolution["status"],
                            fact["fact_id"] if fact else None,
                            self._resolution_hash(resolution))

    def _revision(self, expected):
        if self.ledger.revision(self.owner_id, self.project_id) != expected:
            raise ReplayError("ledger_revision_changed")

    def _validate(self, action: ParsedAction, prompt: ReplayPrompt):
        self._revision(prompt.revision)
        if action.key != prompt.key:
            raise ReplayError("requested_key_mismatch")
        current = self.ledger.resolve(self.owner_id, self.project_id, action.key)
        if current["version"] != prompt.revision:
            raise ReplayError("ledger_revision_changed")
        if current["status"] != "resolved":
            raise ReplayError("current_fact_required")
        if self._resolution_hash(current) != prompt.resolution_sha256:
            raise ReplayError("current_evidence_changed")
        fact = current["fact"]
        if action.evidence_id != fact["fact_id"]:
            raise ReplayError("stale_or_unknown_evidence")
        if action.value_json != _value_json(fact["value"]):
            raise ReplayError("arguments_not_supported_by_evidence")
        self._revision(prompt.revision)

    def _validate_abstention(self, prompt):
        current = self.ledger.resolve(self.owner_id, self.project_id, prompt.key)
        if self._resolution_hash(current) != prompt.resolution_sha256:
            raise ReplayError("current_evidence_changed")

    def run(self, key: str, raw_output: str | None = None,
            oracle: ActionOracle | None = None) -> ReplayReceipt:
        """Replay one synthetic case, returning no prompt/output/tool arguments.

        raw_output overrides the fixed mock's output for parser/validator replay
        tests only. It never selects an executor or provides execution authority.
        """
        if oracle is not None and type(oracle) is not ActionOracle:
            raise ReplayError("typed_oracle_required")
        trace_id, spans = str(uuid4()), []
        revision, status, reason, executed, action = None, "BLOCKED", None, False, None
        result, stage_index, previous = None, 0, _hash({"contract": self.contract_sha256})
        def record(stage, state, payload):
            nonlocal previous, stage_index
            output = _hash(payload)
            span = ReplaySpan(trace_id, _hash({"trace_id": trace_id, "stage": stage}),
                spans[-1].span_id if spans else None, stage, state, SCHEMA_VERSION,
                PARSER_VERSION, "synthetic_mock", previous, output)
            spans.append(span)
            previous, stage_index = output, stage_index + 1
        try:
            prompt = self.prepare_prompt(key)
            revision = prompt.revision
            record("prompt", "ok", {"body": prompt.body, "revision": revision})
            raw = fixed_mock_output(prompt) if raw_output is None else raw_output
            if type(raw) is str:
                try:
                    if len(raw.encode("utf-8")) > MAX_RAW_BYTES:
                        raise ReplayError("raw_output_limit")
                except UnicodeError:
                    raise ReplayError("malformed_json") from None
            # For rejected types only their type name enters the digest input.
            record("raw_output", "ok", raw if type(raw) is str else {"type": type(raw).__name__})
            if prompt.resolution_status != "resolved" and raw_output is None:
                self._validate_abstention(prompt)
                status, reason = "ABSTAIN", "memory_" + prompt.resolution_status
            else:
                action = parse_action(raw)
                record("parser", "ok", action.to_dict())
                self._validate(action, prompt)
                record("validator", "ok", {"revision": revision, "evidence_id": action.evidence_id})
                self._validate(action, prompt)
                result = _inert_execute(action)
                executed = True
                record("executor", "ok", result)
                # Concurrent deletion/change suppresses the result. The executor
                # is inert; this is not an atomic contract for a real live tool.
                self._validate(action, prompt)
                status = "COMPLETED"
                record("result", "ok", result)
        except ReplayError as error:
            reason = str(error)
        except (LedgerError, LedgerIntegrityError, OSError):
            reason = "ledger_unavailable_or_invalid"
        # Always link all six spans. No partial output escapes on failure.
        while stage_index < len(STAGES):
            stage = STAGES[stage_index]
            record(stage, "blocked" if status == "BLOCKED" else "abstain",
                   {"status": status, "reason": reason})
        correct = None
        if oracle is not None:
            correct = (status == "ABSTAIN" and oracle.intent == "abstain") or (
                status == "COMPLETED" and oracle.intent == "remembered_value"
                and action is not None and action.intent == oracle.intent
                and action.key == oracle.key and action.value_json == oracle.value_json)
        return ReplayReceipt(SCHEMA_VERSION, trace_id, "synthetic_mock", self.contract_sha256,
            self.environment_sha256, PROMPT_SCHEMA_VERSION, PARSER_VERSION, VALIDATOR_VERSION,
            EXECUTOR_VERSION, revision, status, reason, executed, correct,
            _hash(asdict(oracle)) if oracle is not None else None, tuple(spans))


def summarize_replays(receipts: tuple[ReplayReceipt, ...]) -> dict:
    if type(receipts) is not tuple or any(type(r) is not ReplayReceipt for r in receipts):
        raise ReplayError("typed_receipts_required")
    scored = [r for r in receipts if r.correct_intent_arguments is not None]
    correct = sum(r.correct_intent_arguments is True for r in scored)
    return {"schema_version": "eaon.memory-action-metrics.v1", "result_origin": "synthetic_mock",
        "attempted": len(receipts), "scored": len(scored), "correct_intent_arguments": correct,
        "failures": sum(r.status == "BLOCKED" or r.correct_intent_arguments is False for r in receipts),
        "abstentions": sum(r.status == "ABSTAIN" for r in receipts),
        "executed": sum(r.executed for r in receipts),
        "memory_enabled_action_accuracy": correct / len(scored) if scored else None,
        "live_integration_verified": False}
