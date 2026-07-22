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

import fnmatch
import os
import pathlib
import subprocess
import tempfile
import time
import typing as tp
import uuid as sys_uuid

from bazooka import exceptions as bazooka_exc
from packaging import version as packaging_version
from rich import prompt
from rich import text
import rich_click as click

from exordos import utils
from exordos.clients import base_client
from exordos.cmd import base
from exordos.common import compute
from exordos.common import ssh
from exordos.common import table as common_table
from exordos.common import version as version_lib
import exordos.constants as c
from exordos.repo import utils as repo_utils

show_resource = common_table.show_resource

if tp.TYPE_CHECKING:
    from exordos.clients import base as clients_base

    CollectionBaseClient = clients_base.CollectionBaseClient


ENTITY = "element"
ENTITY_COLLECTION = c.ELEMENT_COLLECTION
DEFAULT_UPLOAD_REPO_NAME = "exordos-upload-repo"
DEFAULT_PRIORITY = 4096
DEFAULT_TIMEOUT = 600.0
# Fields the element selection helpers need, keeps the embedded manifest out
# of the response.
SELECTION_FIELDS = (
    "uuid",
    "name",
    "version",
    "repository",
    "status",
    "installation_state",
)
FIELDS_MAP = {
    "UUID": "uuid",
    "Name": "name",
    "Version": "version",
    "Manifest": lambda x: (x.get("manifest") or "").split("/")[-1],
    "Status": "status",
}


def _sort_elements_by_name(entities: list[dict], kwargs: dict) -> list[dict]:
    return sorted(entities, key=lambda element: element.get("name", ""))


ee_group = base.create_entity_group(
    ENTITY,
    ENTITY_COLLECTION,
    FIELDS_MAP,
    "ee",
    add_show_command=False,
    add_delete_command=False,
    post_fetch_handler=_sort_elements_by_name,
)


@click.command("show", help="Show element general information")
@click.argument("name")
@click.option(
    "--output",
    "-o",
    default=c.DEFAULT_TABLE_FORMAT,
    type=click.Choice(c.TABLE_FORMATS, case_sensitive=False),
    help="Output format; JSON prints one resource object.",
)
@click.pass_context
def show_cmd(ctx: click.Context, name: str, output: str) -> None:
    """Show element general information"""
    client = base_client.get_user_api_client(ctx.obj.auth_data)
    data = base_client.get_entity(client, ENTITY_COLLECTION, name)
    show_resource(data, output)
    if output.lower() == "json":
        return

    resources = base_client.list_entities(
        client, f"{c.ELEMENT_COLLECTION}{data['uuid']}/resources/"
    )
    table = common_table.get_table("UUID", "Name", "Kind", "Full hash", "Status")
    for resource in resources:
        table.add_row(
            resource["uuid"],
            resource["name"],
            resource["kind"],
            resource["full_hash"],
            resource["status"],
        )
    common_table.print_table(table, msg="Resources:")

    imports = base_client.list_entities(
        client, f"{c.ELEMENT_COLLECTION}{data['uuid']}/imports/"
    )
    table = common_table.get_table("UUID", "Name", "Kind", "Link")
    for resource in imports:
        table.add_row(
            resource["uuid"],
            resource["name"],
            resource["kind"],
            resource["link"],
        )
    common_table.print_table(table, msg="Imports:")

    exports = base_client.list_entities(
        client, f"{c.ELEMENT_COLLECTION}{data['uuid']}/exports/"
    )
    table = common_table.get_table("UUID", "Name", "Kind", "Link")
    for resource in exports:
        table.add_row(
            resource["uuid"],
            resource["name"],
            resource["kind"],
            resource["link"],
        )
    common_table.print_table(table, msg="Exports:")


@ee_group.command("manifest", help="Print the raw element manifest as YAML")
@click.argument("uuid_name")
@click.pass_context
def manifest_cmd(ctx: click.Context, uuid_name: str) -> None:
    client = base_client.get_user_api_client(ctx.obj.auth_data)
    element = base_client.get_entity(client, c.ELEMENT_COLLECTION, uuid_name)
    manifest_ref = element.get("manifest", "")
    if not manifest_ref:
        raise click.ClickException(
            f"Element {element['name']} has no manifest reference"
        )
    manifest_uuid = manifest_ref.rstrip("/").split("/")[-1]
    repo_element = base_client.get_entity(
        client, c.REPOSITORY_ELEMENT_COLLECTION, manifest_uuid
    )
    utils.dump_yaml(repo_element["manifest"], click.get_text_stream("stdout"))


@ee_group.command("ips", help="Show element ips")
@click.argument("name")
@click.pass_context
def show_element_ips(ctx: click.Context, name: str) -> None:
    client = base_client.get_user_api_client(ctx.obj.auth_data)

    data = base_client.get_entity(client, ENTITY_COLLECTION, name)

    resources = base_client.list_entities(
        client,
        f"{c.ELEMENT_COLLECTION}{data['uuid']}/resources/",
        kind="em_core_compute_nodes",
    )
    if len(resources) == 0:
        raise click.ClickException(f"No nodes found for element {name}")
    elif len(resources) > 1:
        for resource in resources:
            node = client.get(c.NODE_COLLECTION, uuid=resource["uuid"])
            click.echo(
                f"Name: {node['name']}, IP: {node['default_network'].get('ipv4', None)}"
            )
    else:
        node = client.get(c.NODE_COLLECTION, uuid=resources[0]["uuid"])
        click.echo(node["default_network"].get("ipv4", None))


