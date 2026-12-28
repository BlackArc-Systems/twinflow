"""Manifested, quiesced backup and safe restore for a dedicated workspace."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import zipfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path, PurePosixPath
from typing import IO, NotRequired, TypedDict

from twinflow.application.process_inputs import ProcessInputs

MAX_BACKUP_FILES = 10_000
MAX_BACKUP_BYTES = 2_147_483_648
MAX_MANIFEST_BYTES = 2_000_000
_FIXED_ZIP_TIME = (2020, 1, 1, 0, 0, 0)
_DATABASE_TABLES = {
    "workspace.sqlite3": ("records", "requests", "audit_events"),
    "operational-data.sqlite": (
        "operational_events",
        "operational_snapshots",
        "operational_batches",
        "operational_source_cursors",
    ),
    "actions.sqlite3": ("approvals", "outbox", "receipts"),
}
_LEGACY_VERSION = 1
_BACKUP_VERSION = 2
_FILE_ROOTS = ("artifacts", "projects", "process", "decisions")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")


class FileMetadata(TypedDict):
    sha256: str
    size: int


class BackupManifest(TypedDict):
    schema_version: int
    files: dict[str, FileMetadata]
    directories: NotRequired[list[str]]
    record_counts: NotRequired[dict[str, dict[str, int]]]


def backup_workspace(root: str | Path, destination: str | Path) -> dict[str, object]:
    """Archive the authoritative workspace data while holding the owner lock."""
    workspace = _source_workspace(root)
    output = Path(destination).resolve()
    if output == workspace or workspace in output.parents:
        raise ValueError("Backup output must be outside the source workspace")
    output.parent.mkdir(parents=True, exist_ok=True)
    with _workspace_lock(workspace):
        database_paths = _database_paths(workspace)
        with tempfile.TemporaryDirectory(dir=output.parent) as temporary_name:
            temporary = Path(temporary_name)
            sources, directories = _workspace_files(workspace)
            record_counts = {}
            for name, source in database_paths:
                copy = temporary / name
                _backup_database(source, copy)
                record_counts[name] = _inspect_database(copy, workspace=workspace)
                sources.append((name, copy))
            _check_source_bounds(sources, directories)
            files: dict[str, FileMetadata] = {}
            manifest: BackupManifest = {
                "schema_version": _BACKUP_VERSION,
                "files": files,
                "directories": directories,
                "record_counts": record_counts,
            }
            archive_tmp = temporary / "workspace-backup.zip"
            archive_tmp.touch(mode=0o600)
            with zipfile.ZipFile(archive_tmp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                remaining = MAX_BACKUP_BYTES
                for name, path in sorted(sources):
                    with (
                        path.open("rb") as source_file,
                        archive.open(_zip_info(name), "w", force_zip64=True) as output_file,
                    ):
                        metadata = _copy_file(
                            source_file, output_file, remaining, "Backup content exceeds size limit"
                        )
                    files[name] = metadata
                    remaining -= metadata["size"]
                content = json.dumps(manifest, sort_keys=True).encode()
                if len(content) > MAX_MANIFEST_BYTES:
                    raise ValueError("Backup manifest exceeds size limit")
                archive.writestr(_zip_info("manifest.json"), content)
            archive_tmp.replace(output)
    return dict(manifest)


def restore_workspace(archive_path: str | Path, root: str | Path) -> dict[str, object]:
    """Stream-validate a complete archive in staging, then atomically install it."""
    archive_file = Path(archive_path).resolve(strict=True)
    requested_target = Path(root)
    if requested_target.is_symlink():
        raise ValueError("Restore target must not be a symlink")
    target = requested_target.resolve()
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise ValueError("Restore target must not exist or must be empty")
    target.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=f".{target.name}-restore-", dir=target.parent))
    try:
        with zipfile.ZipFile(archive_file) as archive:
            infos = archive.infolist()
            _check_archive_bounds(infos)
            names = [info.filename for info in infos]
            if len(names) != len(set(names)) or "manifest.json" not in names:
                raise ValueError("Backup has duplicate members or no manifest")
            for info in infos:
                _safe_member(info)
            manifest = _read_manifest(archive)
            if set(names) != {"manifest.json", *manifest["files"]}:
                raise ValueError("Backup members do not match manifest")
            for name in manifest.get("directories", []):
                stage.joinpath(*PurePosixPath(name).parts).mkdir(parents=True, exist_ok=True)
            for name, metadata in manifest["files"].items():
                destination = stage.joinpath(*PurePosixPath(name).parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                _extract_verified(archive, name, destination, metadata)
        legacy = manifest["schema_version"] == _LEGACY_VERSION
        counts = {
            name: _inspect_database(stage / name, workspace=None if legacy else stage)
            for name in _DATABASE_TABLES
            if name in manifest["files"]
        }
        if not legacy and counts != manifest["record_counts"]:
            raise ValueError("Backup database record counts do not match manifest")
        stage.replace(target)
        if legacy:
            return {**manifest, "omitted_roots": list(_FILE_ROOTS[1:])}
        return dict(manifest)
    except (OSError, KeyError, RuntimeError, json.JSONDecodeError, zipfile.BadZipFile) as exc:
        raise ValueError(f"Invalid backup archive: {exc}") from exc
    finally:
        if stage.exists():
            shutil.rmtree(stage)


def _source_workspace(root: str | Path) -> Path:
    try:
        workspace = Path(root).resolve(strict=True)
    except FileNotFoundError as exc:
        raise ValueError("Workspace does not exist") from exc
    if not workspace.is_dir():
        raise ValueError("Workspace must be a directory")
    return workspace


@contextmanager
def _workspace_lock(workspace: Path) -> Iterator[None]:
    lock_path = workspace / ".owner.lock"
    if lock_path.is_symlink():
        raise ValueError("Workspace owner lock must not be a symlink")
    handle: IO[bytes] = lock_path.open("a+b")
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("Workspace is active; stop the service before backup") from exc
        yield
    finally:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def _database_paths(workspace: Path) -> list[tuple[str, Path]]:
    paths: list[tuple[str, Path]] = []
    for name in _DATABASE_TABLES:
        path = workspace / name
        if path.is_symlink():
            raise ValueError(f"Backup refuses symlink database: {name}")
        if path.exists():
            if not path.is_file():
                raise ValueError(f"Workspace database is not a regular file: {name}")
            paths.append((name, path))
    if not paths or paths[0][0] != "workspace.sqlite3":
        raise ValueError("Workspace database does not exist")
    return paths


def _workspace_files(workspace: Path) -> tuple[list[tuple[str, Path]], list[str]]:
    """Keep files and empty directories in the workspace's owned storage roots."""
    sources: list[tuple[str, Path]] = []
    directories: list[str] = []

    def fail(error: OSError) -> None:
        raise error

    for name in _FILE_ROOTS:
        root = workspace / name
        if root.is_symlink() or (root.exists() and not root.is_dir()):
            raise ValueError(f"Backup storage root must be a directory: {name}")
        if not root.exists():
            continue
        for current, folders, names in os.walk(root, onerror=fail):
            folder = Path(current)
            relative = folder.relative_to(workspace)
            folders[:] = sorted(
                entry for entry in folders if not _scratch_path(relative.parts + (entry,))
            )
            if not folders and not names:
                directories.append(relative.as_posix())
            for entry in [*folders, *names]:
                path = folder / entry
                member = path.relative_to(workspace).as_posix()
                if _scratch_path(path.relative_to(workspace).parts):
                    continue
                if path.is_symlink():
                    raise ValueError(f"Backup refuses symlink workspace data: {member}")
                if entry in folders:
                    continue
                if not path.is_file() or not _allowed_name(member, _BACKUP_VERSION):
                    raise ValueError(f"Backup refuses invalid workspace file: {member}")
                sources.append((member, path))
    return sources, sorted(directories)


