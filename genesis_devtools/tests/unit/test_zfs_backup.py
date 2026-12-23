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
import gzip
import os
import socket
from contextlib import contextmanager
from unittest.mock import Mock

import boto3
from click.testing import CliRunner
from botocore.stub import Stubber
import pytest
import yaml

from genesis_devtools.backup import base, local, s3, zfs
from genesis_devtools import utils
from genesis_devtools.cmd.cli import main


VM_XML = """<domain><devices>
    <disk device="disk"><source dev="/dev/zvol/pool/vm-root"/></disk>
    <disk device="disk"><source dev="/dev/zvol/pool/vm-data"/></disk>
    <disk device="cdrom"><source file="/images/cloud-init.iso"/></disk>
</devices></domain>"""
DISK_DATA = b"example ZFS stream"
RUN_NAME = "2026-12-22-03-00-00-000001"


@pytest.fixture
def zfs_commands(monkeypatch):
    calls = []
    existing = {"pool/vm-root@backup", "pool/vm-root@unrelated"}

    def zfs_list(command, *, text):
        assert command[:3] == ["sudo", "zfs", "list"]
        return "\n".join(sorted(existing))

    process = local._process

    @contextmanager
    def fake_process(command, **kwargs):
        if command[:3] == ["sudo", "zfs", "send"]:
            stream = io.BytesIO()
            subprocess.run(command, check=True, stdout=stream)
            stream.seek(0)
            yield Mock(stdout=stream)
        else:
            with process(command, **kwargs) as proc:
                yield proc

    monkeypatch.setattr(local, "_process", fake_process)

    def run(command, *, check, stdout=None):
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

    directory = tmp_path / RUN_NAME
    report = yaml.safe_load((directory / "backups.yaml").read_text())
    assert report["original_size_bytes"] == len(VM_XML.encode()) + 2 * len(DISK_DATA)
    [domain] = report["domains"]
    assert domain["name"] == "vm"
    assert domain["backup_size_bytes"] == report["backup_size_bytes"]
    assert report["backup_size_bytes"] == sum(
        path.stat().st_size for path in (directory / "vm").iterdir()
    )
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
    assert not list(tmp_path.rglob("backups.yaml"))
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
    assert (backup_dir / RUN_NAME / "backups.yaml").exists() is not interrupt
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
    assert not list(tmp_path.rglob("backups.yaml"))


def test_backup_does_not_publish_report_for_partial_domain_selection(
    tmp_path, zfs_commands, monkeypatch
):
    bad_xml = VM_XML.replace('device="cdrom"', 'device="disk"')
    monkeypatch.setattr(zfs.libvirt, "domain_xml", lambda vm: VM_XML if vm == "vm" else bad_xml)
    assert not local.LocalZFSBackuper(str(tmp_path)).backup(["vm", "bad"])
    assert not list(tmp_path.rglob("backups.yaml"))
    assert not list(tmp_path.iterdir())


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


@pytest.mark.parametrize("report_name", ["backups.yaml", "backups.json"])
def test_manage_local_backup(tmp_path, monkeypatch, report_name):
    monkeypatch.setattr(base, "LOCK_PATH", str(tmp_path / "backup.lock"))
    root = tmp_path / "backups"
    run = root / RUN_NAME
    run.mkdir(parents=True)
    report = {
        "started_at": "2026-12-22T03:00:00+00:00",
        "duration_seconds": 1.5,
        "backup_size_bytes": 12345,
        "compression": "zstd",
        "encrypted": True,
        "domains": [{"name": "vm", "files": [{"name": "disk.zst.encrypted"}]}],
    }
    dump = json.dumps if report_name.endswith(".json") else yaml.safe_dump
    (run / report_name).write_text(dump(report))
    partial = root / f"{RUN_NAME}.partial"
    partial.mkdir()
    (partial / report_name).write_text(dump(report))
    link = root / "2026-12-21-03-00-00"
    link.symlink_to(run, target_is_directory=True)
    config = tmp_path / "backup.yaml"
    config.write_text(
        f"driver:\n  LocalZFSBackuper:\n    backup_dir: {root}\n"
        "backup:\n  encrypt: true\n"
    )
    runner = CliRunner()
    prefix = ["backup", "--config", str(config)]
    result = runner.invoke(main, prefix + ["list"])
    assert result.exit_code == 0, result.output
    for value in (RUN_NAME, report["started_at"], "1.5", "12345", "zstd", "yes"):
        assert value in result.output
    assert link.name not in result.output
    assert partial.name not in result.output
    result = runner.invoke(main, prefix + ["get", RUN_NAME])
    assert result.exit_code == 0, result.output
    assert yaml.safe_load(result.output) == {"name": RUN_NAME, **report}
    for invalid in (f"../{RUN_NAME}", partial.name, link.name):
        assert runner.invoke(main, prefix + ["delete", invalid]).exit_code != 0
    with base.backup_lock():
        assert runner.invoke(main, prefix + ["delete", RUN_NAME]).exit_code != 0
    assert run.is_dir()

    result = runner.invoke(main, ["backup", "-d", str(root), "delete", RUN_NAME])
    assert result.exit_code == 0, result.output
    assert not run.exists()
    assert partial.is_dir()
    assert link.is_symlink()