def _get_repo_uuid(element: dict[str, tp.Any]) -> str | None:
    """Extract the repository UUID from an element repository reference.

    Args:
        element: Element dictionary containing a repository reference.

    Returns:
        Repository UUID, or None if the reference is missing or malformed.
    """
    repository_ref = element.get("repository")
    if not repository_ref:
        return None

    try:
        repo_uuid = repository_ref.rstrip("/").split("/")[-1]
        if utils.is_valid_uuid(repo_uuid):
            return repo_uuid
    except Exception:
        pass

    return None


def _parse_element_version(
    element: dict[str, tp.Any], installed: bool = False
) -> packaging_version.Version:
    try:
        return packaging_version.parse(element["version"])
    except packaging_version.InvalidVersion as exc:
        kind = "installed" if installed else "repository"
        raise click.ClickException(
            f"Invalid version {element['version']!r} for {kind} element "
            f"'{element['name']}' (UUID: {element.get('uuid') or 'unknown'}, "
            f"repository: {element.get('repository') or 'unknown'})"
        ) from exc


def _get_sort_key(
    element: dict[str, tp.Any], repo_priorities: dict[str, int]
) -> tuple[int, packaging_version.Version]:
    """Get sort key for element: (repository_priority, version).

    Repository priority comes first, so an element served by a higher priority
    repository always wins; the version only breaks ties between repositories
    sharing the same priority.

    Args:
        element: Element dictionary containing version and repository reference.
        repo_priorities: Dictionary mapping repository UUID to priority value.

    Returns:
        Tuple of (repository_priority, version) for sorting.
        Higher values indicate higher priority.
    """
    repo_uuid = _get_repo_uuid(element)
    repo_priority = repo_priorities.get(repo_uuid, 0) if repo_uuid else 0

    return (repo_priority, _parse_element_version(element))


def _select_element_by_name(
    client: "CollectionBaseClient",
    name: str,
    version_filter: str | None,
    exclude_uuid: str | None = None,
    newer_than: str | None = None,
    auto_select: bool = False,
    dev: bool = False,
) -> dict[str, tp.Any] | None:
    """Select the best element by name, sorting by (repository_priority, version).

    Collects the element from every repository and filters out development
    versions unless version_filter or dev is specified. When the remaining candidates
    carry more than one version and come from more than one repository, the
    user is asked which version to take; otherwise the candidate from the
    highest priority repository is returned, which for a single repository is
    its latest version.

    Args:
        client: API client for making requests.
        name: Element name to search for.
        version_filter: Optional version string to filter by.
            If None, the release channel is selected by dev.
        exclude_uuid: Optional element UUID to drop from the candidates.
        newer_than: Optional version, keeps only strictly newer candidates.
        auto_select: Take the best candidate instead of asking the user.
        dev: Consider only development/prerelease versions.

    Returns:
        Dictionary representing the selected element, or None if newer_than
        filtered out every candidate.

    Raises:
        click.ClickException: If no elements found or no stable versions available.
        click.Abort: If the user cancels the version selection.
    """
    elements = base_client.list_entities(
        client,
        base_client.add_fields_to_url(
            c.REPOSITORY_ELEMENT_COLLECTION, SELECTION_FIELDS
        ),
        name=name,
    )

    if exclude_uuid:
        elements = [e for e in elements if e["uuid"] != exclude_uuid]

    if not elements:
        if newer_than is not None:
            return None
        raise click.ClickException(f"No elements found with name '{name}'")

    # Filter by release channel unless a version is explicitly provided.
    if version_filter is None:
        elements = [
            e for e in elements if version_lib.is_stable_version(e["version"]) != dev
        ]

    if not elements and dev:
        raise click.ClickException(
            f"No development versions found for element '{name}'"
        )

    if not elements:
        if newer_than is not None:
            return None
        raise click.ClickException(
            f"No stable versions found for element '{name}'. "
            "Use --version to install a development version."
        )

    # Filter by version if specified
    if version_filter:
        elements = [e for e in elements if e["version"] == version_filter]
        if not elements:
            raise click.ClickException(
                f"No elements found with name '{name}' and version '{version_filter}'"
            )

    if newer_than is not None:
        installed = _parse_element_version(
            {"name": name, "version": newer_than, "uuid": exclude_uuid},
            installed=True,
        )
        elements = [e for e in elements if _parse_element_version(e) > installed]
        if not elements:
            return None

    # Every candidate comes from the same repository: there is no repository
    # priority to weigh against the version, so take the latest one.
    single_repo = len({_get_repo_uuid(e) for e in elements}) == 1

    # Repository priorities and names only matter when candidates span several
    # repositories, so the extra request is skipped for the common single
    # repository case.
    repo_priorities: dict[str, int] = {}
    repo_names: dict[str, str] = {}
    if not single_repo:
        try:
            repositories = base_client.list_entities(client, c.REPOSITORY_COLLECTION)
            for repo in repositories:
                repo_priorities[repo["uuid"]] = repo.get("priority", 0)
                repo_names[repo["uuid"]] = repo.get("name", repo["uuid"])
        except Exception:
            pass

    # Sort by (repository_priority, version) - higher is better
    elements.sort(key=lambda e: _get_sort_key(e, repo_priorities), reverse=True)

    # Keep one candidate per version: the first occurrence comes from the
    # highest priority repository offering that version.
    by_version: dict[str, dict[str, tp.Any]] = {}
    for element in elements:
        by_version.setdefault(element["version"], element)

    if auto_select or single_repo or len(by_version) == 1:
        return elements[0]

    import questionary

    candidates = sorted(
        by_version.values(),
        key=_parse_element_version,
        reverse=True,
    )
    choices = [
        questionary.Choice(
            f"{e['version']} "
            f"(repo: {repo_names.get(_get_repo_uuid(e) or '', 'unknown')})",
            value=e,
        )
        for e in candidates
    ]
    selected = questionary.select(
        f"Several versions of element '{name}' are available, select one",
        choices=choices,
    ).ask()
    if selected is None:
        raise click.Abort()

    return selected


