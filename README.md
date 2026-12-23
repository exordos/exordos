![Tests workflow](https://github.com/infraguys/genesis_devtools/actions/workflows/tests.yml/badge.svg)
![PyPI - Python Version](https://img.shields.io/pypi/pyversions/genesis-devtools)
![PyPI - Downloads](https://img.shields.io/pypi/dm/genesis-devtools)



# Genesis Dev Tools

The tools to manager life cycle of genesis projects

# Requirements

Before you can install and use genesis tools you need to install several requirements:
- [packer](https://www.packer.io/)
- [libvirt](https://libvirt.org/)
- [qemu](https://www.qemu.org/)

## Ubuntu

Install packages
```sh
sudo apt update
sudo apt install qemu-kvm qemu-utils libvirt-daemon-system libvirt-dev mkisofs
```

Add user to group
```sh
sudo adduser $USER libvirt
sudo adduser $USER kvm
```

Install packer like described in [this article](https://yandex.cloud/ru/docs/tutorials/infrastructure-management/packer-quickstart#from-y-mirror)

# Install

To install the `genesis-devtools` package, follow these steps:

1. Clone the repository:
    ```sh
    git clone https://github.com/infraguys/genesis_devtools.git
    ```

2. Navigate to the project directory:
    ```sh
    cd genesis_devtools
    ```

3. Install the required dependencies:
    ```sh
    pip install -r requirements.txt
    ```

4. Install the package using pip:
    ```sh
    pip install .
    ```

# Quickstart

## Build
Firstly you need to build the genesis project. Navigate to your project directory and run the genesis build command, specifying the path to your project root directory as an argument. This will build the project according to the configuration defined in the `genesis.yaml` file.

Here are some examples of how to use the build command:
```sh
genesis build /path/to/my/project
```

There are some useful options for the genesis build command.
- Build a Genesis project with a custom developer key path:
```sh
genesis build -i /path/to/my/developer/key /path/to/my/project
```

- Build a Genesis project with the --force option to rebuild if the output already exists:
```sh
genesis build -f /path/to/my/project
```

Look at the `genesis build --help` command for more options.

## Bootstrap

To bootstrap a Genesis installation locally, use the genesis bootstrap command. This command creates and boots a virtual machine with the specified Genesis image.

One of the key options for the bootstrap command is `--launch-mode`, which allows you to specify the launch mode for the application. There are three available modes:

- `element`: This is the default mode, which launches the installation as a single element.
- `core`: This mode launches the installation as a core.
- `custom`: This mode allows you to launch the installation with a custom configuration.

Here are some examples of how to use the `--launch-mode` option:
```sh+
genesis bootstrap -i output/genesis-element.raw
```

Launch the installation in `core` mode:
```sh
genesis bootstrap -i output/genesis-core.raw -m core
```

# Usage

The package provides a command line interface for building genesis projects, managing genesis installations and cover many other useful aspects. To use the command line interface, run the `genesis` command from the command line. For full documentation about CLI commands, run `genesis --help`.

For every genesis project the directory `genesis` should exist in the project root. The project configuration file should be named `genesis.yaml` in this directory. For example my project structure looks like this:

```sh
.
├── my_project
│   └── main.py
├── project_settings.json
├── requirements.txt
├── setup.cfg
├── setup.py
└── README.md
```

The project should be extended as follows:

```sh
.
├── my_project
│   └── main.py
├── genesis
│   └── genesis.yaml
├── README.md
├── project_settings.json
├── requirements.txt
├── setup.cfg
├── setup.py
└── README.md
```

## Genesis configuration file

The `genesis.yaml` file contains the configuration for the genesis project. It should be placed in the `genesis` directory. It consists of several sections such as build, deploy, etc.

Example of the `genesis.yaml` file:

```yaml
# Build section. It describes the build process of the project.
build:
  # Dependencies of the project
  # This section is used to specify build dependencies
  # for the project
  deps:
      # Target path in the image
    - dst: /opt/genesis_core
      # Local path of the build machine
      path:
        src: ../../genesis_core
  
  # This section describes elements of the project.
  # Images, artifacts and manifests for every element. 
  elements:
      # List of images in the element
    - images:
      - name: genesis-core
        format: raw
        
        # OS profile for the image
        profile: ubuntu_24

        # Provisioning script
        script: images/install.sh

        # Override image build parameters, for instance Packer parameters
        override:
          disk_size: "10G"

      manifest: manifests/genesis-core.yaml
      
      # List of artifacts in the element
      artifacts:
        - configs/my-cofig.yaml
        - templates/my-template.yaml
```

## Build project

The `genesis build` command builds the project. The build process is described in the `build` section of the `genesis.yaml` file. The mandatory argument is path to the project root directory.

Build a Genesis project.
```sh
genesis build my_project
```

This will build the Genesis project in the `my_project` directory using the default configuration file will be located in `my_project/genesis/genesis.yaml`.

After build the project output artifacts will be stored in the `output` directory.
For detailed information about the `genesis build` command run `genesis build --help`.

## Manager Genesis installation locally

To bootstrap genesis installation locally, run the `genesis bootstrap` command. The mandatory argument is path to the genesis image. For instance,

```sh
genesis bootstrap output/genesis-core.raw
```

This command will create and boot a virtual machine with the specified genesis image `output/genesis-core.raw`. The default name of the installation is `genesis-core`. For detailed information about the `genesis bootstrap` command run `genesis bootstrap --help`.

To connect to the genesis installation, run the `genesis ssh` command. For instance,
```sh
genesis ssh
```

To list genesis installations, run the `genesis ps` command. For instance,

```sh
genesis ps
```

To delete genesis installation, run the `genesis delete` command. For instance,

```sh
genesis delete genesis-core
```

### Stand specification

For more complicated cases when you need to start an installation with several nodes (that are treated as baremetal nodes) you may use `stand specification`. The stand specification is a YAML file describes the genesis installation. it specifies how many bootstrap nodes, how many baremetal nodes, their characteristics and other parameters. For instance, it may look like this:

[Small stand](data/stands/stand-small.yaml)

Use option `--stand-spec` or `-s` for the `bootstrap` command to specify file with stand description. For instance,

```sh
genesis bootstrap -i output/genesis-core.raw -f -m core -s data/stands/stand-small.yaml
```

## Versions

Semver is used for project versioning. There are three types of versions:
- stable version - format `X.Y.Z`
- release candidate version - format `X.Y.Z-rc+YYYYMMDDHHMMSS.commit_hash[:8]`
- development version - format `X.Y.Z-dev+YYYYMMDDHHMMSS.commit_hash[:8]`

Stable version looks like `1.0.0`, only three digits. Release candidate version looks like `0.0.1-rc+20250224092842.e11604e9`. Development version looks like `0.0.1-dev+20250223180245.fb195339`.

To get project version, run the `genesis get-version` with path to the project root directory as an argument to the command. For instance,

```sh
genesis get-version /path/to/my_project
```

## Backups

The `backup` command is used to backup the current installation. This guide provides a brief overview of the command and its usage, along with several examples to get you started.

The basic syntax of the `backup` command is as follows:

```bash
genesis backup -d /path/to/backup/directory
```

Run the above command to backup the current installation to the specified directory. The command will create a subdirectory for each domain and copy its disks to the specified directory. The backup will repeat every 24 hours by default.

To configure period of backup, run the following command:

```bash
genesis backup -d /path/to/backup/directory -p 1h
```

The above command will backup the current installation to the specified directory every hour.

There is an option to do a backup once and exit:

```bash
genesis backup -d /path/to/backup/directory -oneshot
```

The above command will backup the current installation to the specified directory once and exit.

### Basic Backup

Run backup periodically of all libvirt domains and store it in the current directory:

```bash
genesis backup
```

### Backup Specific Domain

Run backup periodically of a specific libvirt domain and store it in the current directory:

```bash
genesis backup -n domain-name
```

### Exclude Specific Domains

Use `--exclude-name` (or `--no`) to skip specific domains or patterns. `--name` and `--exclude-name/--no` cannot be used together.

For example:

```bash
genesis backup --exclude-name domain-foo --exclude-name domain-bar --exclude-name "domain-stand-*"
```

### Custom Periodic Backup

Run backup periodically of all libvirt domains and store it in the current directory:

```bash
genesis backup -p 1h
```

Available periods are: `1m`, `5m`, `15m`, `30m`, `1h`, `3h`, `6h`, `12h`, `1d`, `3d`, `7d`

### OneShot Backup

Run backup of all libvirt domains and store it in the current directory:

```bash
genesis backup -oneshot
```

This command will backup the current installation to the specified directory once and exit.

### Compressed and encrypted local backups

Local QCOW and ZFS backups keep a directory per VM. Genesis streams each
file through optional compression and then optional encryption. Install the
`gzip` executable for `--compress` or `--compression gzip`, or `zstd` for
`--compression zstd`. Set `GEN_DEV_BACKUP_KEY` and `GEN_DEV_BACKUP_IV` for
encryption and use the same values for recovery.

```text
2026-12-22-03-00-00-123456/
├── backups.yaml
└── vm-01/
    ├── domain.xml.zst.encrypted
    └── root.qcow2.zst.encrypted
```

The plaintext `backups.yaml` lists VM and file names, UTC timestamps, durations,
and original and stored byte counts. ZFS input sizes count the bytes produced
by `zfs send`. Totals exclude the report. Genesis publishes the directory
after every VM succeeds. It cleans up interrupted staging directories marked
by the same host on the next run. Use a dedicated backup directory per host.

To manage completed local QCOW and ZFS backups, use the timestamped directory
name shown by `backup list`.

```bash
genesis backup list
genesis backup get 2026-12-22-03-00-00-123456
genesis backup delete 2026-12-22-03-00-00-123456
```

These commands use `/etc/genesis/backup.yaml` if it exists, or the current
directory otherwise. Set `--config PATH` or `--backup-dir PATH` before the
subcommand to choose another location. The commands also read older
`backups.json` reports. `delete` permanently removes the selected backup
directory.

To restore one image in the same directory, run:

```bash
genesis backup-decrypt --env-file /etc/genesis/backup.env --decompress root.qcow2.zst.encrypted
```

Pass a VM directory to process its encrypted files. The optional env file
must supply both `GEN_DEV_BACKUP_KEY` and `GEN_DEV_BACKUP_IV` as one
`NAME=value` assignment per line. Without it Genesis uses the environment.
The optional `--decompress` flag streams gzip or Zstandard output directly
to the restored file and refuses to overwrite existing files. Omit it to
keep the compressed file. A ZFS `.raw` file contains a `zfs send` stream for
`zfs receive`. Legacy encrypted tar archives restore to a `.tar` file with
`--decompress`. This version reads both legacy CFB and new AES-GCM files.

Local QCOW and ZFS backups with `compression: zstd` default to level 3
and eight compression threads (`-3 -T8`). Set `ZSTD_CLEVEL` or
`ZSTD_NBTHREADS` in the service environment to override either value.

### Recovering interrupted QCOW backups

Both local and S3 QCOW drivers reserve the snapshot name `backup_snap` (or
`snapshot_name` from the driver configuration). A host lock serializes Genesis
backup cycles. Before copying a VM, Genesis checks libvirt snapshot metadata,
commits any active backup overlays to their original disks and verifies the
pivot before removing temporary files and metadata. If the VM is offline with
an attached overlay, or the backing chain cannot be verified, the backup fails
and the overlay is preserved. Inspect the disk chain before retrying.
A failed periodic QCOW cycle skips rotation and retries at the next scheduled time.

### Scheduled ZFS backups

On the libvirt hypervisor, use the [example configuration](data/backups/zfs-local.yaml)
with `genesis backup --config /etc/genesis/backup.yaml`. The `backup` section
accepts `period`, `start`, `rotate`, `compression` (`gzip` or `zstd` for local
drivers), and `encrypt` (boolean). Supply encryption variables through a
systemd `EnvironmentFile` drop-in when running as a service.
Command-line options override the YAML
settings. Set `start` as a quoted `HH:MM:SS` string in the host's local time and
use a period of at least `1d`. For a one-time run, add `--oneshot`.

Use `LocalZFSBackuper` with a dedicated local backup directory or
`S3ZFSBackuper` with the endpoint, credentials, bucket, and a dedicated `host`
prefix. The S3 credentials need upload and object-read permissions for sizes.
S3 rotation also requires permission to list the bucket prefix and delete objects.
Set `rotate` explicitly in the S3 configuration to enable deletion.
On versioned buckets, rotation removes current objects from the listing. Configure
a bucket lifecycle policy separately to expire older versions if needed.

Reserve the configured `snapshot_name` (default `backup`) for Genesis on each
selected zvol. Genesis removes any exact matching snapshot left by an interrupted
run before creating a new one. A lock prevents concurrent Genesis ZFS backups on
the same hypervisor. Snapshots are atomic within each pool. The ZFS drivers
back up zvol disks and save the libvirt XML.
A VM with a different disk source fails validation. ISO devices are skipped.

The S3 driver uploads `backup.json` after all VM objects succeed.

Local and S3 ZFS rotation retain the newest `rotate` runs, including old and
incomplete runs. This means repeated failures can rotate out a successful copy.
Set `rotate: 0` to disable rotation. One-shot runs do not invoke rotation.

To run backups as a system service, install Genesis on the hypervisor and copy
the example configuration and [systemd unit](data/backups/genesis-backup.service):

```bash
sudo install -D -m 600 data/backups/zfs-local.yaml /etc/genesis/backup.yaml
sudo install -m 644 data/backups/genesis-backup.service /etc/systemd/system/genesis-backup.service
sudo systemctl daemon-reload
sudo systemctl enable --now genesis-backup.service
sudo journalctl -u genesis-backup.service -f
```

If Genesis is installed outside `/usr/local/bin`, override the unit's
`ExecStart` with the installed absolute path. Restart the service after
editing `backup.yaml`.

### Install the backup service from a source tarball

Build the archive from the checkout with `tox -e backup-tarball`.
The archive is written to `dist/genesis-backup-<version>.tar.gz`.
Extract it on the libvirt host, enter the extracted directory and run
`sudo python3 install.py --install`. The host needs Python 3.10 or later
with `venv`, access to the Python package index, and `sudo`, `virsh` and
`systemctl`. ZFS pools also require the `zfs` command.

On a fresh install, select a libvirt storage pool. The installer uses the
ZFS driver for `zfs` pools and the QCOW driver for file-based `dir`, `fs`
and `netfs` pools. It asks for the destination, retention count and
compression, with a daily schedule at 03:00. The pool selection sets the
driver. On hosts with mixed disk types, review the domains to back up before
starting the service. The installer keeps an existing
`/etc/genesis/backup.yaml` and asks before enabling and starting the unit.

The installer asks whether to encrypt backups. Enter and confirm the key and
IV using 6–16 printable ASCII characters each. The installer stores them in
`/etc/genesis/backup.env` with mode `0600`. Keep a secure copy for recovery.
Running `--install` again on a managed installation updates the encryption
setting and command wrapper, reusing existing credentials. Restart the
service between backups to apply changes.

The package is installed in `/opt/.venv_genesis`. The installer provides
`genesis-backup`, `genesis-backup-decrypt` and `genesis-backup-list` under
`/usr/local/bin`. For example, run `sudo genesis-backup --oneshot` for an
immediate backup using the service configuration.

From the extracted directory, run `sudo python3 install.py --uninstall`
to stop and remove the service, virtual environment and command symlinks.
Backup files and configuration under `/etc/genesis` are preserved.

### Restore backups

Look at the wiki page [restore backups](https://github.com/infraguys/genesis_devtools/wiki/Backups#restore-backup) for information on how to restore backups.

### Rotation

For the periodic backup, you can set the number of backups to keep(rotation number). The default value is 5. Use the `--rotate` option to set the number of backups to keep:

```bash
genesis backup --rotate 10
```

### Prevent disk overflow

Backups can take a lot of disk space and it can be a reason to crash the whole system if a disk will be full. To prevent such a situation you can set a threshold for disk space that should be free. If during a backup process this threshold will be reached, the backup process will stop. Use the `--min-free-space` option to set the threshold in GB.

```bash
genesis backup --min-free-space 50
``` 
