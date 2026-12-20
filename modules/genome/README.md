# EAON GENESIS v0.3 — GENOME (Phase 0)

An isolated local-first experiment alongside Genesis SELF v0.2. It measures
bounded composition of locally authored algorithms, not AGI or autonomous
modification of EAON. Python 3.11+; standard library only.

## Run

From the repository root:

```bash
python -m unittest discover -s modules/genome -v
python modules/genome/genome.py --output genome-report.json
```

The report is deterministic, including a SHA-256 digest of the canonical
payload without its digest field. The digest is an integrity checksum, not a
signature. Output files must not already exist. No network or paid API calls
occur during the benchmark.

## What is actually composed

Capability gap (explicitly defined for Phase 0): reduce node expansions for
optimal weighted-grid planning. The composer enumerates a local min-heap
frontier with zero (Dijkstra baseline) or Manhattan (A*) heuristic.
Both are optimal under the benchmark's four-neighbor grid with positive
integer entry costs. The independent Bellman-Ford oracle checks optimal
cost and the verifier checks route validity. Selection uses 21 training
cases only; 21 separately generated validation cases check the selected
composition. This fixed validation set is not secret or evidence of
generalization to real projects. No arbitrary code, package installation,
subprocesses or dynamic imports are permitted by the experiment.

Captured run:

| Metric | Baseline | Selected |
| --- | ---: | ---: |
| Training verified | 21/21 | 21/21 |
| Training expanded nodes | 1576 | 1417 |
| Validation verified | 21/21 | 21/21 |
| Validation expanded nodes | 1256 | 1196 |

Reduction: **4.78% expanded nodes**, not measured latency.
Decision: `PROPOSE_FOR_HUMAN_REVIEW`. 18 module tests passed.
A failed baseline/candidate verification rejects the proposal; no gain
returns NO_IMPROVEMENT. No action applies the proposal automatically.

## External discovery (separate from execution)

`catalog.json` contains two real GitHub repository names and pinned commit
SHAs retrieved using GitHub search and commit lookup on 2026-12-18:
[python-pathfinding](https://github.com/brean/python-pathfinding/tree/e271d46f53b39081b5ee33036f875c42f07d5f52)
and [python-astar](https://github.com/jrialland/python-astar/tree/15b3dcf1c699a144e68abfbdb4efec2be4bb25c5).
These are candidate metadata only, not imported implementations. No license,
dependency, security or correctness review was performed for these candidates.
No code from these repositories was copied, downloaded or executed by GENOME.

Optional explicit GitHub public discovery (requires network):

```bash
python modules/genome/discover.py --output discovered.json
python modules/genome/genome.py --catalog discovered.json --output discovered-report.json
```

Discovery uses a fixed public pathfinding query, up to 5 candidates,
unauthenticated read-only requests, no redirects and bounded response sizes.
It pins commit IDs and rejects incomplete/invalid responses. It never uses
tokens, sends personal memory, fetches source content or trusts approval
fields. Errors do not fall back to fabricated search results. The HTTP
adapter was tested with mock responses; live discovery in this execution
environment was not verified. The included catalog was obtained separately
with the GitHub connector. Changing the catalog does not change benchmark
algorithms; the registry is currently evidence-only.

## Next phase (not implemented)

1. Define typed capability contracts and candidate compatibility constraints.
2. Perform license, provenance and dependency review of selected source.
3. Build isolated, resource-limited test environment with no secrets or
   network for reviewed third-party components; independently validate isolation.
4. Add additional domains and unseen tasks with independent verification.
5. Produce human-reviewed versioned integration proposals for SELF. Keep SELF
   unchanged until a separate reviewed change is approved.

No self-modification, AGI, external algorithm integration, genuine sandbox
or real world performance is claimed in this phase.
