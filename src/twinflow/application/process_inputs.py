"""Immutable process inputs shared by jobs submitted from the same project state."""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from twinflow.application.process_port import CONFIG_FILES
from twinflow.application.process_store import STATE_NAME, ProcessStore, state_tables, write_config
from twinflow.model.loader import dump_document


@dataclass(frozen=True)
class ProcessInputs:
    root: Path
    digest: str

    @property
    def project(self) -> Path:
        return self.root / "project"

    @property
    def state(self) -> Path | None:
        path = self.root / "state" / STATE_NAME
        return path if path.is_file() else None

    def verify(self) -> dict[str, str]:
        """Refuse to use an incomplete or changed input snapshot under a pinned digest."""
        try:
            encoded = (self.root / "manifest.json").read_bytes()
            manifest = json.loads(encoded)
        except (OSError, ValueError) as exc:
            raise ValueError("The saved process input manifest cannot be read") from exc
        actual = _file_digests(self.root)
        if (
            hashlib.sha256(encoded).hexdigest() != self.digest
            or not isinstance(manifest, dict)
            or manifest.get("version") != 1
            or manifest.get("files") != actual
        ):
            raise ValueError("The saved process input files do not match their manifest")
        return actual

    @contextmanager
    def materialize(self) -> Iterator[ProcessInputs]:
        """Give each process port a disposable, independent working copy."""
        with TemporaryDirectory(prefix="twinflow-process-run-") as temporary:
            root = Path(temporary) / "inputs"
            shutil.copytree(self.root, root, ignore=_links)
            working = ProcessInputs(root, self.digest)
            working.verify()
            yield working


def capture_inputs(
    artifacts: Path,
    store: ProcessStore,
    project: Path,
    project_id: str,
    version: str,
    state_id: str | None,
    whatifs: Sequence[dict[str, Any]],
) -> ProcessInputs:
    """Seal the chosen bytes before enqueue. Call with the process store lock held."""
    archive = artifacts / "process-inputs"
    archive.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".capture-", dir=archive) as temporary:
        stage = Path(temporary) / "inputs"
        working = stage / "project"
        shutil.copytree(project, working, ignore=_links)
        for name in CONFIG_FILES:
            (working / name).unlink(missing_ok=True)
        write_config(working, store.version_files(project_id, version))
        tables = store.version_tables(project_id, version)
        if tables is not None:
            if (working / "data").is_dir():
                shutil.rmtree(working / "data")
            for name, data in tables.items():
                target = working / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
        if state_id is not None:
            _capture_state(stage / "state", store, project_id, state_id)
        for whatif in whatifs:
            _capture_whatif(working, whatif)
        manifest = {
            "version": 1,
            "setup_tables_saved": tables is not None,
            "files": _file_digests(stage),
        }
        encoded = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
        identity = hashlib.sha256(encoded).hexdigest()
        (stage / "manifest.json").write_bytes(encoded)
        target = archive / identity
        if not target.exists():
            stage.rename(target)
        return ProcessInputs(target, identity)


def _file_digests(root: Path) -> dict[str, str]:
    files = {}
    for path in sorted(root.rglob("*")):
        if path != root / "manifest.json" and path.is_file() and not path.is_symlink():
            with path.open("rb") as stream:
                files[path.relative_to(root).as_posix()] = hashlib.file_digest(
                    stream, "sha256"
                ).hexdigest()
    return files


def _links(folder: str, names: list[str]) -> set[str]:
    return {name for name in names if (Path(folder) / name).is_symlink()}


def _capture_state(target: Path, store: ProcessStore, project_id: str, state_id: str) -> None:
    source = store.state_path(project_id, state_id)
    target.mkdir()
    shutil.copyfile(source, target / STATE_NAME)
    for name in state_tables(source, source.parent):
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source.parent / name, path)


def _capture_whatif(project: Path, whatif: dict[str, Any]) -> None:
    target = project / "whatifs" / f"{whatif['id']}.yaml"
    target.parent.mkdir(parents=True, exist_ok=True)
    name = whatif.get("file")
    if name is None:
        body = {key: whatif[key] for key in ("label", "does", "kind", "changes")}
        target.write_text(dump_document(body), encoding="utf-8")
    elif (source := project / name) != target:
        shutil.copyfile(source, target)
