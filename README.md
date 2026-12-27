# Testtrail

**Find which Python tests to run first after a Git change.**

[![CI](https://github.com/yqhh123456-del/testtrail/actions/workflows/ci.yml/badge.svg?branch=auto%2Fovernight)](https://github.com/yqhh123456-del/testtrail/actions/workflows/ci.yml)

[Usage guide](docs/usage.md) · [GitHub Action](docs/usage.md#use-the-github-action) · [Releases](https://github.com/yqhh123456-del/testtrail/releases) · [Report an issue](https://github.com/yqhh123456-del/testtrail/issues/new/choose)

Testtrail compares two Git commits and shows how changed Python files reach your tests through imports and pytest fixtures. Get a test shortlist with reasons, or a full-suite recommendation when the analysis hits a gap.

## Quick start

Try the bundled example with Python 3.10+ and Git. The demo runs directly from the checkout.

```sh
git clone https://github.com/yqhh123456-del/testtrail.git
cd testtrail
python3 -B -m testtrail --demo
```

The example changes one file, `rates.py`. Testtrail finds four test files to run first and shows the chain that leads to each.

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

## Try it on your own code

From the Testtrail checkout, point it at a Python project with at least two local commits.

```sh
python3 -B -m testtrail --repo ../my-project --base HEAD~1
```

Add `--format markdown` for a report to paste into a pull request or `--format json` for automation. The [usage guide](docs/usage.md) covers merge-base comparisons, optional coverage evidence, and pytest execution.

| Report says | What to do |
| --- | --- |
| `selected` | Run the listed test files first. Each entry shows why it was included. |
| `full` | Run your normal full suite. The report lists the triggers. |
| `none` | The snapshots match, or each changed path matched an explicit ignore rule. |

### Keep your full-suite checks

Use Testtrail for faster first feedback and keep full-suite checks for merge or release decisions. The analyzer uses committed files and can miss relationships created by custom import hooks, subprocesses, or runtime plugin discovery. Coverage evidence can add candidates while preserving full-suite triggers. See [what the analysis can see](docs/usage.md#what-the-analysis-can-see).

## Verify or contribute

- [Reproduce the selection audit, offline install, and benchmark](docs/verification.md).
- [Report a bug or submit a change](CONTRIBUTING.md).
- [See what changed in each version](CHANGELOG.md).

## License

Testtrail is available under the [MIT License](LICENSE).
