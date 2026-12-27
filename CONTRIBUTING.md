# Contributing to Testtrail

## Report a selection problem

Open a [bug report](https://github.com/yqhh123456-del/testtrail/issues/new?template=bug-report.yml) with the Testtrail version, the command you ran, and what you expected the report to select. A small repository or two short file snapshots help us reproduce incorrect paths and missing tests.

Remove secrets, private source, internal paths, and credentials before posting. For a selection bug, include the test that actually failed and the change that caused it.

## Send a change

1. Fork the repository and create a branch from its default branch.
2. Keep the change focused. For a selection fix, add a case that reproduces the problem before the fix.
3. Run the checks from the repository root with Python 3.10+ and Git.

```sh
python3 -B scripts/lint.py
python3 -B -m unittest discover -s tests -q
```

Open a pull request with the behavior you changed and the checks you ran. See the [verification guide](docs/verification.md) for the offline install and performance checks.