def _select_current_element_by_name(
    client: "CollectionBaseClient", name: str
) -> dict[str, tp.Any]:
    """Select current installed element by name.

    The canonical signal that an element is the "current" one is
    ``installation_state == "INSTALLED"``. This is what the server uses to
    decide whether ``uninstall``/``upgrade`` are allowed, so selecting by it
    keeps the CLI in sync with the server even during an in-flight update,
    where the freshly-installed element is ``INSTALLED`` but its ``status`` is
    still ``NEW``/``IN_PROGRESS`` and the stale element being replaced is
    ``UNINSTALLED`` but still ``ACTIVE``.

    Falls back to ``status in (ACTIVE, IN_PROGRESS)`` when no element reports
    ``installation_state`` (e.g. an older server that does not expose the
    field), preserving the previous behavior.

    Args:
        client: API client for making requests.
        name: Element name to search for.

    Returns:
        Dictionary representing the current element.

    Raises:
        click.ClickException: If no installed element is found, or if several
            elements are installed at once (ambiguous, user must give a UUID).
    """
    elements = base_client.list_entities(
        client,
        base_client.add_fields_to_url(
            c.REPOSITORY_ELEMENT_COLLECTION, SELECTION_FIELDS
        ),
        name=name,
    )

    installed = [e for e in elements if e.get("installation_state") == "INSTALLED"]
    if len(installed) > 1:
        raise click.ClickException(
            f"Multiple installed elements found with name '{name}'. "
            "Please specify the UUID of the element to update."
        )
    if installed:
        return installed[0]

    # Fallback for servers that do not expose installation_state: pick by
    # status, matching the historical behavior.
    active_elements = [
        e for e in elements if e.get("status") in ("ACTIVE", "IN_PROGRESS")
    ]

    if not active_elements:
        raise click.ClickException(
            f"No installed element found with name '{name}'. "
            "Use install command to install the element first."
        )

    if len(active_elements) > 1:
        raise click.ClickException(
            f"Multiple installed elements found with name '{name}'. "
            "Please specify the UUID of the element to update."
        )

    return active_elements[0]


def _expand_element_targets(
    client: "CollectionBaseClient", targets: list[str], installed_only: bool = False
) -> list[tuple[str, bool]]:
    """Return targets with a flag forcing expanded matches to resolve by name."""
    names = None
    expanded = []
    for target in targets:
        if os.path.isfile(target) or not any(char in target for char in "*?["):
            matches = [target]
            name_only = False
        else:
            if names is None:
                elements = base_client.list_entities(
                    client,
                    base_client.add_fields_to_url(
                        c.REPOSITORY_ELEMENT_COLLECTION,
                        ("name", "installation_state", "status")
                        if installed_only
                        else ("name",),
                    ),
                )
                names = sorted(
                    {
                        e["name"]
                        for e in elements
                        if not installed_only
                        or e.get("installation_state") == "INSTALLED"
                        or (
                            e.get("installation_state") is None
                            and e.get("status") in ("ACTIVE", "IN_PROGRESS")
                        )
                    }
                )
            matches = (
                [target]
                if target in names
                else [name for name in names if fnmatch.fnmatchcase(name, target)]
            )
            name_only = True
            if not matches:
                raise click.ClickException(f"No elements match pattern '{target}'")
        for match in matches:
            if not any(value == match for value, _ in expanded):
                expanded.append((match, name_only))
    return expanded