def test_rotate_counts_old_and_partial_local_runs(tmp_path):
    old = tmp_path / "2026-12-19-03-00-00"
    (tmp_path / "2026-12-18-03-00-00.tar.zst.encrypted").touch()
    successful = tmp_path / "2026-12-20-03-00-00"
    partial = tmp_path / "2026-12-21-03-00-00.partial"
    partial_archive = tmp_path / "2026-12-21-03-00-00.partial.tar.gz"
    unrelated = tmp_path / "2026-12-19-03-00-00-manual"
    for directory in (old, successful, partial, unrelated):
        directory.mkdir()
    (successful / "backups.json").touch()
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


@pytest.mark.parametrize("overrides", [
    {}, {"ZSTD_CLEVEL": "8", "ZSTD_NBTHREADS": "2"},
])
def test_compress_zstd_defaults_and_overrides(tmp_path, monkeypatch, overrides):
    if not shutil.which("zstd"):
        pytest.skip("zstd unavailable")
    defaults = {"ZSTD_CLEVEL": "3", "ZSTD_NBTHREADS": "8"}
    for key in defaults:
        monkeypatch.delenv(key, raising=False)
    for key, value in overrides.items():
        monkeypatch.setenv(key, value)
    process = Mock(wraps=local._process)
    monkeypatch.setattr(local, "_process", process)
    backuper = local.LocalZFSBackuper(str(tmp_path))
    backuper._compression = "zstd"
    backuper._compress(io.BytesIO(DISK_DATA), io.BytesIO(), None)
    env = process.call_args.kwargs["env"]
    for key, value in defaults.items():
        assert env[key] == overrides.get(key, value)
        assert os.getenv(key) == overrides.get(key)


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
        disk = tmp_path / "root.qcow2"
        disk.write_bytes(DISK_DATA)
        xml = f'<domain><devices><disk><target dev="vda"/><source file="{disk}"/></disk></devices></domain>'
        monkeypatch.setattr(zfs.libvirt, "domain_xml", lambda _: xml)
        monkeypatch.setattr(zfs.libvirt, "snapshot_xml", lambda *_: None)
        monkeypatch.setattr(zfs.libvirt, "is_active_domain", lambda _: False)
        config.write_text(config.read_text().replace(
            f"backup_dir: {destination}", f"backup_dir: {destination}, min_free_disk_space_gb: 0"
        ))
    else:
        xml = VM_XML

    runner = CliRunner()
    result = runner.invoke(main, ["backup", "--config", str(config), "--oneshot"])
    assert result.exit_code == 0, (result.output, result.exception)
    directory = destination / RUN_NAME
    report = yaml.safe_load((directory / "backups.yaml").read_text())
    suffix = ".zst" if compression == "zstd" else ".gz"
    assert report["encrypted"] and report["compression"] == compression
    assert report["driver"] == driver
    assert report["backup_size_bytes"] == sum(
        file.stat().st_size for file in (directory / "vm").iterdir()
    )
    env = tmp_path / "backup.env"
    env.write_text(
        "# service settings\nZSTD_CLEVEL=8\n"
        "GEN_DEV_BACKUP_KEY='test-key'\nGEN_DEV_BACKUP_IV=test-vector\n"
    )
    monkeypatch.setenv("GEN_DEV_BACKUP_KEY", "different-key")
    result = runner.invoke(main, [
        "backup-decrypt", "--env-file", str(env), "--decompress",
        str(directory / "vm"),
    ])
    assert result.exit_code == 0, result.output
    for item in report["domains"][0]["files"]:
        encrypted = directory / "vm" / item["name"]
        assert encrypted.name.endswith(suffix + ".encrypted")
        assert encrypted.exists()
        compressed = encrypted.with_suffix("")
        assert not compressed.exists()
        data = compressed.with_suffix("").read_bytes()
        assert data == (xml.encode() if encrypted.name.startswith("domain.xml") else DISK_DATA)
        assert item["original_size_bytes"] == len(data)
    result = runner.invoke(main, [
        "backup-decrypt", "--env-file", str(env), "--decompress", str(encrypted),
    ])
    assert result.exit_code != 0
    assert "already exists" in result.output


