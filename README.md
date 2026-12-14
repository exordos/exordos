<p align="center">
  <a href="https://github.com/exordos/exordos/actions/workflows/tests.yml"><img src="https://github.com/exordos/exordos/actions/workflows/tests.yml/badge.svg" alt="Tests"></a>
  <a href="https://github.com/exordos/exordos/actions/workflows/build.yml"><img src="https://github.com/exordos/exordos/actions/workflows/build.yml/badge.svg" alt="Build binary"></a>
  <a href="https://github.com/exordos/exordos/actions/workflows/publish-to-pypi.yml"><img src="https://github.com/exordos/exordos/actions/workflows/publish-to-pypi.yml/badge.svg" alt="Publish Python package"></a>
  <a href="https://pypi.org/project/exordos/"><img src="https://img.shields.io/pypi/v/exordos" alt="PyPI - Version"></a>
  <a href="https://pypi.org/project/exordos/"><img src="https://img.shields.io/pypi/pyversions/exordos" alt="PyPI - Python Version"></a>
  <a href="https://pypi.org/project/exordos/"><img src="https://img.shields.io/pypi/dm/exordos" alt="PyPI - Downloads"></a>
  <a href="https://github.com/astral-sh/uv"><img src="https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json" alt="uv"></a>
  <a href="https://github.com/astral-sh/ruff"><img src="https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json" alt="Ruff"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache%202.0-blue.svg" alt="License"></a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="logo_black.svg">
    <source media="(prefers-color-scheme: light)" srcset="logo_white.svg">
    <img height="256" src="logo_white.svg" alt="exordos svg logo">
  </picture>
</p>

# Exordos CLI

**📚 CLI Documentation:** [exordos.github.io/exordos](https://exordos.github.io/exordos/) | **📚 Platform Documentation:** [exordos.github.io/exordos_core](https://exordos.github.io/exordos_core/)

Exordos CLI is the official command-line interface for the [Exordos Core platform](https://github.com/exordos/exordos_core). It provides a unified toolset for managing the full lifecycle of Exordos projects — from building and provisioning elements to bootstrapping installations, managing backups, and interacting with a running Exordos Core environment.

# 🚀 To start using Exordos

Install the CLI with a single command:

```bash
curl -fsSL https://repo.exordos.com/install.sh | sh
```

Linux bundles support x86_64 and ARM64 systems with glibc 2.28 or newer.
The installer requires `curl`, `tar`, and `xz` (`xz-utils` on Ubuntu/Debian).
It verifies SHA-256 and the executable before switching to the downloaded
version. Python and runtime libraries are included and unpacked once during
installation. Existing versions and a backup of a replaced one-file executable
are kept under `<prefix>/lib/exordos/`.

On Linux, new installations use `~/.local` for regular users and `/usr/local`
for root. Existing launchers found in `PATH`, `~/bin`, or `~/.local/bin`
are updated in place when writable; an inaccessible default installation
outside `/usr/local` falls back to `~/.local`. Add `<prefix>/bin` to `PATH` when
using a custom prefix. System installations require root-owned directories
without group or other write access. To select a prefix and a release that provides Linux
bundles, replace `<version>` in:

```bash
curl -fsSL https://repo.exordos.com/install.sh |
  EXORDOS_INSTALL_PREFIX="$HOME/.local" EXORDOS_VERSION="<version>" sh
```

## What Exordos CLI does

Exordos CLI bridges the gap between your local development environment and the Exordos Core platform. With a self-contained installation you can:

- **Build projects** — compile Exordos project images and artifacts from a declarative `exordos.yaml` configuration.
- **Bootstrap installations** — spin up local virtual machine environments from built images for development and testing. Managed realm specs can provide an `elements` list; explicit `--elements` options override it.
- **Manage installations** — connect via SSH, list, and remove running Exordos instances.
- **Import certificates** — use `exordos secret certificates add --method manual --cert fullchain.pem --key privkey.pem` with your project, email, and domain options. Replace PEM files with `exordos secret certificates update <UUID> --cert fullchain.pem --key privkey.pem`. Requires a Core API with manual certificate support.
- **Get an access token** — run `exordos auth login` using the current context, or `TOKEN=$(exordos --no-check-updates auth login)` for scripts. Password and OTP prompts go to stderr.
- **Interact with the platform** — manage elements, IAM, secrets, compute nodes, realms, and more through a rich set of subcommands.
- **Automate backups** — run periodic or one-shot backups of installations with compression, encryption, rotation, and disk-overflow protection.

> **For a full overview of all commands and configuration options, visit the [documentation](https://exordos.github.io/exordos/).**

# 💡 Contributing

Contributing to the project is highly appreciated! However, some rules should be followed for successful inclusion of new changes in the project:

- All changes should be done in a separate branch.
- Changes should include not only new functionality or bug fixes, but also tests for the new code.
- After the changes are completed and **tested**, a Pull Request should be created with a clear description of the new functionality. Add one of the project maintainers as a reviewer.
- Changes can be merged only after receiving approval from one of the project maintainers.

## Rawstor storage

Create a cluster with `exordos storages clusters add --type rawstor --name NAME`.
Initialize OSTs on storage hosts with `storages nodes init --type rawstor`, then
create OST resources with `storages nodes add --cluster NAME --agent AGENT_UUID --name OST_NAME`
and `--failure-domain-path dc/row/rack/server`. Use `init --pool-agent-name` for the local service name
(default: `universal_agent`) and `add --agent` for the registered agent name or UUID.
`init` installs and configures the agent; `add` only creates the desired resource.
The host agent starts each OST;
core admits it into the MDS topology after readiness confirmation.
Each cluster gets WARM persistent (two mirrors) and ephemeral (one mirror) pools
sharing its physical capacity. Local qcow2 disks default to WARM ephemeral.
See [Rawstor storage](docs/rawstor.md) for ports, policy CRUD and space accounting.

`RAWSTOR_VERSION` defaults to `0.3.8`. The CLI installs OST, vhost, librawstor
and the Python binding from [RawStor v0.3.8](https://github.com/rawstor/librawstor/releases/tag/v0.3.8).

## Local test environment on Ubuntu

The test environments require a working Python 3 installation. Check both command names:

```bash
python3 --version
python --version
```

If `python3` works but the unversioned `python` command is missing, install Ubuntu's compatibility package:

```bash
sudo apt update
sudo apt install python-is-python3
```

`python-is-python3` only provides the `python -> python3` link; it does not install Python 3 itself.

Tox uses `uv` for environment creation. In a sandbox or another restricted environment where `~/.cache/uv` is read-only, point the cache to a writable temporary directory:

```bash
UV_CACHE_DIR="${TMPDIR:-/tmp}/uv-cache" tox -e develop
```

OST and MDS instances use the rawstor package's systemd templates and per-instance
configs under `/etc/rawstor/ost` and `/etc/rawstor/mds`. `storages nodes init`
installs ZFS support; select an existing native backing with
`nodes add --location zfs://POOL/DATASET`. Pools and datasets are provisioned
separately. See the Rawstor storage guide above for service permissions and
capacity isolation.

The public cluster `driver_spec` contains only `kind` and `endpoint`; nodes and
pool policies are managed through their separate storage resources. Core builds
their agent snapshot at delivery time. The old `ost_endpoint` field is removed
from the cluster API.