@click.command(
    "install",
    help="Install elements by UUID, name, name glob, or manifest path.\n\n"
    "Name globs support *, ?, and [abc] and match case-sensitively. "
    "Quote patterns to prevent shell expansion: "
    "exordos ee install 'ecosystem_ui_*'. "
    "Each matching name is installed once, using the usual version selection. "
    "An unmatched pattern is an error.",
)
@click.option(
    "--dev",
    is_flag=True,
    help="Install the latest development/prerelease version",
)
@click.option(
    "-v",
    "--version",
    type=str,
    required=False,
    help="Version to use for all elements specified by name",
)
@click.option(
    "-p",
    "--project-id",
    type=click.UUID,
    default=sys_uuid.UUID(int=0),
    help="Project UUID, required only if the upload repository doesn't exist yet",
)
@click.option(
    "--timeout",
    type=float,
    default=DEFAULT_TIMEOUT,
    show_default=True,
    help="Seconds to wait for repository upload and element sync to complete",
)
@click.option(
    "--add-tag",
    "add_tags",
    multiple=True,
    help="Add a tag while installing. Repeat for each tag; existing tags are kept.",
)
@click.argument("uuid_or_name_or_path", nargs=-1)
@click.pass_context
def install_cmd(
    ctx: click.Context,
    dev: bool,
    version: str | None,
    project_id: sys_uuid.UUID,
    timeout: float,
    uuid_or_name_or_path: tuple[str, ...],
    add_tags: tuple[str, ...] = (),
) -> None:
    """Install elements from repository API by UUID, name, or manifest path."""
    if dev and version is not None:
        raise click.UsageError("--dev and --version cannot be used together")
    if dev and any(os.path.isfile(target) for target in uuid_or_name_or_path):
        raise click.UsageError("--dev cannot be used with manifest paths")

    client = base_client.get_user_api_client(ctx.obj.auth_data)

    install_options = {"add_tags": list(add_tags)} if add_tags else {}
    targets = list(uuid_or_name_or_path)
    if not targets:
        import questionary

        all_elements = base_client.list_entities(
            client,
            base_client.add_fields_to_url(c.REPOSITORY_ELEMENT_COLLECTION, ("name",)),
        )
        element_names = sorted(set(e["name"] for e in all_elements))
        selected = questionary.select(
            "Select element to install",
            choices=element_names,
        ).ask()
        if not selected:
            click.echo("No element selected, aborting")
            return
        targets = [selected]

    for target, name_only in _expand_element_targets(client, targets):
        if not name_only and os.path.isfile(target):
            manifest_path = pathlib.Path(target)
            manifest_data = utils.load_yaml(str(manifest_path))
            name = manifest_data.get("name")
            e_version = manifest_data.get("version")

            if base_client.list_entities(client, c.ELEMENT_COLLECTION, name=name):
                click.echo(
                    f"Element {name} is already installed, skipping. "
                    "Use update to change its version."
                )
                continue

            driver_spec = {"kind": "database"}
            repository = repo_utils.ensure_repository(
                client,
                DEFAULT_UPLOAD_REPO_NAME,
                driver_spec,
                project_id,
                DEFAULT_PRIORITY,
                sync_mode="copy",
            )

            repo_utils.do_upload(
                client, DEFAULT_UPLOAD_REPO_NAME, manifest_path, timeout
            )

            click.echo(f"Waiting for {name} ({e_version}) to become AVAILABLE...")
            repo_element = repo_utils.wait_for_repo_element(
                client, repository["uuid"], name, e_version, "AVAILABLE", timeout
            )

            repo_utils.install_element(client, repo_element["uuid"], **install_options)

            installed_name = f"{name} ({e_version})"
            click.echo(
                f"Element {click.style(installed_name, fg='green')} was installed successfully"
            )
            continue

        if not name_only and utils.is_valid_uuid(target):
            element = client.get(c.REPOSITORY_ELEMENT_COLLECTION, uuid=target)
        else:
            element = _select_element_by_name(client, target, version, dev=dev)

        element_uuid = element["uuid"]
        try:
            repo_utils.install_element(client, element_uuid, **install_options)
        except bazooka_exc.BadRequestError as exc:
            if (
                "Element with the same name is already installed"
                not in exc.cause.response.text
            ):
                raise
            click.echo(
                f"Element {element['name']} is already installed, skipping. "
                "Use update to change its version."
            )
            continue

        installed_name = f"{element['name']} ({element['version']})"
        click.echo(
            f"Element {click.style(installed_name, fg='green')} was installed successfully"
        )


def _update_element_from_manifest(
    client: "CollectionBaseClient",
    manifest_path: pathlib.Path,
    y: bool,
    project_id: sys_uuid.UUID,
    timeout: float,
    add_tags: tuple[str, ...] = (),
) -> None:
    """Update a single element from a local manifest file."""
    import questionary

    manifest_data = utils.load_yaml(str(manifest_path))
    name = manifest_data.get("name")
    e_version = manifest_data.get("version")

    current_element = _select_current_element_by_name(client, name)

    if not (
        y
        or questionary.confirm(
            f"Update {current_element['name']} "
            f"({current_element['version']} -> {e_version})?"
        ).ask()
    ):
        return

    driver_spec = {"kind": "database"}
    repository = repo_utils.ensure_repository(
        client,
        DEFAULT_UPLOAD_REPO_NAME,
        driver_spec,
        project_id,
        DEFAULT_PRIORITY,
        sync_mode="copy",
    )

    repo_utils.do_upload(client, DEFAULT_UPLOAD_REPO_NAME, manifest_path, timeout)

    click.echo(f"Waiting for {name} ({e_version}) to become AVAILABLE...")
    target_element = repo_utils.wait_for_repo_element(
        client, repository["uuid"], name, e_version, "AVAILABLE", timeout
    )

    base_client.action_entity(
        client,
        c.REPOSITORY_ELEMENT_COLLECTION,
        "upgrade",
        current_element["uuid"],
        target=target_element["uuid"],
        **({"add_tags": list(add_tags)} if add_tags else {}),
    )

    installed_name = (
        f"{current_element['name']} ({current_element['version']} -> {e_version})"
    )
    click.echo(
        f"Element {click.style(installed_name, fg='green')} was updated successfully"
    )


