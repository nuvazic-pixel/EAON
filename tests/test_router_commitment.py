"""Offline statistical admission never grants authority to the live router."""
from dataclasses import FrozenInstanceError, replace
from hashlib import sha256
import json
import math

import pytest

from core.router_commitment import (
    AuditObservation, CandidateIdentity, CommitmentError, CommitmentPolicy,
    CommitmentReceipt, DatasetManifest, REQUIRED_SLICES, RouterDeploymentGate,
    SampleIdentity,
)


def digest(value):
    return sha256(value.encode("utf-8")).hexdigest()


def corpus(count=300):
    def sample(sample_id, language):
        return SampleIdentity(sample_id, digest(sample_id),
                              (language, "tool_use", "privacy_sensitive"))

    build = DatasetManifest("build.v1", "build", (sample("build-1", "EN"),))
    audit = DatasetManifest("audit.v1", "audit", tuple(
        sample(f"audit-{language}-{index}", language)
        for language in ("RO", "DE", "EN") for index in range(count)))
    test = DatasetManifest("test.v1", "untouched_test", (sample("test-1", "EN"),))
    return build, audit, test


def candidate(name="alpha", cost=1.0):
    return CandidateIdentity(name, digest("config-" + name), digest("environment.v1"), cost)


def policy(**changes):
    return CommitmentPolicy(**{
        "risk_limit": 0.20, "coverage_limit": 0.70,
        "commitment_margin": 0.01, "min_cases_per_slice": 100, **changes})


def observations(candidates, audit, fail=None, cover=None):
    return tuple(AuditObservation(
        c.candidate_id, sample.sample_id,
        bool(cover(c, sample)) if cover else True,
        bool(fail(c, sample)) if fail else False)
        for c in candidates for sample in audit.samples)


def evaluate(candidates=None, manifests=None, configured=None, fail=None, cover=None):
    candidates = candidates or (candidate(),)
    manifests = manifests or corpus()
    gate = RouterDeploymentGate(configured or policy())
    decision = gate.evaluate(candidates, *manifests, observations(candidates, manifests[1], fail, cover))
    return gate, decision, candidates, manifests


def test_all_strata_eligible_and_only_cheapest_feasible_candidate_selected():
    gate, decision, candidates, manifests = evaluate((candidate("costly", 4), candidate("cheap", 1)))
    assert decision.status == "REVIEW_ELIGIBLE"
    assert decision.selected_candidate_id == "cheap"
    receipt = next(r for r in decision.receipts if r.candidate_id == "cheap")
    assert gate.validate_for_review(receipt, candidates[1], *manifests)
    assert tuple(bound.slice_id for bound in receipt.bounds) == REQUIRED_SLICES
    assert receipt.simultaneous_bounds == 20
    assert receipt.audit_set_hash == manifests[1].sha256
    assert receipt.defer_reason is None
    assert "none" in decision.to_dict()["live_authority"]
    assert not hasattr(gate, "activate")


def test_bad_romanian_stratum_defers_despite_acceptable_global_mean():
    candidates = (candidate("cheap", 1), candidate("safe", 2))
    def failure(c, sample):
        return c.candidate_id == "cheap" and sample.sample_id.startswith("audit-RO-") and int(sample.sample_id.rsplit("-", 1)[1]) < 45
    _, decision, _, _ = evaluate(candidates, fail=failure)
    cheap = next(r for r in decision.receipts if r.candidate_id == "cheap")
    assert 45 / 900 < cheap.risk_limit
    assert cheap.status == "SHADOW_ONLY"
    assert cheap.defer_reason == "risk_bound_exceeded:RO"
    assert decision.selected_candidate_id == "safe"


def test_low_coverage_is_not_misrepresented_by_zero_observed_failures():
    _, decision, _, _ = evaluate(cover=lambda c, s: int(s.sample_id.rsplit("-", 1)[1]) < 150)
    receipt = decision.receipts[0]
    assert receipt.status == "SHADOW_ONLY"
    assert receipt.defer_reason == "coverage_bound_below_limit:RO"
    assert receipt.bounds[0].failures == 0
    assert receipt.bounds[0].coverage_lower < receipt.coverage_limit


def test_zero_covered_is_conservatively_deferred():
    _, decision, _, _ = evaluate(cover=lambda c, s: False)
    bound = decision.receipts[0].bounds[0]
    assert bound.risk_upper == 1
    assert bound.coverage_lower == 0
    assert bound.risk_radius is None
    assert decision.status == "SHADOW_ONLY"


def test_small_perfect_audit_defers_and_cannot_be_validated_for_review():
    gate, decision, candidates, manifests = evaluate(manifests=corpus(20))
    receipt = decision.receipts[0]
    assert receipt.defer_reason == "insufficient_audit_cases:RO"
    with pytest.raises(CommitmentError, match="candidate_remains_shadow_only"):
        gate.validate_for_review(receipt, candidates[0], *manifests)


