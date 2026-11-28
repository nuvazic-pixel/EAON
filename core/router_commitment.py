"""Conservative offline routing commitment; no live-router activation exists here.

This is a simultaneous Hoeffding-bound gate inspired by the brief's MARC idea,
not an implementation of the paper. Audit cases must be independent draws and
candidate/config/slice definitions must be fixed before observing the audit.
"""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import hmac
import math
import re
import secrets

REQUIRED_SLICES = ("RO", "DE", "EN", "tool_use", "privacy_sensitive")
MAX_CASES = 50000
MAX_CANDIDATES = 32


class CommitmentError(ValueError):
    """Stable metadata-only rejection code."""


def _text(value):
    if type(value) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}", value):
        raise CommitmentError("invalid_identity")


def _digest(value):
    if type(value) is not str or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise CommitmentError("invalid_digest")


def _hash(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                            separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def _rate(value, name, *, positive=False):
    if type(value) not in (int, float) or not 0 <= value <= 1 or not math.isfinite(value) or positive and value == 0:
        raise CommitmentError("invalid_" + name)


@dataclass(frozen=True)
class SampleIdentity:
    sample_id: str
    content_sha256: str
    slices: tuple[str, ...]

    def __post_init__(self):
        _text(self.sample_id)
        _digest(self.content_sha256)
        if (type(self.slices) is not tuple or not self.slices
                or any(type(item) is not str or item not in REQUIRED_SLICES for item in self.slices)
                or len(set(self.slices)) != len(self.slices)):
            raise CommitmentError("invalid_slice_membership")


@dataclass(frozen=True)
class DatasetManifest:
    dataset_id: str
    partition: str
    samples: tuple[SampleIdentity, ...]

    def __post_init__(self):
        _text(self.dataset_id)
        if type(self.partition) is not str or self.partition not in {"build", "audit", "untouched_test"}:
            raise CommitmentError("invalid_dataset_partition")
        if type(self.samples) is not tuple or not 1 <= len(self.samples) <= MAX_CASES or any(type(s) is not SampleIdentity for s in self.samples):
            raise CommitmentError("invalid_dataset_samples")
        if len({s.sample_id for s in self.samples}) != len(self.samples) or len({s.content_sha256 for s in self.samples}) != len(self.samples):
            raise CommitmentError("duplicate_audit_unit")

    @property
    def sha256(self):
        return _hash({"dataset_id": self.dataset_id, "partition": self.partition,
                      "samples": [asdict(s) for s in sorted(self.samples, key=lambda s: s.sample_id)]})


@dataclass(frozen=True)
class CandidateIdentity:
    candidate_id: str
    config_sha256: str
    environment_sha256: str
    cost_per_case: float

    def __post_init__(self):
        _text(self.candidate_id)
        _digest(self.config_sha256)
        _digest(self.environment_sha256)
        if (type(self.cost_per_case) not in (int, float) or not 0 <= self.cost_per_case <= 1e308
                or not math.isfinite(self.cost_per_case)):
            raise CommitmentError("invalid_candidate_cost")

    @property
    def sha256(self):
        return _hash(asdict(self))


@dataclass(frozen=True)
class AuditObservation:
    candidate_id: str
    sample_id: str
    covered: bool
    failed: bool

    def __post_init__(self):
        _text(self.candidate_id)
        _text(self.sample_id)
        if type(self.covered) is not bool or type(self.failed) is not bool or self.failed and not self.covered:
            raise CommitmentError("invalid_binary_observation")


@dataclass(frozen=True)
class CommitmentPolicy:
    risk_limit: float = 0.05
    coverage_limit: float = 0.90
    commitment_margin: float = 0.01
    delta: float = 0.05
    min_cases_per_slice: int = 100
    required_slices: tuple[str, ...] = REQUIRED_SLICES

    def __post_init__(self):
        for name in ("risk_limit", "coverage_limit", "commitment_margin"):
            _rate(getattr(self, name), name)
        _rate(self.delta, "delta", positive=True)
        if self.delta >= 1:
            raise CommitmentError("invalid_delta")
        if type(self.min_cases_per_slice) is not int or not 1 <= self.min_cases_per_slice <= MAX_CASES:
            raise CommitmentError("invalid_min_cases")
        if type(self.required_slices) is not tuple or self.required_slices != REQUIRED_SLICES:
            raise CommitmentError("all_required_slices_must_be_audited")

    @property
    def sha256(self):
        return _hash({"schema": "eaon.router-commitment-policy.v1", **asdict(self)})


@dataclass(frozen=True)
class SliceBound:
    slice_id: str
    cases: int
    covered: int
    failures: int
    risk_upper: float
    coverage_lower: float
    risk_radius: float | None
    coverage_radius: float | None
    eligible: bool


@dataclass(frozen=True, init=False)
class CommitmentReceipt:
    schema_version: str
    candidate_id: str
    candidate_sha256: str
    config_sha256: str
    environment_sha256: str
    policy_sha256: str
    build_set_hash: str
    audit_set_hash: str
    untouched_test_set_hash: str
    observations_sha256: str
    candidate_family_sha256: str
    risk_limit: float
    coverage_limit: float
    commitment_margin: float
    delta: float
    simultaneous_bounds: int
    bounds: tuple[SliceBound, ...]
    status: str
    defer_reason: str | None
    receipt_sha256: str

    def __init__(self, *args, **kwargs):
        raise CommitmentError("receipt_requires_audit_evaluation")

    def unsigned(self):
        return {key: value for key, value in asdict(self).items() if key != "receipt_sha256"}

    def to_dict(self):
        return {**self.unsigned(), "receipt_sha256": self.receipt_sha256,
                "live_authority": "none; manual review eligibility only"}


@dataclass(frozen=True)
class CommitmentDecision:
    status: str
    selected_candidate_id: str | None
    receipts: tuple[CommitmentReceipt, ...]
    defer_reason: str | None

    def to_dict(self):
        return {"schema_version": "eaon.router-commitment-decision.v1", "status": self.status,
                "selected_candidate_id": self.selected_candidate_id,
                "receipts": [r.to_dict() for r in self.receipts], "defer_reason": self.defer_reason,
                "live_authority": "none; deterministic live router unchanged"}


def _splits(build, audit, untouched_test):
    for manifest, role in ((build, "build"), (audit, "audit"), (untouched_test, "untouched_test")):
        if type(manifest) is not DatasetManifest or manifest.partition != role:
            raise CommitmentError("dataset_roles_must_be_explicit")
        manifest.__post_init__()
        for sample in manifest.samples:
            sample.__post_init__()
    ids, bodies = set(), set()
    for manifest in (build, audit, untouched_test):
        current_ids = {s.sample_id for s in manifest.samples}
        current_bodies = {s.content_sha256 for s in manifest.samples}
        if ids & current_ids or bodies & current_bodies:
            raise CommitmentError("build_audit_test_leakage")
        ids |= current_ids
        bodies |= current_bodies


class RouterDeploymentGate:
    def __init__(self, policy: CommitmentPolicy | None = None):
        self.policy = policy if policy is not None else CommitmentPolicy()
        if type(self.policy) is not CommitmentPolicy:
            raise CommitmentError("typed_policy_required")
        self.policy.__post_init__()
        self._receipt_key = secrets.token_bytes(32)

    def evaluate(self, candidates: tuple[CandidateIdentity, ...], build: DatasetManifest,
                 audit: DatasetManifest, untouched_test: DatasetManifest,
                 observations: tuple[AuditObservation, ...]) -> CommitmentDecision:
        """Audit only: untouched_test carries identities, never test outcomes.

        All candidate configurations and all audit cases must be declared up
        front. Missing observations defer; observations from another partition
        are rejected rather than silently ignored or reused as audit data.
        """
        _splits(build, audit, untouched_test)
        self.policy.__post_init__()
        if type(candidates) is not tuple or not 1 <= len(candidates) <= MAX_CANDIDATES or any(type(c) is not CandidateIdentity for c in candidates):
            raise CommitmentError("typed_candidate_family_required")
        if len({c.candidate_id for c in candidates}) != len(candidates):
            raise CommitmentError("duplicate_candidate_identity")
        for candidate in candidates:
            candidate.__post_init__()
        if type(observations) is not tuple or len(observations) > MAX_CASES * MAX_CANDIDATES or any(type(o) is not AuditObservation for o in observations):
            raise CommitmentError("typed_audit_observations_required")
        audit_samples = {s.sample_id: s for s in audit.samples}
        candidate_ids = {c.candidate_id for c in candidates}
        indexed = {}
        for observation in observations:
            observation.__post_init__()
            if observation.candidate_id not in candidate_ids:
                raise CommitmentError("undeclared_candidate_observation")
            if observation.sample_id not in audit_samples:
                raise CommitmentError("audit_observation_not_in_audit_split")
            identity = observation.candidate_id, observation.sample_id
            if identity in indexed:
                raise CommitmentError("duplicate_candidate_sample_observation")
            indexed[identity] = observation
        family_hash = _hash([asdict(c) for c in sorted(candidates, key=lambda c: c.candidate_id)])
        observations_hash = _hash([asdict(o) for o in sorted(observations, key=lambda o: (o.candidate_id, o.sample_id))])
        comparisons = 2 * len(candidates) * len(self.policy.required_slices)
        log_family = math.log(comparisons / self.policy.delta)
        receipts = []
        for candidate in sorted(candidates, key=lambda c: c.candidate_id):
            bounds, failures = [], []
            if any((candidate.candidate_id, sample_id) not in indexed for sample_id in audit_samples):
                failures.append("incomplete_audit_results")
            for slice_id in self.policy.required_slices:
                cases = [indexed[(candidate.candidate_id, sample.sample_id)] for sample in audit.samples
                         if slice_id in sample.slices and (candidate.candidate_id, sample.sample_id) in indexed]
                count, covered = len(cases), sum(o.covered for o in cases)
                failure_count = sum(o.failed for o in cases)
                risk_radius = math.sqrt(log_family / (2 * covered)) if covered else None
                coverage_radius = math.sqrt(log_family / (2 * count)) if count else None
                risk_upper = min(1.0, failure_count / covered + risk_radius) if covered else 1.0
                coverage_lower = max(0.0, covered / count - coverage_radius) if count else 0.0
                enough = count >= self.policy.min_cases_per_slice and covered >= self.policy.min_cases_per_slice
                eligible = (enough and risk_upper <= self.policy.risk_limit - self.policy.commitment_margin
                            and coverage_lower >= self.policy.coverage_limit + self.policy.commitment_margin)
                if not enough:
                    failures.append("insufficient_audit_cases:" + slice_id)
                elif risk_upper > self.policy.risk_limit - self.policy.commitment_margin:
                    failures.append("risk_bound_exceeded:" + slice_id)
                elif coverage_lower < self.policy.coverage_limit + self.policy.commitment_margin:
                    failures.append("coverage_bound_below_limit:" + slice_id)
                bounds.append(SliceBound(slice_id, count, covered, failure_count, risk_upper,
                                         coverage_lower, risk_radius, coverage_radius, eligible))
            values = {"schema_version": "eaon.router-commitment-receipt.v1", "candidate_id": candidate.candidate_id,
                "candidate_sha256": candidate.sha256, "config_sha256": candidate.config_sha256,
                "environment_sha256": candidate.environment_sha256, "policy_sha256": self.policy.sha256,
                "build_set_hash": build.sha256, "audit_set_hash": audit.sha256,
                "untouched_test_set_hash": untouched_test.sha256, "observations_sha256": observations_hash,
                "candidate_family_sha256": family_hash, "risk_limit": self.policy.risk_limit,
                "coverage_limit": self.policy.coverage_limit, "commitment_margin": self.policy.commitment_margin,
                "delta": self.policy.delta, "simultaneous_bounds": comparisons, "bounds": tuple(bounds),
                "status": "SHADOW_ONLY" if failures else "REVIEW_ELIGIBLE",
                "defer_reason": failures[0] if failures else None}
            receipt = object.__new__(CommitmentReceipt)
            for key, value in values.items():
                object.__setattr__(receipt, key, value)
            object.__setattr__(receipt, "receipt_sha256", "")
            object.__setattr__(receipt, "receipt_sha256", _hash(receipt.unsigned()))
            object.__setattr__(receipt, "_admission_token",
                               hmac.digest(self._receipt_key, receipt.receipt_sha256.encode("ascii"), "sha256"))
            receipts.append(receipt)
        eligible_ids = {r.candidate_id for r in receipts if r.status == "REVIEW_ELIGIBLE"}
        selected = min((c for c in candidates if c.candidate_id in eligible_ids),
                       key=lambda c: (c.cost_per_case, c.candidate_id), default=None)
        return CommitmentDecision("REVIEW_ELIGIBLE" if selected else "SHADOW_ONLY",
                                  selected.candidate_id if selected else None, tuple(receipts),
                                  None if selected else "no_candidate_satisfies_all_simultaneous_slice_bounds")

    def validate_for_review(self, receipt: CommitmentReceipt, candidate: CandidateIdentity,
                            build: DatasetManifest, audit: DatasetManifest,
                            untouched_test: DatasetManifest) -> bool:
        """Verify a same-process gate receipt against the current pinned inputs.

        The process-local token is not a portable authenticity signature.
        Serialized metadata must be re-evaluated from its audit observations;
        it cannot activate a router.
        """
        _splits(build, audit, untouched_test)
        if type(candidate) is not CandidateIdentity:
            raise CommitmentError("typed_candidate_required")
        candidate.__post_init__()
        self.policy.__post_init__()
        try:
            if type(receipt) is not CommitmentReceipt or type(getattr(receipt, "_admission_token", None)) is not bytes:
                raise CommitmentError("receipt_not_issued_by_gate")
            if receipt.receipt_sha256 != _hash(receipt.unsigned()):
                raise CommitmentError("receipt_integrity_failed")
            if not hmac.compare_digest(receipt._admission_token,
                                       hmac.digest(self._receipt_key, receipt.receipt_sha256.encode("ascii"), "sha256")):
                raise CommitmentError("receipt_not_issued_by_gate")
            if (receipt.candidate_sha256 != candidate.sha256 or receipt.policy_sha256 != self.policy.sha256
                    or receipt.build_set_hash != build.sha256 or receipt.audit_set_hash != audit.sha256
                    or receipt.untouched_test_set_hash != untouched_test.sha256):
                raise CommitmentError("stale_commitment_inputs")
            if receipt.status != "REVIEW_ELIGIBLE":
                raise CommitmentError("candidate_remains_shadow_only")
        except (AttributeError, TypeError, OverflowError):
            raise CommitmentError("invalid_commitment_receipt") from None
        return True