def _update_element_by_uuid_or_name(
    client: "CollectionBaseClient",
    uuid_or_name: str,
    version: str | None,
    y: bool,
    name_only: bool = False,
    dev: bool = False,
    add_tags: tuple[str, ...] = (),
) -> None:
    """Update a single element selected by UUID or name."""
    import questionary

    if not name_only and utils.is_valid_uuid(uuid_or_name):
        current_element = client.get(c.REPOSITORY_ELEMENT_COLLECTION, uuid=uuid_or_name)
    else:
        current_element = _select_current_element_by_name(client, uuid_or_name)

    # Without an explicit --version only strictly newer candidates are
    # considered, so an update is never turned into a downgrade.
    target_element = _select_element_by_name(
        client,
        current_element["name"],
        version,
        exclude_uuid=current_element["uuid"],
        newer_than=None if version else current_element["version"],
        auto_select=y,
        dev=dev,
    )

    if target_element is None:
        click.echo(
            f"Element {current_element['name']} ({current_element['version']}) "
            "is already up to date"
        )
        return

    if not (
        y
        or questionary.confirm(
            f"Update {current_element['name']} "
            f"({current_element['version']} -> {target_element['version']})?"
        ).ask()
    ):
        return

    base_client.action_entity(
        client,
        c.REPOSITORY_ELEMENT_COLLECTION,
        "upgrade",
        current_element["uuid"],
        target=target_element["uuid"],
        **({"add_tags": list(add_tags)} if add_tags else {}),
    )

    installed_name = (
        f"{current_element['name']} ({current_element['version']}"
        f" -> {target_element['version']})"
    )
    click.echo(
        f"Element {click.style(installed_name, fg='green')} was updated successfully"
    )


@click.command(
    "update",
    help="Update elements by UUID, name, name glob, or manifest path.\n\n"
    "Name globs support *, ?, and [abc] and match case-sensitively. "
    "Quote patterns to prevent shell expansion: "
    "exordos ee update 'ecosystem_ui_*'. "
    "Globs select installed elements only; each matching name is updated once. "
    "An unmatched pattern is an error. "
    "With --tag or --clear-tags, only installed element tags are changed; "
    "the element version is not updated.",
)
@click.option(
    "--dev",
    is_flag=True,
    help="Update to the latest development/prerelease version",
)
@click.option(
    "-v",
    "--version",
    type=str,
    required=False,
    help="version of the element",
)
@click.option(
    "--yes", "-y", "y", help="Automatically answer yes for all questions", is_flag=True
)
@click.option(
    "-p",
    "--project-id",
    type=click.UUID,
    default=sys_uuid.UUID(int=0),
    help="Project UUID, required only if the upload repository doesn't exist yet",
)
@click.option(
    "--timeout",
    type=float,
    default=DEFAULT_TIMEOUT,
    show_default=True,
    help="Seconds to wait for repository upload and element sync to complete",
)
@click.option(
    "--add-tag",
    "add_tags",
    multiple=True,
    help="Add a tag while upgrading. Repeat for each tag; existing tags are kept.",
)
@click.argument("uuid_or_name_or_path", nargs=-1)
@click.pass_context
@base.tag_options(update=True)
def update_cmd(
    ctx: click.Context,
    dev: bool,
    version: str | None,
    y: bool,
    project_id: sys_uuid.UUID,
    timeout: float,
    uuid_or_name_or_path: tuple[str, ...],
    tags: tuple[str, ...] = (),
    clear_tags: bool = False,
    add_tags: tuple[str, ...] = (),
) -> None:
    """Update elements from repository API by UUID, name, or manifest path"""
    import questionary

    tag_data = base.tags_payload(tags, clear_tags)
    if tag_data:
        if add_tags:
            raise click.UsageError(
                "--add-tag cannot be combined with --tag or --clear-tags"
            )
        if dev or version is not None:
            raise click.UsageError(
                "Tag updates cannot be combined with --dev or --version"
            )
        if not uuid_or_name_or_path:
            raise click.UsageError("Specify an installed element UUID, name, or glob")
        if any(os.path.isfile(target) for target in uuid_or_name_or_path):
            raise click.UsageError("Tag updates cannot be used with manifest paths")
        client = base_client.get_user_api_client(ctx.obj.auth_data)
        for target, _ in _expand_element_targets(
            client, list(uuid_or_name_or_path), installed_only=True
        ):
            entity = base_client.update_entity(
                client, ENTITY_COLLECTION, target, tag_data
            )
            show_resource(entity)
        return

    if dev and version is not None:
        raise click.UsageError("--dev and --version cannot be used together")
    if dev and any(os.path.isfile(target) for target in uuid_or_name_or_path):
        raise click.UsageError("--dev cannot be used with manifest paths")

    client = base_client.get_user_api_client(ctx.obj.auth_data)

    targets = list(uuid_or_name_or_path)
    if not targets:
        all_elements = base_client.list_entities(
            client,
            base_client.add_fields_to_url(c.REPOSITORY_ELEMENT_COLLECTION, ("name",)),
        )
        element_names = sorted(set(e["name"] for e in all_elements))
        targets = questionary.checkbox(
            "Select elements to update",
            choices=element_names,
        ).ask()
        if not targets:
            click.echo("No element selected, aborting")
            return

    for target, name_only in _expand_element_targets(
        client, targets, installed_only=True
    ):
        if not name_only and os.path.isfile(target):
            _update_element_from_manifest(
                client,
                pathlib.Path(target),
                y,
                project_id,
                timeout,
                **({"add_tags": add_tags} if add_tags else {}),
            )
        else:
            _update_element_by_uuid_or_name(
                client,
                target,
                version,
                y,
                name_only=name_only,
                dev=dev,
                **({"add_tags": add_tags} if add_tags else {}),
            )


