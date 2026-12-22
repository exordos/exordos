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
import io
import json
import subprocess
import shutil
import tarfile
from unittest.mock import Mock

import boto3
from click.testing import CliRunner
from botocore.stub import Stubber
import pytest

from genesis_devtools.backup import base, local, s3, zfs
from genesis_devtools import utils
from genesis_devtools.cmd.cli import main


VM_XML = """<domain><devices>
    <disk device="disk"><source dev="/dev/zvol/pool/vm-root"/></disk>
    <disk device="disk"><source dev="/dev/zvol/pool/vm-data"/></disk>
    <disk device="cdrom"><source file="/images/cloud-init.iso"/></disk>
</devices></domain>"""
DISK_DATA = b"example ZFS stream"
RUN_PROCESS = subprocess.run
RUN_NAME = "2026-12-22-03-00-00-000001"


@pytest.fixture
def zfs_commands(monkeypatch):
    calls = []
    existing = {"pool/vm-root@backup", "pool/vm-root@unrelated"}

    def zfs_list(command, *, text):
        assert command[:3] == ["sudo", "zfs", "list"]
        return "\n".join(sorted(existing))

    real_run = subprocess.run

    def run(command, *, check, stdout=None):
        if command[0] == "tar":
            return real_run(command, check=check, stdout=stdout)
        assert check
        operation, *snapshots = command[2:]
        calls.append((operation, snapshots))
        if operation == "destroy":
            existing.remove(snapshots[0])
        elif operation == "snapshot":
            assert not existing.intersection(snapshots)
            existing.update(snapshots)
        elif operation == "send":
            assert snapshots[0] in existing
            stdout.write(DISK_DATA)

    monkeypatch.setattr(zfs.libvirt, "domain_xml", lambda _: VM_XML)
    monkeypatch.setattr(zfs, "backup_run_name", lambda: RUN_NAME)
    monkeypatch.setattr(zfs.subprocess, "check_output", zfs_list)
    monkeypatch.setattr(zfs.subprocess, "run", run)
    return calls, existing


@pytest.mark.parametrize("compress", [False, True])
def test_backup_publishes_local_report(tmp_path, zfs_commands, compress):
    backuper = local.LocalZFSBackuper(str(tmp_path))
    assert backuper.backup(["vm"], compress)

    if compress:
        with tarfile.open(tmp_path / (RUN_NAME + ".tar.gz")) as archive:
            with archive.extractfile("./backup.json") as report_file:
                report = json.load(report_file)
    else:
        report = json.loads((tmp_path / RUN_NAME / "backup.json").read_text())

    assert report["total_size_bytes"] == len(VM_XML.encode()) + 2 * len(DISK_DATA)
    [domain] = report["domains"]
    assert domain["name"] == "vm"
    assert domain["size_bytes"] == report["total_size_bytes"]
    assert domain["started_at"] <= domain["finished_at"]
    assert domain["duration_seconds"] >= 0
    calls, existing = zfs_commands
    assert calls[:2] == [
        ("destroy", ["pool/vm-root@backup"]),
        ("snapshot", ["pool/vm-root@backup", "pool/vm-data@backup"]),
    ]
    assert existing == {"pool/vm-root@unrelated"}
    assert not (tmp_path / (RUN_NAME + ".partial")).exists()


def test_backup_cleans_snapshots_when_send_fails(tmp_path, zfs_commands, monkeypatch):
    run = zfs.subprocess.run

    def fail_send(command, **kwargs):
        if command[2] == "send":
            kwargs["stdout"].write(b"partial")
            raise subprocess.CalledProcessError(1, command)
        return run(command, **kwargs)

    monkeypatch.setattr(zfs.subprocess, "run", fail_send)
    assert not local.LocalZFSBackuper(str(tmp_path)).backup(["vm"])
    assert not list(tmp_path.rglob("backup.json"))
    assert not (tmp_path / RUN_NAME).exists()
    assert zfs_commands[1] == {"pool/vm-root@unrelated"}