def test_default_risk_policy_does_not_promote_by_perfect_mean_alone():
    _, decision, _, _ = evaluate(configured=CommitmentPolicy())
    assert decision.status == "SHADOW_ONLY"
    assert decision.receipts[0].bounds[0].failures == 0
    assert decision.receipts[0].defer_reason == "risk_bound_exceeded:RO"


def test_missing_observation_and_missing_stratum_defer():
    manifests = corpus()
    candidates = (candidate(),)
    gate = RouterDeploymentGate(policy())
    result = observations(candidates, manifests[1])
    decision = gate.evaluate(candidates, *manifests, result[:-1])
    assert decision.receipts[0].defer_reason == "incomplete_audit_results"
    changed = replace(manifests[1], samples=tuple(replace(s, slices=(s.slices[0], "tool_use")) for s in manifests[1].samples))
    decision = gate.evaluate(candidates, manifests[0], changed, manifests[2], observations(candidates, changed))
    assert decision.receipts[0].defer_reason == "insufficient_audit_cases:privacy_sensitive"


def test_delta_and_candidate_family_size_increase_simultaneous_bound():
    _, one, _, _ = evaluate()
    _, two, _, _ = evaluate((candidate(), candidate("beta")))
    _, strict, _, _ = evaluate(configured=policy(delta=0.001))
    first, larger, stricter = one.receipts[0].bounds[0], two.receipts[0].bounds[0], strict.receipts[0].bounds[0]
    expected = math.sqrt(math.log(10 / 0.05) / (2 * first.covered))
    assert first.risk_radius == pytest.approx(expected)
    assert larger.risk_radius > first.risk_radius
    assert stricter.risk_radius > first.risk_radius
    assert first.risk_upper == pytest.approx(first.risk_radius)
    assert first.coverage_lower == pytest.approx(1 - first.coverage_radius)


@pytest.mark.parametrize("other_partition", ["build", "untouched_test"])
@pytest.mark.parametrize("overlap", ["id", "content"])
def test_build_audit_test_are_disjoint_by_id_and_content(other_partition, overlap):
    build, audit, test = corpus(1)
    source = audit.samples[0]
    old = build.samples[0] if other_partition == "build" else test.samples[0]
    duplicate = replace(old, **({"sample_id": source.sample_id} if overlap == "id" else {"content_sha256": source.content_sha256}))
    if other_partition == "build":
        build = replace(build, samples=(duplicate,))
    else:
        test = replace(test, samples=(duplicate,))
    with pytest.raises(CommitmentError, match="build_audit_test_leakage"):
        RouterDeploymentGate().evaluate((candidate(),), build, audit, test, ())


def test_test_outcomes_and_undeclared_candidates_cannot_enter_audit():
    build, audit, test = corpus(1)
    gate = RouterDeploymentGate()
    with pytest.raises(CommitmentError, match="audit_observation_not_in_audit_split"):
        gate.evaluate((candidate(),), build, audit, test,
                      (AuditObservation("alpha", test.samples[0].sample_id, True, False),))
    with pytest.raises(CommitmentError, match="undeclared_candidate_observation"):
        gate.evaluate((candidate(),), build, audit, test,
                      (AuditObservation("unknown", audit.samples[0].sample_id, True, False),))
    with pytest.raises(CommitmentError, match="dataset_roles_must_be_explicit"):
        gate.evaluate((candidate(),), build, test, audit, ())


def test_duplicate_observations_and_sample_units_are_rejected():
    manifests = corpus(1)
    result = observations((candidate(),), manifests[1])
    with pytest.raises(CommitmentError, match="duplicate_candidate_sample_observation"):
        RouterDeploymentGate().evaluate((candidate(),), *manifests, result + result[:1])
    with pytest.raises(CommitmentError, match="duplicate_audit_unit"):
        replace(manifests[1], samples=manifests[1].samples + manifests[1].samples[:1])


def test_serialized_and_forged_receipts_never_authorize_review():
    gate, decision, candidates, manifests = evaluate()
    receipt = decision.receipts[0]
    serialized = json.loads(json.dumps(receipt.to_dict()))
    assert serialized["status"] == "REVIEW_ELIGIBLE"
    with pytest.raises(CommitmentError, match="receipt_requires_audit_evaluation"):
        CommitmentReceipt(**serialized)
    with pytest.raises(CommitmentError, match="receipt_not_issued_by_gate"):
        gate.validate_for_review(serialized, candidates[0], *manifests)
    forged = object.__new__(CommitmentReceipt)
    with pytest.raises(CommitmentError, match="receipt_not_issued_by_gate"):
        gate.validate_for_review(forged, candidates[0], *manifests)
    with pytest.raises(CommitmentError, match="receipt_not_issued_by_gate"):
        RouterDeploymentGate(policy()).validate_for_review(receipt, candidates[0], *manifests)