def _backup_database(source: Path, destination: Path) -> None:
    try:
        with (
            closing(sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)) as database,
            closing(sqlite3.connect(destination)) as backup,
        ):
            database.backup(backup)
    except sqlite3.DatabaseError as exc:
        raise ValueError(f"Invalid SQLite database: {source.name}") from exc


def _check_source_bounds(sources: list[tuple[str, Path]], directories: list[str]) -> None:
    if len(sources) + len(directories) > MAX_BACKUP_FILES:
        raise ValueError("Backup file count exceeds limit")
    if sum(path.stat().st_size for _, path in sources) > MAX_BACKUP_BYTES:
        raise ValueError("Backup content exceeds size limit")


def _check_archive_bounds(infos: list[zipfile.ZipInfo]) -> None:
    if len(infos) > MAX_BACKUP_FILES + 1:
        raise ValueError("Backup file count exceeds limit")
    if sum(info.file_size for info in infos if info.filename != "manifest.json") > MAX_BACKUP_BYTES:
        raise ValueError("Backup content exceeds size limit")


def _read_manifest(archive: zipfile.ZipFile) -> BackupManifest:
    info = archive.getinfo("manifest.json")
    if info.file_size > MAX_MANIFEST_BYTES:
        raise ValueError("Backup manifest exceeds size limit")
    with archive.open(info) as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError("Unsupported backup manifest")
    version = value.get("schema_version")
    if type(version) is not int or version not in (_LEGACY_VERSION, _BACKUP_VERSION):
        raise ValueError("Unsupported backup manifest")
    fields = {"schema_version", "files"}
    if version == _BACKUP_VERSION:
        fields.update(("directories", "record_counts"))
    if set(value) != fields:
        raise ValueError("Unsupported backup manifest")
    files_value = value.get("files")
    if not isinstance(files_value, dict):
        raise ValueError("Backup manifest files must be an object")
    files: dict[str, FileMetadata] = {}
    for name, metadata_value in files_value.items():
        if not isinstance(name, str) or not _allowed_name(name, version):
            raise ValueError(f"Backup manifest contains disallowed file: {name!r}")
        if not isinstance(metadata_value, dict) or set(metadata_value) != {"sha256", "size"}:
            raise ValueError(f"Backup manifest metadata is invalid: {name}")
        digest = metadata_value.get("sha256")
        size = metadata_value.get("size")
        if (
            not isinstance(digest, str)
            or _DIGEST.fullmatch(digest) is None
            or not isinstance(size, int)
            or isinstance(size, bool)
            or not 0 <= size <= MAX_BACKUP_BYTES
        ):
            raise ValueError(f"Backup manifest metadata is invalid: {name}")
        files[name] = {"sha256": digest, "size": size}
    if "workspace.sqlite3" not in files:
        raise ValueError("Backup manifest omits workspace.sqlite3")
    manifest: BackupManifest = {"schema_version": version, "files": files}
    if version == _BACKUP_VERSION:
        manifest["directories"] = _read_directories(value["directories"], files)
        manifest["record_counts"] = _read_counts(value["record_counts"], files)
    return manifest


