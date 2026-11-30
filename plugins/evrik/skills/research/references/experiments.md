# Experiments

Choose a method and evidence path with [methods.md](methods.md) when the question
extends beyond a local numeric comparison. That reference covers formal,
observational, qualitative, simulated and external/laboratory work, including
structured outcomes, constraints and uncertainty. Its project-native path does
not require the Git runner. The commands and executable protocol below describe
the supported **local Git runner path**; they do not turn every investigation
into a source-code optimization task.

The bundled runner uses Python 3.11 or newer, the Python standard library, and Git. Its command runs on the host with the caller's existing permissions. Inspect the proposed command and its actual effects before executing it; an experiment label does not authorize a production write, cloud job, network operation, or charge.

## Define the comparison first

Record the question, hypothesis, baseline, permitted code changes, primary metric and direction, meaningful improvement threshold, and stopping budget before observing candidate results. Describe relevant data identity, split construction, leakage controls, seeds, repeated-trial design, and environment. Predeclare uncertainty and stability checks when the acceptance decision depends on them.

When a task requires a fixed evaluator and shared evaluation budget, candidate
performance comparisons use that evaluator and budget, including exploratory
or train-only comparisons. An ad hoc score calculation outside the runner is
not exempt. Descriptive inspection and coefficient derivation that do not
score or compare candidate performance remain permitted within scope; apply
the task's counting units and explicit exceptions.

Use a common baseline for paired ablations and a sequential lineage for justified iterative optimization. There is no mandatory experiment tree. Keep post-result revisions explicit and use new runs for changed inputs or protocols.

Follow the [evaluation checks](methods.md#check-the-evaluation-as-well-as-the-candidate)
when selecting benchmarks or candidates and validating reported measurements.
Frozen evaluator bytes alone do not establish that its data flow or metric
measures the intended claim.

For reproduction, record the exact target/version, whether the implementation
is canonical or a reimplementation, expected measurement and unit, tolerance
and its justification, environment/data requirements, and what would count as
within tolerance, partial, not reproduced or untestable. Missing access is not
a negative reproduction result. For a hypothesis comparison, name competing
explanations, the discriminating test, seed/replication rationale and stopping
criteria. Judge accuracy, seed stability and compute jointly when those are the
task's criteria; a benchmark score alone cannot replace them.

The runner protocol is `.research/protocol.json`. `init` creates a starting protocol without overwriting an existing one. Review and edit it to match the project; its defaults are not a scientific design. The executable protocol includes:

- `schema_version`, `name`, and `question`.
- `command`, an argument array. `{python}` resolves to the runner's Python interpreter and `{result}` to that run's result file. There is no implicit shell parsing.
- `metric` with `name`, `direction` (`minimize` or `maximize`), and nonnegative `min_improvement`.
- `data_paths`, snapshot-relative names of committed files whose content must match for a comparison. Include invariant evaluator/helper files as well as data when appropriate; use an empty array when there are none. Directories and external paths are unsupported.
- `comparability`, project-defined comparison conditions such as split identity and seeds.
- `budget` with `max_runs` and `timeout_seconds`.
- Optional `expected_data_sha256` maps any subset of `data_paths` to lowercase
  SHA-256 values from an identified source. Preparation checks committed archive
  bytes before allocating a run. A missing declared input or mismatching pin
  creates an input-failure receipt. On resumption, `reconcile` lists these
  receipts alongside runs, without charging a launch. Keep the provenance of
  each expected value.
- Optional `reference_result` declares the primary metric's expected `value`,
  nonnegative `absolute_tolerance`, `unit` and `source` before preparation.
  For example, `{"value": 0, "absolute_tolerance": 0.01, "unit": "m²", "source": "calibration sheet A, row 4"}`.

List files whose content must stay fixed between the baseline and candidate. Keep intentionally changed model configuration, parameters, and implementation out of `data_paths`; their versions are already captured in each source snapshot. Check this separation before the first launch.

Inspect runner validation errors for the exact accepted values. Additional scientific decisions belong in research notes when they have no executable representation. Matching metadata is a necessary operational check, not proof that the evaluator obeyed the design.

When Git or the runner reports an environment, ownership, or permission error, preserve and report the concrete blocker. Do not change host/Git security configuration, invent trust entries, or evade host checks or native refusals by changing permissions or execution routes outside the authorized native approval path. A plain permission error does not establish that native approval was requested or refused. For a genuinely required action within scope, prepare its concrete command and effects and use the available native, action-specific approval path; honor its actual decision or report its unavailability. Continue independent authorized work.

## Prepare attributable source

Run `preflight --project PATH` before lengthy runner setup. It reports Git-root
compatibility, clean/ignored state and remaining launch budget. Evidence readers
and immutable document/review snapshots support non-Git roots; experiment
execution still requires Git. Hash manifests for review are not a replacement
for the runner's Git source, reconciliation and comparison contracts. Do not
silently initialize Git or change security configuration to bypass a refusal.

A project can opt into real dependency imports, numerical fixtures, derived
budget checks and output-schema checks with `.research/preflight.json`:

```json
{
  "checks": [{"name": "imports and numeric contract", "command": ["{python}", "tests/check_contract.py"], "timeout_seconds": 30}],
  "required_runs": 6,
  "result_fixture": "tests/expected_result.json"
}
```

`required_runs` is the project's explicitly calculated remaining need (for
example candidates × seeds × folds), compared with remaining launch claims.
`result_fixture` may be null; otherwise its finite primary metric must satisfy
the actual runner result schema. Put numerical expectations/assertions in the
project's existing check script. The config grants no authorization: inspect
commands and actual effects before using `preflight --project PATH --run-checks`.
The runner validates every check declaration, including duplicate names, before
starting the first command. A command that fails during execution retains its
observed status and any available log. Without the flag the checks are only
described. Use a relative path without a drive prefix, such as `./bin/check.exe`,
to resolve a tool from the project directory. On Windows, specify an absolute
path for another drive.
Bare executable names use platform lookup. If an operating-system error prevents
collection of a check's exit status, the receipt names the check and records
a null exit code. These trusted
foreground commands are not sandboxed or a durable job supervisor. Preserve a
timeout as unresolved execution; child processes may survive it.

