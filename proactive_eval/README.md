# Proactive and memory evaluation contracts

This directory contains the frozen B00 benchmark contracts and the B01 schema adapters, isolated runner, scorer, and CLI. B00 freezes source datasets, split boundaries, primary outcomes, baseline identity, cost limits, and report schemas.

## Frozen artifacts

- [`dataset-registry.json`](dataset-registry.json) pins dataset revisions, licenses, selected files, hashes, source units, and known exclusions. Raw third-party files live only under the gitignored `memory/benchmark/_public/` cache.
- [`protocol-lock.json`](protocol-lock.json) freezes primary endpoints, denominator rules, preregistered thresholds, cluster bootstrap settings, annotation protocol, and model-call caps.
- [`baseline-lock.json`](baseline-lock.json) records baseline inputs and exact report digests; raw per-case results remain gitignored.
- `schemas/` holds actor-only scenarios, scorer-only gold, and versioned report contracts. Gold is a sidecar to be read by the scorer process; it must never enter actor prompts, embeddings, caches, or initial memory state.
- [`NOTICE.md`](NOTICE.md) records source attribution and handling limits.

## Actor/scorer boundary

An actor scenario contains only the observed prefix, the memory visible at that point, and events already occurred. It has no gold label, future turn, acceptable window, answer, later confirmation, or future memory field. Scorer-only records use a separate schema and storage path. The CLI runs actor and scorer plugins in distinct worker processes: actor IPC contains only one scenario, while scorer IPC contains only its gold sidecar and actor output. Worker environments omit inherited credentials and set `STELLA_HOME` to a marked directory outside the repository. The evaluator rejects unknown fields instead of silently dropping them.

All reports retain total, completed, failed, skipped, and not-applicable counts. Each metric carries its own numerator, denominator, status, and value. An empty denominator is `not_applicable` or `not_run`, never a passing zero.

## Commands

Actor resume fingerprints include the selected actor plugin path alongside the pinned inputs, code commit, dirty-tree digest, protocol, resolved configuration, and seed. Scorer fingerprints include the scorer plugin path and gold hash; changing either plugin rejects resume before reusing results.

Validate frozen adapter output with the exact file hashes recorded when those files were prepared:

```powershell
python -m proactive_eval validate `
  --dataset-id when2speak `
  --scenarios memory/benchmark/_public/proactive_eval/adapted/when2speak-test.jsonl `
  --gold memory/benchmark/_public/proactive_eval/adapted/when2speak-test-gold.jsonl `
  --expected-scenario-sha256 <64-hex> `
  --expected-gold-sha256 <64-hex>
```

For a run, pass the same expected hashes, an isolated home outside the checkout, a run directory outside the checkout or under gitignored storage, and actor/scorer `module:callable` plugins. `--resume` requires the same actor fingerprint and input digest; changed inputs are rejected. An interruption after an external call but before its result checkpoint is recorded as a recovery retry, so possible duplicate calls remain visible.

The Python library's `run_actor_stage` callback is an in-process test seam. Use the CLI worker boundary when running application plugins so scorer gold is not resident in the actor worker.

## B03 PITCH timing audit

Run the scorer-side, turn-window audit with the pinned PITCH file and synthetic opportunity timing profiles:

```powershell
python -m proactive_eval.b03
```

The ignored output is written to `memory/benchmark/_public/proactive_eval/runs/B03/pitch-window-audit.json`. It preserves all 384 candidate IDs and timing outcomes, reports intersection, union, within-group, and `do_not_surface` views, and never sends candidate text or window labels to an actor. Synthetic seconds exercise debounce/TTL ordering only; they are not converted into PITCH elapsed-time labels. The run records the effective debounce, TTL, cooldown, and verification-window constants.

## B05 MemUse / ChMap memory-use benchmark

Raw public files are read from the gitignored `memory/benchmark/_public/proactive_eval/raw/` cache and verified against `dataset-registry.json`. Keep `--workdir` outside the checkout; it contains the isolated `STELLA_HOME`, SQLite stores, checkpoints, and (by default) the report. The model-free retrieval and pack-boundary checks are:

```powershell
python -m proactive_eval.b05 `
  --workdir D:\stella-runs\b05-offline `
  --tasks rank,boundary `
  --rank-channels rule,fts `
  --max-runtime-seconds 1800