def test_backup_cleans_first_pool_when_second_pool_fails(
    tmp_path, zfs_commands, monkeypatch
):
    monkeypatch.setattr(
        zfs.libvirt, "domain_xml", lambda _: VM_XML.replace("pool/vm-data", "other/vm-data")
    )
    run = zfs.subprocess.run

    def fail_second_pool(command, **kwargs):
        if command[2:] == ["snapshot", "other/vm-data@backup"]:
            raise subprocess.CalledProcessError(1, command)
        return run(command, **kwargs)

    monkeypatch.setattr(zfs.subprocess, "run", fail_second_pool)
    assert not local.LocalZFSBackuper(str(tmp_path)).backup(["vm"])
    assert zfs_commands[1] == {"pool/vm-root@unrelated"}


@pytest.mark.parametrize("interrupt", [False, True])
def test_backup_oneshot_uses_yaml_and_releases_snapshots(
    tmp_path, zfs_commands, monkeypatch, interrupt
):
    config = tmp_path / "backup.yaml"
    backup_dir = tmp_path / "backups"
    config.write_text(
        f"driver: {{LocalZFSBackuper: {{backup_dir: {backup_dir}}}}}\n"
        "backup: {rotate: 7}\n"
    )
    monkeypatch.setattr(base, "LOCK_PATH", str(tmp_path / "zfs.lock"))
    monkeypatch.setattr(zfs.libvirt, "list_domains", lambda: ["vm"])
    run = zfs.subprocess.run

    def interrupt_send(command, **kwargs):
        if interrupt and command[2] == "send":
            raise KeyboardInterrupt
        return run(command, **kwargs)

    monkeypatch.setattr(zfs.subprocess, "run", interrupt_send)
    result = CliRunner().invoke(
        main, ["backup", "--config", str(config), "--oneshot", "-n", "vm"]
    )
    assert result.exit_code == int(interrupt), result.output
    assert (backup_dir / RUN_NAME / "backup.json").exists() is not interrupt
    assert zfs_commands[1] == {"pool/vm-root@unrelated"}

def test_backup_does_not_create_snapshot_when_leftover_cannot_be_destroyed(
    tmp_path, zfs_commands, monkeypatch
):
    denied = Mock(side_effect=subprocess.CalledProcessError(1, "zfs destroy"))
    monkeypatch.setattr(zfs.subprocess, "run", denied)
    assert not local.LocalZFSBackuper(str(tmp_path)).backup(["vm"])
    denied.assert_called_once_with(
        ["sudo", "zfs", "destroy", "pool/vm-root@backup"], check=True
    )
    assert not list(tmp_path.rglob("backup.json"))


def test_backup_does_not_publish_report_for_partial_domain_selection(
    tmp_path, zfs_commands, monkeypatch
):
    bad_xml = VM_XML.replace('device="cdrom"', 'device="disk"')
    monkeypatch.setattr(zfs.libvirt, "domain_xml", lambda vm: VM_XML if vm == "vm" else bad_xml)
    assert not local.LocalZFSBackuper(str(tmp_path)).backup(["vm", "bad"])
    assert not list(tmp_path.rglob("backup.json"))
    assert (tmp_path / (RUN_NAME + ".partial") / "vm" / "domain.xml").is_file()


def test_backup_lock_releases_after_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(base, "LOCK_PATH", str(tmp_path / "zfs.lock"))
    with pytest.raises(KeyboardInterrupt):
        with base.backup_lock():
            with pytest.raises(base.BackupLockError):
                with base.backup_lock():
                    pytest.fail("A second ZFS backup acquired the lock")
            raise KeyboardInterrupt
    with base.backup_lock():
        pass


def test_rotate_counts_old_and_partial_local_runs(tmp_path):
    old = tmp_path / "2026-12-19-03-00-00"
    (tmp_path / "2026-12-18-03-00-00.tar.zst.encrypted").touch()
    successful = tmp_path / "2026-12-20-03-00-00"
    partial = tmp_path / "2026-12-21-03-00-00.partial"
    partial_archive = tmp_path / "2026-12-21-03-00-00.partial.tar.gz"
    unrelated = tmp_path / "2026-12-19-03-00-00-manual"
    for directory in (old, successful, partial, unrelated):
        directory.mkdir()
    (successful / "backup.json").touch()
    partial_archive.touch()
    backuper = local.LocalZFSBackuper(str(tmp_path))

    backuper.rotate(0)
    assert len(list(tmp_path.iterdir())) == 6
    backuper.rotate(1)
    assert set(tmp_path.iterdir()) == {partial, partial_archive, unrelated}


