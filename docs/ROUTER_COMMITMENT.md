# Offline router deployment commitment

`core/router_commitment.py` implements a conservative, deterministic statistical
review gate inspired by the brief's MARC direction. It does **not** reproduce the
paper's algorithm, learn a router, install models, or grant live routing authority.
The existing deterministic router remains authoritative.

## Inputs and data separation

- `SampleIdentity`: stable sample ID, SHA-256 of the immutable case content, and
  declared slice membership. Never put prompt contents or credentials in IDs.
- `DatasetManifest`: explicitly `build`, `audit`, or `untouched_test`. IDs **and**
  content digests must be unique within and disjoint across all three partitions.
- `CandidateIdentity`: candidate ID, configuration digest, environment digest,
  and a finite nonnegative declared `cost_per_case` in a consistent unit.
- `AuditObservation`: candidate/sample ID and exact Boolean `covered`/`failed`.
  Failure is measured only for covered cases. An abstention is not a success.
  There must be one result per candidate per declared audit case. Missing results
  defer; duplicate results or outcomes from another partition are rejected.
- `CommitmentPolicy`: explicit risk limit, coverage limit, commitment margin,
  confidence delta and minimum cases. The finite required slices are always
  `RO`, `DE`, `EN`, `tool_use`, and `privacy_sensitive`; none can be dropped.

The untouched test enters this API **only as identity metadata**, never outcomes.
Do not tune on that set or relabel its cases as audit data. Supplying an original
test ID or content digest in the audit split is rejected. Hashes bind supplied
identities; they do not establish that a caller honestly hashed or labeled cases.
Keep the raw test outcomes outside the commitment process. Conduct a separate
post-review test without recycling the test set into tuning/audit.

## Finite-sample rule

Declare the entire candidate family, policy, costs, sample definitions, failure
criterion, and slice labels before observing audit outcomes. Audit cases must be
independent, representative draws for the target distribution; duplicated IDs or
content are rejected, but the code cannot detect semantic correlation, hidden
duplicates, manipulated labels, or distribution drift.

For `C` candidates and `S = 5` slices, the gate reserves failure probability
`delta / (2*C*S)` for each one-sided bound. In a candidate/slice with `n` audit
cases, `m` covered cases and `k` failures among covered cases:

```text
a = log(2*C*S / delta)
risk_upper     = min(1, k/m + sqrt(a / (2*m)))
coverage_lower = max(0, m/n - sqrt(a / (2*n)))
```

These are one-sided Hoeffding bounds. The union bound covers both metrics for
every declared candidate and slice; slices may overlap. Risk is conditional on
coverage. Zero covered cases yield risk upper bound 1. Zero cases yield coverage
lower bound 0. Both `n` and `m` must meet `min_cases_per_slice`.

Every slice must simultaneously satisfy:

```text
risk_upper     <= risk_limit - commitment_margin
coverage_lower >= coverage_limit + commitment_margin
```

A good overall average cannot override one failing slice. Small or ambiguous
samples yield `SHADOW_ONLY` with a machine-readable `defer_reason`. A feasible
candidate becomes `REVIEW_ELIGIBLE`; the cheapest declared feasible candidate is
selected, with candidate ID as a deterministic tie-break. Costs are supplied
metadata, not independently measured benchmark evidence.

This guarantee is for one predeclared family and audit. Repeated adaptive trials,
adding candidates after seeing results, changing policy after seeing results, or
optional stopping invalidate that interpretation unless a separate protocol
accounts for the full search. The gate does not certify those procedures.

The defaults (`risk_limit=.05`, `coverage_limit=.90`, margin `.01`, delta `.05`,
minimum 100) deliberately defer small perfect audits. For example, with one
candidate, zero failures and full coverage, the risk requirement alone needs at
least 1,656 independent covered cases in **each** slice under this bound.

## API and receipts

```python
from core.router_commitment import CommitmentPolicy, RouterDeploymentGate

gate = RouterDeploymentGate(CommitmentPolicy())
decision = gate.evaluate(candidates, build_manifest, audit_manifest,
                         untouched_test_manifest, audit_observations)
review_bundle = decision.to_dict()  # metadata and finite-sample bounds only

# Validate against the CURRENT pinned inputs immediately before manual review.
# This is still not permission to activate a live candidate.
receipt = decision.receipts[0]
gate.validate_for_review(receipt, current_candidate, build_manifest,
                         audit_manifest, untouched_test_manifest)
```

Inputs are the typed frozen records above; candidate and observation collections
are tuples. See `tests/test_router_commitment.py` for executable examples.

Each immutable receipt binds candidate, configuration, environment, policy,
build/audit/test manifests, the complete candidate family and audit observations.
It includes `audit_set_hash`, limits, margin, delta, multiplicity, per-slice bounds,
status and defer reason. Canonical hashes and serialized results are deterministic.

The same gate instance authenticates issued receipts with a private process-local
HMAC. Changed inputs, forged receipts, altered public hashes, and serialized
metadata cannot pass `validate_for_review`. This is an accidental/stale-input
guard inside the trusted Python process, **not** a durable signature or security
boundary against code that can inspect process memory. Serialized receipts must
be re-evaluated from the pinned audit inputs in a fresh gate. No receipt has live
activation authority; manual review and a separately verified integration remain
necessary.

Verification: `python -m pytest tests/test_router_commitment.py -q` covers dataset
separation, stratum failure despite a good mean, insufficient evidence,
multiplicity, strict input types, stale configuration and receipt tampering.
