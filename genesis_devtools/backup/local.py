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

import os
import typing as tp
import shutil
import multiprocessing as mp
import subprocess

from genesis_devtools.backup import base
from genesis_devtools.backup import qcow
from genesis_devtools.backup import zfs as zfs_backup
from genesis_devtools import logger as logger_base
from genesis_devtools import utils
from genesis_devtools import constants as c


def _publish_archive(
    directory: str,
    destination: str,
    compression: str,
    encryption: base.EncryptionCreds | None,
) -> str:
    """Publish the archive only after compression and encryption succeed."""
    suffix = {"gzip": ".tar.gz", "zstd": ".tar.zst"}[compression]
    staging = os.path.dirname(directory)
    archive = os.path.join(staging, os.path.basename(directory) + suffix)
    if compression == "zstd":
        subprocess.run(
            ["tar", "--zstd", "-cf", archive, "-C", directory, "."],
            check=True,
        )
    else:
        utils.compress_dir(directory, staging)
    if encryption:
        utils.encrypt_file(archive, encryption.key, encryption.iv)
        archive += c.ENCRYPTED_EXTENSION
        suffix += c.ENCRYPTED_EXTENSION
    os.replace(archive, destination + suffix)
    return destination + suffix


class LocalQcowBackuper(qcow.AbstractQcowBackuper):

    def __init__(
        self,
        backup_dir: str,
        snapshot_name: str = "backup_snap",
        logger: logger_base.AbstractLogger | None = None,
        min_free_disk_space_gb: int = 50,
    ):
        super().__init__(backup_dir, snapshot_name, logger)
        self._min_free_disk_space_gb = min_free_disk_space_gb

    def _save_file_to_backup(
        self,
        file_path: str,
        backup_path: str,
        encryption: base.EncryptionCreds | None = None,
    ) -> None:
        shutil.copyfile(file_path, backup_path)

        if encryption:
            utils.encrypt_file(backup_path, encryption.key, encryption.iv)
            os.remove(backup_path)
            self._logger.info(f"Encryption of {backup_path} done")

    def backup_domain_spec(
        self,
        domain_spec: str,
        domain_backup_path: str,
        domain_filename: str = "domain.xml",
        encryption: base.EncryptionCreds | None = None,
    ) -> None:
        """Backup domain specification."""
        # Prepare directory for the backup
        os.makedirs(domain_backup_path, exist_ok=True)

        with open(os.path.join(domain_backup_path, domain_filename), "w") as f:
            f.write(domain_spec)

        if encryption:
            utils.encrypt_file(
                os.path.join(domain_backup_path, domain_filename),
                encryption.key,
                encryption.iv,
            )
            os.remove(os.path.join(domain_backup_path, domain_filename))
            self._logger.info(f"Encryption of {domain_backup_path} done")

    def backup_domain_disks(
        self,
        disks: tp.Collection[str],
        domain_backup_path: str,
        encryption: base.EncryptionCreds | None = None,
    ) -> None:
        """Backup domain disks."""
        for disk in disks:
            disk_name = os.path.basename(disk)
            backup_disk_path = os.path.join(domain_backup_path, disk_name)
            self._save_file_to_backup(disk, backup_disk_path, encryption)

    def backup_domain_snapshot(
        self,
        disks: tp.Collection[str],
        domain_backup_path: str,
        encryption: base.EncryptionCreds | None = None,
    ) -> None:
        """Backup domain snapshot."""
        snapshot_path = self._snapshot_path(disks[0])
        snapshot_backup_path = os.path.join(
            domain_backup_path, os.path.basename(snapshot_path)
        )
        self._save_file_to_backup(
            snapshot_path, snapshot_backup_path, encryption
        )

    def _do_backup(
        self,
        backup_path: str,
        domains: tp.List[str],
        compress: bool = False,
        encryption: base.EncryptionCreds | None = None,
        compression: str = "gzip",
    ) -> None:
        os.makedirs(backup_path, exist_ok=True)

        if not compress:
            self.backup_domains(backup_path, domains, encryption)
            return

        directory = os.path.join(backup_path, "data")
        os.mkdir(directory, mode=0o700)
        try:
            self.backup_domains(directory, domains)
            archive = _publish_archive(
                directory, backup_path, compression, encryption
            )
            self._logger.info(f"Backup published: {archive}")
        finally:
            shutil.rmtree(backup_path)

    def _terminate_backup_process(self, backup_process: mp.Process) -> None:
        """Terminate the backup process and wait for it to terminate."""
        self._logger.warn("Terminating backup process")
        backup_process.terminate()
        backup_process.join(5)

        if backup_process.exitcode is None:
            self._logger.error("Backup process timed out!")
            backup_process.kill()

            backup_process.join()

    def _cleanup_after_failure(
        self, domains: tp.Collection[str], backup_path: str
    ) -> None:
        try:
            shutil.rmtree(backup_path)
        except FileNotFoundError:
            pass
        except OSError as error:
            self._logger.error(f"Failed to remove {backup_path}: {error}")
        for domain in domains:
            try:
                self._finish_snapshot(domain)
            except Exception as error:
                self._logger.error(f"Snapshot recovery failed for {domain}: {error}")

    def backup(
        self,
        domains: tp.Collection[str],
        compress: bool = False,
        encryption: base.EncryptionCreds | None = None,
        compression: str = "gzip",
        **kwargs: tp.Any,
    ) -> None:
        """Backup the specified domains.

        Args:
            domains: List of domain names to backup.
            compress: Whether to compress the backup.
            encryption: Encryption credentials. If it's specified,
                the backup will be encrypted.
            **kwargs: Additional keyword arguments.
        """
        backup_path = utils.backup_path(self._backup_dir)
        os.makedirs(backup_path, mode=0o700)

        # TODO(akremenetsky): Do check if the potential backup size is
        # less than the free disk space

        free_gb = shutil.disk_usage(backup_path).free >> c.GB_SHIFT
        if free_gb < self._min_free_disk_space_gb:
            os.rmdir(backup_path)
            raise RuntimeError(
                f"Unable to start backup due to low disk space {free_gb} GB",
            )

        # Run the actual backup process in another process.
        # The current process will track the free disk space.
        backup_process = mp.Process(
            target=self._do_backup,
            args=(backup_path, domains, compress, encryption, compression),
            daemon=True,
        )
        backup_process.start()

        try:
            while backup_process.is_alive():
                backup_process.join(2)
                if not backup_process.is_alive():
                    break
                free_gb = shutil.disk_usage(self._backup_dir).free >> c.GB_SHIFT
                if free_gb < self._min_free_disk_space_gb:
                    raise RuntimeError(f"Backup stopped due to low space ({free_gb} GB)")
            if backup_process.exitcode:
                raise RuntimeError("Local backup process failed")
        except BaseException:
            if backup_process.is_alive():
                self._terminate_backup_process(backup_process)
            self._cleanup_after_failure(domains, backup_path)
            raise

        self._logger.info("Backup finished")

    def rotate(self, limit: int = 5) -> None:
        """Keep the last limit backups."""
        # Special value to disable rotation
        if limit == 0:
            return

        # List all items in the backups directory
        all_backups = [
            os.path.join(self._backup_dir, f)
            for f in os.listdir(self._backup_dir)
            if self._backup_dir_pattern.match(f)
        ]

        # Sort the backups by their creation time (older first)
        all_backups.sort(key=lambda x: os.path.getctime(x))

        # If there are more backups than limit, remove the oldest ones
        if len(all_backups) > limit:
            backups_to_remove = all_backups[:-limit]
            for backup in backups_to_remove:
                # Non compressed backups (directory)
                if os.path.isdir(backup):
                    shutil.rmtree(backup)

                # Compressed backups
                elif os.path.isfile(backup):
                    os.remove(backup)

                self._logger.info(f"The backup {backup} was rotated")

    def cleanup(self) -> None:
        raise NotImplementedError()

    def restore(self, backup_path: str) -> None:
        raise NotImplementedError()


