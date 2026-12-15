
# exordos_storages_nodes_update

To change the advertised endpoint, remove the empty node and register it again.

## Usage

```console

 Usage: exordos storages nodes update [OPTIONS] IDENTIFIER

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

* `bind_address`:
    * Type: text
    * Default: `none`
    * Usage: `--bind`

* `failure_domain_path`:
    * Type: text
    * Default: `none`
    * Usage: `--failure-domain-path`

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

 Usage: exordos storages nodes update [OPTIONS] IDENTIFIER

```
