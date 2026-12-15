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

import json
import pathlib
import shutil
import typing as tp
import uuid as sys_uuid

from packaging import version as packaging_version
import rich_click as click

from exordos import constants as c
from exordos.clients import base_client
from exordos.clients import repo as repo_client
from exordos.cmd import base
from exordos.cmd.repo.elements import commands as elements_commands
from exordos.cmd.repo.store import commands as store_commands
from exordos.common import table as common_table
from exordos.repo import utils as repo_utils

show_resource = common_table.show_resource

if tp.TYPE_CHECKING:
    from exordos.common import cmd_context

    ContextObject = cmd_context.ContextObject


# Repository management constants and functions
REPOSITORY_ENTITY = "repository"
REPOSITORY_FIELDS_MAP = {
    "UUID": "uuid",
    "Project": "project_id",
    "Name": "name",
    "Priority": "priority",
    "Refresh Rate": "refresh_rate",
    "Sync mode": "sync_mode",
    "URI": lambda x: x.get("driver_spec", {}).get("url", ""),
    "Status": "status",
}


def _build_driver_spec(
    url: str | None,
    username: str | None,
    password: str | None,
) -> dict[str, str] | None:
    if url is None:
        return None
    spec = {"kind": "nginx", "url": url}
    if username is not None:
        spec["username"] = username
    if password is not None:
        spec["password"] = password
    return spec


@click.group("repo", help="Manage Exordos repository")
def repository_group():
    pass


@repository_group.command(
    "versions", help="List element versions directly from a repository"
)
@click.argument("name")
@click.option("--repo-url", default=c.ELEMENT_REPO_URL, show_default=True)
@click.option("--stable", is_flag=True, help="Only show stable releases")
@click.option("-o", "--output", type=click.Choice(["table", "json"]), default="table")
def versions_cmd(name: str, repo_url: str, stable: bool, output: str) -> None:
    """List releases in numeric order and mark the published latest alias."""
    repository = repo_client.Repository(repo_url.rstrip("/"))
    try:
        versions = repository.get_element_versions_by_inventory(name)
        latest = repository.get_latest_version(name)
        parsed = []
        for version in versions:
            try:
                value = packaging_version.Version(version)
            except packaging_version.InvalidVersion:
                continue
            if not stable or not value.is_prerelease:
                parsed.append((value, version))
        entries = [
            {"version": version, "latest": version == latest}
            for _, version in sorted(parsed, reverse=True)
        ]
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc

    if output == "json":
        click.echo(json.dumps(entries))
    else:
        table = common_table.get_table("Version", "Latest")
        for entry in entries:
            table.add_row(entry["version"], "yes" if entry["latest"] else "")
        common_table.print_table(table)


# Repository list and delete commands (from create_entity_group)
_repository_group = base.create_entity_group(
    REPOSITORY_ENTITY,
    c.REPOSITORY_COLLECTION,
    REPOSITORY_FIELDS_MAP,
    None,
    add_list_command=True,
    add_show_command=True,
    add_delete_command=True,
)

# Add list and show commands to main repo group
repository_group.add_command(_repository_group.commands["list"], aliases=["l"])
repository_group.add_command(_repository_group.commands["show"], aliases=["get", "g"])


def _delete_repository_elements(
    client: tp.Any, repository_uuid: str | sys_uuid.UUID
) -> None:
    elements = base_client.list_entities(
        client,
        c.REPOSITORY_ELEMENT_COLLECTION,
        repository=f"{c.REPOSITORY_COLLECTION}{repository_uuid}",
    )
    for element in elements:
        base_client.delete_entity(
            client, c.REPOSITORY_ELEMENT_COLLECTION, element["uuid"]
        )


@click.command("clear", help=f"Delete all elements from {REPOSITORY_ENTITY}")
@click.argument("uuid", nargs=-1, type=str, required=True)
@click.option(
    "--yes",
    "-y",
    "y",
    help="Automatically answer yes for all questions",
    is_flag=True,
)
@click.pass_context
def repository_clear_cmd(ctx: click.Context, uuid: tuple[str, ...], y: bool) -> None:
    import questionary

    client = base_client.get_user_api_client(ctx.obj.auth_data)
    for name_or_uuid in uuid:
        if not (
            y
            or questionary.confirm(
                f"Clear {REPOSITORY_ENTITY} {name_or_uuid} and delete all its elements?"
            ).ask()
        ):
            continue
        repository_uuid = base_client._get_entity_uuid(
            client, c.REPOSITORY_COLLECTION, name_or_uuid
        )
        _delete_repository_elements(client, repository_uuid)
        click.echo(f"{REPOSITORY_ENTITY} {name_or_uuid} cleared")


