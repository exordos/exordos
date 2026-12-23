#    Copyright 2025 Genesis Corporation.
#
#    All Rights Reserved.
#
#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import io
import os
from pathlib import Path
import shutil
import socket
import subprocess
import time
import typing as tp

import yaml

from genesis_devtools.backup import base
from genesis_devtools.backup import qcow
from genesis_devtools.backup import zfs as zfs_backup
from genesis_devtools import logger as logger_base
from genesis_devtools import utils
from genesis_devtools import constants as c


REPORT_NAME = "backups.yaml"
LEGACY_REPORT_NAME = "backups.json"
STAGING_MARKER = ".genesis-in-progress"
CHUNK_SIZE = 1024 * 1024


def read_backup_report(directory: Path) -> dict:
    for filename in (REPORT_NAME, LEGACY_REPORT_NAME):
        path = directory / filename
        if not path.is_symlink() and path.is_file():
            with path.open(encoding="utf-8") as report_file:
                report = yaml.safe_load(report_file)
            if not isinstance(report, dict):
                raise ValueError(f"Invalid backup report: {path}")
            return report
    raise FileNotFoundError(f"No backup report in {directory}")


def backup_directory(root: Path, name: str) -> Path:
    if not zfs_backup.RUN_NAME.fullmatch(name):
        raise ValueError(f"Invalid backup name: {name}")
    directory = root / name
    if directory.is_symlink() or not directory.is_dir():
        raise FileNotFoundError(f"Backup not found: {name}")
    return directory


@contextmanager
def _process(command, **kwargs):
    """Reap the producer even if a downstream stage fails or is interrupted."""
    with subprocess.Popen(command, stdout=subprocess.PIPE, **kwargs) as proc:
        try:
            yield proc
            if proc.wait():
                raise subprocess.CalledProcessError(proc.returncode, command)
        finally:
            if proc.poll() is None:
                proc.kill()


