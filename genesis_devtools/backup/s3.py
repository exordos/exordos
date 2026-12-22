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

import io
import os
import subprocess
import typing as tp

import boto3

from genesis_devtools.backup import base
from genesis_devtools.backup import qcow
from genesis_devtools.backup import zfs as zfs_backup
from genesis_devtools import logger as logger_base
from genesis_devtools import utils


class S3QcowBackuper(qcow.AbstractQcowBackuper):

    def __init__(
        self,
        endpoint_url: str,
        access_key: str,
        secret_key: str,
        host: str,
        bucket_name: str,
        snapshot_name: str = "backup_snap",
        logger: logger_base.AbstractLogger | None = None,
    ):
        self._access_key = access_key
        self._secret_key = secret_key
        self._host = host
        self._bucket_name = bucket_name
        self._endpoint_url = endpoint_url
        self._logger = logger or logger_base.ClickLogger()
        self._snapshot_name = snapshot_name

    def _upload_stream(
        self,
        stream: tp.IO,
        s3_path: str,
        encryption: base.EncryptionCreds | None = None,
    ) -> None:
        """Upload a stream to S3."""
        s3_client = boto3.client(
            "s3",
            endpoint_url=self._endpoint_url,
            aws_access_key_id=self._access_key,
            aws_secret_access_key=self._secret_key,
        )

        if encryption:
            stream = utils.ReaderEncryptorIO(
                stream, encryption.key, encryption.iv
            )
            s3_path += self.ENCRYPTED_SUFFIX
        s3_client.upload_fileobj(stream, self._bucket_name, s3_path)

    def _upload_file(
        self,
        file_path: str,
        s3_path: str,
        encryption: base.EncryptionCreds | None = None,
    ) -> None:
        """Upload a file to S3."""
        with open(file_path, "rb") as f:
            self._upload_stream(f, s3_path, encryption)

    def backup_domain_spec(
        self,
        domain_spec: str,
        domain_backup_path: str,
        domain_filename: str = "domain.xml",
        encryption: base.EncryptionCreds | None = None,
    ) -> None:
        """Backup domain specification."""
        self._upload_stream(
            io.BytesIO(domain_spec.encode("utf-8")),
            domain_backup_path + "/domain.xml",
            encryption,
        )

    def backup_domain_disks(
        self,
        disks: tp.Collection[str],
        domain_backup_path: str,
        encryption: base.EncryptionCreds | None = None,
    ) -> None:
        """Backup domain disks."""
        for disk in disks:
            s3_path = os.path.join(domain_backup_path, os.path.basename(disk))
            self._upload_file(
                disk,
                s3_path,
                encryption=encryption,
            )

    def backup(
        self,
        domains: tp.Collection[str],
        compress: bool = False,
        encryption: base.EncryptionCreds | None = None,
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
        backup_path = self._host + "/" + utils.backup_path("")
        self.backup_domains(backup_path, domains, encryption)

    def rotate(self, limit: int = 5) -> None:
        """Keep the last limit backups."""
        # TODO(akremenetsky): Nothing to do for rotation right now.
        # It will be implemented later.
        pass

    def cleanup(self) -> None:
        raise NotImplementedError()

    def restore(self, backup_path: str) -> None:
        raise NotImplementedError()


class S3ZFSBackuper(zfs_backup.AbstractZfsBackuper):

    def __init__(
        self,
        endpoint_url: str,
        access_key: str,
        secret_key: str,
        host: str,
        bucket_name: str,
        snapshot_name: str = "backup",
        logger: logger_base.AbstractLogger | None = None,
    ) -> None:
        super().__init__(snapshot_name=snapshot_name, logger=logger)
        self._access_key = access_key
        self._secret_key = secret_key
        if any(part in ("", ".", "..") for part in host.split("/")):
            raise ValueError("S3 ZFS backups require a dedicated, non-empty host prefix")
        self._host = host
        self._bucket_name = bucket_name
        self._endpoint_url = endpoint_url

    def _s3_client(self):
        return boto3.client(
            "s3",
            endpoint_url=self._endpoint_url,
            aws_access_key_id=self._access_key,
            aws_secret_access_key=self._secret_key,
        )

    def _upload_stream(
        self,
        stream: tp.IO,
        s3_path: str,
        encryption: base.EncryptionCreds | None = None,
    ) -> int:
        s3_client = self._s3_client()
        if encryption:
            stream = utils.ReaderEncryptorIO(
                stream, encryption.key, encryption.iv
            )
            s3_path += self.ENCRYPTED_SUFFIX
        s3_client.upload_fileobj(stream, self._bucket_name, s3_path)
        return s3_client.head_object(Bucket=self._bucket_name, Key=s3_path)["ContentLength"]

    def backup_domain_spec(
        self,
        domain_spec: str,
        domain_backup_path: str,
        domain_filename: str = "domain.xml",
        encryption: base.EncryptionCreds | None = None,
    ) -> int:
        return self._upload_stream(
            io.BytesIO(domain_spec.encode("utf-8")),
            os.path.join(domain_backup_path, domain_filename),
            encryption,
        )

    def backup_domain_disks(
        self,
        volumes: tp.Collection[str],
        domain_backup_path: str,
        encryption: base.EncryptionCreds | None = None,
    ) -> int:
        total_size = 0
        for volume in volumes:
            disk_name = os.path.basename(volume) + ".raw"
            s3_path = os.path.join(domain_backup_path, disk_name)

            proc = subprocess.Popen(
                [
                    "sudo",
                    "zfs",
                    "send",
                    f"{volume}@{self._snapshot_name}",
                ],
                stdout=subprocess.PIPE,
            )

            assert proc.stdout is not None
            try:
                total_size += self._upload_stream(proc.stdout, s3_path, encryption)
            finally:
                proc.stdout.close()
                proc.wait()
                if proc.returncode != 0:
                    raise subprocess.CalledProcessError(
                        proc.returncode, proc.args
                    )

        return total_size

    def backup(
        self,
        domains: tp.Collection[str],
        compress: bool = False,
        encryption: base.EncryptionCreds | None = None,
        **kwargs: tp.Any,
    ) -> bool:
        backup_path = f"{self._host}/{zfs_backup.backup_run_name()}"
        report = self.backup_domains(backup_path, domains, encryption)
        if report is None:
            return False

        self._s3_client().put_object(
            Bucket=self._bucket_name,
            Key=f"{backup_path}/{zfs_backup.REPORT_NAME}",
            Body=report,
            ContentType="application/json",
        )
        return True

    def rotate(self, limit: int = 5) -> None:
        if limit == 0:
            return

        client = self._s3_client()
        paginator = client.get_paginator("list_objects_v2")
        prefix = self._host + "/"
        runs = []
        for page in paginator.paginate(
            Bucket=self._bucket_name, Prefix=prefix, Delimiter="/"
        ):
            for entry in page.get("CommonPrefixes", ()):
                run_prefix = entry["Prefix"]
                if run_prefix.startswith(prefix) and zfs_backup.RUN_NAME.fullmatch(
                    run_prefix[len(prefix):-1]
                ):
                    runs.append(run_prefix)

        for run_prefix in sorted(runs, reverse=True)[limit:]:
            keys = [
                entry["Key"]
                for page in paginator.paginate(Bucket=self._bucket_name, Prefix=run_prefix)
                for entry in page.get("Contents", ())
                if entry["Key"].startswith(run_prefix)
            ]
            report_key = run_prefix + zfs_backup.REPORT_NAME
            if report_key in keys:
                client.delete_object(Bucket=self._bucket_name, Key=report_key)
                keys.remove(report_key)
            for start in range(0, len(keys), 1000):
                objects = [{"Key": key} for key in keys[start:start + 1000]]
                response = client.delete_objects(
                    Bucket=self._bucket_name, Delete={"Objects": objects, "Quiet": True}
                )
                if response.get("Errors"):
                    failed = ", ".join(error["Key"] for error in response["Errors"])
                    raise RuntimeError(f"S3 failed to delete: {failed}")
            self._logger.info(f"Backup {run_prefix} was rotated")

    def cleanup(self) -> None:
        raise NotImplementedError()

    def restore(self, **kwargs: tp.Any) -> None:
        raise NotImplementedError()
