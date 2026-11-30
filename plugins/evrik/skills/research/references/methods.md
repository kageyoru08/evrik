# Investigation methods

Use this reference for a broad research goal, an unfamiliar domain, or a question
whose evidence is not a single comparable numeric score. Use the project's
existing scientific workflow and tools when they fit. A domain label does not
select a method; the question, observable evidence and decision do.

## Turn a goal into a testable investigation

For a consequential open question, keep a compact investigation table in the
current working record. A focused task may need only one row. Do not create a
second checkpoint or require a fixed number of agents, hypotheses or iterations.

| Hypothesis or proposed explanation | Evidence and strongest alternative | Distinguishing prediction/test | Feasibility, cost and constraints | Observation and decision |
| --- | --- | --- | --- | --- |
| Claim with scope and units | Source/version and contrary evidence | Expected result under each explanation; what would overturn the claim | Available data/tools, authorized effects, budget and stopping rule | Actual evidence reference; retain, reject, revise, unresolved or stop |

Generate a small set of materially different explanations or approaches when
the question is open. Check relevant prior work, known failure modes and a simple
baseline before selecting one. An unsuccessful search does not establish novelty.
Prefer the feasible test that most directly separates the live explanations;
do not optimize an easy proxy merely because it produces a score. Record the
prediction and decision rule before looking at candidate results. If the method,
data, oracle or physical access is missing, complete useful independent work and
name the missing prerequisite instead of inventing an observation.

Give the simplest competing method the same data and evaluation budget. Record
which assumption both explanations share. Where feasible, withhold or reverse
one decisive observation and predict the decision under each condition, including
a tie. Keep the first result even when the baseline wins. When the truth is
known and a method predicts intervals, check their empirical coverage and report
the number of independent cases. When comparing intervals, evaluate their
width or a prespecified interval score as well as coverage. If the claim is about
a subgroup or adaptively selected candidates, record the selection rule and
check coverage on independent cases from that population. Report which coverage
a guarantee provides and whether selection preserves its assumptions.

For iterative search, compare scores at the same cutoff and with the same
opportunity to select a result. Identify the last candidate, the best one
available at that cutoff, and any later peak when they give different answers.
If one candidate must serve a whole group, report the score of the actual
group choice and the information available when it was chosen. For a hindsight
bound, maximize over feasible group choices and identify any looser bound
obtained by choosing separately for each item.

For a model check, identify which sampled settings distinguish the proposed
law from each alternative at the measurement resolution. Repeated settings
can improve precision while leaving competing curve shapes indistinguishable.
If detection is weak, compare designs at the same budget and false-alarm rate
and check the detector on data with a known departure.

After each completed test, compare prediction with observation, inspect failures
and contradictory evidence, and update the table. Choose a justified next test,
pivot, or stop within the standing scope and budget. A pivot needs an explicit
reason and a new prospective design when it changes the question or comparison.
It cannot erase spent attempts, null results or an earlier acceptance criterion.
Do not repeat a test solely to obtain a favorable outcome.

## Assess project maturity

When asked whether a project is ready, name the decision, scope, revision and
environment. Use the existing project record for these six criteria.

| Criterion | Evidence for the decision |
| --- | --- |
| A1. Read the sources | Inspect each in-scope source at the depth needed for its claims, including decisive methods, callers and dependencies. Record the version and what was actually accessible. Keep a material gap open when only a title, abstract or excerpt is available and cannot answer the question. |
| A2. Map the obligations | Turn relevant capabilities and failure modes into checkable requirements. For each, distinguish what is documented, implemented, tested and verified. Cite the evidence, environment and limits for each status. Mark missing evidence unknown. |
| A3. Resolve material findings | Trace each finding from its source and counterexample to its cause, the smallest adequate remedy and the observed outcome. Distinguish defects in the project, evaluator, fixture and environment. Preserve working contracts and the first outcome. |
| A4. Test the claim | Exercise the actual entry point with an observation that distinguishes success from a plausible failure. Use an independent reference, a negative case or a recovery check where relevant. Record what was measured. Package inspection, successful execution and scientific validation each support different claims. |
| A5. Review the exact revision | For substantial changes and the acceptance decision, obtain independent review of the exact target and affected dependencies. Keep the reviewer's Standards and Spec findings separate. The owner resolves findings and verifies the result on that revision. |
| A6. Decide within scope | The owner and reviewer check A1–A5 against every material obligation, including missing sources, blocked tests and stale evidence. Read back the saved results. Accept the stated scope when the evidence covers it. Otherwise identify what remains open and which observation would change the decision. |