repository_group.add_command(repository_clear_cmd, aliases=["c"])


@click.command("delete", help=f"Delete {REPOSITORY_ENTITY}")
@click.argument("uuid", nargs=-1, type=str, required=True)
@click.option(
    "--yes",
    "-y",
    "y",
    help="Automatically answer yes for all questions",
    is_flag=True,
)
@click.pass_context
def repository_delete_cmd(ctx: click.Context, uuid: tuple[str, ...], y: bool) -> None:
    import questionary

    client = base_client.get_user_api_client(ctx.obj.auth_data)
    for name_or_uuid in uuid:
        if not (
            y
            or questionary.confirm(f"Delete {REPOSITORY_ENTITY} {name_or_uuid}?").ask()
        ):
            continue
        repository_uuid = base_client._get_entity_uuid(
            client, c.REPOSITORY_COLLECTION, name_or_uuid
        )
        _delete_repository_elements(client, repository_uuid)
        base_client.delete_entity(client, c.REPOSITORY_COLLECTION, repository_uuid)
        click.echo(f"{REPOSITORY_ENTITY} {name_or_uuid} deleted")


repository_group.add_command(repository_delete_cmd, aliases=["d"])


@click.command("add", help=f"Add a new {REPOSITORY_ENTITY}")
@base.output_option
@click.pass_context
@click.option(
    "-u",
    "--uuid",
    type=click.UUID,
    default=None,
    help=f"UUID of the {REPOSITORY_ENTITY}",
)
@click.option(
    "-p",
    "--project-id",
    type=click.UUID,
    required=True,
    help=f"UUID of the project in which to deploy the {REPOSITORY_ENTITY}",
)
@click.option(
    "-n",
    "--name",
    type=str,
    default="",
    help=f"Name of the {REPOSITORY_ENTITY}",
)
@click.option(
    "-D",
    "--description",
    type=str,
    default="",
    help=f"Description of the {REPOSITORY_ENTITY}",
)
@click.option(
    "--priority",
    type=int,
    default=2048,
    help=f"Priority of the {REPOSITORY_ENTITY} (0-4096)",
)
@click.option(
    "--refresh-rate",
    type=int,
    default=3600,
    help=f"Refresh rate of the {REPOSITORY_ENTITY} in seconds",
)
@click.option(
    "--sync-mode",
    type=click.Choice(["copy", "lazy"]),
    default="lazy",
    help=f"Sync mode of the {REPOSITORY_ENTITY}",
)
@click.option(
    "--repo-url",
    type=str,
    required=True,
    help="URL of the repository. Example: https://repo.exordos.com/exordos-elements/",
)
@click.option(
    "--repo-user",
    type=str,
    default=None,
    help="Username for the repository",
)
@click.option(
    "--repo-password",
    type=str,
    default=None,
    help="Password for the repository",
)
@base.tag_options()
def repository_add_cmd(
    ctx: click.Context,
    uuid: sys_uuid.UUID | None,
    project_id: sys_uuid.UUID,
    name: str,
    description: str,
    priority: int,
    refresh_rate: int,
    sync_mode: str,
    repo_url: str,
    repo_user: str | None,
    repo_password: str | None,
    output: str = "table",
    tags: tuple[str, ...] = (),
) -> None:
    tag_data = base.tags_payload(tags)
    client = base_client.get_user_api_client(ctx.obj.auth_data)
    if uuid is None:
        uuid = sys_uuid.uuid4()
    data = {
        "uuid": str(uuid),
        "project_id": str(project_id),
        "name": name,
        "description": description,
        "priority": priority,
        "refresh_rate": refresh_rate,
        "sync_mode": sync_mode,
    }
    driver_spec = _build_driver_spec(repo_url, repo_user, repo_password)
    if driver_spec is not None:
        data["driver_spec"] = driver_spec
    data.update(tag_data)
    entity = base_client.add_entity(client, c.REPOSITORY_COLLECTION, data)
    show_resource(entity, output=output)


