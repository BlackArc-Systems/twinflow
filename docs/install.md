# Install

![A gantry crane lowering crates onto an empty foundation plate](images/headers/install.webp)

Twinflow currently supports installation from a source checkout or a pinned Git
revision. There is no published wheel, public package-index release, container image,
or deployment chart. The local workspace is intended for one dedicated trusted
workspace; it is not a hosted multi-tenant deployment. See the [operating
boundary](enterprise/README.md#provenance-and-trust-boundary) before choosing a pilot
environment.

## Local development from a checkout

Requirements: Python 3.11 or newer, Node.js 22.12 or newer, and npm. From the
repository root, install the API and development extras into a virtual environment:

```bash
python -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[api,dev]"
```

The `dev` extra includes `charts`, which currently builds a hash-pinned Pillow source
archive from the upstream repository because the required fix is not yet available as
a PyPI `13.1.0` release. Installing `dev` or `charts` therefore needs a C compiler and
JPEG and zlib development headers. On Ubuntu, install `libjpeg-dev` and `zlib1g-dev`
before the Python extras. On macOS, install the Command Line Tools and a JPEG
development library. The archived source identifies itself as `13.1.0.dev0`; this is
not a claim that PyPI has released Pillow 13.1.0. The independent dependency audit
covers registry packages; [the fresh-wheel smoke](../scripts/smoke_wheel.py) checks the
pinned source provenance and PNG rendering separately.

The editable install uses the source in this checkout. The core package includes the
simulation engine, scenario and data contracts, baseline scheduler, validation, and
verification. Core runtime dependencies include SimPy, NumPy, Polars, SciPy, PyYAML,
SimpleEval, Plotly, openpyxl, and Pydantic.

In another terminal, install the locked web dependencies and start the UI:

```bash
cd web
npm ci
npm run dev
```

Start the API in terminal one with:

```bash
.venv/bin/python -m twinflow.service.serve --host 127.0.0.1 --port 8000 \
  --models-root examples --workspace-root .twinflow-workspace
```

Open the local URL printed by Vite. For the complete first run, follow the
[quickstart](quickstart.md). If port 8000 belongs to another service, select a free API
port and point Vite at it, for example:

```bash
.venv/bin/python -m twinflow.service.serve --host 127.0.0.1 --port 8010 \
  --models-root examples --workspace-root .twinflow-workspace
```

In the `web` terminal, run `TWINFLOW_API_TARGET=http://127.0.0.1:8010 npm run dev`.

## Pinned source installation

For another project, use a reviewed commit rather than a moving branch. Repository SSH
access is required:

```bash
python -m pip install "twinflow[api,agent,scheduling] @ git+ssh://git@github.com/BlackArc-Systems/twinflow.git@<release-commit>"
```

Use the `api` extra for the REST service and file uploads, `agent` for MCP, and
`scheduling` for the optional OR-Tools CP-SAT solver. The deterministic baseline
scheduler does not need the `scheduling` extra. Add `dev` only for repository checks;
it installs test and lint tools. For a local checkout, use the editable install above
instead of the pinned Git form.

## Feature checks

After installing from a checkout, confirm the basic CLI and API service are available:

```bash
twinflow --help
twinflow scenario validate examples/spring/spring.twin.yaml
python -m twinflow.service.serve --help
```

To check optional capabilities, run `python -m twinflow.mcp.server --help` after
installing `agent`, and `twinflow schedule examples/scheduling/problem.json --solver
baseline` after installing the core. To use CP-SAT, install `scheduling` and pass
`--solver ortools`.

## Serve the built workspace

Run `npm ci` and `npm run build` from `web/`, then start the API from the repository root:

```bash
twinflow serve --web-root web/dist --models-root examples --workspace-root .twinflow-workspace
```

Open `http://127.0.0.1:8000/`. The API serves the built UI and its assets on the same
origin. A release-candidate archive pairs the wheel with the built `web/` directory,
synthetic `examples/`, font notices, source revision, and a checksum manifest. Verify
`SHA256SUMS`, install the wheel with the required extras, and set `--web-root` and
`--models-root` to the extracted `web/` and `examples/` directories. Retain a matching prior
bundle for rollback. See the [operating
boundary](enterprise/README.md) before using customer data.

## Verification for maintainers

These commands need the `dev` extra and are repository checks, not steps required by an
operator installing a pinned source revision:

```bash
python -m pytest -q
ruff check src tests scripts
ruff format --check src tests scripts
mypy --strict src
```

From `web/`, `npm run build` type-checks and builds the frontend. `npm run test:browser`
and `npm run test:process-e2e` start local services with disposable workspaces. For
deployment, backup, and restore instructions, see the [enterprise workspace
guide](enterprise/README.md#legacy-manufacturing-and-command-line) and the
[release roadmap](enterprise/ENTERPRISE-RELEASE-ROADMAP.md).