Preserve the original scope across revisions. Counts of indexed sources, a
passing suite or an empty findings list cannot establish coverage on their own.

Name the mechanism and who performed each test. A rule written into the guide
implements an instruction at that revision. To verify that a researcher follows
it, observe the researcher using the guide on a case that tests the rule.
Attribute an independent calculation to the auditor or tool that performed it.

## Search for an equation

Start from the question and the available observations. Define the quantities,
units, domain and intended use. Consider whether the question admits a meaningful
equation and whether the available evidence could distinguish competing ones.
Generate candidates from constraints, mechanisms or exploratory data. Compare
their limiting cases, symmetries and alternative parameterizations with a simple
baseline and the closest prior work. A familiar law recovered from data, a new
expression for the same law, and an unreported scientific relationship warrant
different claims. State the scope of the prior-work search and any unresolved
equivalence before asserting novelty.

If a derivation uses the converse of a stated condition, justify that direction.
Try a case the original condition allows and the converse excludes. If the
result needs the stronger assumption, state the subclass it actually covers.

Assign evidence to each claim in the working record. A universal property needs
a derivation or a counterexample. Select a formal checker such as Lean when the
deliverable requires it or when mechanizing a consequential exact step would
settle the question. Run the checker on the intended statement and assumptions,
inspect its transitive axioms and unfinished proofs, and retain its actual output.
If a claim specifies its axiom dependencies, match the output for each named
declaration to the set or upper bound claimed for that declaration.
Trace any step connecting the formal result to the scientific claim. If the
theorem takes that step as a hypothesis, identify the evidence for it.
When exact identity matters, check how the equation verifier accepted the
result. For a numerical tolerance, try a known nonzero residual within that
tolerance and report what the numerical test establishes.
A claim about measurements, learned behavior or implementation needs observations
at the stated unit of analysis. For a mixed claim, also test whether the formal
assumptions describe those observations. Some questions call for documentary or
qualitative evidence, or an explicit finding that the relationship is unidentified.
For a law inferred across simulations, trace the compared quantities back to
the generator. Check whether its equations impose the proposed relationship.
If so, report recovery of that assumption and seek independent evidence for
the physical relationship.

Before confirming a selected expression, freeze its form, fitted parameters or
fitting procedure, the comparator and a prediction that distinguishes them. Test
on independent observations or cases withheld from selection when available.
Report the original outcome, counterexamples and range of applicability. If the
available evidence only generates a candidate, identify it as such.

## Match the method to the evidence

State the objects/population, sampling or selection, independent unit, inputs,
baseline/comparator, oracle or measurement method, units, constraints, and stopping
rule that matter to the decision. Use the applicable rows below, not a mandatory
checklist for every project. Distinguish a proposal, a simulation, an executed
measurement, an independent replication and an accepted scientific claim.

| Work | Design and validation to retain |
| --- | --- |
| Computational experiment or algorithm search | Fixed evaluator and inputs, representative instances, comparator, resource cost, held-out cases when selection can overfit, seeds and independent repeats when stochastic. Preserve invalid candidates and evaluator errors. |
| Mathematics or formal reasoning | Exact statement, definitions, assumptions, proof or counterexample, checker/library version and trusted axioms. Use the actual formal checker when required. Numerical examples or an unverified proof sketch do not establish a general theorem. An exhaustive finite check supports only its declared finite domain. |
| Physics, numerical simulation or Earth science | Dimensions/units, initial and boundary conditions, calibration, conservation or other applicable invariants, discretization/convergence and sensitivity checks. Separate simulator predictions from real-world validation and approximation error from measurement uncertainty. |
| Empirical or wet-lab intervention | Experimental unit, controls, randomization/blinding when relevant, calibration, batch effects, independent replicates, sample/protocol identities and measurement uncertainty. Use authorized existing instruments/workflows; a suggested protocol or dry run is not an executed experiment. |
| Observational or social-science study | Population, sampling, missingness, measurement validity, confounders and identification assumptions. A causal claim needs a justified identification design; association or an agent simulation alone does not establish causation. Distinguish simulated subjects from observed people. |
| Qualitative investigation | Sampling rationale, provenance and context, coding/interpretation method, contradictory cases and the scope of any saturation claim. Preserve traceable excerpts and privacy/consent constraints; do not turn themes into a numeric score without a justified rubric. |
| Literature synthesis | Actual source access, study/evidence families, claim entailment, conflicting findings and applicability. Follow [literature.md](literature.md); several reports of one study are not independent replication. |

