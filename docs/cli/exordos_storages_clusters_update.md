
# exordos_storages_clusters_update

None

## Usage

```console

 Usage: exordos storages clusters update [OPTIONS] IDENTIFIER

```

## Options

* `identifier` (REQUIRED):
    * Type: text
    * Default: `sentinel.unset`
    * Usage: `identifier`

* `name`:
    * Type: text
    * Default: `none`
    * Usage: `--name`

* `description`:
    * Type: text
    * Default: `none`
    * Usage: `--description`

* `nodes`:
    * Type: integer range
    * Default: `sentinel.unset`
    * Usage: `--nodes`

  Increase the managed OST VM count

* `size`:
    * Type: integer range
    * Default: `sentinel.unset`
    * Usage: `--size`

  Grow each OST data disk to this size in GiB

* `cpu`:
    * Type: integer range
    * Default: `sentinel.unset`
    * Usage: `--cpu`

  vCPUs per OST VM

* `ram`:
    * Type: integer range
    * Default: `sentinel.unset`
    * Usage: `--ram`

  RAM per OST VM in MiB

* `output`:
    * Type: choice
    * Default: `table`
    * Usage: `--output
-o`

  Output format; JSON prints one resource object (an array for bulk creation).

* `help`:
    * Type: boolean
    * Default: `false`
    * Usage: `--help`

  Show this message and exit.

## CLI Help

```console

 Usage: exordos storages clusters update [OPTIONS] IDENTIFIER

```