@click.command("update", help=f"Update {REPOSITORY_ENTITY}")
@base.output_option
@click.pass_context
@click.argument(
    "uuid",
    type=str,
    required=True,
)
@click.option(
    "-p",
    "--project-id",
    type=click.UUID,
    default=None,
    help=f"UUID of the project in which to deploy the {REPOSITORY_ENTITY}",
)
@click.option(
    "-n",
    "--name",
    type=str,
    default=None,
    help=f"Name of the {REPOSITORY_ENTITY}",
)
@click.option(
    "-D",
    "--description",
    type=str,
    default=None,
    help=f"Description of the {REPOSITORY_ENTITY}",
)
@click.option(
    "--status",
    type=click.Choice(["NEW", "ACTIVE", "IN_PROGRESS", "DISABLED", "ERROR"]),
    default=None,
    help=f"Status of the {REPOSITORY_ENTITY}",
)
@click.option(
    "--priority",
    type=int,
    default=None,
    help=f"Priority of the {REPOSITORY_ENTITY} (0-4096)",
)
@click.option(
    "--refresh-rate",
    type=int,
    default=None,
    help=f"Refresh rate of the {REPOSITORY_ENTITY} in seconds",
)
@click.option(
    "--sync-mode",
    type=click.Choice(["copy", "lazy"]),
    default=None,
    help=f"Sync mode of the {REPOSITORY_ENTITY}",
)
@click.option(
    "--repo-url",
    type=str,
    default=None,
    help="URL of the repository. Example: https://repo.exordos.com/exordos-elements/",
)
@click.option(
    "--repo-user",
    type=str,
    default=None,
    help="Username for the repository",
)
@click.option(
    "--repo-password",
    type=str,
    default=None,
    help="Password for the repository",
)
@base.tag_options(update=True)
def repository_update_cmd(
    ctx: click.Context,
    uuid: str,
    project_id: sys_uuid.UUID | None,
    name: str | None,
    description: str | None,
    status: str | None,
    priority: int | None,
    refresh_rate: int | None,
    sync_mode: str | None,
    repo_url: str | None,
    repo_user: str | None,
    repo_password: str | None,
    output: str = "table",
    tags: tuple[str, ...] = (),
    clear_tags: bool = False,
) -> None:
    tag_data = base.tags_payload(tags, clear_tags)
    client = base_client.get_user_api_client(ctx.obj.auth_data)
    data = {}
    if project_id is not None:
        data["project_id"] = str(project_id)
    if name is not None:
        data["name"] = name
    if description is not None:
        data["description"] = description
    if status is not None:
        data["status"] = status
    if priority is not None:
        data["priority"] = priority
    if refresh_rate is not None:
        data["refresh_rate"] = refresh_rate
    if sync_mode is not None:
        data["sync_mode"] = sync_mode

    driver_spec = _build_driver_spec(repo_url, repo_user, repo_password)
    if driver_spec is not None:
        data["driver_spec"] = driver_spec

    data.update(tag_data)
    entity = base_client.update_entity(client, c.REPOSITORY_COLLECTION, uuid, data)
    show_resource(entity, output=output)


repository_group.add_command(repository_add_cmd, aliases=["a"])
repository_group.add_command(repository_update_cmd, aliases=["u"])


@click.command(
    "refresh",
    help=f"Refresh {REPOSITORY_ENTITY}. Refresh all lazy repositories if not specified",
)
@click.pass_context
@click.argument(
    "name_or_uuid",
    type=str,
    required=False,
)
def repository_refresh_cmd(
    ctx: click.Context,
    name_or_uuid: str | None,
) -> None:
    client = base_client.get_user_api_client(ctx.obj.auth_data)
    if name_or_uuid is None:
        repositories = base_client.list_entities(
            client, c.REPOSITORY_COLLECTION, sync_mode="lazy"
        )
        failed = []
        for repository in repositories:
            try:
                base_client.action_entity(
                    client, c.REPOSITORY_COLLECTION, "refresh", repository["uuid"]
                )
            except Exception as exc:
                failed.append(repository["name"])
                click.echo(
                    f"Repository {click.style(repository['name'], fg='red')} "
                    f"was not refreshed: {exc}",
                    err=True,
                )
                continue
            click.echo(
                f"Repository {click.style(repository['name'], fg='green')} "
                "was refreshed successfully"
            )
        if failed:
            raise click.ClickException(
                f"Failed to refresh repositories: {', '.join(failed)}"
            )
        return

    entity_uuid = base_client._get_entity_uuid(
        client, c.REPOSITORY_COLLECTION, name_or_uuid
    )
    base_client.action_entity(client, c.REPOSITORY_COLLECTION, "refresh", entity_uuid)
    click.echo(
        f"Repository {click.style(name_or_uuid, fg='green')} was refreshed successfully"
    )


