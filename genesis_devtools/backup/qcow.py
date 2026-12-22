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
import re
import abc
import typing as tp
import time
import xml.etree.ElementTree as ET

import prettytable

from genesis_devtools.backup import base
from genesis_devtools import logger as logger_base
from genesis_devtools.infra.libvirt import libvirt
from genesis_devtools import utils


class AbstractQcowBackuper(base.AbstractBackuper):

    COMPRESS_SUFFIX = ".tar.gz"
    ENCRYPTED_SUFFIX = ".encrypted"

    # Compile a regex pattern to match the backup directory or
    # archive names
    _backup_dir_pattern = re.compile(r"^\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2}")

    def __init__(
        self,
        backup_dir: str,
        snapshot_name: str = "backup_snap",
        logger: logger_base.AbstractLogger | None = None,
    ):
        self._backup_dir = backup_dir
        self._logger = logger or logger_base.ClickLogger()
        self._snapshot_name = snapshot_name

    def _snapshot_path(self, disk_path: str) -> str:
        return os.path.splitext(disk_path)[0] + "." + self._snapshot_name

    @staticmethod
    def _disk_map(root: ET.Element) -> dict[str, ET.Element]:
        return {
            disk.find("target").attrib["dev"]: disk
            for disk in root.findall("./devices/disk")
            if disk.get("device", "disk") == "disk"
        }

    def _finish_snapshot(
        self,
        domain: str,
        backup_path: str | None = None,
        encryption: base.EncryptionCreds | None = None,
    ) -> None:
        """Resume interrupted pivots using the original libvirt disk map."""
        xml = libvirt.snapshot_xml(domain, self._snapshot_name)
        if xml is None:
            if backup_path is not None:
                raise RuntimeError(f"Missing snapshot metadata for {domain}")
            return

        snapshot = ET.fromstring(xml)
        original = self._disk_map(snapshot.find("domain"))
        external = snapshot.findall("./disks/disk[@snapshot='external']")
        if not external or snapshot.findtext("state") != "disk-snapshot":
            raise RuntimeError(f"Unexpected snapshot type for {domain}")

        overlays = {}
        for disk in external:
            target = disk.attrib["name"]
            base_path = original[target].find("source").attrib["file"]
            overlay = disk.find("source").attrib["file"]
            if overlay != self._snapshot_path(base_path) or overlay == base_path:
                raise RuntimeError(f"Unexpected overlay for {domain}/{target}")
            overlays[target] = (base_path, overlay)

        current = self._disk_map(ET.fromstring(libvirt.domain_xml(domain)))
        errors = []
        for target, (base_path, overlay) in overlays.items():
            try:
                disk = current[target]
                source = disk.find("source").attrib["file"]
                if source == base_path:
                    continue
                backing = disk.find("backingStore/source")
                if (
                    source != overlay
                    or backing is None
                    or backing.get("file") != base_path
                    or not libvirt.is_active_domain(domain)
                ):
                    raise RuntimeError("Cannot confirm active overlay and base")
                libvirt.merge_disk_snapshot(domain, target, base_path, overlay)
            except Exception as error:
                errors.append(f"{target}: {error}")

        if errors:
            raise RuntimeError(f"Cannot finish {domain} snapshot: {errors}")

        # A successful blockcommit alone is insufficient after a partial pivot.
        live = ET.fromstring(libvirt.domain_xml(domain))
        current = self._disk_map(live)
        config = ET.fromstring(libvirt.domain_xml(domain, inactive=True))
        referenced = {
            os.path.realpath(source.attrib["file"])
            for root in (live, config)
            for source in root.iter("source")
            if "file" in source.attrib
        }
        for target, (base_path, overlay) in overlays.items():
            if (
                current[target].find("source").get("file") != base_path
                or os.path.realpath(overlay) in referenced
            ):
                raise RuntimeError(f"Overlay still in use: {overlay}")

        try:
            if backup_path is not None:
                self.backup_domain_snapshot(
                    [base_path for base_path, _ in overlays.values()],
                    backup_path,
                    encryption=encryption,
                )
        finally:
            for _, overlay in overlays.values():
                try:
                    os.remove(overlay)
                except FileNotFoundError:
                    pass
            libvirt.delete_snapshot(domain, self._snapshot_name)

    def _backup_domain(
        self,
        domain: str,
        domain_backup_path: str,
        encryption: base.EncryptionCreds | None = None,
    ) -> tuple[str, str, str, str, str, str]:
        start = time.monotonic()
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        self._finish_snapshot(domain)
        domain_spec = libvirt.domain_xml(domain)
        devices = self._disk_map(ET.fromstring(domain_spec))
        disks = []
        for target, disk in devices.items():
            source = disk.find("source")
            path = source.get("file") if source is not None else None
            if not path or path.endswith("." + self._snapshot_name):
                raise RuntimeError(f"Unexpected disk source for {domain}/{target}")
            disks.append(path)
        if not disks:
            raise RuntimeError(f"No disks found for domain {domain}")

        self.backup_domain_spec(
            domain_spec, domain_backup_path, encryption=encryption
        )
        active = libvirt.is_active_domain(domain)
        copied = False
        try:
            if active:
                libvirt.create_snapshot(domain, self._snapshot_name)
            self.backup_domain_disks(
                disks, domain_backup_path, encryption=encryption
            )
            copied = True
        finally:
            if active:
                self._finish_snapshot(
                    domain, domain_backup_path if copied else None, encryption
                )

        size = utils.human_readable_size(sum(os.path.getsize(d) for d in disks))
        te = time.strftime("%Y-%m-%d %H:%M:%S")
        return domain, ts, te, f"{time.monotonic() - start:.2f}", size, "success"

    @abc.abstractmethod
    def backup_domain_spec(
        self,
        domain_spec: str,
        domain_backup_path: str,
        domain_filename: str = "domain.xml",
        encryption: base.EncryptionCreds | None = None,
    ) -> None:
        """Backup domain specification."""

    @abc.abstractmethod
    def backup_domain_disks(
        self,
        disks: tp.Collection[str],
        domain_backup_path: str,
        encryption: base.EncryptionCreds | None = None,
    ) -> None:
        """Backup domain disks."""

    def backup_domain_snapshot(
        self,
        disks: tp.Collection[str],
        domain_backup_path: str,
        encryption: base.EncryptionCreds | None = None,
    ) -> None:
        """Backup domain snapshot."""
        # Nothing to do by default. It's not a mandatory step.
        pass

    def backup_domains(
        self,
        backup_path: str,
        domains: tp.List[str],
        encryption: base.EncryptionCreds | None = None,
    ) -> None:
        table = prettytable.PrettyTable()
        table.field_names = [
            "domain",
            "time start",
            "time end",
            "duration (s)",
            "size",
            "status",
        ]

        failed = []
        for domain in domains:
            domain_backup_path = os.path.join(backup_path, domain)

            try:
                domain, ts, te, duration, size, status = self._backup_domain(
                    domain,
                    domain_backup_path,
                    encryption=encryption,
                )
            except Exception as e:
                failed.append(domain)
                self._logger.error(f"Failed to backup domain {domain}: {e}")
                continue

            table.add_row([domain, ts, te, duration, size, status])

        self._logger.info(f"Summary: {backup_path}")
        self._logger.info(table)
        if failed or not domains:
            raise RuntimeError(f"Incomplete QCOW backup. Failed domains: {failed}")
