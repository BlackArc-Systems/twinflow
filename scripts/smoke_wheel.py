"""Check a fresh Twinflow wheel installation outside the source checkout."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import subprocess
import sys
from importlib.metadata import distribution, requires
from importlib.resources import files
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory


def smoke_core() -> None:
    package = files("twinflow")
    required = (
        "erp/erp.schema.json",
        "process/assets/process.template.html",
        "process/assets/THIRD-PARTY-LICENSES.txt",
        "process/process-defaults.yaml",
        "process/schema/results.schema.json",
        "report/assets/report.template.html",
        "report/assets/THIRD-PARTY-LICENSES.txt",
        "scenario/schema.json",
        "scheduling/problem.schema.json",
    )
    for relative in required:
        if not package.joinpath(*relative.split("/")).is_file():
            raise RuntimeError(f"Missing installed asset: {relative}")


def smoke_cli() -> None:
    """Execute the installed console script and a tiny capsule outside the checkout."""
    cli = Path(sys.executable).with_name("twinflow")
    if not cli.is_file():
        raise RuntimeError("The installed wheel did not create the twinflow console script")
    # The executable is derived from this installed environment's interpreter.
    help_result = subprocess.run(  # noqa: S603
        [str(cli), "--help"], capture_output=True, text=True, check=False
    )
    if help_result.returncode != 0 or "scenario" not in help_result.stdout:
        raise RuntimeError("The installed twinflow console script could not show help")

    capsule = {
        "schema_version": "0.1",
        "required_capabilities": ["office.basic"],
        "model": {
            "domain": "office",
            "revision": "wheel-smoke",
            "resources": [
                {"id": "analyst", "roles": ["analyst"], "capacity": 1, "calendar": [[0, 1000]]}
            ],
            "tasks": [{"id": "intake", "duration": 2, "role": "analyst"}],
        },
        "snapshot": {
            "id": "wheel-smoke-snapshot",
            "as_of": "2026-09-12T08:00:00-05:00",
            "model_revision": "wheel-smoke",
            "cases": [{"id": "wheel-smoke-case", "data": {}}],
        },
        "experiment": {"id": "wheel-smoke", "replications": 1, "seed": 42},
        "assumptions": ["Wheel installation smoke only."],
        "provenance": {"source": "scripts/smoke_wheel.py"},
    }
    with TemporaryDirectory(prefix="twinflow-wheel-smoke-") as temporary:
        root = Path(temporary)
        path = root / "office.twin.json"
        path.write_text(json.dumps(capsule), encoding="utf-8")
        validation = subprocess.run(  # noqa: S603
            [str(cli), "scenario", "validate", str(path)],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        if validation.returncode != 0:
            raise RuntimeError(f"Installed wheel rejected its smoke capsule: {validation.stderr}")
        output = root / "result"
        run = subprocess.run(  # noqa: S603
            [
                str(cli),
                "scenario",
                "run",
                str(path),
                "--seed",
                "42",
                "--reps",
                "1",
                "--out",
                str(output),
            ],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        if run.returncode != 0:
            raise RuntimeError(f"Installed wheel could not run its smoke capsule: {run.stderr}")
        result = json.loads((output / "result.json").read_text(encoding="utf-8"))
        if result.get("domain") != "office" or result.get("seed") != 42:
            raise RuntimeError("Installed wheel returned the wrong smoke result")


async def smoke_api(*, agent: bool) -> None:
    from twinflow.service.app import create_app

    with TemporaryDirectory() as workspace:
        app = create_app(workspace_root=workspace)
        async with app.router.lifespan_context(app):
            paths = app.openapi()["paths"]
            if "/api/workspace/projects" not in paths:
                raise RuntimeError("Missing project routes in the installed API")
            mounted_mcp = any(getattr(route, "path", None) == "/mcp" for route in app.routes)
            if mounted_mcp != agent:
                raise RuntimeError(f"Unexpected MCP availability for wheel profile: {mounted_mcp}")


def smoke_charts() -> None:
    """Verify the hash-pinned upstream Pillow source and render a PNG chart."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from packaging.requirements import Requirement
    from PIL import Image

    chart_requirements = [Requirement(item) for item in requires("twinflow") or ()]
    pin = next((item.url for item in chart_requirements if item.name.lower() == "pillow"), None)
    if pin is None:
        raise RuntimeError("Missing the chart profile's upstream Pillow source pin")
    expected_url, _, expected_digest = pin.partition("#sha256=")
    if not re.fullmatch(r"[a-f0-9]{64}", expected_digest):
        raise RuntimeError("The Pillow source pin must include a SHA-256 archive digest")

    metadata = distribution("pillow").read_text("direct_url.json")
    source = json.loads(metadata) if metadata else {}
    actual_url = source.get("url", "").partition("#")[0]
    actual_digest = source.get("archive_info", {}).get("hashes", {}).get("sha256")
    if actual_url != expected_url or actual_digest not in (None, expected_digest):
        raise RuntimeError("Installed Pillow does not match Twinflow's declared patched source")

    figure = Figure(figsize=(2, 1), dpi=100)
    figure.subplots().plot([0, 1], [0, 1])
    with BytesIO() as png:
        FigureCanvasAgg(figure).print_png(png)
        png.seek(0)
        with Image.open(png) as rendered:
            rendered.load()
            if rendered.format != "PNG" or rendered.size != (200, 100):
                raise RuntimeError("The chart profile did not render the expected PNG")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=("core", "api", "agent", "charts"))
    args = parser.parse_args()
    smoke_core()
    smoke_cli()
    if args.profile == "charts":
        smoke_charts()
    elif args.profile in ("api", "agent"):
        asyncio.run(smoke_api(agent=args.profile == "agent"))