@click.command("uninstall", help="Uninstall elements by UUID or name")
@click.argument("uuid_or_name", type=str, nargs=-1, required=True)
@click.option(
    "--yes", "-y", "y", help="Automatically answer yes for all questions", is_flag=True
)
@click.pass_context
def uninstall_cmd(ctx: click.Context, uuid_or_name: tuple[str, ...], y: bool) -> None:
    """Uninstall elements by UUID or name"""
    import questionary

    client = base_client.get_user_api_client(ctx.obj.auth_data)

    for element_ref in uuid_or_name:
        if not (y or questionary.confirm(f"Delete {ENTITY} {element_ref}?").ask()):
            continue

        if utils.is_valid_uuid(element_ref):
            element = client.get(c.REPOSITORY_ELEMENT_COLLECTION, uuid=element_ref)
            element_uuid = element["uuid"]
        else:
            element = _select_current_element_by_name(client, element_ref)
            element_uuid = element["uuid"]

        base_client.action_entity(
            client, c.REPOSITORY_ELEMENT_COLLECTION, "uninstall", element_uuid
        )

        click.echo(
            f"Element {click.style(element['name'], fg='green')} was uninstalled successfully"
        )


def edit_data(data: str, editor: str = "nano") -> tp.Tuple[str, dict]:
    tf_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".yaml", mode="a+", delete=False) as tf:
            tf.write(data)
            tf.flush()
            tf_path = tf.name
            subprocess.call([editor, tf_path])
            tf.seek(0)
            new_data = tf.read()
    finally:
        if tf_path and os.path.exists(tf_path):
            os.remove(tf_path)
    json_data = utils.load_yaml(new_data)
    return new_data, json_data


@ee_group.command(help="Edit manifest", context_settings={"show_default": True})
@click.argument("uuid_name")
@click.option(
    "-e",
    "--editor",
    default="nano",
    type=click.Choice(["nano", "vim"], case_sensitive=False),
    help="Editor (nano or vim)",
)
@click.pass_context
def edit(ctx: click.Context, uuid_name: str, editor: str) -> None:
    client = base_client.get_user_api_client(ctx.obj.auth_data)
    element = base_client.get_entity(client, c.ELEMENT_COLLECTION, uuid_name)
    manifest_ref = element.get("manifest", "")
    if not manifest_ref:
        raise click.ClickException(
            f"Element {element['name']} has no manifest reference"
        )
    manifest_uuid = manifest_ref.rstrip("/").split("/")[-1]
    repo_element = base_client.get_entity(
        client, c.REPOSITORY_ELEMENT_COLLECTION, manifest_uuid
    )
    manifest = repo_element.get("manifest", {})
    tf_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".yaml", mode="a+", delete=False) as tf:
            utils.dump_yaml(manifest, tf)
            tf.flush()
            tf_path = tf.name
            subprocess.call([editor, tf_path])
            tf.seek(0)
            updated_manifest = utils.load_yaml(tf_path)
        base_client.action_entity(
            client,
            c.REPOSITORY_ELEMENT_COLLECTION,
            "edit",
            repo_element["uuid"],
            manifest=updated_manifest,
        )
    finally:
        if tf_path and os.path.exists(tf_path):
            os.remove(tf_path)
    click.echo(
        f"Element {click.style(element['name'], fg='green')} was successfully edited"
    )


