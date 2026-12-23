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

from contextlib import contextmanager
import io
import subprocess
import tempfile
import os
import time
import shutil
import itertools
import typing as tp
from importlib.metadata import entry_points

import git
import yaml
from cryptography.hazmat.primitives import ciphers, hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.ciphers import modes as cipher_models
from cryptography.hazmat.primitives.ciphers import algorithms
from cryptography.hazmat import backends as crypto_back

import genesis_devtools.constants as c


def load_from_entry_point(group: str, name: str) -> tp.Any:
    """Load class from entry points."""
    for ep in entry_points():
        if ep.group == group and ep.name == name:
            return ep.load()

    raise RuntimeError(f"No class '{name}' found in entry points {group}")


def load_driver(
    config: str | dict, group: str = c.EP_BACKUP_DRIVERS
) -> tp.Any:
    if isinstance(config, str):
        with open(config, encoding="utf-8") as config_file:
            config = yaml.safe_load(config_file)
    if not isinstance(config, dict):
        raise ValueError("Backup configuration must be a mapping")
    driver = config.get("driver")
    if not isinstance(driver, dict) or len(driver) != 1:
        raise ValueError("Configure exactly one backup driver")
    driver_name, params = next(iter(driver.items()))
    if not isinstance(params, dict):
        raise ValueError("Backup driver parameters must be a mapping")
    driver_class = load_from_entry_point(group, driver_name)
    return driver_class(**params)


def get_genesis_config(
    project_dir: str, genesiss_cfg_file: str = c.DEF_GEN_CFG_FILE_NAME
) -> tp.Dict[str, tp.Any]:
    """Find the project configuration file."""
    alternatives = [
        os.path.join(project_dir, genesiss_cfg_file),
        os.path.join(project_dir, c.DEF_GEN_WORK_DIR_NAME, genesiss_cfg_file),
    ]

    for alt in alternatives:
        if os.path.exists(alt):
            with open(alt, "r") as f:
                return yaml.safe_load(f)

    raise FileNotFoundError("Genesis configuration file not found")


def get_keys_by_path_or_env(path: tp.Optional[str]) -> tp.Optional[str]:
    # Keys by path has the first priority
    if path is not None:
        if not os.path.exists(path) or not os.path.isfile(path):
            raise ValueError(f"Invalid path to the developer keys: {path}")

        with open(path) as f:
            return f.read()
    # The second priority is the developer key by env
    elif developer_keys := os.environ.get(c.ENV_GEN_DEV_KEYS):
        return developer_keys

    return


def installation_net_name(name: str) -> str:
    return f"{name}-net"


def installation_bootstrap_name(name: str) -> str:
    return f"{name}-bootstrap"


def installation_name_from_bootstrap(bootstrap_name: str) -> str:
    return bootstrap_name.replace("-bootstrap", "")


def get_project_version(
    path: str, rc_branches=c.RC_BRANCHES, start_version=(0, 0, 0)
) -> str:
    if not os.path.exists(path):
        raise FileNotFoundError(f"File {path} not found")

    if not os.path.isdir(path):
        raise ValueError(f"Path {path} is not a directory")

    # Open the git repo
    repo = git.Repo(path)

    # If a tag is set, return it as version
    for tag in repo.tags:
        if tag.commit == repo.head.commit:
            return tag.name

    # Find the nearest tag
    nearest_tag = None
    for commit in repo.iter_commits(max_count=100):
        for tag in repo.tags:
            if tag.commit == commit:
                nearest_tag = tag
                break

        if nearest_tag:
            break

    # Get the current version
    if nearest_tag:
        try:
            major, minor, patch = (int(i) for i in nearest_tag.name.split("."))
        except ValueError:
            raise ValueError(
                f"Invalid format for tag {nearest_tag.name}, "
                "expected major.minor.patch version format"
            )
    # Empty repo, start from 0.0.0
    else:
        major, minor, patch = start_version

    # Increment the version
    patch += 1

    hexsha = repo.head.commit.hexsha

    try:
        branch = repo.active_branch.name
    except Exception:
        # Detached head
        branch = None

    date = repo.head.commit.committed_date
    date_repr = "{}{:02}{:02}{:02}{:02}{:02}".format(
        time.gmtime(date).tm_year,
        time.gmtime(date).tm_mon,
        time.gmtime(date).tm_mday,
        time.gmtime(date).tm_hour,
        time.gmtime(date).tm_min,
        time.gmtime(date).tm_sec,
    )

    # Determine the prefix
    if branch in rc_branches:
        prefix = "rc"
    else:
        prefix = "dev"

    return f"{major}.{minor}.{patch}-{prefix}+{date_repr}.{hexsha[:8]}"


