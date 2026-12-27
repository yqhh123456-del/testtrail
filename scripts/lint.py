"""Check Python syntax and whitespace without fetching a linter."""

import ast
import sys
import tabnanny
import tokenize
from pathlib import Path

files = sorted(path for root in ("scripts", "testtrail", "tests")
               for path in Path(root).rglob("*.py"))
issues = []
for path in files:
    with tokenize.open(path) as stream:
        source = stream.read()
    try:
        ast.parse(source, filename=str(path))
        with path.open("rb") as stream:
            tabnanny.process_tokens(tokenize.tokenize(stream.readline))
    except (SyntaxError, tokenize.TokenError, tabnanny.NannyNag) as error:
        issues.append(f"{path}: {error}")
    for number, line in enumerate(source.splitlines(), 1):
        if line.rstrip(" \t") != line:
            issues.append(f"{path}:{number}: trailing whitespace")
    if not source.endswith("\n"):
        issues.append(f"{path}: missing final newline")

if issues:
    print("\n".join(issues), file=sys.stderr)
    raise SystemExit(1)
print(f"Lint passed ({len(files)} files, syntax, indentation and whitespace).")