For a formal result, compare the checked statement and hypotheses with the
intended claim. Record which steps the checker verified and which still rely on
external arguments or assumptions. If the conclusion claims a conditional rule
actually applies, exhibit an object in the intended domain that satisfies its
premises. A conditional theorem alone also holds when its premises are impossible.
When a parameter varies, compare the quantifiers. A bound against the value
at zero can hold while the quantity rises between two positive settings.
For a trace-based requirement, identify the state and event history it needs.
If the model omits that history, check whether two reachable traces can agree
on the checked property but disagree on the requirement. Record that pair as a
semantic mismatch and assess the claim under its stated quantifier and domain.
For a global optimum, a feasible candidate supplies one bound. A matching
bound over the full feasible domain certifies exact optimality. A better
feasible candidate disproves it. For an approximation claim, a certified
error bound within the declared tolerance suffices. A feasible improvement
beyond that tolerance on the same scale refutes the claim. Report any
remaining gap. Several candidates of different quality can meet the same threshold.

For empirical comparisons, retain the independent sample count and unit.
Verify which trial produced each score counted as an independent repeat.
For time to a threshold, define the crossing rule, required persistence and
observation window. Specify whether event time means the start of a qualifying
run or the observation that confirms it. At incomplete follow-up, report the
last time the data establish that the event had not occurred. An unfinished
run may already have started. Record a terminal failure separately.
For repeated attempts, state how many successes are required out of how many
attempts. When judging ranks and threshold decisions, evaluate each one
the intended use requires on the same cases.
Predeclare uncertainty or stability analysis
when the decision depends on it; justify the interval/test/model assumptions and
report missing uncertainty instead of inventing confidence. Separate exploration
from confirmation and account for adaptive selection or multiple comparisons
when they affect the claim. Reusing a known test set does not make it fresh.
For a multiple-testing correction, specify the family and how failed tests
are handled. Check the selected identities against the stated rule, including
ties at the largest accepted raw p-value when using a step-up procedure.
For repeated looks, restarts or a changing set of candidates, record which
observations informed each candidate and its decision rule. Where the test
requires fresh evidence, use observations withheld from those choices or
collected afterwards, as its assumptions permit. Check that the claimed error
bound covers the actual inspection times, candidates and restarts.
For matched binary outcomes, retain the counts that changed in each direction.
If only the success totals survive, bound the possible paired result before
deciding significance. Check the reported p-value against the stated one- or
two-sided test on the same pairs when it affects the decision.
For claims of practical agreement, predeclare a tolerance and check whether
the uncertainty bounds for disagreement fit within it. Account for shared
cases, raters or other dependent observations.

For agreement measured on a selected panel, record the selected rater IDs and
how selection handles ties and input order. If selection should be independent
of input order, reorder identical observations and compare the selected IDs
before interpreting the agreement statistic.

Before interpreting a fitted parameter, check whether the data identify it
separately from calibration and nuisance parameters.

For multiple objectives, retain the objective vector with units/directions,
feasibility constraints and resource costs. Specify the decision policy before
selection: for example, compare feasible candidates on a primary objective or
retain nondominated tradeoffs. A weighted scalar is appropriate only with a
justified, declared scaling/weighting policy. If a component is missing, check
whether its admissible range can change the decision under that policy.
If the ranking should survive a change of units, convert one metric and its
references together. Repeat any calibration, pruning and weight fitting that
the scoring procedure performs. Convert fixed coefficients to the new units.
A primary-metric win cannot override a failed safety, validity or feasibility
constraint. For cost comparisons, match the billing unit or currency, time
window and resources charged to each job. Distinguish estimates from settled
charges. If jobs share a bill, state the allocation evidence and check which
cost differences or budget decisions the totals actually determine.
When a transformation can
change feasibility, check the constraints on the candidate representation the
evaluator or instrument will use. Preserve intervals, curves,
proof objects, images, instrument files and qualitative judgments in their native
form; do not force them into the runner's numeric `metrics` object.

## Check the evaluation as well as the candidate

