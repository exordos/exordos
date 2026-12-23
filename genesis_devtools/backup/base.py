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
import fcntl
import shlex
from contextlib import contextmanager
import abc
import typing as tp


LOCK_PATH = "/run/lock/genesis-backup.lock"


class BackupLockError(RuntimeError):
    pass


@contextmanager
def backup_lock():
    """Serialize backup cycles across drivers and users on this host."""
    flags = os.O_RDONLY | os.O_NOFOLLOW
    try:
        lock_fd = os.open(LOCK_PATH, flags)
    except FileNotFoundError:
        try:
            lock_fd = os.open(LOCK_PATH, flags | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            lock_fd = os.open(LOCK_PATH, flags)
        else:
            os.fchmod(lock_fd, 0o644)
    with os.fdopen(lock_fd, "rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise BackupLockError(
                "Another backup is running on this host"
            ) from error
        yield


class EncryptionCreds(tp.NamedTuple):
    LEN = 16
    MIN_LEN = 6

    key: bytes
    iv: bytes

    @classmethod
    def validate_env(cls, values=None):
        if values is None:
            values = os.environ
        for name in ("GEN_DEV_BACKUP_KEY", "GEN_DEV_BACKUP_IV"):
            value = values.get(name, "")
            if not cls.MIN_LEN <= len(value) <= cls.LEN:
                raise ValueError(
                    f"{name} must contain {cls.MIN_LEN} to {cls.LEN} characters"
                )

    @classmethod
    def from_env(cls, values=None):
        if values is None:
            values = os.environ
        cls.validate_env(values)
        return cls(
            key=values["GEN_DEV_BACKUP_KEY"].ljust(cls.LEN, "0").encode(),
            iv=values["GEN_DEV_BACKUP_IV"].ljust(cls.LEN, "0").encode(),
        )

    @classmethod
    def from_file(cls, path: str):
        values = {}
        with open(path, encoding="utf-8") as env_file:
            for line in env_file:
                name, _, value = line.strip().partition("=")
                name = name.strip()
                if name.startswith("export "):
                    name = name[7:].strip()
                if name not in ("GEN_DEV_BACKUP_KEY", "GEN_DEV_BACKUP_IV"):
                    continue
                value = value.strip()
                if value.startswith(("'", '"')):
                    try:
                        value, = shlex.split(value)
                    except ValueError:
                        raise ValueError(f"Invalid quoting for {name}") from None
                values[name] = value
        return cls.from_env(values)


class AbstractBackuper(abc.ABC):
    @abc.abstractmethod
    def backup(
        self,
        domains: tp.Collection[str],
        compress: bool = False,
        encryption: EncryptionCreds | None = None,
        **kwargs: tp.Any,
    ) -> bool | None:
        """Backup the specified domains.

        Args:
            domains: List of domain names to backup.
            compress: Whether to compress the backup.
            encryption: Encryption credentials. If it's specified,
                the backup will be encrypted.
            **kwargs: Additional keyword arguments.
        """

    @abc.abstractmethod
    def rotate(self, limit: int) -> None:
        raise NotImplementedError

    @abc.abstractmethod
    def cleanup(self) -> None:
        raise NotImplementedError

    @abc.abstractmethod
    def restore(self, **kwargs: tp.Any) -> None:
        raise NotImplementedError
