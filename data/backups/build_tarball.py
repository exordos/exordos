"""Build a self-contained source archive for the Genesis backup installer."""

import io
from pathlib import Path
import subprocess
import sys
import tarfile


ROOT = Path(__file__).resolve().parents[2]


def main():
    version = subprocess.check_output(
        [sys.executable, "setup.py", "--version"], cwd=ROOT, text=True,
    ).splitlines()[-1].strip()
    sources = subprocess.check_output(
        ["git", "ls-files", "-z", "--", "genesis_devtools", "genesis", "data"],
        cwd=ROOT,
    ).decode().split("\0")
    files = {name: name for name in sources if name and (ROOT / name).is_file()}
    files.update({name: name for name in (
        "README.md", "LICENSE", "setup.py", "setup.cfg", "requirements.txt",
        "genesis_devtools/backup/__init__.py",
        "genesis_devtools/infra/__init__.py",
        "genesis_devtools/infra/driver/__init__.py",
    )})
    files["data/backups/install.py"] = "install.py"
    files["data/backups/backup-command.sh"] = "data/backups/backup-command.sh"
    name = f"genesis-backup-{version}"
    destination = ROOT / "dist" / f"{name}.tar.gz"
    destination.parent.mkdir(exist_ok=True)
    with tarfile.open(destination, "w:gz") as archive:
        for source, target in sorted(files.items()):
            archive.add(ROOT / source, arcname=f"{name}/{target}", recursive=False)
        content = f"{version}\n".encode()
        entry = tarfile.TarInfo(f"{name}/VERSION")
        entry.size = len(content)
        entry.mode = 0o644
        archive.addfile(entry, io.BytesIO(content))
    print(destination)


if __name__ == "__main__":
    main()
