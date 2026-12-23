#!/usr/bin/env python3
"""Install or remove the Genesis backup service on a libvirt host."""

import argparse
import getpass
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET


VENV = Path("/opt/.venv_genesis")
CONFIG = Path("/etc/genesis/backup.yaml")
UNIT = Path("/etc/systemd/system/genesis-backup.service")
COMMAND_DIR = Path("/usr/local/bin")
ALIASES = ("genesis-backup", "genesis-backup-decrypt", "genesis-backup-list")
ROOT = Path(__file__).resolve().parent


def ask(label, default):
    return input(f"{label} [{default}]: ").strip() or default


def ask_secret(name, credentials):
    while True:
        value = getpass.getpass(f"{name} (6-16 printable ASCII characters): ")
        if not (credentials.MIN_LEN <= len(value) <= credentials.LEN
                and value.isascii() and value.isprintable() and value.strip()):
            print("Invalid length or characters. Try again.")
            continue
        if value == getpass.getpass(f"Confirm {name}: "):
            return value
        print("Values do not match. Try again.")


def save_private(path, text):
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False,
    ) as file:
        temp = Path(file.name)
        try:
            file.write(text)
            file.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def configure_encryption(config, venv):
    # Run with the installed interpreter so YAML and Genesis are available.
    import yaml
    from genesis_devtools.backup.base import EncryptionCreds

    profile = yaml.safe_load(config.read_text())
    params = next(iter(profile["driver"].values()))
    if Path(params["backup_dir"]).expanduser().resolve().is_relative_to(venv.resolve()):
        raise ValueError("Backup directory must be outside the Genesis virtualenv")
    settings = profile.setdefault("backup", {})
    default = "yes" if settings.get("encrypt") else "no"
    while True:
        answer = ask("Encrypt backups? (yes/no)", default).lower()
        if answer in ("yes", "y", "no", "n"):
            break
    enabled = answer in ("yes", "y")
    if enabled:
        env = config.with_suffix(".env")
        if env.is_symlink():
            raise ValueError(f"Refusing symlink: {env}")
        existing = env.read_text() if env.exists() else ""
        names = ("GEN_DEV_BACKUP_KEY", "GEN_DEV_BACKUP_IV")
        if any(line.split("=", 1)[0].strip() in names for line in existing.splitlines()):
            creds = EncryptionCreds.from_file(str(env))
            if len(creds.key) != EncryptionCreds.LEN or len(creds.iv) != EncryptionCreds.LEN:
                raise ValueError(f"Invalid key or IV in {env}")
            env.chmod(0o600)
            print(f"Using existing encryption credentials from {env}.")
        else:
            values = {name: ask_secret(name, EncryptionCreds) for name in names}
            EncryptionCreds.validate_env(values)
            if existing and not existing.endswith("\n"):
                existing += "\n"
            save_private(env, existing + "".join(
                f"{name}={json.dumps(value)}\n" for name, value in values.items()
            ))
        print(f"Keep a separate secure copy of {env} for recovery.")
    if settings.get("encrypt") is not enabled:
        settings["encrypt"] = enabled
        save_private(config, yaml.safe_dump(profile, sort_keys=False, allow_unicode=True))


def configure_installed():
    subprocess.run([
        str(VENV / "bin" / "python"), "-c",
        "from install import configure_encryption, CONFIG, VENV\n"
        "try: configure_encryption(CONFIG, VENV)\n"
        "except (ValueError, OSError, EOFError) as exc: raise SystemExit(str(exc))",
    ], cwd=ROOT, check=True)
    wrapper = VENV / "bin" / "genesis-backup-command"
    save_private(wrapper, (ROOT / "data/backups/backup-command.sh").read_text())
    wrapper.chmod(0o755)
    for alias in ALIASES:
        print(f"  {COMMAND_DIR / alias} -> {wrapper}")


def select_driver():
    virsh = ["virsh", "--connect", "qemu:///system"]
    names = subprocess.check_output(
        [*virsh, "pool-list", "--all", "--name"], text=True,
    ).splitlines()
    pools = []
    for line in names:
        name = line.strip()
        if not name:
            continue
        xml = subprocess.check_output([*virsh, "pool-dumpxml", "--pool", name], text=True)
        pool_type = ET.fromstring(xml).get("type")
        if pool_type in ("zfs", "dir", "fs", "netfs"):
            pools.append((name, pool_type))
        else:
            print(f"Skipping pool {name!r} of unsupported type {pool_type!r}.")
    if not pools:
        raise ValueError("No supported libvirt storage pools found")
    for index, (name, pool_type) in enumerate(pools, 1):
        print(f"{index}. {name} ({pool_type})")
    index = int(ask("Select a storage pool", "1"))
    if not 1 <= index <= len(pools):
        raise ValueError("Invalid storage pool number")
    return "LocalZFSBackuper" if pools[index - 1][1] == "zfs" else "LocalQcowBackuper"