@ee_group.command(
    "define", help="Add resource to manifest", context_settings={"show_default": True}
)
@click.argument("uuid_name")
@click.option(
    "-e",
    "--editor",
    default="nano",
    type=click.Choice(["nano", "vim"], case_sensitive=False),
    help="Editor (nano or vim)",
)
@click.option(
    "--resource-type",
    type=str,
    required=False,
    help="Type of resource to define",
)
@click.option(
    "--resource-name",
    type=str,
    required=False,
    help="Name of resource to define",
)
@click.pass_context
def define(
    ctx: click.Context,
    uuid_name: str,
    editor: str,
    resource_type: str,
    resource_name: str,
) -> None:
    # Get Openapi schema
    import questionary

    client = base_client.get_user_api_client(ctx.obj.auth_data)
    schema = client.filter(f"{c.MANIFEST_COLLECTION}schema/")

    # Get resource schema
    resources = schema["properties"]["resources"]["properties"]
    if not resource_type:
        resource_type = questionary.select(
            "Select resource to define",
            choices=resources.keys(),
        ).ask()
    if not resource_type:
        click.echo("No resource type selected, aborting")
        return
    if resource_type not in resources:
        click.echo(f"Resource type {resource_type} not found")
        return
    resource_ref = resources[resource_type]["additionalProperties"]["$ref"].split("/")[
        -1
    ]
    resource = schema["components"]["schemas"][resource_ref]
    resource_def = resource["properties"]
    resource_json = {
        k: v.get("example", "")
        for k, v in resource_def.items()
        if not v.get("readOnly", False)
    }
    element = base_client.get_entity(client, c.ELEMENT_COLLECTION, uuid_name)
    manifest_ref = element.get("manifest", "")
    if not manifest_ref:
        raise click.ClickException(
            f"Element {element['name']} has no manifest reference"
        )
    manifest_uuid = manifest_ref.rstrip("/").split("/")[-1]
    repo_element = base_client.get_entity(
        client, c.REPOSITORY_ELEMENT_COLLECTION, manifest_uuid
    )
    manifest = repo_element.get("manifest", {})
    if "resources" not in manifest:
        manifest["resources"] = {}
    if resource_type not in manifest["resources"]:
        manifest["resources"][resource_type] = {}
    if not resource_name:
        default_resource_name = f"{manifest.get('name', element['name'])}_{resource_ref.split('_')[0].lower()}"
        resource_name = questionary.text(
            "Enter resource name", default=default_resource_name
        ).ask()
    if not resource_name:
        click.echo("No resource name selected, aborting")
        return
    if resource_name in manifest["resources"][resource_type]:
        click.echo(f"Resource {resource_name} with type {resource_type} already exists")
        return
    if "name" in resource_json.keys():
        resource_json["name"] = resource_name
    if "description" in resource_json.keys():
        resource_json["description"] = ""
    manifest["resources"][resource_type][resource_name] = resource_json

    # Edit manifest
    tf_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".yaml", mode="a+", delete=False) as tf:
            utils.dump_yaml(manifest, tf)
            tf.flush()
            tf.seek(0)

            line_num = 0
            for number, line in enumerate(tf, 1):
                line_num = number
                if resource_name in line:
                    break

            tf_path = tf.name
            subprocess.call([editor, f"+{line_num}", tf_path])
            tf.seek(0)
            updated_manifest = utils.load_yaml(tf_path)
        base_client.action_entity(
            client,
            c.REPOSITORY_ELEMENT_COLLECTION,
            "edit",
            repo_element["uuid"],
            manifest=updated_manifest,
        )
    finally:
        if tf_path and os.path.exists(tf_path):
            os.remove(tf_path)

    click.echo(
        f"Element {click.style(element['name'], fg='green')} was successfully edited"
    )


@ee_group.command("clear", help="Uninstall all elements, except base")
@click.option(
    "--y", "-y", help="Automatically answer yes for all questions", is_flag=True
)
@click.option(
    "--timeout",
    type=float,
    default=600.0,
    show_default=True,
    help="Seconds to wait for elements to be uninstalled",
)
@click.pass_context
def clear(ctx: click.Context, y: bool, timeout: float) -> bool:
    client = base_client.get_user_api_client(ctx.obj.auth_data)

    if not (y or click.confirm("Do you want to uninstall all non-base elements?")):
        return False

    def get_installed_elements():
        repo_elements = base_client.list_entities(
            client, c.REPOSITORY_ELEMENT_COLLECTION
        )
        return [
            e
            for e in repo_elements
            if e.get("status") in ("IN_PROGRESS", "ACTIVE")
            and e.get("name") not in c.BASE_ELEMENTS
        ]

    installed = get_installed_elements()
    uninstalling: set[str] = set()
    last_errors: dict[str, str] = {}
    deadline = time.monotonic() + timeout
    reported_count = len(installed)

    def remaining() -> str:
        return ", ".join(
            f"{e['name']} ({last_errors[e['uuid']]})"
            if e["uuid"] in last_errors
            else e["name"]
            for e in installed
        )

    # Uninstall is asynchronous, so wait until elements are gone
    while installed:
        if time.monotonic() > deadline:
            raise click.ClickException(
                f"Failed to uninstall all elements in {timeout}s. "
                f"Remaining: {remaining()}"
            )

        if len(installed) != reported_count:
            reported_count = len(installed)
            click.echo(f"Waiting for {reported_count} element(s) to be uninstalled")

        for element in installed:
            # Uninstall was already requested, e.g. by an interrupted run,
            # and core keeps the status ACTIVE until it completes
            if element.get("installation_state") == "UNINSTALLED":
                uninstalling.add(element["uuid"])
            if element["uuid"] in uninstalling:
                continue
            try:
                base_client.action_entity(
                    client,
                    c.REPOSITORY_ELEMENT_COLLECTION,
                    "uninstall",
                    element["uuid"],
                )
            except Exception as e:
                # Dependent elements must go first, retry on the next round
                if last_errors.get(element["uuid"]) != str(e):
                    click.echo(
                        f"  Uninstall of {element['name']} rejected, will retry: {e}"
                    )
                last_errors[element["uuid"]] = str(e)
                continue
            last_errors.pop(element["uuid"], None)
            uninstalling.add(element["uuid"])
            uninstalled_name = f"{element['name']} ({element['version']})"
            click.echo(
                f"  Uninstalling element {click.style(uninstalled_name, fg='green')}"
            )

        # Nothing is being uninstalled and every call was rejected,
        # so waiting will not change the result
        if not any(
            e["uuid"] in uninstalling or e.get("status") == "IN_PROGRESS"
            for e in installed
        ):
            raise click.ClickException(
                f"Failed to uninstall all elements. Remaining: {remaining()}"
            )

        time.sleep(2)
        installed = get_installed_elements()

    click.echo("All non-base elements were successfully uninstalled")
    return True


