# Back up and restore

![A process line beside a glass safe that holds a ghost copy of the line](../images/headers/how-to-back-up-and-restore.webp)

This guide answers one question. How do I save my workspace so I can get it back after a disk fails or a mistake?

## What this does

`twinflow admin backup` packs workspace databases, project files, saved process data, evidence artifacts, and published decisions into one ZIP file. `twinflow admin restore` verifies the archive and installs it in a new folder.

## Before you start

- You run the service. The workspace is the folder you gave it with `--workspace-root`. Here it is `.twinflow-workspace`. It holds `workspace.sqlite3`.
- Stop the service and pause any separate commands publishing into the workspace before taking the backup.
- These commands work on files. They do not talk to a running server.
- Keep deployment configuration, the caller-token registry, and the existing signing key in your protected configuration and secret backups. Twinflow uses the original signing key to verify stored planning artifacts after restore.

## Steps

1. Stop the service. Then pack the workspace. The archive must be outside the workspace folder.

   ```bash
   twinflow admin backup --workspace .twinflow-workspace --out backup.zip
   ```

   The command prints a version 2 manifest and stores it as `manifest.json` in the archive. It lists each file's SHA-256 digest and size, any empty storage directories, and record counts for the workspace databases.

2. Restore into a folder that does not exist, or is empty.

   ```bash
   twinflow admin restore --workspace restored-workspace backup.zip
   ```

   Restore prints the verified manifest. Version 1 archives contain the databases and run artifacts only. Their result lists `projects`, `process`, and `decisions` under `omitted_roots`. Recover any missing files from a separately retained copy of the original workspace before relying on a legacy restore.

3. Start the same service version with `--workspace-root restored-workspace` and supply its saved configuration. In a signed deployment, point `TWINFLOW_SIGNING_KEY_FILE` at the original key and `TWINFLOW_TOKENS_FILE` at the restored registry, both outside the workspace.

4. Open a restored project, inspect a saved setup and a completed run, and check the evidence and audit history. Repeat a representative run with its saved inputs to check recovery.

## What you get

Restore verifies archive paths, file digests, database integrity, counts, and workspace references in staging before installing a version 2 backup.

## If something goes wrong

- **"Workspace is active; stop the service before backup"**: another process owns the workspace. Stop the service and run it again.
- **"Backup output must be outside the source workspace"**: put `--out` in another folder.
- **"Restore target must not exist or must be empty"**: restore never writes over a workspace. Pick a new folder name, or move the old one aside.
- **"Invalid backup archive: ..."**: the zip is damaged or edited. Restore refuses it, and the target folder is not made.
- **"refusing to overwrite an existing file"**: `signing-key new` never replaces a key. Pick a new `--out`.
- **Lost key**: the signed planning profile no longer verifies. Create a replacement with `twinflow admin signing-key new --out service.key`, restart with that key, and put the profile again. See the [agent guide](../enterprise/AGENT-GUIDE.md#signing-key).

## Next

[Connect an agent](connect-an-agent.md) makes tokens for callers. The full admin command list is in the [CLI reference](../cli.md).