def new_config():
    driver = select_driver()
    if driver == "LocalZFSBackuper" and not shutil.which("zfs"):
        raise ValueError("The selected pool requires the zfs executable")
    directory = Path(ask("Backup directory", "/var/backups/genesis"))
    if not directory.is_absolute() or directory.resolve().is_relative_to(VENV.resolve()):
        raise ValueError("Use an absolute backup directory outside the Genesis virtualenv")
    rotate = int(ask("Backups to retain (0 disables rotation)", "7"))
    if rotate < 0:
        raise ValueError("Retention must be non-negative")
    compression = ask("Compression (zstd, gzip, none)", "zstd" if shutil.which("zstd") else "none")
    if compression not in ("zstd", "gzip", "none"):
        raise ValueError("Invalid compression")
    if compression != "none" and not shutil.which(compression):
        raise ValueError(f"Install {compression} to use this compression")
    return (
        f"driver:\n  {driver}:\n    backup_dir: {json.dumps(str(directory))}\n"
        "backup:\n  period: 1d\n  start: '03:00:00'\n"
        f"  rotate: {rotate}\n"
        + (f"  compression: {compression}\n" if compression != "none" else "")
    )


def install():
    wrapper = VENV / "bin" / "genesis-backup-command"
    links = [COMMAND_DIR / alias for alias in ALIASES]
    if (VENV / ".genesis-backup-install").is_file() and CONFIG.is_file() and UNIT.is_file():
        configure_installed()
        print(f"To apply changes between backups, run: systemctl restart {UNIT.name}")
        return
    for path in (VENV, UNIT, *links):
        if os.path.lexists(path):
            raise ValueError(f"Installation would overwrite {path}; remove the existing installation first")
    for command in ("virsh", "sudo", "systemctl"):
        if not shutil.which(command):
            raise ValueError(f"Missing required command: {command}")
    config = None if CONFIG.is_file() else new_config()
    if config is None:
        print(f"Using existing configuration {CONFIG}.")
    else:
        print("The selected pool determines the driver. Review domain selection on mixed hosts.")
    start = ask("Enable and start the service now? (y/N)", "n").lower() in ("y", "yes")

    templates = ROOT / "data" / "backups"
    version = (ROOT / "VERSION").read_text().strip()
    service = (templates / UNIT.name).read_text().replace(
        "ExecStart=/usr/local/bin/genesis", f"ExecStart={VENV}/bin/genesis",
    )
    created = []
    VENV.mkdir()
    try:
        subprocess.run([sys.executable, "-m", "venv", str(VENV)], check=True)
        python = VENV / "bin" / "python"
        subprocess.run(
            [str(python), "-m", "pip", "install", "setuptools<81", "pbr<5.8.1", "wheel"],
            check=True,
        )
        subprocess.run(
            [str(python), "-m", "pip", "install", "--no-build-isolation", str(ROOT)],
            check=True,
            env={**os.environ, "PBR_VERSION": version},
        )
        subprocess.run(
            [str(VENV / "bin" / "genesis"), "backup", "--help"],
            check=True, stdout=subprocess.DEVNULL,
        )
        if config is not None:
            CONFIG.parent.mkdir(parents=True, exist_ok=True)
            with os.fdopen(os.open(CONFIG, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
                created.append(CONFIG)
                file.write(config)
        COMMAND_DIR.mkdir(parents=True, exist_ok=True)
        for link in links:
            link.symlink_to(wrapper)
            created.append(link)
        with UNIT.open("x") as file:
            created.append(UNIT)
            file.write(service)
        configure_installed()
        (VENV / ".genesis-backup-install").touch()
    except (OSError, subprocess.SubprocessError, KeyboardInterrupt):
        for path in reversed(created):
            path.unlink(missing_ok=True)
        shutil.rmtree(VENV)
        raise

    subprocess.run(["systemctl", "daemon-reload"], check=True)
    if start:
        subprocess.run(["systemctl", "enable", "--now", UNIT.name], check=True)
    print(f"Installed Genesis backup. Configuration: {CONFIG}")


def uninstall():
    if VENV.is_symlink() or not (VENV / ".genesis-backup-install").is_file():
        raise ValueError(f"No Genesis backup installation found in {VENV}")
    if UNIT.is_file():
        subprocess.run(["systemctl", "disable", "--now", UNIT.name], check=True)
        UNIT.unlink()
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    wrapper = VENV / "bin" / "genesis-backup-command"
    for alias in ALIASES:
        link = COMMAND_DIR / alias
        if link.is_symlink() and link.readlink() == wrapper:
            link.unlink()
    shutil.rmtree(VENV)
    print("Removed Genesis backup. Configuration and backups were preserved.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--install", action="store_true")
    actions.add_argument("--uninstall", action="store_true")
    args = parser.parse_args()
    if sys.version_info < (3, 10):
        parser.exit(1, "Python 3.10 or later is required.\n")
    if os.geteuid():
        parser.exit(1, "Run the installer as root.\n")
    try:
        (install if args.install else uninstall)()
    except (OSError, ValueError, EOFError, subprocess.SubprocessError, ET.ParseError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