def wait_for(
    predicate: tp.Callable,
    timeout: float = 120.0,
    step: float = 0.5,
    title: str | None = None,
) -> None:
    spinner = itertools.cycle(("-", "\\", "|", "/"))
    start = time.monotonic()
    print(f"{title} ... ", end="")
    while not predicate():
        # Print the title and interactive spinner
        if title:
            print(f"\r{title} ... {next(spinner)}", end="")

        if time.monotonic() - start > timeout:
            raise TimeoutError(f"Timeout after {timeout} seconds")
        time.sleep(step)

    print(f"\r{title} ... ok")


def get_version_suffix(version_type: c.VersionSuffixType, **kwargs) -> str:
    if version_type == "latest":
        return "latest"
    elif version_type == "none":
        return ""
    elif version_type == "element":
        if "project_dir" not in kwargs:
            raise ValueError(
                "project_dir is required for element version type"
            )
        project_dir = kwargs["project_dir"]
        return get_project_version(project_dir)

    raise ValueError(f"Invalid version type {version_type}")


def get_directory_size(directory: str) -> int:
    total_size = 0
    for dirpath, dirnames, filenames in os.walk(directory):
        for f in filenames:
            fp = os.path.join(dirpath, f)
            total_size += os.path.getsize(fp)

        for d in dirnames:
            total_size += get_directory_size(os.path.join(dirpath, d))

    return total_size


def human_readable_size(size: int, decimal_places: int = 2):
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if size < 1024.0:
            break
        size /= 1024.0
    return f"{size:.{decimal_places}f} {unit}"


def backup_path(backup_dir: str) -> str:
    backup_relative_path = time.strftime("%Y-%m-%d-%H-%M-%S")
    return os.path.join(backup_dir, backup_relative_path)


def compress_dir(
    directory: str, output_dir: str, compression_format: str = "gztar"
) -> None:
    """
    Compresses the specified directory and places the archive in the
    output directory.

    :param directory: The path to the directory to be compressed.
    :param output_dir: The path to the directory where the compressed
                       archive will be placed.
    """
    # Ensure the output directory exists
    os.makedirs(output_dir, exist_ok=True)

    # Define the base name for the archive (without extension)
    archive_base_name = os.path.join(output_dir, os.path.basename(directory))

    # Create a zip archive of the directory
    shutil.make_archive(archive_base_name, compression_format, directory)


_STREAM_HEADER = b"GENESIS-GCM-01"
_SALT_SIZE = 32
_RECORD_SIZE = 1024 * 1024
_TAG_SIZE = 16


def _file_cipher(key: bytes, iv: bytes, salt: bytes) -> AESGCM:
    # Each file gets its own key so its record counter can start at zero.
    kdf = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=salt, info=_STREAM_HEADER + iv
    )
    return AESGCM(kdf.derive(key))


def encrypt_stream(source, write, key: bytes, iv: bytes) -> int:
    """Bound memory and the size of each authenticated encryption operation."""
    salt = os.urandom(_SALT_SIZE)
    cipher = _file_cipher(key, iv, salt)
    write(_STREAM_HEADER + salt)
    size = 0
    for index in itertools.count():
        chunk = source.read(_RECORD_SIZE)
        # A short final record (possibly empty) authenticates the end of file.
        final = len(chunk) < _RECORD_SIZE
        write(cipher.encrypt(index.to_bytes(12, "big"), chunk, bytes([final])))
        size += len(chunk)
        if final:
            return size


def _decrypt_stream(infile, outfile, key: bytes, iv: bytes) -> None:
    salt = infile.read(_SALT_SIZE)
    cipher = _file_cipher(key, iv, salt)
    for index in itertools.count():
        record = infile.read(_RECORD_SIZE + _TAG_SIZE)
        if len(record) < _TAG_SIZE:
            raise ValueError("Truncated encrypted backup")
        final = len(record) < _RECORD_SIZE + _TAG_SIZE
        outfile.write(cipher.decrypt(
            index.to_bytes(12, "big"), record, bytes([final])
        ))
        if final:
            return