def test_backup_removes_plaintext_on_compression_failure(
    tmp_path, monkeypatch, zfs_commands
):
    import sys

    monkeypatch.setattr(local.shutil, "which", lambda _: sys.executable)
    process = local._process

    def fail_compressor(command, **kwargs):
        if command[0] == "zstd":
            command = [sys.executable, "-c", "import sys; sys.stdin.buffer.read(); sys.exit(1)"]
        return process(command, **kwargs)

    monkeypatch.setattr(local, "_process", fail_compressor)
    backuper = local.LocalZFSBackuper(str(tmp_path))
    assert not backuper.backup(
        ["vm"], compress=True, compression="zstd",
        encryption=base.EncryptionCreds(b"k" * 16, b"v" * 16),
    )
    assert not list(tmp_path.iterdir())
    assert zfs_commands[1] == {"pool/vm-root@unrelated"}

def test_backup_retries_after_abandoned_staging(tmp_path, zfs_commands):
    stale = tmp_path / (RUN_NAME + ".partial")
    stale.mkdir()
    (stale / local.STAGING_MARKER).write_text(socket.gethostname())
    (stale / "disk.partial").write_bytes(b"incomplete")
    unrelated = tmp_path / "2026-12-21-03-00-00.partial"
    unrelated.mkdir()
    assert local.LocalZFSBackuper(str(tmp_path)).backup(["vm"])
    assert not stale.exists()
    assert unrelated.exists()
    assert (tmp_path / RUN_NAME / "backups.yaml").exists()


@pytest.mark.parametrize("length", [0, 1024 * 1024, 2 * 1024 * 1024 + 7])
def test_decrypt_file_stream_roundtrip(tmp_path, length):
    from cryptography.exceptions import InvalidTag

    data = os.urandom(length)
    key = b"k" * 16
    iv = b"v" * 16
    encrypted = tmp_path / "disk.encrypted"
    with encrypted.open("wb") as output:
        assert utils.encrypt_stream(io.BytesIO(data), output.write, key, iv) == length
    utils.decrypt_file(str(encrypted), key, iv)
    assert (tmp_path / "disk").read_bytes() == data
    encrypted.write_bytes(encrypted.read_bytes()[:-1])
    with pytest.raises((InvalidTag, ValueError)):
        utils.decrypt_file(str(encrypted), key, iv)
    assert not (tmp_path / "disk.tmp").exists()
    assert (tmp_path / "disk").read_bytes() == data


def test_decrypt_file_legacy_archive(tmp_path):
    path = tmp_path / "legacy.tar.zst"
    path.write_bytes(DISK_DATA)
    key = b"k" * 16
    iv = b"v" * 16
    utils.encrypt_file(str(path), key, iv)
    path.unlink()
    utils.decrypt_file(str(path) + ".encrypted", key, iv)
    assert path.read_bytes() == DISK_DATA


def test_backup_rejects_failed_producer_after_output(tmp_path, zfs_commands, monkeypatch):
    process = local._process

    @contextmanager
    def fail_after_output(command, **kwargs):
        with process(command, **kwargs) as proc:
            yield proc
        if command[:3] == ["sudo", "zfs", "send"]:
            raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(local, "_process", fail_after_output)
    driver = local.LocalZFSBackuper(str(tmp_path))
    assert not driver.backup(["vm"], compress=True)
    assert not list(tmp_path.iterdir())
    assert zfs_commands[1] == {"pool/vm-root@unrelated"}

def test_backup_decrypt_rejects_incomplete_env_file(tmp_path, monkeypatch):
    env = tmp_path / "backup.env"
    env.write_text("GEN_DEV_BACKUP_KEY=test-key")
    monkeypatch.setenv("GEN_DEV_BACKUP_IV", "test-vector")
    result = CliRunner().invoke(main, ["backup-decrypt", "--env-file", str(env), str(tmp_path)])
    assert result.exit_code == 2
    assert "GEN_DEV_BACKUP_IV" in result.output


def test_backup_decrypt_does_not_publish_corrupt_compressed_data(tmp_path):
    env = tmp_path / "backup.env"
    env.write_text("GEN_DEV_BACKUP_KEY=test-key\nGEN_DEV_BACKUP_IV=test-vector\n")
    creds = base.EncryptionCreds.from_file(env)
    encrypted = tmp_path / "disk.gz.encrypted"
    with encrypted.open("wb") as output:
        utils.encrypt_stream(
            io.BytesIO(gzip.compress(DISK_DATA)), output.write, creds.key, creds.iv
        )
    encrypted.write_bytes(encrypted.read_bytes()[:-1])
    result = CliRunner().invoke(main, [
        "backup-decrypt", "--decompress", "--env-file", str(env), str(encrypted),
    ])
    assert result.exit_code != 0
    assert set(tmp_path.iterdir()) == {env, encrypted}