repository_group.add_command(repository_refresh_cmd)


@click.command("upload", help=f"Upload element to {REPOSITORY_ENTITY}")
@click.pass_context
@click.option(
    "-r",
    "--repository",
    type=str,
    required=True,
    help="Repository name or UUID to upload element to",
)
@click.argument(
    "manifest",
    type=pathlib.Path,
    required=True,
)
def repository_upload_cmd(
    ctx: click.Context,
    repository: str,
    manifest: pathlib.Path,
) -> None:
    client = base_client.get_user_api_client(ctx.obj.auth_data)
    repo_utils.do_upload(client, repository, manifest)


repository_group.add_command(repository_upload_cmd)

# Add elements subgroup
repository_group.add_command(elements_commands.elements_group, aliases=["e"])
repository_group.add_command(store_commands.store_group, aliases=["s"])


@repository_group.command("push", help="Push the element to the repository")
@click.option(
    "-c",
    "--exordos-cfg-file",
    default=c.DEF_GEN_CFG_FILE_NAME,
    help="Name of the project configuration file",
)
@click.option(
    "-d",
    "--driver",
    default=None,
    help="Driver to use, nginx for example",
)
@click.option(
    "--driver-params",
    multiple=True,
    help=(
        "Additional params to pass to the driver. "
        "The format is 'key=value'. For example: --driver-params "
        'url=http://repo.local.exordos.com:8080/ --driver-params auth=["user","password"]'
    ),
)
@click.option(
    "-t",
    "--target",
    default=None,
    help="Target repository to push to",
)
@click.option(
    "-e",
    "--element-dir",
    default=lambda: pathlib.Path(c.DEF_GEN_OUTPUT_DIR_NAME),
    help="Directory where element artifacts are stored",
    type=click.Path(path_type=pathlib.Path),
)
@click.option(
    "-f",
    "--force",
    show_default=True,
    is_flag=True,
    help="Force push even if the element already exists",
)
@click.option(
    "-l",
    "--latest",
    show_default=True,
    is_flag=True,
    help="Push the element too as the latest version (if stable version)",
)
@click.option(
    "-j",
    "--jobs",
    default=1,
    show_default=True,
    type=click.IntRange(min=1),
    help="Number of artifacts to upload in parallel",
)
@click.option(
    "--delete-output",
    show_default=True,
    is_flag=True,
    help="Delete the element directory after a successful push",
)
@click.argument("project_dir", type=click.Path(), default=".")
@click.pass_obj
def push_cmd(
    obj: "ContextObject",
    exordos_cfg_file: str,
    driver: str | None,
    driver_params: tuple[str, ...],
    target: str | None,
    element_dir: pathlib.Path,
    force: bool,
    latest: bool,
    jobs: int,
    delete_output: bool,
    project_dir: pathlib.Path,
) -> None:
    # Only explicit global options override the selected repository's realm.
    user = password = endpoint = access_token = None
    ctx = click.get_current_context().parent
    while ctx is not None:
        for option in ("user", "password", "endpoint", "access_token"):
            if (
                ctx.get_parameter_source(option)
                != click.core.ParameterSource.COMMANDLINE
            ):
                continue
            if option == "user" and user is None:
                user = ctx.params[option]
            elif option == "password" and password is None:
                password = ctx.params[option]
            elif option == "endpoint":
                endpoint = ctx.params[option]
            elif option == "access_token":
                access_token = ctx.params[option]
        ctx = ctx.parent
    repo_driver = repo_utils.load_repo_driver(
        exordos_cfg_file,
        target,
        project_dir,
        obj.cfg_path,
        driver,
        driver_params,
        otp_prompt=obj.auth_data.get("otp_prompt"),
        user=user,
        password=password,
        endpoint=endpoint,
        access_token=access_token,
    )
    repo_utils.do_push(repo_driver, element_dir, force, latest, jobs)

    if delete_output:
        shutil.rmtree(element_dir)
