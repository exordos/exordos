from unittest.mock import call, patch

import pytest
import yaml

from data.backups import install
from genesis_devtools.backup.base import EncryptionCreds


@pytest.mark.parametrize(
    "choice, driver", [("", "LocalQcowBackuper"), ("2", "LocalZFSBackuper")]
)
def test_select_driver_strips_virsh_padding(choice, driver):
    virsh = ["virsh", "--connect", "qemu:///system"]
    responses = [
        "default             \n    \n  vm storage    \n\n",
        "<pool type='dir'/>",
        "<pool type='zfs'/>",
    ]
    with patch.object(install.subprocess, "check_output", side_effect=responses) as output:
        with patch("builtins.input", return_value=choice):
            assert install.select_driver() == driver
    assert output.call_args_list == [
        call([*virsh, "pool-list", "--all", "--name"], text=True),
        call([*virsh, "pool-dumpxml", "--pool", "default"], text=True),
        call([*virsh, "pool-dumpxml", "--pool", "vm storage"], text=True),
    ]


def test_configure_encryption(tmp_path, monkeypatch):
    config = tmp_path / "backup.yaml"
    config.write_text("driver: {LocalQcowBackuper: {backup_dir: /var/backups/genesis}}\n")
    env = tmp_path / "backup.env"
    env.write_text("ZSTD_CLEVEL=5\n")
    key = 'test"$\\key'
    iv = "test'iv"
    with patch("builtins.input", return_value="yes"), patch(
        "getpass.getpass", side_effect=["short", "abcdef", "abcdefg", key, key, iv, iv]
    ):
        install.configure_encryption(config, tmp_path / "venv")
    assert yaml.safe_load(config.read_text())["backup"]["encrypt"] is True
    assert env.stat().st_mode & 0o777 == 0o600
    assert env.read_text().startswith("ZSTD_CLEVEL=5\n")
    assert EncryptionCreds.from_file(env) == EncryptionCreds.from_env({
        "GEN_DEV_BACKUP_KEY": key, "GEN_DEV_BACKUP_IV": iv,
    })
    original = env.read_bytes()
    with patch("builtins.input", side_effect=["", "no"]):
        install.configure_encryption(config, tmp_path / "venv")
        install.configure_encryption(config, tmp_path / "venv")
    assert yaml.safe_load(config.read_text())["backup"]["encrypt"] is False
    assert env.read_bytes() == original
