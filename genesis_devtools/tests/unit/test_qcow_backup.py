#    Copyright 2026 Genesis Corporation.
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
import os
from unittest.mock import Mock

import pytest

from genesis_devtools.backup import local, s3
from genesis_devtools.infra.libvirt import libvirt


@pytest.fixture
def vm(tmp_path, monkeypatch):
    disks = {"vda": tmp_path / "a.qcow2", "sdc": tmp_path / "b.raw"}
    for path in disks.values():
        path.write_bytes(b"base")
    active = set()
    metadata = None

    def domain_xml(domain, inactive=False):
        devices = []
        for target, path in disks.items():
            source = path
            backing = ""
            if target in active:
                source = path.with_suffix(".backup_snap")
                backing = f'<backingStore><source file="{path}"/></backingStore>'
            devices.append(
                f'<disk device="disk"><target dev="{target}"/>'
                f'<source file="{source}"/>{backing}</disk>'
            )
        return "<domain><devices>" + "".join(devices) + "</devices></domain>"

    def create(domain, name):
        nonlocal metadata
        assert not active and metadata is None
        original = domain_xml(domain)
        entries = []
        for target, path in disks.items():
            overlay = path.with_suffix("." + name)
            assert not overlay.exists()
            overlay.write_bytes(b"new")
            active.add(target)
            entries.append(
                f'<disk name="{target}" snapshot="external">'
                f'<source file="{overlay}"/></disk>'
            )
        metadata = (
            "<domainsnapshot><state>disk-snapshot</state><disks>"
            + "".join(entries) + "</disks>" + original + "</domainsnapshot>"
        )

    def pivot(domain, target, base, overlay):
        assert target in active
        assert str(disks[target]) == base
        assert str(disks[target].with_suffix(".backup_snap")) == overlay
        active.remove(target)

    def delete(domain, name):
        nonlocal metadata
        assert not active
        metadata = None

    monkeypatch.setattr(libvirt, "domain_xml", domain_xml)
    monkeypatch.setattr(libvirt, "snapshot_xml", lambda domain, name: metadata)
    monkeypatch.setattr(libvirt, "create_snapshot", create)
    monkeypatch.setattr(libvirt, "delete_snapshot", delete)
    monkeypatch.setattr(libvirt, "merge_disk_snapshot", pivot)
    monkeypatch.setattr(libvirt, "is_active_domain", lambda domain: True)
    return active


@pytest.mark.parametrize("remote", [False, True])
def test_backup_retries_interrupted_pivot(vm, tmp_path, monkeypatch, remote):
    if remote:
        driver = s3.S3QcowBackuper("url", "key", "secret", "host", "bucket")
        monkeypatch.setattr(driver, "_upload_stream", Mock())
    else:
        driver = local.LocalQcowBackuper(str(tmp_path), min_free_disk_space_gb=0)

    pivot = libvirt.merge_disk_snapshot

    def interrupted(domain, target, base, overlay):
        if target == "sdc":
            raise RuntimeError("pivot failed")
        pivot(domain, target, base, overlay)

    monkeypatch.setattr(libvirt, "merge_disk_snapshot", interrupted)
    with pytest.raises(RuntimeError, match="Incomplete QCOW"):
        driver.backup_domains(str(tmp_path / "first"), ["vm"])
    assert vm == {"sdc"}
    assert (tmp_path / "b.backup_snap").exists()

    monkeypatch.setattr(libvirt, "merge_disk_snapshot", pivot)
    driver.backup_domains(str(tmp_path / "retry"), ["vm"])
    assert not vm
    assert not list(tmp_path.glob("*.backup_snap"))
    assert libvirt.snapshot_xml("vm", "backup_snap") is None


@pytest.mark.parametrize("method", ["backup_domain_disks", "backup_domain_snapshot"])
def test_backup_cleans_after_copy_error(vm, tmp_path, monkeypatch, method):
    driver = local.LocalQcowBackuper(str(tmp_path), min_free_disk_space_gb=0)
    monkeypatch.setattr(driver, method, Mock(side_effect=OSError("disk full")))
    with pytest.raises(RuntimeError, match="Incomplete QCOW"):
        driver.backup_domains(str(tmp_path / "copy"), ["vm"])
    assert not vm
    assert not list(tmp_path.glob("*.backup_snap"))
    assert libvirt.snapshot_xml("vm", "backup_snap") is None


def test_backup_recovers_after_low_space(vm, tmp_path, monkeypatch):
    driver = local.LocalQcowBackuper(str(tmp_path), min_free_disk_space_gb=0)
    libvirt.create_snapshot("vm", "backup_snap")
    with monkeypatch.context() as patch:
        patch.setattr(driver, "_check_space", Mock(side_effect=[None, OSError("full")]))
        with pytest.raises(RuntimeError, match="Incomplete QCOW"):
            driver.backup(["vm"])
    assert not vm
    assert not list(tmp_path.glob("*.backup_snap"))
    assert not list(tmp_path.glob("*.partial"))
    assert driver.backup(["vm"])
    assert len(list(tmp_path.glob("*/backups.yaml"))) == 1


def test_backup_preserves_offline_overlay(vm, tmp_path, monkeypatch):
    driver = local.LocalQcowBackuper(str(tmp_path), min_free_disk_space_gb=0)
    libvirt.create_snapshot("vm", "backup_snap")
    monkeypatch.setattr(libvirt, "is_active_domain", lambda domain: False)
    with pytest.raises(RuntimeError, match="Incomplete QCOW"):
        driver.backup_domains(str(tmp_path / "copy"), ["vm"])
    assert vm == {"vda", "sdc"}
    assert (tmp_path / "b.backup_snap").read_bytes() == b"new"
    assert libvirt.snapshot_xml("vm", "backup_snap")

def test_backup_preserves_overlay_referenced_by_persistent_xml(
    vm, tmp_path, monkeypatch
):
    driver = local.LocalQcowBackuper(str(tmp_path), min_free_disk_space_gb=0)
    libvirt.create_snapshot("vm", "backup_snap")
    original_xml = libvirt.domain_xml
    persistent = original_xml("vm")
    monkeypatch.setattr(
        libvirt, "domain_xml",
        lambda domain, inactive=False: persistent if inactive else original_xml(domain),
    )
    with pytest.raises(RuntimeError, match="Overlay still in use"):
        driver._finish_snapshot("vm")
    assert (tmp_path / "a.backup_snap").exists()
    assert libvirt.snapshot_xml("vm", "backup_snap")

def test_backup_retries_after_stream_write_failure(vm, tmp_path, monkeypatch):
    disk = tmp_path / "a.qcow2"
    data = os.urandom(5 * 1024 * 1024)
    disk.write_bytes(data)
    driver = local.LocalQcowBackuper(str(tmp_path), min_free_disk_space_gb=0)

    def fail_large_write(size):
        if size > 1024:
            raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(driver, "_check_space", fail_large_write)
        with pytest.raises(RuntimeError, match="Incomplete QCOW"):
            driver.backup(["vm"], compress=True)
    assert not vm
    assert not list(tmp_path.glob("*.partial"))
    assert disk.read_bytes() == data
    assert driver.backup(["vm"], compress=True)
    assert not vm
    assert len(list(tmp_path.glob("*/backups.yaml"))) == 1
