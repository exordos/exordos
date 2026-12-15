#    Copyright 2026 Genesis Corporation.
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

import ipaddress
import multiprocessing
import os
import pathlib
import stat
from unittest import mock

import click
import pytest
import requests
import rich.console
import yaml

from exordos.cmd.compute.hypervisors import commands as hv_commands
from exordos.cmd.stand import commands


def test_save_admin_password_file_uses_owner_only_permissions(
    tmp_path: pathlib.Path,
) -> None:
    password_path = tmp_path / "secrets" / "admin-password"
    previous_umask = os.umask(0o002)
    try:
        commands._save_admin_password_file(
            str(password_path), "test-password", mock.Mock()
        )
    finally:
        os.umask(previous_umask)

    assert password_path.read_text(encoding="utf-8") == "test-password"
    assert stat.S_IMODE(password_path.stat().st_mode) == 0o600


def test_print_bootstrap_summary_includes_core_version_in_realm() -> None:
    console = rich.console.Console(record=True)
    with mock.patch("rich.console.Console", return_value=console):
        commands._print_bootstrap_summary(
            installation_name="test-realm",
            core_version="1.2.3",
            admin_password="test-password",
            core_ip=None,
            ssh_public_key_path="~/.ssh/test.pub",
            ssh_private_key_path=None,
        )

    assert "1.2.3" in console.export_text()


class TestResolveHypervisorPlacement:
    _CIDR = ipaddress.IPv4Network("10.20.0.0/22")

    def test_core_without_explicit_uri_defaults_to_network_first_address(self):
        uri, kind = commands._resolve_hypervisor_placement("core", "", self._CIDR)

        assert uri == "qemu+tcp://10.20.0.1/system"
        assert kind == "libvirt"

    def test_core_with_explicit_uri_uses_it_unchanged(self):
        uri, kind = commands._resolve_hypervisor_placement(
            "core", "qemu+ssh://user@10.0.0.5/system", self._CIDR
        )

        assert uri == "qemu+ssh://user@10.0.0.5/system"
        assert kind == "libvirt"

    def test_local_without_explicit_uri_uses_the_local_socket(self):
        uri, kind = commands._resolve_hypervisor_placement("local", "", self._CIDR)

        assert uri == hv_commands.DEFAULT_LOCAL_CONNECTION_URI
        assert kind == "exordos_local_hyper"

    def test_local_with_explicit_uri_is_rejected(self):
        with pytest.raises(click.UsageError, match="--pool-agent-placement=local"):
            commands._resolve_hypervisor_placement(
                "local", "qemu+tcp://10.0.0.5/system", self._CIDR
            )


class TestRequireLocalHypervisorProvisioned:
    def test_raises_if_agent_venv_is_missing(self):
        with (
            mock.patch.object(hv_commands, "agent_venv_exists", return_value=False),
            mock.patch.object(hv_commands, "storage_pool_exists") as pool_exists_mock,
            pytest.raises(click.UsageError, match="hypervisors init"),
        ):
            commands._require_local_hypervisor_provisioned(
                "exordos-agent", "default", add_sudo=False
            )

        pool_exists_mock.assert_not_called()

    def test_raises_if_storage_pool_is_missing(self):
        with (
            mock.patch.object(hv_commands, "agent_venv_exists", return_value=True),
            mock.patch.object(hv_commands, "storage_pool_exists", return_value=False),
            pytest.raises(click.UsageError, match="Storage pool 'default'"),
        ):
            commands._require_local_hypervisor_provisioned(
                "exordos-agent", "default", add_sudo=False
            )

    def test_passes_when_both_are_present(self):
        with (
            mock.patch.object(hv_commands, "agent_venv_exists", return_value=True),
            mock.patch.object(hv_commands, "storage_pool_exists", return_value=True),
        ):
            commands._require_local_hypervisor_provisioned(
                "exordos-agent", "default", add_sudo=False
            )


def _write_realm(args: tuple) -> None:
    cfg_path, name = args
    from exordos.cmd.stand import commands as stand_commands

    stand_commands._update_realm_config(
        name,
        ipaddress.IPv4Address("10.40.0.2"),
        ipaddress.IPv4Network("10.40.0.0/22"),
        "admin",
        cfg_path,
    )


