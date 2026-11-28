# EAON — Edge AI Orchestration Node

Local-first orchestration, evidence-backed memory, Reality Debugger and reproducible
verification. EAON is the umbrella for these experiments and their next integration.

**Consolidated on 20 September 2026.** This repository collects the existing INTEL
runtime, the Knowledge Gap branch, recovered prototype source and project decisions
previously spread across conversations. The modules run independently; they are
not yet one fully integrated assistant.

[Starea proiectului în română](docs/PROJECT_STATUS_RO.md) ·
[Verified status](docs/PROJECT_STATUS.md) · [History](docs/HISTORY.md) ·
[Architecture](docs/ARCHITECTURE.md) · [Roadmap](docs/ROADMAP.md)

## Local run on Windows

Extract the complete reviewed desktop package into its own folder, then open
**Instaleaza-EAON.cmd**, followed by **Porneste-EAON.cmd**. It selects Python
3.12, installs a local `.venv` and starts a loopback text/project UI. Voice is
optional. Existing configuration and databases are preserved; projects, explicit
memory edits, verified backups and restore-to-new-file controls are in the UI.
See [Romanian installation instructions](docs/LOCAL_INSTALL.md).

The [20 November brief](docs/briefs/2026-11-20.md), implemented on 28 November,
adds an opt-in [fact ledger](docs/MEMORY_LEDGER.md) with source deletion,
a statistical [router review gate](docs/ROUTER_COMMITMENT.md), a small retrieval
control, synthetic full-stack replay and bounded [MCP preflight](docs/MCP_BOUNDARY.md).
The router gate does not activate a live policy and MCP execution remains disabled.

The [13 November brief](docs/briefs/2026-11-13.md) maps implemented traced memory,
counterevidence, voice admission and mock workflows to their research sources
and limits. [Evidence cards](docs/EVIDENCE_CARDS.md) preserve v1 journal history
while new events use policy v2.