```

`rank` evaluates ChMap topic ranking. `boundary` checks MemUse M3 archived/expired, M4 scope/visibility, and M5 observing-candidate exclusion at the production retrieval boundary. Model tasks (`joint`, `pairing`, `m6`) require explicit `--channel`, `--llm-base-url` ending in `/v1`, and `--llm-model`; no historical endpoint or model is selected automatically. `embedding` and `hybrid` also require an explicit embedding endpoint without a `/v1` suffix and an embedding model. `m6` additionally requires explicit `--memory-base-url` and `--memory-model`. A metadata-only `/models` request validates the requested IDs before any model task starts. Set bounded `--max-calls` and `--max-runtime-seconds`; `--resume` requires the exact fingerprint and the same workdir.

The model tasks measure fixed-decision reply content: this branch's participation manager does not read memory content when deciding whether to speak. M1 is an oracle upper-bound condition; MS uses only that MemUse user's earlier-session summaries. These measurements do not certify product behavior or replace B06 blind review and B08 platform acceptance.

## Readiness

B00 freezes the offline protocol and data fingerprints. It does not certify model behavior, real QQ/WebChat delivery, release payloads, or Windows installation. See the date-stamped B00 report and the task state in `progress.md` for the exact run evidence and remaining gates.

### Matched M6 and two-stage judging

`--m6-controls` includes the no-memory M0 for each selected item and reuses its joint checkpoint if present. Without `--memuse-pairs`, `--m6-pairs 72` uses all pairs. Smaller M6 runs select the shortest combined histories. The report separates missing cells from unscored pairs. `--m6-extra-channels embedding hybrid` evaluates both retrieval modes on the same completed write replay. Each contrast shares the primary empty-store M0. Never count channels as independent samples.

Joint uses the original ChMap selection by default (156 of 417 points with all records). Choose `--chmap-selection none` for MemUse only. `--chmap-selection all --chmap-records 0` is a separate exploratory protocol covering every point. Selection, channels, prompt version and judge identity participate in the resume fingerprint.

For machines that can host one model at a time, run generation with the reply model loaded and a distinct planned judge ID. This example assumes a local server and uses placeholders for the model IDs.

```powershell
python -m proactive_eval.b05 --workdir D:\stella-runs\m6-paired --tasks m6 --channel rule --m6-controls --m6-pairs 72 --llm-base-url http://127.0.0.1:8081/v1 --llm-model REPLY --memory-base-url http://127.0.0.1:8081 --memory-model REPLY --defer-judge --judge-model JUDGE --max-calls 2000 --max-runtime-seconds 18000
```

Use the same options with `--resume` on subsequent invocations. `--stop-at-unix` can shorten one invocation without changing the declared budgets. A deferred M6 ingestion interrupted mid-item retains the partial database for diagnosis and retries that item in a fresh directory. Generation reports stay `PARTIAL` while awaiting the judge. Once every generation task is `COMPLETE`, unload the reply model, verify it has exited and load the chosen judge at the declared address.

```powershell
python -m proactive_eval.b05_judge --workdir D:\stella-runs\m6-paired --judge-base-url http://127.0.0.1:8081/v1 --judge-model JUDGE --max-calls 1000
```

Rerun this command to resume. The judge checks model ID, endpoint, source hashes and row counts before scoring. `report/independent_judge.json` contains aggregates. Review generation failures, judge parse failures, embedding failures and actual coverage before interpreting any score. Do not publish private prompts, row-level scores, raw datasets or databases.

### Historical evidence

Run `python -m proactive_eval.audit_evidence COPY.db [COPY2.db ...]` only on closed, standalone SQLite backups. The command rechecks each accepted source span with its saved provenance and current candidate type, verifies the source snapshot against the backup and reports aggregate counts only. It never updates memories or reconstructs the full original consolidation batch. A flag requests review. It does not authorize removal.

## B06 synthetic Chinese dev calibration

Run `python -m proactive_eval.b06 --prepare D:\stella-runs\b06-dev30` with a new directory. Give each independent Chinese-speaking annotator just one of the two local HTML files. They contain the same 30 synthetic contexts in different orders and show a turn at a time. Export progress before closing the page and reload the saved JSON in the same packet. Neither packet includes system outputs, gold labels, evaluation strata or real user data.

For each turn mark whether a reply is welcome (SPEAK, SILENT or AMBIGUOUS), the allowed window and target, memory necessity, and supporting evidence or none. Record permission and rate limits in the window, separately from semantic welcome. Preserve disagreements for a third reviewer. Never infer WAIT or DROP from SILENT.

Run `python -m proactive_eval.b06 --compare A.json B.json` on both completed exports. It requires the same material and guide, every decision and different rater packets. The report gives three-class Cohen's kappa for welcome, disagreement rate, label distributions and decision IDs requiring review. Undefined or below 0.60 means revise guidance and relabel dev. Distinct files cannot establish human independence. This is only the calibration subset. The complete 240 contexts, anonymous paired review of 120 outputs, adjudication and holdout authorization remain separate requirements.