class _LocalBackup:
    _compression = None
    _min_free_disk_space_gb = 0

    def _remove_interrupted_runs(self):
        # The CLI holds the host backup lock for the entire cycle.
        with os.scandir(self._backup_dir) as entries:
            for entry in entries:
                if not entry.name.endswith(".partial"):
                    continue
                if not zfs_backup.RUN_NAME.fullmatch(entry.name[:-8]):
                    continue
                if not entry.is_dir(follow_symlinks=False):
                    continue
                marker = os.path.join(entry.path, STAGING_MARKER)
                if os.path.isfile(marker) and not os.path.islink(marker):
                    with open(marker, encoding="utf-8") as file:
                        if file.read(256) == socket.gethostname():
                            shutil.rmtree(entry.path)

    def _check_space(self, size=0):
        if self._min_free_disk_space_gb:
            free = shutil.disk_usage(self._backup_dir).free
            if free - size < self._min_free_disk_space_gb << c.GB_SHIFT:
                raise OSError(f"Insufficient free space in {self._backup_dir}")

    def _write_stream(self, source, output, encryption):
        def write(data):
            self._check_space(len(data))
            output.write(data)

        if encryption:
            return utils.encrypt_stream(source, write, encryption.key, encryption.iv)
        size = 0
        while chunk := source.read(CHUNK_SIZE):
            write(chunk)
            size += len(chunk)
        return size

    def _compress(self, source, output, encryption):
        # Drain stdout concurrently so neither side of the pipe can fill up.
        command = [self._compression, "-c"]
        env = None
        if self._compression == "zstd":
            env = os.environ.copy()
            env.setdefault("ZSTD_CLEVEL", "3")
            env.setdefault("ZSTD_NBTHREADS", "8")
        size = 0
        with ThreadPoolExecutor(max_workers=1) as worker:
            with _process(command, stdin=subprocess.PIPE, env=env) as proc:
                def drain():
                    with proc.stdout:
                        self._write_stream(proc.stdout, output, encryption)

                result = worker.submit(drain)
                try:
                    with proc.stdin:
                        while chunk := source.read(CHUNK_SIZE):
                            proc.stdin.write(chunk)
                            size += len(chunk)
                except BrokenPipeError:
                    result.result()
                    raise
                result.result()
        return size

    def _save(self, source, directory, name, encryption):
        if self._compression:
            name += ".zst" if self._compression == "zstd" else ".gz"
        if encryption:
            name += c.ENCRYPTED_EXTENSION
        path = os.path.join(directory, name)
        if os.path.lexists(path):
            raise FileExistsError(path)
        partial = path + ".partial"
        with open(partial, "xb") as output:
            if self._compression:
                original = self._compress(source, output, encryption)
            else:
                original = self._write_stream(source, output, encryption)
            stored = output.tell()
        os.rename(partial, path)
        self._files.append({
            "name": name,
            "original_size_bytes": original,
            "backup_size_bytes": stored,
        })
        return stored

    def backup_domain_spec(
        self, domain_spec, domain_backup_path, domain_filename="domain.xml",
        encryption=None,
    ):
        os.makedirs(domain_backup_path, mode=0o700, exist_ok=True)
        return self._save(
            io.BytesIO(domain_spec.encode("utf-8")), domain_backup_path,
            domain_filename, encryption,
        )

    def _backup_domain(self, domain, domain_backup_path, encryption=None):
        self._files = []
        started = datetime.now(timezone.utc)
        start = time.monotonic()
        result = super()._backup_domain(domain, domain_backup_path, encryption)
        self._reports.append({
            "name": domain,
            "started_at": started.isoformat(),
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "duration_seconds": round(time.monotonic() - start, 3),
            "original_size_bytes": sum(f["original_size_bytes"] for f in self._files),
            "backup_size_bytes": sum(f["backup_size_bytes"] for f in self._files),
            "files": self._files,
        })
        return result

    def backup(
        self, domains: tp.Collection[str], compress: bool = False,
        encryption: base.EncryptionCreds | None = None,
        compression: str = "gzip", **kwargs: tp.Any,
    ) -> bool:
        self._compression = compression if compress else None
        if compress and compression not in ("gzip", "zstd"):
            raise ValueError("Unknown compression format")
        if compress and not shutil.which(compression):
            raise RuntimeError(f"Missing compressor: {compression}")
        self._reports = []
        started = datetime.now(timezone.utc)
        start = time.monotonic()
        destination = os.path.join(self._backup_dir, zfs_backup.backup_run_name())
        staging = destination + ".partial"
        if os.path.lexists(destination):
            raise FileExistsError(destination)
        os.makedirs(self._backup_dir, mode=0o700, exist_ok=True)
        self._remove_interrupted_runs()
        os.mkdir(staging, mode=0o700)
        marker = os.path.join(staging, STAGING_MARKER)
        try:
            with open(marker, "x", encoding="utf-8") as file:
                file.write(socket.gethostname())
            for domain in domains:
                if not domain or domain in (
                    ".", "..", REPORT_NAME, LEGACY_REPORT_NAME, STAGING_MARKER
                ) or "/" in domain:
                    raise ValueError(f"Invalid domain name: {domain}")
            self.backup_domains(staging, domains, encryption)
            if not domains or len(self._reports) != len(domains):
                return False
            report = {
                "version": 1,
                "host": socket.gethostname(),
                "driver": type(self).__name__,
                "started_at": started.isoformat(),
                "finished_at": datetime.now(timezone.utc).isoformat(),
                "duration_seconds": round(time.monotonic() - start, 3),
                "compression": self._compression,
                "encrypted": encryption is not None,
                "original_size_bytes": sum(d["original_size_bytes"] for d in self._reports),
                "backup_size_bytes": sum(d["backup_size_bytes"] for d in self._reports),
                "domains": self._reports,
            }
            with open(os.path.join(staging, REPORT_NAME), "x", encoding="utf-8") as out:
                yaml.safe_dump(report, out, allow_unicode=True, sort_keys=False)
            os.remove(marker)
            os.rename(staging, destination)
        finally:
            if os.path.isdir(staging):
                shutil.rmtree(staging)
        self._logger.info(f"Backup published: {destination}")
        return True

    def rotate(self, limit: int = 5) -> None:
        if limit == 0:
            return

        runs: dict[str, list[str]] = {}
        with os.scandir(self._backup_dir) as entries:
            for entry in entries:
                if not (entry.is_dir(follow_symlinks=False) or entry.is_file(follow_symlinks=False)):
                    continue
                run = entry.name
                for suffix in (c.ENCRYPTED_EXTENSION, ".tar.gz", ".tar.zst", ".partial"):
                    if run.endswith(suffix):
                        run = run[:-len(suffix)]
                if zfs_backup.RUN_NAME.fullmatch(run):
                    runs.setdefault(run, []).append(entry.path)

        for run in sorted(runs, reverse=True)[limit:]:
            for path in runs[run]:
                if os.path.isdir(path):
                    for filename in (REPORT_NAME, LEGACY_REPORT_NAME):
                        (Path(path) / filename).unlink(missing_ok=True)
                    shutil.rmtree(path)
                else:
                    os.remove(path)
            self._logger.info(f"Backup {run} was rotated")

    def cleanup(self) -> None:
        raise NotImplementedError()

    def restore(self, **kwargs: tp.Any) -> None:
        raise NotImplementedError()


class LocalQcowBackuper(_LocalBackup, qcow.AbstractQcowBackuper):

    def __init__(
        self,
        backup_dir: str,
        snapshot_name: str = "backup_snap",
        logger: logger_base.AbstractLogger | None = None,
        min_free_disk_space_gb: int = 50,
    ):
        super().__init__(os.path.expanduser(backup_dir), snapshot_name, logger)
        self._min_free_disk_space_gb = min_free_disk_space_gb
        self._reports = []

    def backup_domain_disks(self, disks, domain_backup_path, encryption=None):
        for disk in disks:
            with open(disk, "rb") as source:
                self._save(source, domain_backup_path, os.path.basename(disk), encryption)

    def backup_domain_snapshot(self, disks, domain_backup_path, encryption=None):
        self.backup_domain_disks(
            [self._snapshot_path(disks[0])], domain_backup_path, encryption
        )


class LocalZFSBackuper(_LocalBackup, zfs_backup.AbstractZfsBackuper):

    def __init__(
        self,
        backup_dir: str,
        snapshot_name: str = "backup",
        logger: logger_base.AbstractLogger | None = None,
        min_free_disk_space_gb: int = 0,
    ) -> None:
        super().__init__(snapshot_name=snapshot_name, logger=logger)
        self._backup_dir = os.path.expanduser(backup_dir)
        self._min_free_disk_space_gb = min_free_disk_space_gb
        self._reports = []

    def backup_domain_disks(self, volumes, domain_backup_path, encryption=None):
        size = 0
        for volume in volumes:
            command = ["sudo", "zfs", "send", f"{volume}@{self._snapshot_name}"]
            with _process(command) as proc:
                size += self._save(
                    proc.stdout, domain_backup_path,
                    os.path.basename(volume) + ".raw", encryption,
                )
        return size
