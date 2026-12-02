# Using Evrik

After [installing Evrik](../README.md), open a new Codex chat and invoke `$research`. Give it a question, the evidence it can use, and any limits on time or computation. You can redirect or stop the investigation at any point.

> Use $research to assess whether this method works on small datasets. Use the papers in this folder and public primary sources. Show which findings apply to my dataset and which questions remain open.

> Use $research to compare one candidate with our baseline. Choose the metric and held-out split before looking at results. Allow two evaluator launches.

Literature work can use local files and anonymous public sources without Git or an additional service account. For a proof or another nonnumeric result, Evrik can work with the project's own tools and preserve their outputs. Codex usage and any external computation you choose have their own costs.

## Change installations

Two editions can share version 0.0.1. Get the intended full commit and ZIP SHA-256 from the [release notes](https://github.com/kageyoru08/evrik/releases/tag/v0.0.1). For an existing installation that follows the GitHub default branch, run `codex plugin marketplace upgrade evrik --json`.

Run `codex plugin marketplace list --json` and find the `root` of the Evrik marketplace. Compare `git -C "MARKETPLACE_ROOT" rev-parse HEAD` with the intended commit. Then check a file that differs between the two editions. Run the commands below after substituting the marketplace root and the installed plugin directory from the active Codex profile (normally `plugins/cache/evrik/evrik/0.0.1` under the Codex home). The two Git blob IDs must agree.

```sh
git -C "MARKETPLACE_ROOT" rev-parse HEAD:plugins/evrik/skills/research/references/evidence.md
git hash-object --no-filters "INSTALLED_PLUGIN_DIR/skills/research/references/evidence.md"
```

An installation pinned to the November 30 commit keeps that edition during refresh. To select a different pin, or to recover a stale snapshot or cache, first confirm the intended source is reachable and retain the previous full commit for recovery. Re-register Evrik in the same profile, replacing `FULL_COMMIT` with the desired SHA. Omit `--ref FULL_COMMIT` to follow the default branch. If the origin is unavailable, keep the installed copy and retry after access returns.

```sh
codex plugin remove evrik@evrik --json
codex plugin marketplace remove evrik --json
codex plugin marketplace add https://github.com/kageyoru08/evrik.git --ref FULL_COMMIT --json
codex plugin add evrik@evrik --json
```

Repeat the commit and blob checks. Start a fresh Codex chat, select `$research`, and review the optional hooks in `/hooks`. The same sequence with the saved November 30 SHA restores the original edition. A clone with an existing local `v0.0.1` tag can check the published ref via `git ls-remote https://github.com/kageyoru08/evrik.git refs/tags/v0.0.1` while retaining its local tag. Project evidence stays in the project's own `.research/` directory.

For the historical package identifier, run `codex plugin remove research-lab@research-lab --json` and `codex plugin marketplace remove research-lab --json`, then install from the intended Evrik checkout as described in the README.

## Try the local experiment

From an Evrik checkout, run the following with Python 3.11 or newer and Git. Use `python3` if that is your Python executable. Choose a new or empty demo directory.

```sh
python examples/run_demo.py --workspace ../evrik-demo
```

The demo creates a small Git project and runs two predictors on the same fixed test set. Open `.research/demo-report.json` inside the demo directory to see how the fitted predictor compares with the training mean and how each result compares with the expected error. The inputs are synthetic. [Example source](../examples/run_demo.py)

## Use your own evaluator

To see the runner commands from this checkout, run `python plugins/evrik/skills/research/scripts/research.py --help`. The installed skill locates its own copy. Each operation below accepts `--project` followed by the path to your project's Git root.

| Step | What to do |
| --- | --- |
| Set up | `init` creates `.research/protocol.json`. Use `reconcile --note NOTE_PATH` for relevant inherited notes and resolve the returned items before experimental edits. For a genuinely new investigation, use `reconcile --no-inherited-notes --rationale TEXT`. |
| Define the comparison | Set the command, primary metric, direction, minimum improvement, fixed inputs and budget in the protocol. Ignore `.research/` in Git and commit the source and inputs. `preflight` checks runner compatibility. |
| Evaluate | Use `prepare --label LABEL` on the clean baseline commit and `run --id ID` with the returned ID. Commit the intended candidate change, prepare it and run its returned ID. |
| Decide | Use `compare --baseline FIRST_ID --candidate SECOND_ID` for improvement. If you declared a reference value and tolerance, `verify-result --id ID` checks agreement with that reference. |

The evaluator runs with your permissions. Use a trusted foreground command that waits for its workers and writes finite numeric metrics, for example `{"metrics":{"mse":0.125}}`. `preflight --run-checks` also executes project-supplied commands. The runner archives committed Git files and rejects snapshots containing symlinks or submodules. Comparison requires matching protocols, declared input identities and recorded environments. The study design determines what the measured difference means. [Experiment reference](../plugins/evrik/skills/research/references/experiments.md)

## Resume a project

> Use $research to resume this investigation. Read the checkpoint and saved results, tell me what remains open and how many launches are available, then identify the next justified action.

With the runner, use `reconcile` for saved state and `inspect --id ID` for an individual run. Records are under `.research/`, including run artifacts in `.research/runs/`. Each run ID allows one launch attempt. A failed or interrupted launch can spend budget and leave work unresolved. Inspect its evidence before requesting a deliberate `prepare --replicate --label LABEL`. Older records can still be inspected, while preparing new work requires a recorded entry decision. [Run and recovery details](../plugins/evrik/skills/research/references/experiments.md)

## Inspect captured evidence

Native capture is opt-in. Review the hook definitions in Codex `/hooks` before trusting them. In a supported root session, `evidence activate` declares the artifacts to read back. Public web capture also requires `--public-web --record CHECKPOINT_PATH`, where the checkpoint is one of the declared artifacts. Follow the reader command returned by activation. `evidence check` reports freshness and `evidence close` records the outcome. `MATCH` identifies an exact response for the declared content. A source's meaning, access to a complete paper, and scientific validity require their own evidence. When capture is unavailable, ordinary saved records can document the material inspected and the remaining limit. [Evidence commands and supported routes](../plugins/evrik/skills/research/references/evidence.md)