class LocalZFSBackuper(zfs_backup.AbstractZfsBackuper):

    def __init__(
        self,
        backup_dir: str,
        snapshot_name: str = "backup",
        logger: logger_base.AbstractLogger | None = None,
    ) -> None:
        super().__init__(snapshot_name=snapshot_name, logger=logger)
        self._backup_dir = os.path.expanduser(backup_dir)

    def _save_volume_to_backup(
        self,
        volume: str,
        backup_path: str,
        encryption: base.EncryptionCreds | None = None,
    ) -> int:
        disk_name = os.path.basename(volume) + ".raw"
        target_path = os.path.join(backup_path, disk_name)

        with open(target_path, "wb") as f:
            subprocess.run(
                [
                    "sudo",
                    "zfs",
                    "send",
                    f"{volume}@{self._snapshot_name}",
                ],
                check=True,
                stdout=f,
            )

        if encryption:
            utils.encrypt_file(target_path, encryption.key, encryption.iv)
            os.remove(target_path)
            self._logger.info(f"Encryption of {target_path} done")
            target_path += self.ENCRYPTED_SUFFIX
        return os.path.getsize(target_path)

    def backup_domain_spec(
        self,
        domain_spec: str,
        domain_backup_path: str,
        domain_filename: str = "domain.xml",
        encryption: base.EncryptionCreds | None = None,
    ) -> int:
        os.makedirs(domain_backup_path, exist_ok=True)

        domain_path = os.path.join(domain_backup_path, domain_filename)
        with open(domain_path, "w", encoding="utf-8") as f:
            f.write(domain_spec)

        if encryption:
            utils.encrypt_file(domain_path, encryption.key, encryption.iv)
            os.remove(domain_path)
            self._logger.info(f"Encryption of {domain_backup_path} done")
            domain_path += self.ENCRYPTED_SUFFIX
        return os.path.getsize(domain_path)

    def backup_domain_disks(
        self,
        volumes: tp.Collection[str],
        domain_backup_path: str,
        encryption: base.EncryptionCreds | None = None,
    ) -> int:
        return sum(
            self._save_volume_to_backup(volume, domain_backup_path, encryption)
            for volume in volumes
        )

    def backup(
        self,
        domains: tp.Collection[str],
        compress: bool = False,
        encryption: base.EncryptionCreds | None = None,
        compression: str = "gzip",
        **kwargs: tp.Any,
    ) -> bool:
        backup_path = os.path.join(self._backup_dir, zfs_backup.backup_run_name())
        staging_path = backup_path + ".partial"
        directory = os.path.join(staging_path, "data") if compress else staging_path
        os.makedirs(staging_path, mode=0o700)
        if compress:
            os.mkdir(directory)
        try:
            report = self.backup_domains(
                directory, domains, None if compress else encryption
            )
            if report is None:
                return False

            report_path = os.path.join(directory, zfs_backup.REPORT_NAME)
            with open(report_path, "wb") as report_file:
                report_file.write(report)

            if compress:
                backup_path = _publish_archive(
                    directory, backup_path, compression, encryption
                )
            else:
                os.rename(staging_path, backup_path)
        finally:
            if compress:
                shutil.rmtree(staging_path)
        self._logger.info(f"Backup published: {backup_path}")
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
                    try:
                        os.remove(os.path.join(path, zfs_backup.REPORT_NAME))
                    except FileNotFoundError:
                        pass
                    shutil.rmtree(path)
                else:
                    os.remove(path)
            self._logger.info(f"Backup {run} was rotated")

    def cleanup(self) -> None:
        raise NotImplementedError()

    def restore(self, **kwargs: tp.Any) -> None:
        raise NotImplementedError()
