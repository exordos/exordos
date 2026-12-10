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

import os
import time

import requests
import rich_click as click

from exordos.common import version as common_version
import exordos.constants as c


def check_latest_version(echo_on_latest: bool = False) -> bool:
    """Check for the latest version on GitHub and warn if newer version exists."""
    try:
        response = requests.get(f"{c.GITHUB_RELEASES_URL}/latest", timeout=1)
        response.raise_for_status()
        latest_tag = response.json()["tag_name"]

        from packaging import version

        from exordos import version as exordos_version

        if version.parse(latest_tag) > version.parse(exordos_version.version_info):
            click.secho(
                f"New version available: {latest_tag} (current: {exordos_version.version_info}) "
                f"Update by:\ncurl -fsSL {c.EXORDOS_REPO_URL}/install.sh | sh",
                fg="yellow",
                err=True,
            )
            return False
        else:
            if echo_on_latest:
                click.secho(
                    f"You are using the latest version: {exordos_version.version_info}",
                    fg="green",
                )
    except Exception as err:
        click.secho(
            f"Failed to check for the latest version on GitHub: {err}",
            fg="red",
            err=True,
        )
    return True


def should_check_version():
    """Check if we should perform a version check."""
    try:
        # Check if file exists and is not empty
        if not os.path.exists(c.LAST_CHECK_FILE):
            return True

        # Read the last check time
        with open(c.LAST_CHECK_FILE, "r") as f:
            content = f.read().strip()
            if not content:
                return True

            last_check = float(content)

        # Check if enough time has passed
        if time.time() - last_check > c.UPDATE_CHECK_INTERVAL:
            return True
        return False
    except Exception:
        return False  # Default to no checking if we can't read the file


def save_last_check_time():
    """Save the current timestamp to the version check file."""
    try:
        os.makedirs(os.path.dirname(c.LAST_CHECK_FILE), exist_ok=True)
        with open(c.LAST_CHECK_FILE, "w") as f:
            f.write(str(time.time()))
    except Exception:
        # Silently ignore write errors
        pass


@click.command(name="version", help=f"Prints the {c.PKG_NAME} version")
def version_cmd() -> None:
    from exordos import version

    click.echo(version.version_info)


@click.command(name="latest", help="Check for the latest version on GitHub")
@click.pass_context
def latest_cmd(ctx: click.Context) -> None:
    if ctx.obj.need_update is not None:
        if ctx.obj.need_update is False:
            from exordos import version as exordos_version

            click.secho(
                f"You are using the latest version: {exordos_version.version_info}",
                fg="green",
            )
        return
    check_latest_version(echo_on_latest=True)


@click.command("get-version", help="Return the version of the project")
@click.argument("element_dir", type=click.Path())
def get_project_version_cmd(element_dir: str) -> None:
    version = common_version.get_project_version(element_dir)
    click.secho(version, fg="green")