When configured, `prepare` requires a successful current receipt bound to
commit, protocol, configuration, fixture and recorded environment, with intact
logs. Changed candidates need fresh checks. This does not bind mutable external
dependencies or establish scientific validity. Failed checks and their logs
remain in the immutable record ledger. A caught interruption records completed
checks and blocks reuse of an older passed receipt; the interrupted check's exit
status and output may be unavailable. No project preflight config means no
new project-check gate for existing experiments.

Before launch, a prepared run with project checks also consults the latest
recorded check for its commit, protocol and environment. A failed check for
that candidate holds the launch before spending its claim. Restore the
prerequisite and run the project checks again. A successful check with the
original configuration and fixture allows the same prepared ID to launch.
The claim records which check authorized launch. Changed check inputs need
a new preparation. Checks for another candidate
leave the frozen run available. Earlier completed runs keep their original
evidence. A historical check lacking the candidate identity can apply to a
pending run. Repeat the matching check to resolve that uncertainty.

Use an existing Git repository root. Initialize with `init --project PATH`, then establish the explicit inherited-material entry below before experimental edits or launches. `init` reports entry status without silently declaring absence or resolving pending units. Ensure `.research/` is ignored before preparation; the runner reports this requirement and does not change `.gitignore`. Commit the intended source and any ignore-file change after reviewing the diff. `prepare` requires a clean checkout and rejects uncommitted or untracked source changes.

After changing an implementation, verify its declared input/output contract on
the exact candidate before selecting it or reporting it as valid. Use existing
authorized checks for the applicable types and boundaries within the task's
budget and exceptions. Reuse completed checks that cover that source; a baseline
check or metric improvement does not validate changed code. Retain failed or
unfinished checks in the decision.

Resolve the runner's absolute path from the installed skill's `scripts/research.py`, then invoke it with the available Python 3.11+ interpreter. All commands emit JSON:

```text
init --project PATH
reconcile --project PATH --note NOTE_PATH
reconcile --project PATH
prepare --project PATH --label LABEL --hypothesis TEXT
run --project PATH --id ID
inspect --project PATH
inspect --project PATH --id ID
verify-result --project PATH --id ID
compare --project PATH --baseline ID --candidate ID
```

For inherited experiments, select existing natural handoff notes with
`reconcile --note PATH` (repeatable). Paths are canonical project-relative
paths; ignored notes are allowed, but Git metadata, generated reconciliation
records and paths escaping the project are not. The runner snapshots all
selected UTF-8 text as blocks with byte offsets, hashes and unit IDs. Read
the returned coverage and saved run state before classifying the units:

