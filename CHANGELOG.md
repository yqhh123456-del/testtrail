# Changelog

## 0.2.0rc1

- Trace package re-exports, builtin imports with a literal fromlist, pytest optional imports, and shared plugin dependencies. Keep plain conftests scoped to their directories.
- Merge same-baseline coverage shards deterministically and report matched observations. Conflicting baselines are rejected.
- Preview and forward pytest options, report the files that make a checkout dirty, and handle exit codes across focused and full phases.
- Read Windows-shaped paths and multiple evidence files in the GitHub Action. Keep complete JSON when a report exceeds the job-summary budget.
- Speed up module indexing and add reproducible checks for selection accuracy, scale, and an offline wheel install.

## 0.1.0

- Initial Python and Git test-impact analyzer with an offline demo, evidence import, pytest planning, and a GitHub Action.
