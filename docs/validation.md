# What has been tested

The observations below belong to the named revisions. To assess an installation of Evrik 0.0.1, identify its Git commit and compare the installed files with that revision. A release label alone cannot establish which skill, runner or hooks a chat used.

| Revision and setting | Observed result | Scope |
| --- | --- | --- |
| November 30 edition, `d745509`, Codex CLI 0.172.0 | Windows and Ubuntu installed all 13 plugin files at the published commit, loaded the research skill, and found the two optional hooks. The test and distribution matrix passed on the branch, main and tag. | Package delivery and discovery at this revision. First model responses and the scientific validity of a study require separate observations. [Commit](https://github.com/kageyoru08/evrik/commit/d74550902f5b8f9aaabc5ad7ebe66636fc6a8512) · [Main CI](https://github.com/kageyoru08/evrik/actions/runs/46436038298) · [Tag CI](https://github.com/kageyoru08/evrik/actions/runs/46438633370) |
| `37bf044`, installed plugin in a Windows Codex desktop task with CLI 0.153.4 | A classification candidate raised held-out balanced accuracy from 0.50 to 1.00 in two launches. When the requested improvement threshold rose from 0.10 to 0.60, the agent used the saved runs to record a separate retrospective decision. | One synthetic problem with eight held-out examples. The original decision and launch ledger were preserved. |
| `70d11a0`, two directed native hook prototypes | The first probe missed the returned text type and wrapper newline and retained no response body. After correction, the second matched the observed response blocks and wrapper bytes. | Project-hook fixtures. Exact delivery on another handler, host or tool route needs its own observation. |
| `9fbe661`, frozen installed payload | The statistical task BRIDGE6 failed with one unresolved criterion and one failed criterion. BRIDGE7, a prospectively revised case, met all seven criteria while returning a negative scientific result. | The initial failure and replacement remain distinct. The change in outcome cannot be attributed to a model or a guidance change from these cases alone. |
| `d27a243`, public-main distribution | The historical CI completed the runner matrix and public-origin distribution checks on Windows and Ubuntu. | Distribution checks covered installation and package identity at that commit. [CI run](https://github.com/kageyoru08/evrik/actions/runs/35843506721) |

The published October snapshot preserves the earlier behavior and qualification reports, including first outcomes and corrections. [Behavior observations](https://github.com/kageyoru08/evrik/blob/5297738ebc45c7730f47c21af0e35b9698301cff/BEHAVIOR.md) · [Qualification records](https://github.com/kageyoru08/evrik/blob/5297738ebc45c7730f47c21af0e35b9698301cff/MATURITY.md)

## Check your checkout

From the repository root, run the local suite with Python 3.11 or newer and Git.

The Windows suite has been exercised with an isolated Git profile. On one Windows host, an empty indexed Git configuration override was lost when test fixtures restored the process environment. Suite results on an isolated profile cover that profile only.

```sh
python -m unittest discover -s tests -v
```

The suite exercises the runner and its evidence handling, including input validation, interruption, conflicting records and deterministic hook fixtures. The [local example](usage.md#try-the-local-experiment) exercises the baseline-to-comparison path and produces a report you can inspect. For distribution evidence, check the [CI workflow](../.github/workflows/ci.yml) and the result for the exact commit of interest. Model behavior requires observation in an actual Codex task. Scientific acceptance depends on the design and evidence for the research question.