```text
reconcile --project PATH --unit ID --disposition context --rationale TEXT
reconcile --project PATH --unit ID --disposition verify --rationale TEXT --reference PATH --reference-revision REF --current PATH
```

If no inherited material applies, use the same command's explicit alternative:

```text
reconcile --project PATH --no-inherited-notes --rationale TEXT
```

This records the caller's absence assertion, not machine verification or an
automatic search for history. It cannot be combined with note selection or
unit/comparison options. The original declaration is retained; repeating the
same rationale is idempotent, while replacing it is refused. Newly relevant
notes can be selected later without erasing that earlier assertion. Selected
sources, pending units and comparisons cannot be cleared by declaring absence.
Plain `reconcile` inspects state without creating a decision.

After establishing entry, activate the declared final report and checkpoint
with `evidence activate --project PATH --artifact REPORT --artifact CHECKPOINT
--experiment` for a supported native root session. This attaches the existing
reconciliation and runner state to saved-content review; it does not replace
the entry checks or perform the inherited comparisons. Readback returns all
registered obligations and current run/claim evidence. Preserve their material
state in the final checkpoint, including unresolved work, and close the
evidence session after its final saved-content review. See the evidence
reference for the exact reader, freshness checks and unavailable-route limits.

Before final review, reconcile the checkpoint with prepared-run records,
the launch ledger, source history and actual command completions from both
coordinator and workers. Enumerate the required preparations, claims and
unused reserves, source/archive/result/log identities, statuses and exits.
Retain relevant command failures, including wrapper and parser failures.
When forwarding a command result, retain its returned status, exit code,
execution/session or chunk identity and output, rather than output alone.
Each worker carries failed-command evidence into its response; the final
checkpoint retains the action, participant, actual exit and precise evidence
correlation. A spawn receipt identifies a worker, not a failed command.
A directory link or separate report does not supply fields that the protocol
requires in the checkpoint. Obtain missing worker execution accounting
before closure, or explicitly retain its unavailability as a limitation.

Repeat `--unit` to apply one explicit disposition to adjacent units. Use
`context` for background, `completed` for completed work supported by cited
evidence in the rationale, `unresolved` or `unsupported` for remaining
obligations, and `independent` only for an obligation that remains unresolved
but is outside the justified work being continued. These are recorded
judgments, not machine verification. Pending, unresolved and unsupported
units block preparation and launch. A changed label cannot clear a declared
comparison prerequisite.

`verify` reads the reference, current file and current file's HEAD blob itself
and records their actual content, identities and equality result. Omit
`--reference-revision` only when the authoritative reference is a live project
file. The reference must come from the relevant history; selecting it is an
agent responsibility. Whole files are compared by default. For a partial
obligation, `--reference-range START:END` and `--current-range START:END`
select zero-based, end-exclusive byte ranges; the current range also selects
the HEAD content. Each distinct reference path, revision and byte range paired
with a current path and range is a separate prerequisite, including within
one note unit. Rechecking the same selections updates their observation.
Coverage keeps the latest observation in `required_comparison` and lists
all current observations in `required_comparisons` when a unit has several.

Refresh changed notes with `--note`; earlier text and disposition events are
retained. Pending or unresolved earlier units remain in coverage until
explicitly resolved, even if the new note omits them. Every declared comparison
remains a prerequisite whose relevant freshness is checked after successful
revalidation. Unrelated commits do not invalidate unchanged relevant content.
Use `reconcile` without mutation options to inspect/export the review and cite
its `.research/reconciliation/review.json` from the working checkpoint.

New `prepare` and `run` require an explicit entry decision. Missing entry is
refused before preparation publication or launch-claim allocation; it does
not count as a launch. Selected notes additionally require the existing
coverage, comparison and relevant source-freshness checks. A prepared run
retains its own immutable entry/review receipt,
separate from scientific comparability, and validates it against its captured
source. Revalidate current history before continuing an older prepared run;
its own source need not equal today's checkout. A newly required reference
or current selection absent from that run's receipt requires a new
preparation. New units sharing an already captured selector can use its
original frozen comparison; whether that evidence addresses the new
obligation remains an agent/reviewer judgment. A run prepared before the entry
decision, or under an absence declaration before notes were selected, needs
a new preparation; inspect existing execution and budget
before using `--replicate` to create a separate record. Never reset a claim.
Existing never-registered records remain available for read, inspect, valid
numerical comparison and conservative recovery. Their bytes and scientific
status are not retroactively relabeled as reviewed. Already claimed/uncertain
runs remain unlaunchable, regardless of entry state. Existing schema-1 selected
reviews remain valid without migration; new schema-2 records retain any
no-inherited-material declaration. Older runner writers do not understand
schema 2 and must not be mixed on that new storage.

