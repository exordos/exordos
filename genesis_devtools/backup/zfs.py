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

import abc
from datetime import datetime, timezone
import json
import os
import re
import subprocess
import time
import typing as tp
import xml.etree.ElementTree as ET

from genesis_devtools.backup import base
from genesis_devtools import logger as logger_base
from genesis_devtools.infra.libvirt import libvirt


REPORT_NAME = "backup.json"
RUN_NAME = re.compile(r"\d{4}(?:-\d{2}){5}(?:-\d{6})?")


def backup_run_name() -> str:
    return datetime.now().strftime("%Y-%m-%d-%H-%M-%S-%f")


class AbstractZfsBackuper(base.AbstractBackuper):

    ENCRYPTED_SUFFIX = ".encrypted"

    def __init__(
        self,
        snapshot_name: str = "backup",
        logger: logger_base.AbstractLogger | None = None,
    ) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_.:-]+", snapshot_name):
            raise ValueError("snapshot_name must be a single ZFS snapshot name")
        self._snapshot_name = snapshot_name
        self._logger = logger or logger_base.ClickLogger()

    @abc.abstractmethod
    def backup_domain_spec(
        self,
        domain_spec: str,
        domain_backup_path: str,
        domain_filename: str = "domain.xml",
        encryption: base.EncryptionCreds | None = None,
    ) -> int:
        """Back up the domain specification and return its stored size."""

    @abc.abstractmethod
    def backup_domain_disks(
        self,
        volumes: tp.Collection[str],
        domain_backup_path: str,
        encryption: base.EncryptionCreds | None = None,
    ) -> int:
        """Back up the ZFS volumes and return their total stored size."""

    def _backup_domain(
        self,
        domain: str,
        domain_backup_path: str,
        encryption: base.EncryptionCreds | None = None,
    ) -> dict:
        started_at = datetime.now(timezone.utc)
        start = time.monotonic()
        domain_spec = libvirt.domain_xml(domain)
        volumes = []
        for disk in ET.fromstring(domain_spec).findall("./devices/disk"):
            if disk.get("device", "disk") != "disk":
                continue
            source = disk.find("source")
            device = source.get("dev", "") if source is not None else ""
            if not device.startswith("/dev/zvol/"):
                target = disk.find("target")
                target_name = target.get("dev") if target is not None else None
                raise ValueError(f"Disk {target_name or '(unknown)'} is not a ZFS zvol")
            volumes.append(device[len("/dev/zvol/") :])
        if not volumes:
            raise ValueError("No ZFS volumes found")
        if len({os.path.basename(volume) for volume in volumes}) != len(volumes):
            raise ValueError("ZFS volumes have conflicting backup filenames")

        snapshots_by_pool: dict[str, list[str]] = {}
        for volume in volumes:
            pool = volume.partition("/")[0]
            snapshots_by_pool.setdefault(pool, []).append(
                f"{volume}@{self._snapshot_name}"
            )

        existing = set(
            subprocess.check_output(
                [
                    "sudo", "zfs", "list", "-H", "-t", "volume,snapshot",
                    "-o", "name", "-r", *volumes,
                ],
                text=True,
            ).splitlines()
        )
        for snapshots in snapshots_by_pool.values():
            for snapshot in snapshots:
                if snapshot in existing:
                    self._logger.info(f"Removing leftover ZFS snapshot {snapshot}")
                    subprocess.run(["sudo", "zfs", "destroy", snapshot], check=True)

        created = []
        try:
            for snapshots in snapshots_by_pool.values():
                subprocess.run(["sudo", "zfs", "snapshot", *snapshots], check=True)
                created.extend(snapshots)
            size = self.backup_domain_spec(
                domain_spec, domain_backup_path, encryption=encryption
            )
            size += self.backup_domain_disks(
                volumes, domain_backup_path, encryption=encryption
            )
        finally:
            for snapshot in created:
                try:
                    subprocess.run(["sudo", "zfs", "destroy", snapshot], check=True)
                except (OSError, subprocess.CalledProcessError) as error:
                    self._logger.error(
                        f"Failed to destroy snapshot {snapshot}: {error}"
                    )

        return {
            "name": domain,
            "started_at": started_at.isoformat(),
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "duration_seconds": round(time.monotonic() - start, 3),
            "size_bytes": size,
        }

    def backup_domains(
        self,
        backup_path: str,
        domains: tp.Collection[str],
        encryption: base.EncryptionCreds | None = None,
    ) -> bytes | None:
        started_at = datetime.now(timezone.utc)
        results = []
        for domain in sorted(domains):
            try:
                result = self._backup_domain(
                    domain, os.path.join(backup_path, domain), encryption
                )
            except Exception as error:
                self._logger.error(f"Failed to back up domain {domain}: {error}")
            else:
                results.append(result)
                self._logger.info(
                    f"Backed up {domain}: {result['size_bytes']} bytes "
                    f"in {result['duration_seconds']} s"
                )

        self._logger.info(
            f"Backup summary for {backup_path}: {len(results)}/{len(domains)} domains"
        )
        if not results or len(results) != len(domains):
            return None
        report = {
            "started_at": started_at.isoformat(),
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "total_size_bytes": sum(result["size_bytes"] for result in results),
            "domains": results,
        }
        return (json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