def encrypt_file(
    path: str,
    key: bytes,
    iv: bytes,
    chunk_size_kb: int = 128,
    extension: str = c.ENCRYPTED_EXTENSION,
) -> None:
    # Ensure that the key and iv are the correct lengths
    # for AES (16 bytes for AES-128)
    if len(key) != 16 or len(iv) != 16:
        raise ValueError("Key and IV must be 16 bytes long")

    # Create a cipher object
    cipher = ciphers.Cipher(
        algorithms.AES(key),
        cipher_models.CFB(iv),
        backend=crypto_back.default_backend(),
    )
    chunk_size = chunk_size_kb << 10
    encrypted_path = path + extension

    # Open the input file and the temporary output file
    try:
        with open(path, "rb") as infile, open(encrypted_path, "wb") as outfile:
            # Create an encryptor object
            encryptor = cipher.encryptor()

            # Read the file in chunks and write the encrypted
            # data to the temp file
            while True:
                chunk = infile.read(chunk_size)
                if len(chunk) == 0:
                    break
                outfile.write(encryptor.update(chunk))
            outfile.write(encryptor.finalize())
    except Exception as e:
        os.remove(encrypted_path)
        raise e


@contextmanager
def _decompression_sink(output, compressor):
    if compressor is None:
        yield output
        return

    command = [compressor, "-dc"]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=output) as proc:
        try:
            with proc.stdin:
                yield proc.stdin
            if proc.wait():
                raise ValueError(f"{compressor} decompression failed")
        finally:
            if proc.poll() is None:
                proc.kill()


def decrypt_file(
    path: str,
    key: bytes,
    iv: bytes,
    chunk_size_kb: int = 128,
    extension: str = c.ENCRYPTED_EXTENSION,
    decompress: bool = False,
) -> str:
    if len(key) != 16 or len(iv) != 16:
        raise ValueError("Key and IV must be 16 bytes long")

    plain_path = path[: -len(extension)] if path.endswith(extension) else path
    compressor = None
    if decompress:
        stem, suffix = os.path.splitext(plain_path)
        compressor = {".zst": "zstd", ".gz": "gzip"}.get(suffix)
        if compressor:
            plain_path = stem
        if os.path.lexists(plain_path):
            raise FileExistsError(f"Output already exists: {plain_path}")

    with tempfile.NamedTemporaryFile(
        dir=os.path.dirname(plain_path) or ".", delete=False
    ) as output:
        try:
            with open(path, "rb") as infile, _decompression_sink(output, compressor) as sink:
                if infile.read(len(_STREAM_HEADER)) == _STREAM_HEADER:
                    _decrypt_stream(infile, sink, key, iv)
                else:
                    # Legacy archives and individually encrypted files use CFB.
                    infile.seek(0)
                    decryptor = ciphers.Cipher(
                        algorithms.AES(key), cipher_models.CFB(iv)
                    ).decryptor()
                    while chunk := infile.read(chunk_size_kb << 10):
                        sink.write(decryptor.update(chunk))
                    sink.write(decryptor.finalize())
            output.close()
            if decompress:
                os.link(output.name, plain_path)
            else:
                os.replace(output.name, plain_path)
        finally:
            if os.path.exists(output.name):
                os.unlink(output.name)
    return plain_path


class ReaderEncryptorIO(io.BytesIO):
    def __init__(
        self,
        file: tp.IO[bytes],
        key: bytes,
        iv: bytes,
        chunk_size_kb: int = 128,
    ) -> None:
        # Ensure that the key and iv are the correct lengths
        # for AES (16 bytes for AES-128)
        if len(key) != 16 or len(iv) != 16:
            raise ValueError("Key and IV must be 16 bytes long")

        self._file = file
        self._cipher = ciphers.Cipher(
            algorithms.AES(key),
            cipher_models.CFB(iv),
            backend=crypto_back.default_backend(),
        )

        self._encryptor = self._cipher.encryptor()
        self._chunk_size = chunk_size_kb << 10

    def tell(self) -> int:
        return self._file.tell()

    def read(self, size: int = -1) -> bytes:
        if size == 0:
            return b""

        if size < 0:
            return (
                self._encryptor.update(self._file.read())
                + self._encryptor.finalize()
            )

        data = self._file.read(size)
        if len(data) < size:
            return self._encryptor.update(data) + self._encryptor.finalize()

        return self._encryptor.update(data)

    def seek(self, offset: int, whence: int = 0) -> int:
        if offset == 0 and whence == 0:
            self._encryptor = self._cipher.encryptor()

        return self._file.seek(offset, whence)

    def close(self) -> None:
        self._file.close()

    def __enter__(self) -> tp.IO[bytes]:
        return self

    def __exit__(
        self,
        exc_type: tp.Type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: tp.Any,
    ) -> None:
        self.close()