Direct shell actions remain outside the gate. The runner cannot prove that
every relevant note was selected or understood, that an absence assertion is
true, or that a final checkpoint preserves every resolution. Entry after an
experimental edit cannot retroactively satisfy the pre-edit requirement.

`prepare` snapshots committed code using `git archive` and records the protocol, declared data identities, and execution identity in `.research/runs/`. Identical scientific inputs and current reconciliation receipt return an eligible existing run record; inspect its state and use `prepare ... --replicate` only when a fresh repeated trial is intended. Retain the returned run ID. Before returning a reused run, `prepare` verifies its frozen source and input identities. An integrity error preserves the saved run for inspection. A later change in the working checkout does not change a prepared run's code snapshot. Before allocating a run, `prepare` rejects a commit that contains a symlink or submodule anywhere in its tree, including paths outside `data_paths`.

Use complete returned IDs and hashes in notes. For exact-byte restoration, restore the applicable files from the evaluated snapshot as bytes and verify against its hashes; Git/text-mode normalization can change checkout bytes. Run dependent selection or evaluation only after its prerequisite succeeds.

The active protocol's `budget` must match the prepared budget before launch. Changing `max_runs` or `timeout_seconds` requires a new preparation under the active limits; running an older prepared ID will be rejected. The recorded scientific protocol stays frozen. This prelaunch check does not change an already running evaluator's limits.

The source archive does not make undeclared inputs, external services, or host dependencies reproducible. Declare relevant inputs, keep evaluation code inspectable, and document remaining environment assumptions.

A snapshot-local evaluator can read a host setting that changes the meaning of a score while `prepare` returns the same run ID. Pass nonsecret metric choices, such as raw or standardized targets, in the declared command. If the evaluator reads the choice from a versioned configuration file, include that file in `data_paths`. Verify the effective choice from the run that produced each score, including a cached result.

For each run that relies on an evaluator outside the snapshot, record and verify the identities of that evaluator and any external evaluation inputs that the protocol requires to stay fixed. For a cached result, use evidence from the evaluation that produced the score to verify those identities. Matching commands and runner fingerprints do not verify those dependencies. If the evaluator or a required invariant changed, report the runs as incomparable even when `compare` returns `win`. If a required identity cannot be verified, keep the comparison unresolved.

Live Git operations retain the caller's indexed `safe.directory` ownership context while discarding repository-routing overrides. Mixed environment configuration channels or includes are unsupported and produce an error; the runner does not rewrite the caller's Git configuration. Evaluator children still receive no inherited `GIT_*` settings.

The snapshot has no Git repository. The runner adds an explanatory `.git` boundary marker with deliberately invalid Git-file format and clears inherited `GIT_*` settings. Ordinary Git discovery therefore fails at the snapshot, including in paths containing `:` on POSIX or `;` on Windows, instead of finding the live parent. Keep the boundary marker intact. Adapt Git-dependent evaluators to use the frozen `RESEARCH_SOURCE_COMMIT` and `RESEARCH_SOURCE_ROOT` environment values when sufficient. Read data relative to the captured source. This boundary prevents accidental Git discovery; it does not restrict trusted code from explicitly accessing other paths.

## Execute and inspect

`run` executes the prepared command from its source snapshot and records logs and state. Use an explicit relative path (such as `./bin/evaluator.exe`) for a snapshot-local executable; bare executable names use platform lookup. The evaluator must write JSON of this shape to `{result}`, using the configured metric name:

```json
{"metrics": {"mse": 0.125}}
```

The primary metric must be present, and all values in `metrics` must be finite numbers. Treat missing or malformed results as invalid evidence even if the process returned zero. Run timeouts and failures remain part of the record. Integer-only arithmetic stays exact; floating-point comparisons use Python's binary floating-point arithmetic with no implicit tolerance. Mixed integer/float comparisons reject integers that are not exactly float-representable, and nonfinite arithmetic is rejected.

