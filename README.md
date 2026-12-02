<p><img src="plugins/evrik/skills/research/assets/logo-dark.svg" width="96" height="96" alt="Evrik logo"></p>

# Evrik

Evrik is a Codex plugin for literature research and traceable investigations. Use `$research` to assess sources, test a hypothesis or resume work from saved evidence. For local computational experiments, a Python runner records the protocol, committed source, inputs, launches and results under `.research/`.

## Install Evrik 0.0.1

Use a Codex CLI with plugin marketplace and hook support, Git, and Python 3.11 or newer. Evrik uses local tools and public or local sources without additional service credentials. Host usage and external computation may incur costs.

From the root of a fresh checkout of the **release revision**, install the local marketplace before running tests there. Codex copies the plugin directory as it exists on disk, including generated files such as Python bytecode.

```sh
codex plugin marketplace add .
codex plugin add evrik@evrik
```

Open a new Codex chat and select Evrik or invoke `$research`. Review the two optional evidence hooks in `/hooks` before trusting them. For a quick first task, open a project that already has a research note and ask:

> Use $research to read this note and its cited sources. Which conclusion is best supported, and what evidence would change it?

The GitHub marketplace address is `kageyoru08/evrik`. Its default branch supplies the revision published there. If you already have 0.0.1, check the marketplace commit and installed file to identify your edition. The migration instructions cover default-branch installs, commit pins and rollback. [Change installations](docs/usage.md#change-installations) · [Plugin manifest](plugins/evrik/.codex-plugin/plugin.json)

## Try the runner

From this checkout, choose a new or empty demo directory:

```sh
python examples/run_demo.py --workspace ../evrik-demo
```

The demo compares two predictors on fixed synthetic data and writes a report to `.research/demo-report.json` inside the demo directory. A successful run establishes what happened on those inputs. Broader conclusions depend on the study design. [User guide](docs/usage.md) · [Validation and limits](docs/validation.md)

Evrik is an original implementation. Its experiment and evidence workflow draws inspiration from [OpenResearch](https://github.com/alphaXiv/OpenResearch), with selected research workflow ideas from [HyperResearch](https://github.com/jordan-gibbs/hyperresearch/tree/6bae23c735c51b5df73cd1d89010588301dc8804) and [OpenScience](https://github.com/synthetic-sciences/openscience/tree/3e94875cde9920f6e2c76a63ba8d7da969317429).

MIT, copyright Kageyoru. [License](LICENSE)