def test_receipt_is_frozen_and_tampering_is_detected():
    gate, decision, candidates, manifests = evaluate()
    receipt = decision.receipts[0]
    with pytest.raises(FrozenInstanceError):
        receipt.risk_limit = 1
    object.__setattr__(receipt, "risk_limit", 1)
    with pytest.raises(CommitmentError, match="receipt_integrity_failed"):
        gate.validate_for_review(receipt, candidates[0], *manifests)
    # Recomputing the public digest does not create the private admission token.
    unsigned = json.dumps(receipt.unsigned(), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    object.__setattr__(receipt, "receipt_sha256", digest(unsigned))
    with pytest.raises(CommitmentError, match="receipt_not_issued_by_gate"):
        gate.validate_for_review(receipt, candidates[0], *manifests)


@pytest.mark.parametrize("changed", ["candidate", "config", "environment", "policy", "build", "audit", "test"])
def test_stale_commitment_inputs_are_rejected(changed):
    gate, decision, candidates, manifests = evaluate()
    receipt, current = decision.receipts[0], candidates[0]
    build, audit, test = manifests
    if changed == "candidate":
        current = replace(current, candidate_id="other")
    elif changed == "config":
        current = replace(current, config_sha256=digest("changed"))
    elif changed == "environment":
        current = replace(current, environment_sha256=digest("changed"))
    elif changed == "policy":
        gate.policy = replace(gate.policy, delta=0.01)
    elif changed == "build":
        build = replace(build, dataset_id="build.v2")
    elif changed == "audit":
        audit = replace(audit, dataset_id="audit.v2")
    else:
        test = replace(test, dataset_id="test.v2")
    with pytest.raises(CommitmentError, match="stale_commitment_inputs"):
        gate.validate_for_review(receipt, current, build, audit, test)


def test_receipt_is_deterministic_across_observation_and_candidate_order():
    manifests = corpus()
    candidates = (candidate(), candidate("beta"))
    observed = observations(candidates, manifests[1])
    gate = RouterDeploymentGate(policy())
    first = gate.evaluate(candidates, *manifests, observed)
    second = gate.evaluate(tuple(reversed(candidates)), *manifests, tuple(reversed(observed)))
    assert first.to_dict() == second.to_dict()


@pytest.mark.parametrize("field", ["risk_limit", "coverage_limit", "commitment_margin", "delta"])
@pytest.mark.parametrize("value", [-0.1, float("nan"), float("inf"), True, "0.1", None])
def test_invalid_rates_are_rejected(field, value):
    with pytest.raises(CommitmentError):
        policy(**{field: value})


@pytest.mark.parametrize("value", [True, 0, -1, 1.5, "100", 50001])
def test_invalid_sample_counts_are_rejected(value):
    with pytest.raises(CommitmentError, match="invalid_min_cases"):
        policy(min_cases_per_slice=value)


@pytest.mark.parametrize("covered,failed", [(1, False), (True, 0), (False, True), (None, False)])
def test_observations_are_strict_binary_values(covered, failed):
    with pytest.raises(CommitmentError, match="invalid_binary_observation"):
        AuditObservation("alpha", "audit-1", covered, failed)


@pytest.mark.parametrize("value", [-1, float("nan"), float("inf"), True, None])
def test_candidate_cost_is_finite_nonnegative(value):
    with pytest.raises(CommitmentError, match="invalid_candidate_cost"):
        candidate(cost=value)


def test_policy_cannot_drop_strata_and_manifest_types_are_guarded():
    with pytest.raises(CommitmentError, match="all_required_slices_must_be_audited"):
        policy(required_slices=("EN",))
    with pytest.raises(CommitmentError, match="invalid_slice_membership"):
        SampleIdentity("sample", digest("sample"), (["EN"],))
    with pytest.raises(CommitmentError, match="typed_candidate_family_required"):
        RouterDeploymentGate().evaluate([candidate()], *corpus(1), ())
    with pytest.raises(CommitmentError, match="typed_audit_observations_required"):
        RouterDeploymentGate().evaluate((candidate(),), *corpus(1), [])


def test_mutated_frozen_metadata_is_revalidated():
    build, audit, test = corpus(1)
    object.__setattr__(audit.samples[0], "content_sha256", "not-a-hash")
    with pytest.raises(CommitmentError, match="invalid_digest"):
        RouterDeploymentGate().evaluate((candidate(),), build, audit, test, ())
