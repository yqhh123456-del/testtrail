# Verify Testtrail

[Back to Testtrail](../README.md)

## Local tests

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

## Selection audit

The audit compares the selected paths with observed unittest outcomes across six local Git scenarios.

```sh
python3 -B scripts/selection_audit.py
```