@pytest.fixture
def s3_backuper():
    return s3.S3ZFSBackuper("https://s3.example", "test", "test", "host", "bucket")


@pytest.mark.parametrize("send_status", [0, 1])
def test_backup_uploads_s3_report_only_after_success(
    s3_backuper, zfs_commands, monkeypatch, send_status
):
    uploads = []

    def upload_fileobj(stream, bucket, key):
        uploads.append((key, stream.read()))

    client = Mock()
    client.upload_fileobj.side_effect = upload_fileobj
    client.head_object.side_effect = lambda **_: {"ContentLength": len(uploads[-1][1])}
    client.put_object.side_effect = lambda **kw: uploads.append((kw["Key"], kw["Body"]))
    monkeypatch.setattr(s3_backuper, "_s3_client", lambda: client)

    def popen(command, *, stdout):
        assert stdout == subprocess.PIPE
        assert command[-1] in zfs_commands[1]
        return Mock(stdout=io.BytesIO(DISK_DATA), returncode=send_status, args=command)

    monkeypatch.setattr(s3.subprocess, "Popen", popen)
    assert s3_backuper.backup(["vm"]) is (send_status == 0)
    assert uploads[0][0].endswith("/vm/domain.xml")
    if send_status == 0:
        key, data = uploads[-1]
        assert key == f"host/{RUN_NAME}/backup.json"
        assert json.loads(data)["total_size_bytes"] == len(VM_XML.encode()) + 2 * len(DISK_DATA)
    else:
        client.put_object.assert_not_called()
    assert zfs_commands[1] == {"pool/vm-root@unrelated"}


@pytest.mark.parametrize("delete_error", [False, True])
def test_rotate_scopes_s3_retention_and_handles_pagination(
    s3_backuper, monkeypatch, delete_error
):
    client = boto3.client(
        "s3", aws_access_key_id="fake", aws_secret_access_key="fake"
    )
    monkeypatch.setattr(s3_backuper, "_s3_client", lambda: client)
    old = "host/2026-12-19-03-00-00/"
    middle = "host/2026-12-20-03-00-00/"
    newest = "host/2026-12-21-03-00-00/"
    neighbor = "host2/2026-12-19-03-00-00/"
    with Stubber(client) as stub:
        s3_backuper.rotate(0)
        stub.add_response(
            "list_objects_v2",
            {
                "CommonPrefixes": [{"Prefix": old}, {"Prefix": neighbor}],
                "IsTruncated": True,
                "NextContinuationToken": "next",
            },
            {"Bucket": "bucket", "Prefix": "host/", "Delimiter": "/"},
        )
        stub.add_response(
            "list_objects_v2",
            {"CommonPrefixes": [{"Prefix": middle}, {"Prefix": newest}]},
            {"Bucket": "bucket", "Prefix": "host/", "Delimiter": "/", "ContinuationToken": "next"},
        )
        stub.add_response(
            "list_objects_v2",
            {
                "Contents": [{"Key": middle + "vm/disk.raw"}],
                "IsTruncated": True,
                "NextContinuationToken": "objects",
            },
            {"Bucket": "bucket", "Prefix": middle},
        )
        stub.add_response(
            "list_objects_v2",
            {"Contents": [{"Key": middle + "backup.json"}, {"Key": neighbor + "disk.raw"}]},
            {"Bucket": "bucket", "Prefix": middle, "ContinuationToken": "objects"},
        )
        stub.add_response(
            "delete_object", {}, {"Bucket": "bucket", "Key": middle + "backup.json"}
        )
        stub.add_response(
            "delete_objects",
            {"Errors": [{"Key": middle + "vm/disk.raw", "Code": "AccessDenied"}]}
            if delete_error else {},
            {"Bucket": "bucket", "Delete": {"Objects": [{"Key": middle + "vm/disk.raw"}], "Quiet": True}},
        )
        if delete_error:
            with pytest.raises(RuntimeError, match="failed to delete"):
                s3_backuper.rotate(1)
        else:
            stub.add_response(
                "list_objects_v2",
                {"Contents": [{"Key": old + "vm/disk.raw"}]},
                {"Bucket": "bucket", "Prefix": old},
            )
            stub.add_response(
                "delete_objects", {},
                {"Bucket": "bucket", "Delete": {"Objects": [{"Key": old + "vm/disk.raw"}], "Quiet": True}},
            )
            s3_backuper.rotate(1)
        stub.assert_no_pending_responses()