For manual development setup in a checkout containing this version:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-local.txt
.\.venv\Scripts\python.exe scripts\local_run.py
```

This runs the INTEL gateway and voice interlock tests, starts `main.py --stats`,
and writes a fresh six-sample mock voice report under `benchmarks/voice/runs/`.
Ollama is optional for this check. For an actual local model prompt, start Ollama,
install `llama3`, then run `scripts\local_run.py --prompt "Hello EAON"`.
Full PowerShell pull commands and limits: [EAON local pe Windows](docs/LOCAL_WINDOWS.md).

### Local voice and chat UI

Install `requirements-voice.txt`, run `scripts/setup_voice_model.py` once,
install `llama3` and `mistral` in Ollama, then run `scripts/voice_ui.py`. Open
`http://127.0.0.1:8501` for text chat, push-to-talk microphone transcription
with Sherpa ONNX, and a button that reads replies with your browser voice.
Text, voice and the root CLI share the keyword router, exact-ID gateway, Ollama
chat client and local metadata-only telemetry at `data/telemetry.jsonl`.
The [Windows instructions](docs/LOCAL_WINDOWS.md#interfață-cu-text-și-microfon-local)
include PowerShell commands. This path does not enable always-on listening,
tool execution, or physical device control.

## Start with the SELF loop

Python 3.11+; Genesis needs only the standard library:

```bash
git clone https://github.com/nuvazic-pixel/EAON.git
cd EAON
python scripts/run_module.py genesis think "I want EAON to remember ideas and check assumptions."
python scripts/run_module.py genesis recall "ideas"
python scripts/run_module.py genesis verify
```

This classifies input, retrieves local memory, labels assumptions/risks/tests,
creates a deterministic council-style response and appends hash-linked JSONL records.
It does not call an LLM or execute its suggested next action. The default journal is
`modules/genesis/data/memory.jsonl`, excluded from Git.

### Project continuity

The standard-library continuity kernel keeps project goals, bounded tasks,
source-backed decisions, hypotheses and unknowns across sessions:

```sh
python scripts/run_module.py kernel --db data/continuity.db init
python scripts/run_module.py kernel --db data/continuity.db project demo "Continuity demo"
python scripts/run_module.py kernel --db data/continuity.db recover demo
```

Use a new database path for `init`. See the [operating guide](docs/CONTINUITY_KERNEL.md)
for revisions, checkpoints, memory providers and the Synapse evidence boundary.

To use an existing project in local conversation, start Ollama and run
`python main.py --project-db data/continuity.db --project-id demo`.
The UI's **Proiect** form attaches the same store explicitly. Each turn rereads
verified state; switching or detaching clears previous chat and voice drafts.
The conversation does not write to the journal automatically.

## Recovered components

| Component | Location | What exists |
|---|---|---|
| INTEL orchestration 2.0 | [core](core/), [adapters](adapters/) | Keyword intent, Ollama calls, threat enrichment, risk modes, optional Slack/Jira |
| Knowledge Gap + ingestion 0.1 | [knowledge](knowledge/), [ingestion](ingestion/) | Provenance records, structural gaps, OpenAlex adapter, SQLite store |
| Genesis SELF 0.2 | [modules/genesis](modules/genesis/) | JSONL memory, retrieval, Reality Debugger, deterministic council, CLI |
| Local-first 0.1 | [modules/local_first](modules/local_first/) | Local documents → source evidence → SQLite → extractive/Ollama response |
| Skills 0.1 | [modules/skills](modules/skills/) | Five skill definitions, keyword routing, selected context loading |
| Cognitive Twin Genesis 0.1 | [modules/cognitive_twin](modules/cognitive_twin/) | FastAPI/PostgreSQL graph, evidence, hypotheses, feedback, snapshots |
| Voice C3/A1/B2 | [benchmarks/voice](benchmarks/voice/) | RO/DE/EN scoring, wake metrics, stage latencies, State Journal |
| MetaBench 0.1 | [benchmarks/metabench](benchmarks/metabench/) | Seeded cognitive tasks, mock/Ollama adapters, JSON/HTML reports |
| BHIDT verification 0.4 | [integrations/bhidt](integrations/bhidt/) | Recompute vs journal, fingerprint, four verdicts, EAON evidence adapter |
| CIE contracts 0.1 | [modules/cie](modules/cie/) | Typed proposals, blind critique, evidence provenance gate |
| ENCR policy 0.1 | [modules/governance](modules/governance/) | Deterministic policy decisions; no executor or OS permissions |
| BioLab M0 | [modules/biolab](modules/biolab/) | Synthetic observations, strict validation, reproducible audit hashes |
| EAON-Red | [research/eaon_red](research/eaon_red/) | Offline security-benchmark search source; SDK not bundled |
| Cognitive graph schema | [schemas/cognitive_graph_v0_1.json](schemas/cognitive_graph_v0_1.json) | Reusable schema without the populated personal profile |

Versions belong to their original components. INTEL `2.0`, SELF `0.2`, local-first
`0.1` and BHIDT `0.4` are not a single linear EAON release sequence.

## Other entry points

```bash
# Local documents and SQLite; probes local Ollama by default
python scripts/run_module.py local-first ingest examples/seed.md
python scripts/run_module.py local-first ask "Does evidence tracking improve auditability?"

# Skill selection demo; no model invocation
python scripts/run_module.py skills

# Synthetic voice harness, not a microphone/ASR measurement
python scripts/run_module.py voice run --manifest examples/manifest.csv --output runs/smoke --adapter mock
python scripts/run_module.py voice verify runs/smoke/state-journal.jsonl
```

The launcher selects a separate process, import root and working directory for each
package. Relative input/output paths resolve inside that module. Several historical
packages are named `eaon`; do not install them together in one environment.
See [reproduction instructions](docs/REPRODUCING.md) for dependencies and other modules.

## Verification

Use Python 3.12+ for the complete captured verification environment:

```bash
python -m venv .venv
# Activate .venv for your operating system, then:
python -m pip install -r requirements-verify.txt
python scripts/verify_workspace.py
```

The workspace verifier runs isolated suites, including CIE/ENCR in the root
suite and BioLab separately. It reports failures and missing dependencies explicitly. The [verification report](docs/VERIFICATION.md) captures the earlier
recovery baseline and its limits.
Mock tests do not establish live speech accuracy, model quality, database deployment
or real-world safety.

## Project direction

The local continuity kernel now provides confirmed memory, hypotheses and
unknowns, project state cards, one active goal, bounded tasks, evidence retrieval
and explicit verification/checkpoints. The root CLI and voice/chat UI can attach
a project for each local conversation. Connecting the remaining independent
modules to that kernel remains further integration work.

The [voice/interlock protocol](docs/topics/VOICE_AND_SAFETY.md),
[memory design](docs/topics/MEMORY_AND_CONTINUITY.md),
[integration register](docs/topics/INTEGRATIONS.md) and
[research layer](docs/topics/RESEARCH.md) preserve the agreed updates and their
implementation status. No consciousness, AGI, multiverse detection or universal
scientific-discovery capability is claimed.

The voice benchmark module has an isolated mock-only interlock policy and
adversarial tests. Its network-boundary test double does not verify real OS
isolation. The local UI shares the root orchestrator and telemetry, and uses
live Sherpa ONNX transcription. It does not use the benchmark interlock or
physical-tool path.
The root INTEL path now rejects missing/unknown model IDs and failed model calls
instead of returning a fabricated successful response.

## Provenance and privacy

[Recovery notes](docs/RECOVERY.md) describe sources, unavailable pieces, privacy
edits and preserved Git history. The [artifact manifest](docs/recovery/artifacts.json)
records archive and source-file hashes. Private memories, recordings, credentials,
populated personal graphs and generated caches are excluded.

The April baseline used **Emergent Autonomous Orchestration Network**. Its
[historical README](docs/legacy/README_INTEL_2_0.md) is retained; the current project
name is **Edge AI Orchestration Node**.

## Consolidation update — 30 October 2026

CIE and ENCR v0.1 plus BioLab M0 are included as independent experiments.
The adaptive cloud router remains on its feature branch pending adapter and
constraint fixes. Existing UI/CLI model dispatch is unchanged.
See [integration provenance and acceptance](docs/CONSOLIDATION_2026_10_30.md).
