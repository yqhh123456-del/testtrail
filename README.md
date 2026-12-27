**One changed Python file. Four tests worth running first. Follow the imports from your Git diff to each test.**

```text
TESTTRAIL  /  PYTHON CHANGE IMPACT
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
1 file changed  →  4/14 test files traced
██████░░░░░░░░░░░░░░  TRACE FOUND

TRAILS  ·  changed file → test
  tests/test_rates.py
    rates.py → test_rates.py
  tests/test_quotes.py
    rates.py → quote.py → test_quotes.py
  tests/checkout/test_checkout.py
    rates.py → quote.py → checkout.py → test_checkout.py
  tests/checkout/test_returns.py
    rates.py → quote.py → conftest.py → test_returns.py
```

Testtrail reads two Git snapshots and traces changed source files through imports and pytest fixtures. It gives reviewers a short, explainable list of tests to run first and tells automation when to use the full suite.

## Try it offline

From this checkout, with Python 3.10 or newer:

```sh
python -m testtrail --demo
```

## Compare your commits

Install the CLI into your Python environment and run it from a checkout of the project you want to analyze:

```sh
python -m pip install .
testtrail --base origin/main --head HEAD --merge-base
```

Use `--repo path/to/project` to point at another checkout. With `--merge-base`, the comparison starts at the common ancestor, matching the changes introduced by a typical feature branch. Omit it to compare the two snapshots directly, for example with `--base HEAD~1`. Both revisions and their objects must be present locally. For GitHub Actions pull requests, use a checkout with `fetch-depth: 0`.

```sh
testtrail --base HEAD~1 --format markdown > test-impact.md
testtrail --base HEAD~1 --format json > test-impact.json
```

Markdown includes all traced paths for a PR description. JSON includes the actual commit IDs, all discovered test files, and the complete paths behind the decision.

| Decision | What to do |
| --- | --- |
| `selected` | Use `selected_tests` as the first test batch. Each entry has a static trail, an observation, or both in `traced_tests`. |
| `full` | Run your existing full-suite command. `reasons` lists the triggers and `traced_tests` still shows any known impact. |
| `none` | The trees match, or every changed path was explicitly ignored. |

The JSON schema starts at version 1. File paths are repository-relative and `traced_tests[].revision` records which tree established the trail. `observed_paths` lists changed files recorded during baseline test execution. On a `full` decision, `selected_tests` lists all discovered test files for inspection. Keep the existing suite as the source of truth for runner configuration and custom discovery. All three decisions exit with status 0. Invalid options, missing refs, and Git read errors exit with status 2.

## Run tests on purpose

If pytest is installed in the same Python environment, inspect a plan or start a run. The plan is JSON with the working directory and each command's exact argument vector.

```sh
testtrail --base HEAD~1 --pytest-plan --full-after --pytest-arg=-q
testtrail --base HEAD~1 --run-pytest --full-after --pytest-arg=-q
```

`--run-pytest` executes the focused batch for `selected`, your usual pytest discovery for `full`, and skips execution for `none`. With `--full-after`, the focused batch runs before normal discovery. Test failures and an empty focused collection still allow the full phase, and the overall command preserves the first nonzero pytest status. Interruptions, collection aborts, usage errors, and internal pytest errors stop the sequence. The runner checks that the analyzed head is checked out and the worktree is clean before each phase. Ignored local files, installed plugins, and pytest configuration can still affect execution.

Use one `--pytest-arg=TOKEN` per argument. Both phases receive the same arguments verbatim, with focused test paths appended after the pytest option separator. For example, `--pytest-arg=-k --pytest-arg='shipping and not slow'` applies that expression to both phases. For an unrestricted follow-up run, leave collection filters out of the shared arguments. Direct generated artifacts such as JUnit XML to a path outside the analyzed checkout so the next clean-worktree check can pass.

To add pytest alongside a source install, use `python -m pip install '.[pytest]'`.

## Add observed evidence

Static imports miss some relationships, including a plugin calling into code that its test file never imports. An optional pytest-cov report lets Testtrail add tests observed executing a changed Python file.

From the **baseline checkout**, run the normal test suite with pytest-cov enabled, then convert its contexts to an artifact:

```sh
python -m pytest --rootdir=. --cov=src --cov-context=test --cov-report=
python -m coverage json --show-contexts -o coverage-contexts.json
testtrail --base HEAD --capture-coverage coverage-contexts.json > testtrail-evidence.json
```

Use the coverage target that matches your repository. Install the optional dependencies with `python -m pip install '.[evidence]'` from the Testtrail source checkout. Preserve the resulting evidence file with the commit that produced it, then analyze a later head using that exact baseline:

```sh
testtrail --base origin/main --merge-base --evidence testtrail-evidence.json --format markdown
```

The artifact binds observations to a full Git commit ID. Only surviving tests with matching, tracked Python paths can contribute. Observations add candidates and explanations. Any full-suite trigger from the static analysis stays in effect. For `--merge-base`, collect at the resolved common ancestor. Coverage input is capped at 32 MiB and compact evidence at 16 MiB. Move generated reports somewhere outside the checkout or ignore them locally before running the pytest adapter.

### Combine evidence from CI shards

Capture each shard's coverage against the same baseline commit. A downstream job can pass the downloaded artifacts with repeated `--evidence` flags or produce a portable artifact first:

```sh
testtrail --merge-evidence evidence-linux.json --merge-evidence evidence-windows.json > evidence-merged.json
testtrail --base origin/main --merge-base --evidence evidence-merged.json --format json
```