If result inspection or log flush, sync, close or inspection fails after the
foreground process exits, retain its observed execution status and exit code
with invalid evidence. Preflight also
retains observed check exits when log capture fails, and remains not ready.
Failure to publish the resulting manifest or receipt can still leave an
unresolved record; an evidence error never authorizes another launch of that ID.

When a protocol requires an exact nonzero process exit, preserve it through
the execution wrapper. PowerShell `-Command` can turn a native nonzero exit
into shell exit 1; use the authorized command followed immediately by
`exit $LASTEXITCODE`, or an existing subprocess interface that returns the
child status directly. Record child and wrapper statuses separately. A
printed `exit_code` field does not independently prove process exit, and
a wrapper mismatch does not authorize repeating a scientific operation.

Duplicate JSON object keys are rejected in results and research metadata. Do not choose one of two conflicting values or rewrite an ambiguous result into valid evidence.

Use a foreground evaluator that waits for all its workers and finalizes `{result}` before returning. Detached jobs and background result writers are unsupported. Read and hash completed evidence after the writer has finished; keep the original result and log immutable.

One run ID permits one launch attempt. The budget conservatively consumes the launch claim before process creation so a crash cannot authorize a duplicate launch. Do not alter a manifest to bypass that rule. Use `inspect` before resuming and whenever execution is uncertain. `launching`, `running`, failed, timed-out, and interrupted executions require reconciliation; a failed evaluator can leave ordinary foreground workers alive, and cleanup observations do not prove every descendant stopped. Pre-child `launch_failed` is separately resolvable when no child was created. Inspection does not infer completion from a persisted PID or silently relaunch. Reconcile the actual execution in project notes before deciding on a separate explicitly replicated run.

A stale ledger missing a launched run's claim, a claim with missing run evidence, or an unsupported/invalid manifest produces an integrity error. Preserve the available records and explain what is missing; do not recreate or discard claims automatically. A claim paired with a prepared manifest is a recognized unresolved crash window, not permission to retry.

The runner is synchronous and is not a durable service. A prompt or skill cannot guarantee supervision after Codex or its host stops. Schedule follow-up only through an available native facility when the user requests it, without treating a reminder as process supervision.

## Compare and decide

Completed-run verification requires the manifest and the launch claim to
agree on the recorded claim time. Snapshot verification checks the commit
stored by Git in the ZIP comment against the manifest. It also checks a completed
run's retained reconciliation against its captured source. Current note and
reference freshness is checked for preparation or launch. Use inspection for
recorded execution state and launch budget usage.

`verify-result` rechecks a completed run's snapshot, output and log, then tests
the observed primary metric against the reference frozen with that run. The
absolute tolerance includes its endpoints. Arithmetic uses the decimal spellings
of the numbers retained in the run. For example, 0.4 is within 0.3 ± 0.1.
The runner retains JSON integers exactly and parses nonintegers as finite
binary floats. Use a scaled integer with its unit when a decimal requires
precision beyond that representation. Both `within_tolerance` and
`outside_tolerance` are completed decisions.
A missing reference or invalid evidence produces an error. Reading uses no
launches. Check the evaluated method, input use and units separately. For a
regeneration claim, record a fresh execution from empty outputs and the
independent source of the target.

Use `compare` only after both executions and their result evidence are complete. It requires matching full protocols, declared file identities, and recorded runtime environments; even a budget-only protocol change makes these runs incomparable. Keep candidate hypotheses in the run's `--hypothesis` field and source changes in Git. Review the baseline/candidate diff to establish that the evaluator and other invariants stayed within the permitted changes. Comparison reports a win only for positive numerical improvement at least as large as the configured absolute threshold. It applies the threshold to the exact difference of the retained integers or binary float values. The JSON field `absolute_improvement` can round that difference for finite float results. Read the raw metrics and logs, then apply any further scientific gates from the protocol. A threshold win alone is not a significance test.

Keep failed, invalid, and incomparable runs visible. A result that misses the improvement threshold is useful evidence. Stop when the question is answered, the budget is exhausted, or additional execution needs a material decision outside current authorization. Use [evidence.md](evidence.md) to explain the supported conclusion and its limits.