@pytest.mark.parametrize("compression", ["gzip", "zstd"])
@pytest.mark.parametrize("driver", ["LocalQcowBackuper", "LocalZFSBackuper"])
def test_backup_compresses_before_encryption(
    tmp_path, monkeypatch, zfs_commands, compression, driver
):
    if compression == "zstd" and not shutil.which("zstd"):
        pytest.skip("zstd unavailable")
    config = tmp_path / "backup.yaml"
    destination = tmp_path / "backups"
    config.write_text(
        f"driver: {{{driver}: {{backup_dir: {destination}}}}}\n"
        f"backup: {{compression: {compression}, encrypt: true}}\n"
    )
    monkeypatch.setenv("GEN_DEV_BACKUP_KEY", "test-key")
    monkeypatch.setenv("GEN_DEV_BACKUP_IV", "test-vector")
    monkeypatch.setattr(base, "LOCK_PATH", str(tmp_path / "lock"))
    monkeypatch.setattr(zfs.libvirt, "list_domains", lambda: ["vm"])
    if driver == "LocalQcowBackuper":
        def copy_domain(self, directory, domains, encryption=None):
            assert encryption is None
            self.backup_domain_spec(VM_XML, directory + "/vm")

        monkeypatch.setattr(local.LocalQcowBackuper, "backup_domains", copy_domain)
        monkeypatch.setattr(utils, "backup_path", lambda parent: str(destination / RUN_NAME))
        config.write_text(config.read_text().replace(
            f"backup_dir: {destination}", f"backup_dir: {destination}, min_free_disk_space_gb: 0"
        ))

    runner = CliRunner()
    result = runner.invoke(main, ["backup", "--config", str(config), "--oneshot"])
    assert result.exit_code == 0, (result.output, result.exception)
    suffix = ".tar.zst" if compression == "zstd" else ".tar.gz"
    archive = destination / (RUN_NAME + suffix)
    encrypted = destination / (archive.name + ".encrypted")
    assert list(destination.iterdir()) == [encrypted]
    result = runner.invoke(main, ["backup-decrypt", str(encrypted)])
    assert result.exit_code == 0, result.output
    if compression == "zstd":
        data = RUN_PROCESS(
            ["zstd", "-dc", str(archive)], check=True, stdout=subprocess.PIPE
        ).stdout
        restored = tarfile.open(fileobj=io.BytesIO(data))
    else:
        restored = tarfile.open(archive)
    with restored:
        assert restored.extractfile("./vm/domain.xml").read() == VM_XML.encode()
        if driver == "LocalZFSBackuper":
            assert restored.extractfile("./vm/vm-root.raw").read() == DISK_DATA
            assert restored.extractfile("./backup.json")

def test_backup_removes_plaintext_on_compression_failure(
    tmp_path, monkeypatch, zfs_commands
):
    from genesis_devtools.backup.base import EncryptionCreds

    run = zfs.subprocess.run

    def fail_tar(command, **kwargs):
        if command[0] == "tar":
            raise subprocess.CalledProcessError(1, command)
        return run(command, **kwargs)

    monkeypatch.setattr(zfs.subprocess, "run", fail_tar)
    backuper = local.LocalZFSBackuper(str(tmp_path))
    with pytest.raises(subprocess.CalledProcessError):
        backuper.backup(
            ["vm"], compress=True, compression="zstd",
            encryption=EncryptionCreds(b"k" * 16, b"v" * 16),
        )
    assert not list(tmp_path.iterdir())
    assert zfs_commands[1] == {"pool/vm-root@unrelated"}