When adapting a source into an evaluation question, check the measured outcome,
population and scoring rule against the source. Match each required answer to
what the participant is asked and given. If a correction changes the question
or rubric, preserve the first score and assess the revised case separately.

Before optimization, state which data and feedback may guide development and
which are reserved for final evaluation. Check for shared examples or evidence
units across that boundary even when their identifiers differ. Check that fitted
preprocessing uses only data allowed by the evaluation design, even if fitting
uses no outcome labels. Choose benchmarks for the question's coverage and
relevance, record exclusions, and select candidates on development evidence.
When pooling labeled data to claim performance across sources, count cases by
source and label. Identify combinations the target requires but the data omit.
Report which target results are still possible, or state the assumptions needed
to estimate them. A rule using only source identity can test how informative
provenance is on the observed benchmark.
State how evaluation data were withheld. For a claim of technical isolation,
check access from the candidate's actual execution context, including history
and copies. When separation relies on instructions, record that fact and any
observed access or feedback. Possible access alone does not establish exposure.
Do not feed protected test outcomes back into candidate, benchmark or report
selection. If that boundary was crossed, preserve the exposure and treat
dependent results as exploratory. Obtain genuinely independent confirmation
under a new prospective design when the claim requires it.

For a consequential measured claim, check how inputs, preprocessing, units,
denominators, aggregation and missing/failed observations produce the reported
result. When a score uses group frequencies and the population count, carry
the count from the population that produced those frequencies through later
filtering. Inferring it from the smallest group frequency assumes a singleton.
Check a case where every group has multiple observations.
Keep each measurement or score tied to its sample or candidate when
sorting, filtering or joining data. Verify that each scored case uses the
reference specified for it when evaluation requires one. Distinguish valid
zero-valued observations from missing or failed measurements when deciding
which observations count.
For a proportion within a population, count cases in the intersection of the
event and that population. If only their totals are known, bound the overlap
before interpreting a ratio as a probability.
For survey percentages, record how many people were eligible and answered
each question. Use the denominator and weights for the quantity being
estimated. Check whether respondents could select multiple options before
adding category percentages.
For coverage of a reference list, retain the identities matched by each proposal
and count distinct references. Two proposals can match the same reference.
If only per-proposal match flags survive, state whether one proposal can cover
several references and bound coverage under that rule.
If submissions are recovered after grading, retain the original and recovered
counts and scores. For a claim about all assignments, include the unscored
ones under the declared scoring policy or bound their effect on the conclusion.
For a comparison among eligible cases, report eligibility in each group.
Before extending it to everyone, establish what the outcome means for excluded
cases and check whether their possible outcomes could reverse the comparison.
Check how preprocessing and the evaluator handle detection limits and other
censored observations. Keep the original encoding available for that check.
For time-based calculations, verify timestamps, order and window membership
against the declared time basis, cadence and period boundaries. Account for
gaps and duplicate timestamps when a calculation uses adjacent rows.
For retrospective prediction, check which input versions were available at the
declared prediction time, including reporting lags and later revisions.
Before claiming reproduction or an extension, compare the implemented
algorithm or analysis with the stated method, assumptions and controls; an output
schema or favorable score alone does not establish implementation fidelity.
When attributing a result to an agent decision, trace where the workflow used
that decision and how it affected execution or results. If a controller claims
to adapt to past results, choose histories for which the stated policy predicts
different actions. Hold the round and other inputs fixed, then check the actual
decisions and the code that selects them.
When several outcomes share a score but call for different follow-up actions,
check the action chosen against the original label on each relevant case.
For a generated candidate, retain the provider's reported finish reason even
when usage counts are absent. Check whether the returned content meets the
required output contract and which candidate reached the evaluator.
When evaluation rewrites a candidate or supplies a template, retain the
original and bind the score to the code and settings actually used. Recheck
that binding before reusing the score. In a sealed submission, compare each
scored input with the digest recorded for its exact path or role before grading.
If refitting is used to diagnose a model, identify whether the reported score
belongs to its submitted or refitted parameters.
When delivering a selected candidate, verify that the delivered material
matches the evaluated version. If it differs, assess the delivered version
against the claimed metric and required constraints before reporting its score.
Compare the actual data with the declared dataset; disclose substitutions
or subsampling. For a figure or table used as evidence, trace its values and
labels to the data or outputs that produced it. Identify illustrative or
simulated series explicitly and distinguish them from empirical measurements.
When an evaluator or measurement can be influenced by the
candidate, use authorized independent recomputation or a discriminating control
outside that influence. Retain the executed code, ordinary tool outputs and
selection history needed for that check. Never inspect hidden reasoning or
private actor sessions.