Merging reads the artifact files directly and works without Git. The command deduplicates source/test pairs, emits identical artifact bytes in any shard order, and rejects mixed baseline commits. A merge accepts up to 64 inputs and caps the resulting artifact at 250,000 distinct pairs and 16 MiB. Reports that use coverage identify the baseline and count the pairs that matched changed sources and surviving tests. The artifact format stays at schema version 1.

## Use the GitHub Action

The composite action reads `base` and `head` locally and uses their merge base by default. It appends a Markdown job summary and exposes `decision`, `traced`, and the runner-local JSON file path as `report`. Large reports keep the full JSON and show counts in the job summary. Run it with Python 3.10+ and Git.

Save this workflow in Testtrail's own checkout to show test impact on pull requests. To use it in another repository, use the published action's repository and pinned revision in place of `uses: ./`.

```yaml
name: Test impact
on: pull_request
permissions:
  contents: read
jobs:
  impact:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v6
        with:
          fetch-depth: 0
          persist-credentials: false
      - uses: actions/setup-python@v6
        with:
          python-version: "3.12"
      - uses: ./
        id: impact
        with:
          base: ${{ github.event.pull_request.base.sha }}
          head: ${{ github.event.pull_request.head.sha }}
      - name: Read the report
        env:
          REPORT: ${{ steps.impact.outputs.report }}
        run: |
          python - "$REPORT" <<'PY'
          import json
          import sys

          with open(sys.argv[1], encoding="utf-8") as stream:
              report = json.load(stream)
          print(f"Decision {report['decision']}, {len(report['selected_tests'])} test files")
          PY
```

The action and report-reading step produced this output in a local runner simulation with two coverage shards:

```text
Testtrail: selected (2 tests traced)
Decision selected, 2 test files
```

Keep `fetch-depth: 0` for pull requests so Git can resolve the baseline and find the common ancestor. A nested checkout can set `repository` to its workspace-relative directory. The optional `import-roots`, `test-globs`, `ignore`, and `evidence` inputs accept one entry per line. Evidence paths are relative to the analyzed checkout, and all shards must use the comparison's baseline commit.

## Match your layout

- Testtrail indexes imports from the repository root, `src`, and `tests`, including the search roots added by pytest's default prepend mode. Add roots such as `--root packages/billing/src` for monorepos.
- Test discovery includes both `test_*.py` and `*_test.py` anywhere in the tree. Add a convention with `--test-glob 'checks/check_*.py'`.
- A changed non-Python input triggers the full suite by default. Use `--ignore 'docs/*.md'` for paths your team has decided are safe to omit. Globs match repository-relative paths, including directory separators. Ignore rules apply only to non-Python regular files.

## What the analysis can see

```mermaid
flowchart LR
    A["Base and head Git trees"] --> B["Build two Python AST import graphs"]
    B --> C["Trace changed paths to surviving tests"]
    E["Optional baseline coverage evidence"] --> C
    C --> D["Report or pytest plan"]
    B --> F["Collect analysis gaps"]
    F --> D
```

The graph follows package initialization, star imports, and literal calls to `importlib.import_module`, `__import__`, and `pytest.importorskip`. It models `pytest_plugins` as shared registrations, while ordinary `conftest.py` dependencies stay within their directory scope. It traces each snapshot separately and chooses a shortest explanation for each test. Looking at the base tree keeps deleted or moved dependencies visible.

Testtrail inspects committed source as data by default. The pytest workflow requires explicit execution. A parse error, recognized nonliteral import, oversized source, or changed Python file with no trail to a surviving test triggers a full-suite recommendation. Changes to pytest plugin registrations and focused runs that would omit a test-module registrar also trigger the full suite. The scanner caps individual Python files at 1 MiB and the combined unique source blobs at 64 MiB. The import graph cannot model every runtime relationship, such as custom import hooks, environment-driven plugin discovery, subprocesses, or relationships among non-Python assets. Use the report to prioritize feedback, and pair it with your normal full-suite checks.

## Development

Runtime dependencies are Python and, for live comparisons, Git. With setuptools 77+ and wheel already available, install offline into an existing virtual environment:

```sh
python -m pip install --no-index --no-build-isolation --no-deps .
python -B scripts/lint.py
python -B -m unittest discover -s tests -v
```

CI checks Python 3.10 and 3.14. Integration tests cover real local Git histories, renamed modules, shallow checkouts, malformed coverage exports, the pytest adapter, and the GitHub Action bridge.

### Verify the release install offline

With pip 22.3+, setuptools 77+, and wheel already available, verify a committed revision with this command:

```sh
python -B scripts/verify_release.py --revision HEAD
```

The verifier builds the wheel from a Git archive, installs it into a disposable virtual environment, and runs the installed CLI from an isolated directory. It checks the packaged offline demo, exercises the installed command against the selection audit's Git histories, and compares self-analysis output with the archived GitHub Action's JSON. Its final JSON lists the examined files and results.

## Reproduce the scale check

```sh
python -B scripts/benchmark.py --tests 2400 --assets 10000 --traced 60 --runs 7 --format json
```

The benchmark creates and cleans up an isolated Git history in this checkout and verifies the exact set of traced tests. In a Linux cloud benchmark, it traced **60 of 2,400** test files across **14,800** tracked paths in a median **0.42 seconds** over seven runs. Results vary with machine, object storage, and import density.

## Roadmap

- Persist import indexes by Git blob ID to speed up repeated comparisons in large repositories.

## License

MIT. See [LICENSE](LICENSE).
