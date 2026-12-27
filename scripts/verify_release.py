"""Build a committed source tree offline and verify the installed release."""

import argparse
import io
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]


class VerificationError(Exception):
    """A release candidate failed one of the verification gates."""


def _run(cwd: Path, env: dict[str, str], *command: str) -> bytes:
    result = subprocess.run(
        command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True,
        timeout=120, check=False,
    )
    if result.returncode:
        details = (result.stderr or result.stdout).decode("utf-8", "backslashreplace").strip()
        raise VerificationError(f"{command[0]} exited with {result.returncode}: {details}")
    return result.stdout


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise VerificationError(message)


def _check_contents(wheel: Path) -> list[str]:
    with zipfile.ZipFile(wheel) as package:
        members = sorted(package.namelist())
        for required in ("testtrail/fixtures/pier.json", "testtrail/cli.py", "testtrail/__main__.py"):
            _require(required in members, f"wheel is missing {required}")
        _require(any(path.endswith(".dist-info/licenses/LICENSE") for path in members),
                 "wheel is missing its MIT license")
        _require(all(path.startswith("testtrail/") or ".dist-info/" in path for path in members),
                 "wheel contains unexpected files")
        metadata = [path for path in members if path.endswith(".dist-info/METADATA")]
        _require(len(metadata) == 1, "wheel must contain one package metadata file")
        requirements = [line for line in package.read(metadata[0]).decode("utf-8").splitlines()
                        if line.startswith("Requires-Dist:")]
        _require(all("extra ==" in requirement for requirement in requirements),
                 "wheel has a mandatory runtime dependency")
        return members


def verify(revision: str) -> dict:
    with tempfile.TemporaryDirectory(prefix=".verified-wheel-", dir=PROJECT) as folder:
        scratch = Path(folder)
        source, wheels, isolated, temporary = (scratch / name for name in (
            "source", "wheels", "isolated", "tmp",
        ))
        for directory in (source, wheels, isolated, temporary):
            directory.mkdir()
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("GIT_", "PIP_", "TESTTRAIL_")) and key not in {"PYTHONHOME", "PYTHONPATH"}}
        env.update(
            GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="", GIT_NO_REPLACE_OBJECTS="1", NO_COLOR="1",
            PIP_CONFIG_FILE=os.devnull, PIP_DISABLE_PIP_VERSION_CHECK="1", PIP_NO_CACHE_DIR="1",
            PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8",
            TMPDIR=str(temporary), TEMP=str(temporary), TMP=str(temporary),
        )
        commit = _run(PROJECT, env, "git", "rev-parse", "--verify", "--end-of-options",
                      f"{revision}^{{commit}}").decode("ascii").strip()
        tree = _run(PROJECT, env, "git", "archive", "--format=zip", commit)
        with zipfile.ZipFile(io.BytesIO(tree)) as archive:
            archive.extractall(source)
        python = sys.executable
        _run(source, env, python, "-m", "pip", "wheel", "--no-index", "--no-build-isolation",
             "--no-deps", "--wheel-dir", str(wheels), ".")
        built = list(wheels.glob("testtrail-*.whl"))
        _require(len(built) == 1, "expected one Testtrail wheel")
        wheel = built[0]
        members = _check_contents(wheel)

        venv = scratch / "venv"
        _run(isolated, env, python, "-m", "venv", "--without-pip", str(venv))
        bin_dir = venv / ("Scripts" if os.name == "nt" else "bin")
        suffix = ".exe" if os.name == "nt" else ""
        venv_python = bin_dir / ("python" + suffix)
        cli = str(bin_dir / ("testtrail" + suffix))
        _run(isolated, env, python, "-m", "pip", "--python", str(venv_python), "install",
             "--no-index", "--no-deps", "--no-compile", str(wheel))
        loaded = _run(isolated, env, str(venv_python), "-I", "-B", "-c",
                      "import json, testtrail; print(json.dumps(testtrail.__file__))")
        _require(Path(json.loads(loaded)).resolve().is_relative_to(venv.resolve()),
                 "isolated Python imported Testtrail from outside its virtual environment")
        version = _run(isolated, env, cli, "--version").decode("utf-8").strip()
        _require(version == f"testtrail {wheel.name.split('-')[1]}",
                 "the installed CLI version differs from the wheel version")
        demo = json.loads(_run(isolated, env, cli, "--demo", "--format", "json"))
        _require(demo["decision"] == "selected" and len(demo["selected_tests"]) == 4
                 and len(demo["discovered_tests"]) == 14, "installed demo trace differs from expected")
        card = _run(isolated, env, cli, "--demo").decode("utf-8")
        _require("1 file changed  →  4/14 test files traced" in card,
                 "installed demo terminal card differs from expected")

        audit = json.loads(_run(
            isolated, env, python, "-B", str(PROJECT / "scripts/selection_audit.py"), "--testtrail", cli,
        ))
        _require(audit["passed"] and len(audit["scenarios"]) >= 6, "installed CLI failed the selection audit")

        installed = json.loads(_run(isolated, env, cli, "--repo", str(PROJECT), "--base", commit,
                                    "--head", commit, "--merge-base", "--format", "json"))
        _require(installed["decision"] == "none" and installed["base"] == installed["head"] == commit,
                 "installed CLI failed self-analysis of the committed tree")
        output = scratch / "outputs"
        summary = scratch / "summary"
        action_env = dict(env, GITHUB_WORKSPACE=str(PROJECT), GITHUB_OUTPUT=str(output),
                          GITHUB_STEP_SUMMARY=str(summary), RUNNER_TEMP=str(scratch),
                          TESTTRAIL_BASE=commit, TESTTRAIL_HEAD=commit)
        _run(isolated, action_env, python, "-I", "-B", str(source / "scripts/github_action.py"))
        outputs = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())
        action = json.loads(Path(outputs["report"]).read_text(encoding="utf-8"))
        _require(action == installed and outputs["decision"] == installed["decision"],
                 "archived GitHub Action and installed CLI reports differ")
        _require("**Decision: NONE**" in summary.read_text(encoding="utf-8"),
                 "archived GitHub Action wrote an unexpected summary")
        return {
            "commit": commit,
            "version": version,
            "python": sys.version.split()[0],
            "git": _run(isolated, env, "git", "--version").decode("ascii").strip(),
            "wheel": wheel.name,
            "wheel_bytes": wheel.stat().st_size,
            "wheel_contents": members,
            "demo": {"traced": len(demo["selected_tests"]), "discovered": len(demo["discovered_tests"])},
            "selection_audit": sorted(audit["scenarios"]),
            "self_analysis": installed["decision"],
            "action_bridge": outputs["decision"],
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", default="HEAD", help="commit to build (default: HEAD)")
    args = parser.parse_args()
    try:
        result = verify(args.revision)
    except (OSError, ValueError, VerificationError, zipfile.BadZipFile, subprocess.TimeoutExpired) as error:
        print(f"Release verification failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