def _read_directories(value: object, files: dict[str, FileMetadata]) -> list[str]:
    if not isinstance(value, list) or len(value) + len(files) > MAX_BACKUP_FILES:
        raise ValueError("Backup manifest directories are invalid")
    directories: list[str] = []
    for name in value:
        if (
            not isinstance(name, str)
            or not _allowed_name(name, _BACKUP_VERSION, directory=True)
            or name in files
        ):
            raise ValueError("Backup manifest contains an invalid directory")
        directories.append(name)
    if len(directories) != len(set(directories)):
        raise ValueError("Backup manifest contains duplicate directories")
    return directories


def _read_counts(value: object, files: dict[str, FileMetadata]) -> dict[str, dict[str, int]]:
    if not isinstance(value, dict) or set(value) != files.keys() & _DATABASE_TABLES.keys():
        raise ValueError("Backup manifest database inventory is invalid")
    counts: dict[str, dict[str, int]] = {}
    for database, tables in value.items():
        if not isinstance(tables, dict) or not tables.keys() <= set(_DATABASE_TABLES[database]):
            raise ValueError("Backup manifest database inventory is invalid")
        if any(type(count) is not int or count < 0 for count in tables.values()):
            raise ValueError("Backup manifest database record counts are invalid")
        counts[database] = tables
    return counts


def _scratch_path(parts: tuple[str, ...]) -> bool:
    return (
        (len(parts) >= 2 and parts[0] == "projects" and parts[1].startswith(".incoming-"))
        or (len(parts) >= 3 and parts[0] == "process" and parts[2] == "work")
        or (
            len(parts) >= 3
            and parts[:2] == ("artifacts", "process-inputs")
            and parts[2].startswith(".capture-")
        )
    )