@pytest.mark.parametrize("current_context", ["admin", "operator"])
def test_update_realm_config_refreshes_admin_credentials(tmp_path, current_context):
    cfg_path = tmp_path / "exordosctl.yaml"
    operator = {"user": "operator", "password": "operator-password"}
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "current-realm": "test",
                "realms": {
                    "test": {
                        "contexts": {
                            "admin": {
                                "user": "admin",
                                "password": "old-password",
                                "access_token": "old-access-token",
                                "refresh_token": "old-refresh-token",
                            },
                            "operator": operator,
                        },
                        "current-context": current_context,
                    }
                },
            }
        )
    )

    commands._update_realm_config(
        "test",
        ipaddress.IPv4Address("10.31.0.2"),
        ipaddress.IPv4Network("10.31.0.0/22"),
        "new-password",
        str(cfg_path),
    )

    config = yaml.safe_load(cfg_path.read_text())
    realm = config["realms"]["test"]
    assert realm["contexts"]["admin"] == {
        "user": "admin",
        "password": "new-password",
    }
    assert realm["contexts"]["operator"] == operator
    assert realm["current-context"] == current_context
    assert realm["endpoint"] == "http://10.31.0.2/api/core"


def test_update_realm_config_keeps_parallel_writes(tmp_path) -> None:
    cfg_path = str(tmp_path / "exordosctl.yaml")
    names = [f"test{i}" for i in range(8)]

    with multiprocessing.Pool(len(names)) as pool:
        pool.map(_write_realm, [(cfg_path, name) for name in names])

    with open(cfg_path) as f:
        config = yaml.safe_load(f)

    assert sorted(config["realms"]) == sorted(names)


@pytest.mark.parametrize("category", [None, "artifacts"])
def test_download_inventory_reports_missing_repository_file(tmp_path, category):
    base_url = "https://repo.example/exordos-elements/ecosystem_realm/0.2.7"
    response = requests.Response()
    response.raw = mock.Mock()
    response.status_code = 404
    response.reason = "Not Found"
    response._content = b"<html>nginx 404 Not Found</html>"
    session = mock.Mock()
    session.get.return_value = response
    with pytest.raises(click.ClickException) as caught:
        if category is None:
            commands._download_inventory_json(session, base_url)
        else:
            commands._download_inventory_files(
                session, base_url, {category: ["openapi_user.yaml"]}, tmp_path
            )
    message = str(caught.value)
    path = "inventory.json" if category is None else "artifacts/openapi_user.yaml"
    assert f"{base_url}/{path}" in message
    assert "HTTP 404 Not Found" in message
    assert "published in the repository" in message
    assert "<html>" not in message


@pytest.mark.parametrize("placement", ["core", "local"])
def test_bootstrap_passes_hypervisor_fields_to_spec(placement):
    import dataclasses

    from click import testing

    from exordos.stand import models

    fields = {
        "name": "compute-host",
        "description": "Bootstrap host",
        "avail_cores": 12,
        "avail_ram": 32768,
        "cores_ratio": 4.0,
        "ram_ratio": 1.5,
    }
    args = [
        "--inventory",
        "test-inventory",
        "--launch-mode",
        "core",
        "--pool-agent-placement",
        placement,
    ]
    for key, value in fields.items():
        args.extend(["--hyper-" + key.replace("_", "-"), str(value)])
    captured = []
    hypervisor_model = models.Hypervisor

    def capture(**kwargs):
        captured.append(dataclasses.asdict(hypervisor_model(**kwargs)))
        raise RuntimeError("stop before provisioning")

    with (
        mock.patch.object(commands.repo_fs, "FSRepoDriver"),
        mock.patch.object(commands, "_get_core_image_uri_from_manifest"),
        mock.patch.object(commands.subprocess, "call", return_value=0),
        mock.patch.object(commands, "_require_local_hypervisor_provisioned"),
        mock.patch.object(commands.hv_commands, "local_agent_node_uuid"),
        mock.patch.object(commands.hv_commands, "generate_node_private_key_base64"),
        mock.patch.object(commands.stand_models, "Hypervisor", side_effect=capture),
    ):
        result = testing.CliRunner().invoke(commands.bootstrap_cmd, args)

    assert isinstance(result.exception, RuntimeError), result.output
    assert str(result.exception) == "stop before provisioning"
    assert len(captured) == 1
    for key, value in fields.items():
        assert captured[0][key] == value


@pytest.mark.parametrize("option", ["--hyper-cores-ratio", "--hyper-ram-ratio"])
def test_bootstrap_rejects_negative_hypervisor_ratios(option):
    from click import testing

    result = testing.CliRunner().invoke(commands.bootstrap_cmd, [option, "-1"])
    assert result.exit_code == 2
    assert option in result.output
    assert "not in the range" in result.output
