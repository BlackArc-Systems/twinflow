"""Run the documented local starter through the installed `twinflow` command."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def main() -> int:
    """Validate and run the bundled capsule, then check its retained result contract."""
    repository = Path(__file__).resolve().parents[1]
    capsule = repository / "examples" / "cnc-shop" / "cnc-shop.twin.yaml"
    cli = shutil.which("twinflow") or str(Path(sys.executable).with_name("twinflow"))
    if not Path(cli).is_file():
        raise RuntimeError("Install the Twinflow package before running this smoke")

    # The executable is the installed Twinflow entry point; all arguments are fixed or temp paths.
    validated = subprocess.run(  # noqa: S603
        [cli, "scenario", "validate", str(capsule)],
        cwd=repository,
        check=False,
        capture_output=True,
        text=True,
    )
    if validated.returncode != 0:
        raise RuntimeError(f"Starter capsule validation failed: {validated.stderr}")

    with tempfile.TemporaryDirectory(prefix="twinflow-starter-") as temporary:
        output = Path(temporary) / "run"
        completed = subprocess.run(  # noqa: S603
            [
                cli,
                "scenario",
                "run",
                str(capsule),
                "--reps",
                "5",
                "--seed",
                "42",
                "--summary",
                "--out",
                str(output),
            ],
            cwd=repository,
            check=False,
            capture_output=True,
            text=True,
        )
        if completed.returncode != 0:
            raise RuntimeError(f"Starter capsule run failed: {completed.stderr}")
        result_path = output / "result.json"
        if not result_path.is_file():
            raise RuntimeError("Starter run did not write result.json")
        result = json.loads(result_path.read_text(encoding="utf-8"))
        if (
            result.get("domain") != "manufacturing"
            or result.get("replications") != 5
            or result.get("seed") != 42
            or result.get("validity") != "provisional"
            or len(result.get("per_replication", [])) != 5
        ):
            raise RuntimeError("Starter result is missing required scope or evidence fields")

    print("Documented starter passed: capsule validates and writes five seeded replications.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