For a material numeric claim, follow one reported value back to the exact input,
split, transformation, executed method and output. If that input is unavailable
or the evaluator silently substitutes a value, hold the dependent claim. Test a
case where the answer must change and check it by a calculation independent of
the evaluator. Preserve both the original failure and any corrected run.

Issue separate decisions for regeneration, improvement, and a proposed new
finding. Regenerate the declared measurement from empty output against its
prospective unit and tolerance. Compare methods on matched inputs and resources.
A proposed empirical finding needs a distinguishing observation on independent
evidence. A mathematical finding needs a proof or counterexample at the claimed
scope. Check both against prior work. Record an unresolved decision wherever
evidence ends.

A different reviewer can still rely on the same dependent evidence. Distinguish
review agreement from independent measurement; an unavailable checker or protected
dataset leaves that scientific claim unverified. Use existing project controls
and authorization rather than inventing a sandbox or blocking unrelated work.

For a disputed measurement, method choice or claim, an AI reviewer examines the
original evidence and alternatives and records a decision, rejection or abstention.
For paired judgments, map each raw choice back to its candidate in each
presentation order. Retain ties, abstentions, and the number of distinct
pairs observed out of those possible. Reversing a pair tests position effects
with the same judge.
Match each rubric item to the evidence it asks for. Source code can establish
that a method is available. To credit its use in a particular run, link the
effective configuration and the person or service that ran it to the output
used for the reported result. Attribute a matching rerun to its own producer.
When judging against reference labels, record which submission materials
each judge could inspect.
Calibrate the reviewer on fixed, independently labelled supported, wrong and
insufficient cases. When adapting a labelled case, preserve the original
claim, evidence and label. Check what follows from the exact material shown
to the reviewer, including unit conversions and changes in quantifier.
When an argument is used to infer a function's output, check the contract
available to the reviewer. Compare the grounds as well as the labels and
report disagreements against each reference separately.
Retain first decisions, reasons, material errors, abstentions, denominators
and the model version where known. Recalibrate when the judging
method or version changes. If domain evidence is insufficient, hold the claim
and continue other authorized work. Leave the evidence and decision rationale available
for the user to inspect or overrule.

Checking only the cases a detector flags leaves its missed cases unobserved.
If flagged and unflagged cases are sampled separately for independent
adjudication, use the sampling design to estimate the true case counts in
each group before computing population sensitivity.
When interpreting positive flags in a different population, report sensitivity,
the false-positive rate and their denominators. A projection of the fraction
of flags that will be correct needs the target prevalence and an assumption
that both rates carry over. Use a range if prevalence is uncertain.

If the research question itself concerns human benefit, analyze existing
authorized human observations with matched tasks and budgets where available.
Identify who performed each task, time measured, order, prior exposure and the
denominators for errors and abstentions. Mark unmeasured effects as unknown.

## Choose the execution and evidence path

Use the bundled Git runner when committed source, declared file invariants,
trusted foreground execution and comparable finite numeric metrics fit the
question. Follow [experiments.md](experiments.md), including inherited-material
entry, immutable snapshots, one-launch claims and the shared budget. The runner
compares a primary score; domain validation and the scientific decision still
need the method above. Additional result fields do not become checked scientific
constraints merely because the evaluator wrote them to JSON.

For non-Git projects, external services, laboratory work, asynchronous jobs,
formal proof artifacts or nonnumeric outputs, use the authorized project-native
workflow. Do not initialize Git, fabricate a scalar or wrap a detached submission
as a completed runner experiment merely to fit its interface. The runner's
`init/reconcile/prepare/run/compare` gates apply to its Git experiment path;
other paths retain the same substantive obligations in the working record:

1. Read the relevant inherited notes and actual execution/job state before new
   experimental edits or actions. Retain unresolved prerequisites and prior
   attempts; record their evidence-backed disposition before dependent work.