def _allowed_name(name: str, version: int, *, directory: bool = False) -> bool:
    path = PurePosixPath(name)
    if (
        not path.parts
        or path.is_absolute()
        or ".." in path.parts
        or "\\" in name
        or path.as_posix() != name
        or _scratch_path(path.parts)
    ):
        return False
    if not directory and name in _DATABASE_TABLES:
        return True
    roots = ("artifacts",) if version == _LEGACY_VERSION else _FILE_ROOTS
    return path.parts[0] in roots and (directory or len(path.parts) > 1)


def _safe_member(info: zipfile.ZipInfo) -> None:
    if not _allowed_name(info.filename, _BACKUP_VERSION) and info.filename != "manifest.json":
        raise ValueError(f"Unsafe backup member: {info.filename}")
    if info.is_dir():
        raise ValueError(f"Unsafe backup member: {info.filename}")
    mode = info.external_attr >> 16
    if mode & 0o170000 == 0o120000:
        raise ValueError(f"Backup contains symlink: {info.filename}")


def _extract_verified(
    archive: zipfile.ZipFile, name: str, destination: Path, metadata: FileMetadata
) -> None:
    with archive.open(name) as source, destination.open("xb") as output:
        copied = _copy_file(source, output, metadata["size"], f"Backup size mismatch: {name}")
    if copied != metadata:
        raise ValueError(f"Backup digest mismatch: {name}")


def _inspect_database(path: Path, *, workspace: Path | None) -> dict[str, int]:
    workspace_db = path.name == "workspace.sqlite3"
    expected_tables = _DATABASE_TABLES[path.name]
    try:
        uri = f"{path.as_uri()}?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as database:
            row = database.execute("PRAGMA quick_check").fetchone()
            tables = {
                item[0]
                for item in database.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if row != ("ok",) or (workspace_db and not set(expected_tables) <= tables):
                raise ValueError(f"Backup database failed validation: {path.name}")
            if database.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise ValueError(f"Backup database contains broken references: {path.name}")
            counts = {}
            for table in set(expected_tables) & tables:
                query = f"SELECT COUNT(*) FROM {table}"  # noqa: S608 - fixed table names
                counts[table] = int(database.execute(query).fetchone()[0])
            if workspace_db and workspace is not None:
                _check_workspace_references(database, workspace)
            return counts
    except sqlite3.DatabaseError as exc:
        raise ValueError(f"Backup database is invalid: {path.name}") from exc


def _check_workspace_references(database: sqlite3.Connection, workspace: Path) -> None:
    projects = {row[0] for row in database.execute("SELECT id FROM records WHERE kind='projects'")}
    for project in projects:
        if (
            not isinstance(project, str)
            or not re.fullmatch(r"[0-9a-f]{32}", project)
            or not (workspace / "projects" / project).is_dir()
        ):
            raise ValueError("Workspace backup is missing a project folder")
    for (reference,) in database.execute("SELECT job_id FROM requests"):
        if not isinstance(reference, str) or not reference:
            raise ValueError("Workspace backup contains an invalid request result reference")
        if "/" in reference:
            kind, _, identity = reference.partition("/")
        else:
            kind, identity = "jobs", reference
        if (
            database.execute(
                "SELECT 1 FROM records WHERE kind=? AND id=?", (kind, identity)
            ).fetchone()
            is None
        ):
            raise ValueError("Workspace backup contains a request without its result record")
    inputs = database.execute(
        "SELECT DISTINCT json_extract(body, '$.input_digest') FROM records "
        "WHERE kind = 'jobs' AND json_extract(body, '$.domain') = 'process' "
        "AND json_extract(body, '$.input_digest') IS NOT NULL"
    )
    for (digest,) in inputs:
        if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            raise ValueError("Workspace backup contains an invalid process input reference")
        root = workspace / "artifacts" / "process-inputs" / digest
        try:
            ProcessInputs(root, digest).verify()
        except (OSError, ValueError) as exc:
            raise ValueError(f"Workspace backup process input verification failed: {exc}") from exc


def _copy_file(
    source: IO[bytes],
    output: IO[bytes],
    limit: int,
    error: str,
) -> FileMetadata:
    digest = hashlib.sha256()
    size = 0
    for block in iter(lambda: source.read(1024 * 1024), b""):
        size += len(block)
        if size > limit:
            raise ValueError(error)
        digest.update(block)
        output.write(block)
    return {"sha256": digest.hexdigest(), "size": size}


def _zip_info(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, _FIXED_ZIP_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o100600 << 16
    return info
