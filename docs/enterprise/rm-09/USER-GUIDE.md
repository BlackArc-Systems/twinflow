# RM-09 Dedicated Service Operations Guide

## Local service

Loopback is the safe default and does not require a token:

```bash
python -m twinflow.service.serve --host 127.0.0.1 \
  --workspace-root .twinflow-workspace --models-root examples
```

This mode is for one trusted operator on the same machine. It is not tenant isolation.

## Dedicated network service

Create a caller token registry and set explicit browser/host allowlists before binding beyond loopback:

```bash
export TWINFLOW_TOKENS_FILE=/etc/twinflow/tokens.json
twinflow admin token new --caller planner --scopes read,plan --days 90   # prints the token once
export TWINFLOW_SIGNING_KEY_FILE=/etc/twinflow/signing.key
twinflow admin signing-key new --out "$TWINFLOW_SIGNING_KEY_FILE"
export TWINFLOW_ALLOWED_HOSTS='twinflow.internal.example'
export TWINFLOW_CORS_ORIGINS='https://planner.internal.example'
python -m twinflow.service.serve --host 0.0.0.0 --port 8000 \
  --workspace-root /srv/twinflow/workspace
```

Clients send `Authorization: Bearer <token>` for every `/api` call and for OpenAPI/docs routes.
`/health` and `/ready` are intentionally unauthenticated, return no workspace data, and support
infrastructure probes. Responses include `X-Correlation-ID`; a client may supply up to 128 safe
letters, digits, dots, underscores, or hyphens in that header.

Each token belongs to one named service caller with `read`, `plan`, `admin`, or a mix of scopes.
The registry stores token hashes and is read at startup. Rotate a token by minting a new one,
removing the old entry and restarting the service. Run separate service processes and workspace
directories for separate trust domains. See the [hosted pilot identity requirements](../TWINFLOW-DOT-HOSTING.md#identity-and-authorization).

Only one process can own a workspace. A second process exits during application construction.
After an unclean restart, queued/running experiments become `interrupted` and cancellation
requests become `canceled`; clients must submit a new request key to retry interrupted work.

## Evidence and bounds

`GET /api/workspace/jobs/{job_id}/evidence?offset=0&limit=100` pages evidence embedded in a job
result. The endpoint never accepts a path. Imports, submissions, cancellations, and exports write
append-only audit metadata in SQLite. Configure runtime bounds by explicitly constructing
`ServiceSettings` when embedding the app; environment construction intentionally exposes only
the bind token and allowlists at present.

## Backup and restore

Stop the service before creating a backup. The command checks the same owner lock as the service
and refuses to run while that workspace is active:

```bash
python -m twinflow.cli.admin backup \
  --workspace /srv/twinflow/workspace --out /backups/twinflow-workspace.zip
```

Restore into a path that is absent or empty:

```bash
python -m twinflow.cli.admin restore /backups/twinflow-workspace.zip \
  --workspace /srv/twinflow/restored-workspace
```

Version 2 archives include the SQLite stores, project uploads, saved process data, run artifacts,
and published decisions. Restore validates the manifest, data files, database integrity, and
record counts before installing the staged workspace. Version 1 archives remain readable and
report which storage roots they omitted. See the [backup and restore guide](../../how-to/back-up-and-restore.md)
for external configuration and signing keys, and rehearse the recovery workflow periodically.
This local checkpoint captures a stopped workspace at the time of backup.

## Release candidate and rollback

The `twinflow-release-candidate` CI artifact bundles the installed wheel, the production workspace
build, locked runtime requirements, version and source revision, CycloneDX inventories for the
Python runtime lock and web build inputs, local restore measurements in `verification.json`,
and checksums. Keep the previous
accepted bundle and a verified pre-upgrade backup with its signing key and service configuration.

1. From the unpacked artifact root, verify `SHA256SUMS` with `sha256sum -c SHA256SUMS` on Linux
   or `shasum -a 256 -c SHA256SUMS` on macOS. Install the locked requirements and the matching wheel
   in a fresh environment. Serve the bundle's `web/` with `--web-root` from that installation on
   the same origin as its API. For versioned workspace builds, startup checks
   `web/workspace-build.json` against the runtime version before opening the workspace.
2. Before moving traffic, check `/ready`, compare the authenticated `/api/workspace/runtime`
   version with `VERSION`, and open a saved workspace link. Sign in, open a completed run, and
   download its evidence. Keep HTML revalidation and fingerprinted asset caching at the proxy.
3. If the rehearsal fails, stop the candidate. Restore the pre-upgrade backup into a fresh
   workspace directory. Serve the previous wheel and its matching `web/` with the saved signing key
   and configuration. Repeat the checks on the recovered service before moving traffic.