2. Save the prospective design, input/source identities, tool/environment versions,
   permitted effects, budget and decision rule. Inspect the real tool contract.
   For a step that must preserve state, check what initialization and error
   recovery can change before using it.
   Choose a local or anonymous route under the skill's
   [credential-free contract](../SKILL.md#work-without-service-credentials).
   Do not initialize an SDK or connect a service that requires credentials;
   retain that execution limit and continue independent work. Inspect diagnostic
   code before running it; keep any credentials it could expose out of prompts,
   logs and saved evidence. Retain nonsecret execution identifiers for verification.
   For updates to stored data, verify that a failed or interrupted write
   leaves the last valid state intact or recoverable.
   Install a supporting tool only when needed and authorized; never install or
   activate a plugin or connect an instrument against the user's instructions.
3. Execute through that workflow with its real approval and safety controls.
   Before dispatch, confirm that the workflow enforces each required safety
   prerequisite and that it has been met. Withhold the affected action if a
   required result is missing, ambiguous or failed. When a simulation is a
   prerequisite for execution, verify that it covers the actual execution
   configuration and constraints relevant to that prerequisite.
   Verify that the workflow parses incoming requests and model proposals as
   data and validates operations, arguments and file destinations against
   their authorized scope before any side effect. This includes binding
   follow-up calls to the authorized request and operation. In a shared
   workflow, verify that requests, state and records stay bound to their
   authorized session.
   Retain request/job/sample identity, timestamps, status/exit and raw outputs.
   Verify that each accepted result belongs to the specific completed request,
   including across retries and restarts. Check that returned objectives match
   the declared names, units and any positional order.
   Check that each required operator response applies to its own request and
   that the workflow honored it before treating the action as complete.
   Submission, polling and completed measurement are distinct events. Inspect an
   uncertain job before resubmitting; a chat ending does not prove termination.
   For concurrent work, identify sample provenance, resource ownership and
   reservations before dispatch. When the protocol caps launches or evaluations,
   include work already started or reserved when checking the whole next
   batch against the remaining budget. Use the workflow's existing reservation,
   cancellation and release lifecycle. For a cancellation request affecting
   dispatched work, verify that the workflow confirms the work has stopped
   before making its resources available again. After interruption, reconcile
   actual instrument/job/resource state before resubmission or reuse. A local
   record neither reserves an instrument nor makes an external operation
   idempotent.
4. Verify execution status and required outputs before accepting an
   evaluator's verdict.
   When results require several parts or repetitions, check the expected
   identities, reconcile summary counts with individual outcomes, and resolve
   duplicates before treating the set as complete.
   Read the completed outputs, apply the declared oracle, constraints and
   uncertainty analysis, and save the decision and limits. A failed access,
   checker, instrument or parser is not a negative scientific result. Corrections
   preserve the original output and state which dependent claims change.

For inspectable local copies, the existing record commands work without Git.
Resolve `RUNNER` to this skill's `scripts/research.py`; replace the example paths
and keys with the real project and evidence. `study.md` contains the method,
identities, external execution state, budget, claims and limits. Save each raw
output separately and retain its returned receipt ID in the working record:

```text
python RUNNER record save --project ROOT --key study-design --input study.md
python RUNNER record save --project ROOT --key observation-001 --input observations.json
python RUNNER record save --project ROOT --key instrument-001 --input instrument-output.bin
python RUNNER status --project ROOT
```

Keys label a study or stage; preserve earlier receipt IDs when saving a revision. Record
copies require local regular files under the authorized root; they are exclusive
byte copies, not external execution attestation, semantic validation, a scientific
result parser, access control or a durable job supervisor. Keep restricted data
in its approved system when copying is not permitted; record only authorized
identifiers and the resulting review/access limitation. Native readback is a
separate opt-in route under [evidence.md](evidence.md); do not activate it when
the user prohibits activation. Review the actual saved contents and provenance
even when using ordinary file tools and record copies.

## Learn without losing the experiment

Carry useful findings into the existing checkpoint or project knowledge record:
the source/run identity, predicted versus observed result, the transferable
lesson, conditions where it applies, contrary evidence and the next uncertainty.
Keep a tentative explanation distinguishable from a validated fact. Before
reusing a lesson on another domain, dataset or apparatus, check those conditions
and any changed dependencies; otherwise treat transfer as a hypothesis to test.
Do not summarize away a failure or use accumulated memory as independent evidence.

Write the answer from the updated investigation table and evidence. Audit claim
support and method validity as well as artifact integrity; use an independent
reviewer for substantial changes under the skill's existing review rules. Report
unavailable execution or source access at its actual scope. A workflow that can
organize several fields does not establish universal scientific competence.