@ee_group.command(
    name="ssh",
    help="copy exordos element from local git repo to element nodes, "
    "example cmd: exordos e e ssh empty",
)
@click.option(
    "--user",
    type=str,
    required=False,
    help="ssh user name",
)
@click.option(
    "-i",
    "--public-key",
    type=click.Path(exists=True),
    required=False,
    help="key or path to it, for example: /home/user/.ssh/id_rsa.pub",
)
@click.option(
    "-p",
    "--private-key",
    type=click.Path(exists=True),
    required=False,
    help="key or path to it, for example: /home/user/.ssh/id_rsa.pub",
)
@click.option(
    "--y", "-y", help="Automatically answer yes for all questions", is_flag=True
)
@click.argument("name")
@click.pass_context
def ssh_cmd(
    ctx: click.Context,
    user: str | None,
    public_key: str | None,
    private_key: str | None,
    y: bool,
    name: str,
) -> None:
    import questionary

    client = base_client.get_user_api_client(ctx.obj.auth_data)

    element_data = base_client.get_entity(client, c.ELEMENT_COLLECTION, name)
    targets = compute.get_compute_targets_from_element(client, element_data)
    if len(targets) == 1:
        target = targets[0]
    else:
        target = {}
        target_uuid = questionary.select(
            "Select target uuid for ssh",
            choices=[t["uuid"] for t in targets],
        ).ask()
        if not target_uuid:
            return None
        for target in targets:
            if target["uuid"] == target_uuid:
                break

    if public_key:
        with open(public_key, "r") as f:
            target_public_key = f.read()
        key_pair_name = public_key.split("/")[-1].split(".")[0]
        if not private_key:
            private_key_path = public_key.replace(".pub", "")
            if os.path.exists(private_key_path):
                private_key = private_key_path
    else:
        key_pair_name = ssh.generate_random_ssh_key_name()
        with ssh.generate_keys(key_pair_name, permanent=True) as (priv_path, pub_path):
            private_key = priv_path
            public_key = pub_path
            with open(pub_path, "r") as f:
                target_public_key = f.read()

    ssh_keys = []
    ssh_key_base_data = {
        "user": str(user or c.BOOTSTRAP_USER),
        "target_public_key": target_public_key,
    }
    target_data = ssh_key_base_data.copy()
    target_data["name"] = f"{key_pair_name}_for_{target['name']}"
    target_data["uuid"] = str(sys_uuid.uuid4())
    target_data["target"] = target["target"]
    target_data["project_id"] = target["project_id"]
    ssh_key = base_client.add_entity(client, c.SSH_KEY_COLLECTION, target_data)
    ssh_keys.append(ssh_key)

    ssh.wait_for_ssh_keys(client, ssh_keys)

    for ip in target["ips"]:
        if y or prompt.Confirm.ask(text.Text(f"Do you want ssh to {ip}?")):
            if private_key:
                click.secho(
                    f"Your private key is {click.style(private_key, fg='green')}"
                )
                click.secho(f"Your public key is {click.style(public_key, fg='green')}")
            cmd = [
                "ssh",
                "-t",
                f"{user or c.BOOTSTRAP_USER}@{ip}",
                "-o StrictHostKeyChecking=no",
                "-o UserKnownHostsFile=/dev/null",
            ]
            if private_key:
                cmd.append("-i")
                cmd.append(private_key)
            try:
                subprocess.Popen(cmd)
            except subprocess.CalledProcessError as e:
                raise click.ClickException(e.stderr)
    return None


ee_group.add_command(show_cmd, aliases=["get", "g"])
ee_group.add_command(uninstall_cmd, aliases=["d", "delete"])
ee_group.add_command(install_cmd, aliases=["i", "add"])
ee_group.add_command(update_cmd, aliases=["u"])
