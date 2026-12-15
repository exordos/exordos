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
import base64
import configparser
import contextlib
import getpass
from unittest import mock

import click
from click import testing
import pytest

from exordos.cmd.backup import commands as backup_commands
from exordos.cmd.compute.hypervisors import commands as hv_commands
from exordos.common import cmd_context
from exordos.common import crypto


def _obj(auth_data: dict | None = None) -> cmd_context.ContextObject:
    return cmd_context.ContextObject(
        auth_data=auth_data or {},
        cfg_path=None,
        developer_key_path=None,
        cfg={},
        need_update=None,
    )


_FAKE_AGENT_TARGET = hv_commands.AgentInstallTarget(
    venv_path="/opt/universal_agent/.venv",
    exec_path="/usr/bin/exordos-universal-agent",
    config_path="/etc/exordos_universal_agent/exordos_universal_agent.conf",
    meta_file="/var/lib/exordos/universal_agent/pool_meta.json",
    default_private_key_path="/var/lib/exordos/universal_agent/private_key",
    unit_path="/etc/systemd/system/exordos-universal-agent.service",
    unit_name="exordos-universal-agent.service",
)


@contextlib.contextmanager
def _patch_common_init_deps():
    """Patch the init_cmd dependencies almost every test below mocks but
    never asserts on by name, bundled into one context manager to stay
    under Python's nested `with (...)` item limit."""
    with (
        mock.patch.object(hv_commands, "_check_debian_like", return_value=True),
        mock.patch.object(hv_commands, "agent_venv_exists", return_value=False),
        mock.patch("subprocess.call", return_value=0),
        mock.patch.object(hv_commands, "_install_packages"),
        mock.patch.object(hv_commands, "install_rawstor_packages"),
        mock.patch.object(hv_commands, "add_libvirt_qemu_to_rawstor_group"),
        mock.patch.object(hv_commands, "allow_apparmor_access_to_rawstor_sockets"),
        mock.patch.object(hv_commands, "_add_user_to_groups"),
        mock.patch.object(hv_commands, "_create_storage_pool"),
        mock.patch.object(hv_commands, "_ensure_local_networks"),
        mock.patch.object(
            hv_commands,
            "_download_rom_file",
            return_value="/usr/share/qemu/1af41041.rom",
        ),
    ):
        yield


class TestPool0:
    """Tests for exordos.cmd.compute.hypervisors.commands._pool0, which
    backs the Tier/Ephemeral/Total/Available columns in `hypervisors list`.
    """

    def test_extracts_the_first_pool_field(self) -> None:
        entity = {
            "storage_pools": [
                {"tier": "HOT", "ephemeral": False, "capacity_usable": 100},
                {"tier": "COLD", "ephemeral": True, "capacity_usable": 50},
            ]
        }

        assert hv_commands._pool0(entity, "tier") == "HOT"
        assert hv_commands._pool0(entity, "capacity_usable") == 100

    def test_defaults_to_unknown_without_storage_pools(self) -> None:
        assert hv_commands._pool0({}, "tier") == "Unknown"
        assert hv_commands._pool0({"storage_pools": []}, "tier") == "Unknown"


class TestDetectLocalResources:
    """Tests for exordos.cmd.compute.hypervisors.commands._detect_local_cores
    and _detect_local_ram_mb.
    """

    def test_detect_local_cores_uses_os_cpu_count(self) -> None:
        with mock.patch.object(hv_commands.os, "cpu_count", return_value=4):
            assert hv_commands._detect_local_cores() == 4

    def test_detect_local_cores_falls_back_to_one(self) -> None:
        with mock.patch.object(hv_commands.os, "cpu_count", return_value=None):
            assert hv_commands._detect_local_cores() == 1

    def test_detect_local_ram_mb_parses_meminfo(self, tmp_path) -> None:
        meminfo = tmp_path / "meminfo"
        meminfo.write_text("MemTotal:       16384000 kB\nMemFree:        1000 kB\n")

        assert hv_commands._detect_local_ram_mb(str(meminfo)) == 16384000 // 1024

    def test_detect_local_ram_mb_raises_when_missing(self, tmp_path) -> None:
        meminfo = tmp_path / "meminfo"
        meminfo.write_text("MemFree:        1000 kB\n")

        with pytest.raises(click.ClickException, match="Unable to determine"):
            hv_commands._detect_local_ram_mb(str(meminfo))


class TestDefaultHypervisorUuid:
    """Tests for
    exordos.cmd.compute.hypervisors.commands._default_hypervisor_uuid.
    """

    def test_derives_stable_uuid_from_product_uuid(self, tmp_path) -> None:
        product_uuid_path = tmp_path / "product_uuid"
        product_uuid_path.write_text("4c4c4544-0034-3010-8035-b9c04f503432\n")

        result = hv_commands._default_hypervisor_uuid(str(product_uuid_path))

        assert result == hv_commands.sys_uuid.uuid5(
            hv_commands._HYPERVISOR_UUID_NAMESPACE,
            "4c4c4544-0034-3010-8035-b9c04f503432",
        )

    def test_same_product_uuid_yields_the_same_uuid(self, tmp_path) -> None:
        product_uuid_path = tmp_path / "product_uuid"
        product_uuid_path.write_text("4c4c4544-0034-3010-8035-b9c04f503432")

        first = hv_commands._default_hypervisor_uuid(str(product_uuid_path))
        second = hv_commands._default_hypervisor_uuid(str(product_uuid_path))

        assert first == second

    def test_falls_back_to_random_uuid_when_missing(self, tmp_path) -> None:
        missing_path = tmp_path / "does-not-exist"

        result = hv_commands._default_hypervisor_uuid(str(missing_path))

        assert isinstance(result, hv_commands.sys_uuid.UUID)

    def test_yields_a_valid_uuid_even_for_a_placeholder_dmi_value(
        self, tmp_path
    ) -> None:
        # Some hypervisors/BIOSes report a placeholder like this instead
        # of a real product UUID - it must still hash into a valid UUID
        # rather than crash the command.
        product_uuid_path = tmp_path / "product_uuid"
        product_uuid_path.write_text("Not Settable")

        result = hv_commands._default_hypervisor_uuid(str(product_uuid_path))

        assert isinstance(result, hv_commands.sys_uuid.UUID)

    def test_falls_back_to_sudo_cat_on_permission_error(self, tmp_path) -> None:
        # product_uuid is typically root-only readable; this command runs
        # as a regular sudo-capable user, not root.
        product_uuid_path = tmp_path / "product_uuid"
        product_uuid_path.write_text("4c4c4544-0034-3010-8035-b9c04f503432\n")

        fake_result = mock.MagicMock(stdout="4c4c4544-0034-3010-8035-b9c04f503432\n")
        with (
            mock.patch.object(
                hv_commands, "open", side_effect=PermissionError, create=True
            ),
            mock.patch.object(
                hv_commands, "run_command", return_value=fake_result
            ) as run_mock,
        ):
            result = hv_commands._default_hypervisor_uuid(str(product_uuid_path))

        assert result == hv_commands.sys_uuid.uuid5(
            hv_commands._HYPERVISOR_UUID_NAMESPACE,
            "4c4c4544-0034-3010-8035-b9c04f503432",
        )
        run_mock.assert_called_once_with(["sudo", "cat", str(product_uuid_path)])

    def test_falls_back_to_random_uuid_when_sudo_cat_also_fails(self, tmp_path) -> None:
        # A hardened system where even sudo can't read the file must fall
        # back too, rather than crashing the command.
        product_uuid_path = tmp_path / "product_uuid"
        product_uuid_path.write_text("4c4c4544-0034-3010-8035-b9c04f503432")

        with (
            mock.patch.object(
                hv_commands, "open", side_effect=PermissionError, create=True
            ),
            mock.patch.object(
                hv_commands,
                "run_command",
                side_effect=hv_commands.exceptions.RunException("sudo cat failed"),
            ),
        ):
            result = hv_commands._default_hypervisor_uuid(str(product_uuid_path))

        assert isinstance(result, hv_commands.sys_uuid.UUID)


class TestDefaultHypervisorName:
    """Tests for
    exordos.cmd.compute.hypervisors.commands._default_hypervisor_name.
    """

    def test_uses_hostname(self) -> None:
        with mock.patch.object(
            hv_commands.socket, "gethostname", return_value="host-1"
        ):
            assert hv_commands._default_hypervisor_name() == "host-1"

    def test_falls_back_when_hostname_empty(self) -> None:
        with mock.patch.object(hv_commands.socket, "gethostname", return_value=""):
            assert hv_commands._default_hypervisor_name() == "hypervisor"


class TestLocalAgentNodeUuid:
    """Tests for local_agent_node_uuid: node-id file, DMI product_uuid
    fallback, and the case where neither exists.
    """

    def test_reads_node_id_file_when_present(self, tmp_path) -> None:
        node_id_path = tmp_path / "node-id"
        node_id_path.write_text("some-node-uuid\n")

        result = hv_commands.local_agent_node_uuid(
            node_id_path=str(node_id_path),
            product_uuid_path=str(tmp_path / "product_uuid"),
        )

        assert result == "some-node-uuid"

    def test_falls_back_to_product_uuid_when_node_id_missing(self, tmp_path) -> None:
        product_uuid_path = tmp_path / "product_uuid"
        product_uuid_path.write_text("some-product-uuid\n")

        result = hv_commands.local_agent_node_uuid(
            node_id_path=str(tmp_path / "node-id"),
            product_uuid_path=str(product_uuid_path),
        )

        assert result == "some-product-uuid"

    def test_falls_back_to_sudo_cat_on_permission_error(self, tmp_path) -> None:
        # product_uuid is typically root-only readable; this command runs
        # as a regular sudo-capable user, not root.
        product_uuid_path = tmp_path / "product_uuid"
        product_uuid_path.write_text("some-product-uuid\n")

        fake_result = mock.MagicMock(stdout="some-product-uuid\n")
        with (
            mock.patch.object(
                hv_commands, "open", side_effect=PermissionError, create=True
            ),
            mock.patch.object(
                hv_commands, "run_command", return_value=fake_result
            ) as run_mock,
        ):
            result = hv_commands.local_agent_node_uuid(
                node_id_path=str(tmp_path / "node-id"),
                product_uuid_path=str(product_uuid_path),
            )

        assert result == "some-product-uuid"
        run_mock.assert_called_once_with(["sudo", "cat", str(product_uuid_path)])

    def test_raises_a_clean_error_when_neither_path_exists(self, tmp_path) -> None:
        with pytest.raises(click.ClickException, match="Unable to determine"):
            hv_commands.local_agent_node_uuid(
                node_id_path=str(tmp_path / "node-id"),
                product_uuid_path=str(tmp_path / "product_uuid"),
            )


class TestInitCmdRegistration:
    """Tests for exordos.cmd.compute.hypervisors.commands.init_cmd: the
    always-on dependency install, and the --add-gated registration step.
    """

    def test_without_add_prepares_runtime_before_core_is_available(self) -> None:
        """Prepare dependencies without contacting Core during image builds."""
        runner = testing.CliRunner()
        with (
            _patch_common_init_deps(),
            mock.patch.object(hv_commands, "install_agent_venv") as venv_mock,
            mock.patch.object(
                hv_commands,
                "resolve_agent_install_target",
                return_value=_FAKE_AGENT_TARGET,
            ) as resolve_target_mock,
            mock.patch.object(hv_commands, "_configure_libvirt"),
            mock.patch.object(hv_commands.base_client, "add_entity"),
        ):
            result = runner.invoke(
                hv_commands.init_cmd,
                [],
                obj=_obj(auth_data={"endpoint": "http://10.20.0.2/api/core"}),
            )

        assert result.exit_code == 0, result.output
        venv_mock.assert_called_once_with(
            "/opt/universal_agent/.venv", with_rawstor=True
        )
        resolve_target_mock.assert_not_called()

    def test_without_add_updates_bindings_for_existing_named_agent(self):
        with (
            _patch_common_init_deps(),
            mock.patch.object(hv_commands, "agent_venv_exists", return_value=True),
            mock.patch.object(hv_commands.os.path, "isfile", return_value=True),
            mock.patch.object(
                hv_commands, "prepare_rawstor_wheel", return_value="/tmp/new.whl"
            ),
            mock.patch.object(hv_commands, "run_command") as run,
            mock.patch.object(
                hv_commands.base_client, "register_agent_and_write_key"
            ) as register,
        ):
            result = testing.CliRunner().invoke(
                hv_commands.init_cmd,
                ["--pool-agent-name", "my_universal_agent"],
                obj=_obj(auth_data={}),
            )
        assert result.exit_code == 0, result.output
        assert run.call_args_list == [
            mock.call(
                [
                    "sudo",
                    "/opt/my_universal_agent/.venv/bin/pip",
                    "install",
                    "--force-reinstall",
                    "--no-deps",
                    "/tmp/new.whl",
                ]
            ),
            mock.call(
                ["sudo", "systemctl", "restart", "exordos-my-universal-agent.service"]
            ),
        ]
        register.assert_not_called()

    def test_without_add_skips_registration_and_libvirt_config(self) -> None:
        runner = testing.CliRunner()
        with (
            _patch_common_init_deps(),
            mock.patch.object(hv_commands, "install_agent_venv"),
            mock.patch.object(
                hv_commands,
                "resolve_agent_install_target",
                return_value=_FAKE_AGENT_TARGET,
            ),
            mock.patch.object(
                hv_commands, "_configure_libvirt"
            ) as configure_libvirt_mock,
            mock.patch.object(hv_commands.base_client, "add_entity") as add_entity_mock,
        ):
            result = runner.invoke(
                hv_commands.init_cmd,
                [],
                obj=_obj(auth_data={"endpoint": "http://10.20.0.2/api/core"}),
            )

        assert result.exit_code == 0, result.output
        configure_libvirt_mock.assert_not_called()
        add_entity_mock.assert_not_called()

    def test_add_invokes_add_cmd_directly(self) -> None:
        """`init --add` must work like `init && add`: it forwards straight
        to add_cmd, with no get-then-update-if-exists indirection.
        """
        runner = testing.CliRunner()
        with (
            _patch_common_init_deps(),
            mock.patch.object(hv_commands, "install_agent_venv"),
            mock.patch.object(
                hv_commands,
                "resolve_agent_install_target",
                return_value=_FAKE_AGENT_TARGET,
            ),
            mock.patch.object(hv_commands, "_configure_libvirt"),
            mock.patch.object(hv_commands, "_detect_local_cores", return_value=8),
            mock.patch.object(hv_commands, "_detect_local_ram_mb", return_value=16384),
            mock.patch.object(
                hv_commands, "local_agent_node_uuid", return_value="node-uuid"
            ),
            mock.patch.object(hv_commands, "add_cmd") as add_cmd_mock,
            mock.patch.object(hv_commands.base_client, "get_user_api_client"),
            mock.patch.object(hv_commands, "reset_agent_meta_file"),
            mock.patch.object(hv_commands, "write_agent_config"),
            mock.patch.object(hv_commands.base_client, "register_agent_and_write_key"),
            mock.patch.object(hv_commands, "install_agent_systemd_unit"),
        ):
            result = runner.invoke(
                hv_commands.init_cmd,
                ["--add"],
                obj=_obj(auth_data={"endpoint": "http://10.20.0.2/api/core"}),
            )

        assert result.exit_code == 0, result.output
        add_cmd_mock.assert_called_once()
        kwargs = add_cmd_mock.call_args.kwargs
        assert kwargs["avail_cores"] == 8
        assert kwargs["avail_ram"] == 16384
        assert "kind=exordos_local_hyper" in kwargs["driver_spec"]
        storage = next(
            field.split("=", 1)[1]
            for field in kwargs["driver_spec"]
            if field.startswith("storage_pool=")
        )
        assert storage == '[{"name": "default"}]'

    def test_add_installs_rawstor_packages_but_no_local_pool(self) -> None:
        """RawStor initialization only installs the vhost-attaching packages -
        it doesn't claim a local rawstor pool (storage nodes are initialized
        and registered separately), so driver_spec must not carry rawstor_pools.
        """
        runner = testing.CliRunner()
        with (
            _patch_common_init_deps(),
            mock.patch.object(hv_commands, "install_agent_venv"),
            mock.patch.object(
                hv_commands,
                "resolve_agent_install_target",
                return_value=_FAKE_AGENT_TARGET,
            ),
            mock.patch.object(hv_commands, "_configure_libvirt"),
            mock.patch.object(hv_commands, "install_rawstor_packages") as rawstor_mock,
            mock.patch.object(hv_commands, "add_libvirt_qemu_to_rawstor_group"),
            mock.patch.object(hv_commands, "allow_apparmor_access_to_rawstor_sockets"),
            mock.patch.object(hv_commands, "_detect_local_cores", return_value=8),
            mock.patch.object(hv_commands, "_detect_local_ram_mb", return_value=16384),
            mock.patch.object(
                hv_commands, "local_agent_node_uuid", return_value="node-uuid"
            ),
            mock.patch.object(hv_commands, "add_cmd") as add_cmd_mock,
            mock.patch.object(hv_commands.base_client, "get_user_api_client"),
            mock.patch.object(hv_commands, "reset_agent_meta_file"),
            mock.patch.object(hv_commands, "write_agent_config"),
            mock.patch.object(hv_commands.base_client, "register_agent_and_write_key"),
            mock.patch.object(hv_commands, "install_agent_systemd_unit"),
        ):
            result = runner.invoke(
                hv_commands.init_cmd,
                ["--add"],
                obj=_obj(auth_data={"endpoint": "http://10.20.0.2/api/core"}),
            )

        assert result.exit_code == 0, result.output
        rawstor_mock.assert_called_once()
        kwargs = add_cmd_mock.call_args.kwargs
        assert not any(f.startswith("rawstor_pools=") for f in kwargs["driver_spec"])

    def test_add_local_hyper_fetches_and_deploys_agent_private_key(self) -> None:
        """A local hypervisor's `init --add` must register this host's
        universal agent and deploy its node's encryption key to the
        local agent, same as `bootstrap` does, so the agent can talk
        to orch/status over encrypted communication.
        """
        runner = testing.CliRunner()
        entity_uuid = "8d10a674-b454-4edb-a94f-f46b38b910d2"
        fake_client = mock.MagicMock()
        auth_data = {"endpoint": "http://10.100.0.2/api/core", "username": "admin"}
        with (
            _patch_common_init_deps(),
            mock.patch.object(hv_commands, "install_agent_venv"),
            mock.patch.object(
                hv_commands,
                "resolve_agent_install_target",
                return_value=_FAKE_AGENT_TARGET,
            ),
            mock.patch.object(hv_commands, "_configure_libvirt"),
            mock.patch.object(hv_commands, "_detect_local_cores", return_value=8),
            mock.patch.object(hv_commands, "_detect_local_ram_mb", return_value=16384),
            mock.patch.object(
                hv_commands, "local_agent_node_uuid", return_value="node-uuid"
            ),
            mock.patch.object(
                hv_commands.base_client,
                "get_user_api_client",
                return_value=fake_client,
            ),
            mock.patch.object(
                hv_commands.base_client,
                "add_entity",
                return_value={"uuid": entity_uuid},
            ),
            mock.patch.object(
                hv_commands.base_client, "register_agent_and_write_key"
            ) as register_and_write_mock,
            mock.patch.object(hv_commands, "show_resource"),
            mock.patch.object(hv_commands, "reset_agent_meta_file") as reset_meta_mock,
            mock.patch.object(
                hv_commands,
                "write_agent_config",
                return_value="/var/lib/exordos/universal_agent/private_key",
            ) as write_config_mock,
            mock.patch.object(
                hv_commands, "install_agent_systemd_unit"
            ) as install_unit_mock,
        ):
            result = runner.invoke(
                hv_commands.init_cmd,
                ["--add", "--uuid", entity_uuid],
                obj=_obj(auth_data=auth_data),
            )

        assert result.exit_code == 0, result.output
        reset_meta_mock.assert_called_once_with(_FAKE_AGENT_TARGET.meta_file)
        write_config_mock.assert_called_once_with(
            orch_endpoint=f"http://10.100.0.2:{hv_commands.ORCH_API_PORT}",
            status_endpoint=f"http://10.100.0.2:{hv_commands.STATUS_API_PORT}",
            config_path=_FAKE_AGENT_TARGET.config_path,
            meta_file=_FAKE_AGENT_TARGET.meta_file,
            default_private_key_path=_FAKE_AGENT_TARGET.default_private_key_path,
        )
        register_and_write_mock.assert_called_once_with(
            fake_client,
            "node-uuid",
            "/var/lib/exordos/universal_agent/private_key",
            capabilities=hv_commands.LOCAL_POOL_AGENT_CAPABILITIES,
        )
        install_unit_mock.assert_called_once_with(
            exec_path=_FAKE_AGENT_TARGET.exec_path,
            config_path=_FAKE_AGENT_TARGET.config_path,
            unit_path=_FAKE_AGENT_TARGET.unit_path,
            unit_name=_FAKE_AGENT_TARGET.unit_name,
        )

    def test_add_without_connection_uri_or_name_uses_defaults(self) -> None:
        runner = testing.CliRunner()
        with (
            _patch_common_init_deps(),
            mock.patch.object(hv_commands, "install_agent_venv"),
            mock.patch.object(
                hv_commands,
                "resolve_agent_install_target",
                return_value=_FAKE_AGENT_TARGET,
            ),
            mock.patch.object(
                hv_commands, "_configure_libvirt"
            ) as configure_libvirt_mock,
            mock.patch.object(hv_commands, "_detect_local_cores", return_value=8),
            mock.patch.object(hv_commands, "_detect_local_ram_mb", return_value=16384),
            mock.patch.object(
                hv_commands, "local_agent_node_uuid", return_value="node-uuid"
            ),
            mock.patch.object(
                hv_commands.socket, "gethostname", return_value="my-hyper-host"
            ),
            mock.patch.object(
                hv_commands.base_client, "get_user_api_client"
            ) as get_client_mock,
            mock.patch.object(
                hv_commands.base_client, "add_entity", return_value={"uuid": "x"}
            ) as add_entity_mock,
            mock.patch.object(hv_commands, "show_resource"),
            mock.patch.object(hv_commands, "reset_agent_meta_file"),
            mock.patch.object(hv_commands, "write_agent_config"),
            mock.patch.object(hv_commands.base_client, "register_agent_and_write_key"),
            mock.patch.object(hv_commands, "install_agent_systemd_unit"),
        ):
            auth_data = {"endpoint": "http://orch:11010", "username": "admin"}
            result = runner.invoke(
                hv_commands.init_cmd,
                ["--add"],
                obj=_obj(auth_data=auth_data),
            )

        assert result.exit_code == 0, result.output
        configure_libvirt_mock.assert_not_called()
        add_entity_mock.assert_called_once()
        data = add_entity_mock.call_args[0][2]
        assert data["driver_spec"]["connection_uri"] == "qemu:///system"
        assert data["driver_spec"]["kind"] == "exordos_local_hyper"
        assert data["driver_spec"]["node"] == "node-uuid"
        assert data["avail_cores"] == 8
        assert data["avail_ram"] == 16384
        assert data["name"] == "my-hyper-host"
        for mock.call in get_client_mock.call_args_list:
            assert mock.call.args[0] == auth_data

    def test_add_with_explicit_avail_cores_and_ram_skips_detection(self) -> None:
        runner = testing.CliRunner()
        with (
            _patch_common_init_deps(),
            mock.patch.object(hv_commands, "install_agent_venv"),
            mock.patch.object(
                hv_commands,
                "resolve_agent_install_target",
                return_value=_FAKE_AGENT_TARGET,
            ),
            mock.patch.object(hv_commands, "_configure_libvirt"),
            mock.patch.object(hv_commands, "_detect_local_cores") as detect_cores_mock,
            mock.patch.object(hv_commands, "_detect_local_ram_mb") as detect_ram_mock,
            mock.patch.object(
                hv_commands, "local_agent_node_uuid", return_value="node-uuid"
            ),
            mock.patch.object(hv_commands.base_client, "get_user_api_client"),
            mock.patch.object(
                hv_commands.base_client, "add_entity", return_value={"uuid": "x"}
            ) as add_entity_mock,
            mock.patch.object(hv_commands, "show_resource"),
            mock.patch.object(hv_commands, "reset_agent_meta_file"),
            mock.patch.object(hv_commands, "write_agent_config"),
            mock.patch.object(hv_commands.base_client, "register_agent_and_write_key"),
            mock.patch.object(hv_commands, "install_agent_systemd_unit"),
        ):
            result = runner.invoke(
                hv_commands.init_cmd,
                ["--add", "--avail-cores", "2", "--avail-ram", "4096"],
                obj=_obj(auth_data={"endpoint": "http://10.20.0.2/api/core"}),
            )

        assert result.exit_code == 0, result.output
        detect_cores_mock.assert_not_called()
        detect_ram_mock.assert_not_called()
        data = add_entity_mock.call_args[0][2]
        assert data["avail_cores"] == 2
        assert data["avail_ram"] == 4096

    def test_add_forwards_all_hypervisor_entity_options(self) -> None:
        entity_uuid = "8d10a674-b454-4edb-a94f-f46b38b910d2"
        runner = testing.CliRunner()
        with (
            _patch_common_init_deps(),
            mock.patch.object(hv_commands, "install_agent_venv"),
            mock.patch.object(
                hv_commands,
                "resolve_agent_install_target",
                return_value=_FAKE_AGENT_TARGET,
            ),
            mock.patch.object(hv_commands, "_configure_libvirt"),
            mock.patch.object(
                hv_commands, "local_agent_node_uuid", return_value="node-uuid"
            ),
            mock.patch.object(hv_commands.base_client, "get_user_api_client"),
            mock.patch.object(
                hv_commands.base_client, "add_entity", return_value={"uuid": "x"}
            ) as add_entity_mock,
            mock.patch.object(hv_commands, "show_resource"),
            mock.patch.object(hv_commands, "reset_agent_meta_file"),
            mock.patch.object(hv_commands, "write_agent_config"),
            mock.patch.object(hv_commands.base_client, "register_agent_and_write_key"),
            mock.patch.object(hv_commands, "install_agent_systemd_unit"),
        ):
            result = runner.invoke(
                hv_commands.init_cmd,
                [
                    "--add",
                    "--uuid",
                    entity_uuid,
                    "--name",
                    "hv-1",
                    "--description",
                    "my hypervisor",
                    "--avail-cores",
                    "2",
                    "--avail-ram",
                    "4096",
                    "--cores-ratio",
                    "1.5",
                    "--ram-ratio",
                    "2.0",
                    "--machine-type",
                    "HW",
                ],
                obj=_obj(auth_data={"endpoint": "http://10.20.0.2/api/core"}),
            )

        assert result.exit_code == 0, result.output
        add_entity_mock.assert_called_once()
        data = add_entity_mock.call_args[0][2]
        assert data["uuid"] == entity_uuid
        assert data["name"] == "hv-1"
        assert data["description"] == "my hypervisor"
        assert data["cores_ratio"] == 1.5
        assert data["ram_ratio"] == 2.0
        assert data["machine_type"] == "HW"

    def test_remote_connection_uri_configures_libvirt(self) -> None:
        runner = testing.CliRunner()
        with (
            _patch_common_init_deps(),
            mock.patch.object(hv_commands, "install_agent_venv"),
            mock.patch.object(
                hv_commands,
                "resolve_agent_install_target",
                return_value=_FAKE_AGENT_TARGET,
            ),
            mock.patch.object(
                hv_commands, "_configure_libvirt"
            ) as configure_libvirt_mock,
        ):
            result = runner.invoke(
                hv_commands.init_cmd,
                ["--connection-uri", "qemu+tcp://10.0.0.5/system"],
                obj=_obj(auth_data={"endpoint": "http://10.20.0.2/api/core"}),
            )

        assert result.exit_code == 0, result.output
        configure_libvirt_mock.assert_called_once()

    def test_add_reuses_the_global_exordos_credentials(self) -> None:
        """--add must authenticate with the same ctx.obj.auth_data the root
        `exordos --endpoint/--user/--password` options already resolved,
        not a separate credential source."""
        runner = testing.CliRunner()
        auth_data = {
            "endpoint": "http://10.20.0.2/api/core",
            "username": "admin",
            "password": "secret",
        }
        with (
            _patch_common_init_deps(),
            mock.patch.object(hv_commands, "install_agent_venv"),
            mock.patch.object(
                hv_commands,
                "resolve_agent_install_target",
                return_value=_FAKE_AGENT_TARGET,
            ),
            mock.patch.object(hv_commands, "_configure_libvirt"),
            mock.patch.object(hv_commands, "_detect_local_cores", return_value=8),
            mock.patch.object(hv_commands, "_detect_local_ram_mb", return_value=16384),
            mock.patch.object(
                hv_commands, "local_agent_node_uuid", return_value="node-uuid"
            ),
            mock.patch.object(
                hv_commands.base_client, "get_user_api_client"
            ) as get_client_mock,
            mock.patch.object(hv_commands.base_client, "add_entity", return_value={}),
            mock.patch.object(hv_commands, "show_resource"),
            mock.patch.object(hv_commands, "reset_agent_meta_file"),
            mock.patch.object(hv_commands, "write_agent_config"),
            mock.patch.object(hv_commands.base_client, "register_agent_and_write_key"),
            mock.patch.object(hv_commands, "install_agent_systemd_unit"),
        ):
            result = runner.invoke(
                hv_commands.init_cmd,
                ["--add"],
                obj=_obj(auth_data=auth_data),
            )

        assert result.exit_code == 0, result.output
        for mock.call in get_client_mock.call_args_list:
            assert mock.call.args[0] == auth_data

    def test_init_always_installs_rawstor_hypervisor_package_set(self) -> None:
        runner = testing.CliRunner()
        with (
            _patch_common_init_deps(),
            mock.patch.object(hv_commands, "install_agent_venv") as venv_mock,
            mock.patch.object(
                hv_commands,
                "resolve_agent_install_target",
                return_value=_FAKE_AGENT_TARGET,
            ),
            mock.patch.object(hv_commands, "_configure_libvirt"),
            mock.patch.object(hv_commands, "is_root", return_value=False),
            mock.patch.object(hv_commands, "install_rawstor_packages") as rawstor_mock,
            mock.patch.object(
                hv_commands, "add_libvirt_qemu_to_rawstor_group"
            ) as group_mock,
            mock.patch.object(hv_commands, "allow_apparmor_access_to_rawstor_sockets"),
        ):
            result = runner.invoke(
                hv_commands.init_cmd,
                [],
                obj=_obj(auth_data={"endpoint": "http://10.20.0.2/api/core"}),
            )

        assert result.exit_code == 0, result.output
        venv_mock.assert_called_once_with(
            "/opt/universal_agent/.venv", with_rawstor=True
        )
        rawstor_mock.assert_called_once_with(["librawstor", "rawstor-vhost"], True)
        group_mock.assert_called_once_with(True)


class TestAgentConfigContent:
    """Tests for the pure content-building helpers:
    _agent_config_content, _agent_systemd_unit_content.
    """

    def test_agent_config_content(self) -> None:
        content = hv_commands._agent_config_content(
            "http://10.20.0.2:11011",
            "http://10.20.0.2:11012",
            "/opt/exordos-hyper-agent/pool_meta.json",
            "/etc/exordos_universal_agent/node_private_key",
        )
        assert "orch_secure_communication = True" in content
        assert "orch_endpoint = http://10.20.0.2:11011" in content
        assert "status_endpoint = http://10.20.0.2:11012" in content
        assert (
            "private_key_path = /etc/exordos_universal_agent/node_private_key"
            in content
        )
        assert "caps_drivers = LocalPoolAgentDriver" in content
        assert "verify_node_on_register = False" in content
        assert "meta_file = /opt/exordos-hyper-agent/pool_meta.json" in content

    def test_agent_systemd_unit_content(self) -> None:
        content = hv_commands._agent_systemd_unit_content(
            "/opt/universal_agent/.venv/bin/exordos-universal-agent",
            "/etc/exordos_universal_agent/exordos_universal_agent.conf",
        )
        assert (
            "ExecStart=/opt/universal_agent/.venv/bin/exordos-universal-agent "
            "--config-file /etc/exordos_universal_agent/exordos_universal_agent.conf"
            in content
        )


class TestEnsureLocalNetworks:
    """Tests for _ensure_local_networks. `network`/`boot_network` are
    logical libvirt network names the orchestrator itself assigns ports
    by (set up once by the stand's original bootstrap, never renamed
    per-hypervisor) - a hypervisor added via `init`/`init --add` needs
    matching local libvirt networks by those exact names, or scheduled
    machines immediately fail to start.

    On a 'network'-type hypervisor (single-host/local testing), only
    the boot network is auto-created (isolated); the main network is
    left to the operator, as before.

    On a 'bridge'-type hypervisor, neither network is local/transient:
    both the iPXE ROM's `dhcp` and the main network need a real L2 path
    to wherever the core's centrally-served DHCP/traffic actually flows
    - ISC dhcpd matches a request to a subnet by the interface it
    arrived on, and the stand's original bootstrap host typically uses
    a separate NIC/bridge per network. --network-bridge/--boot-bridge
    name those bridges explicitly; each falls back to --network's
    bridge when not given, for a simpler single-bridge setup.
    """

    def test_creates_missing_boot_network(self) -> None:
        with (
            mock.patch.object(hv_commands.libvirt, "has_net", return_value=False),
            mock.patch.object(
                hv_commands.libvirt, "create_isolated_network"
            ) as isolated_mock,
        ):
            hv_commands._ensure_local_networks(
                "network", "exordos-core-net", None, "exordos-core-boot-net", None
            )

        isolated_mock.assert_called_once_with(name="exordos-core-boot-net")

    def test_skips_boot_network_that_already_exists(self) -> None:
        with (
            mock.patch.object(hv_commands.libvirt, "has_net", return_value=True),
            mock.patch.object(
                hv_commands.libvirt, "create_isolated_network"
            ) as isolated_mock,
            mock.patch.object(
                hv_commands.libvirt, "create_bridge_forward_network"
            ) as bridge_mock,
        ):
            hv_commands._ensure_local_networks(
                "network", "exordos-core-net", None, "exordos-core-boot-net", None
            )

        isolated_mock.assert_not_called()
        bridge_mock.assert_not_called()

    def test_network_type_network_does_not_auto_create_main_network(self) -> None:
        """On a 'network'-type hypervisor, --network is deliberately left
        to the operator - only the boot network is auto-created."""
        with (
            mock.patch.object(hv_commands.libvirt, "has_net", return_value=False),
            mock.patch.object(hv_commands.libvirt, "create_isolated_network"),
            mock.patch.object(
                hv_commands.libvirt, "create_bridge_forward_network"
            ) as bridge_mock,
        ):
            hv_commands._ensure_local_networks(
                "network", "exordos-core-net", None, "exordos-core-boot-net", None
            )

        bridge_mock.assert_not_called()

    def test_creates_bridge_forwarding_main_and_boot_networks(self) -> None:
        """On a bridge-type hypervisor without separate bridge overrides,
        both the main and boot logical networks fall back to
        --network's own value as the underlying bridge device."""
        with (
            mock.patch.object(hv_commands.libvirt, "has_net", return_value=False),
            mock.patch.object(
                hv_commands.libvirt, "create_bridge_forward_network"
            ) as bridge_mock,
        ):
            hv_commands._ensure_local_networks(
                "bridge", "exordos-core-net", None, "exordos-core-boot-net", None
            )

        bridge_mock.assert_has_calls(
            [
                mock.call(name="exordos-core-net", bridge="exordos-core-net"),
                mock.call(name="exordos-core-boot-net", bridge="exordos-core-net"),
            ],
            any_order=True,
        )

    def test_creates_bridge_forwarding_networks_on_explicit_bridges(self) -> None:
        """--network-bridge/--boot-bridge, when given, win over
        --network's own value - e.g. the boot subnet is reachable over a
        separate L2/NIC from the main one."""
        with (
            mock.patch.object(hv_commands.libvirt, "has_net", return_value=False),
            mock.patch.object(
                hv_commands.libvirt, "create_bridge_forward_network"
            ) as bridge_mock,
        ):
            hv_commands._ensure_local_networks(
                "bridge",
                "exordos-core-net",
                "br-core",
                "exordos-core-boot-net",
                "br-boot",
            )

        bridge_mock.assert_has_calls(
            [
                mock.call(name="exordos-core-net", bridge="br-core"),
                mock.call(name="exordos-core-boot-net", bridge="br-boot"),
            ],
            any_order=True,
        )

    def test_boot_bridge_falls_back_to_network_bridge_not_network_name(
        self,
    ) -> None:
        """Without --boot-bridge, the boot network rides --network-bridge
        (the real device) rather than --network (the logical name)."""
        with (
            mock.patch.object(hv_commands.libvirt, "has_net", return_value=False),
            mock.patch.object(
                hv_commands.libvirt, "create_bridge_forward_network"
            ) as bridge_mock,
        ):
            hv_commands._ensure_local_networks(
                "bridge",
                "exordos-core-net",
                "br-core",
                "exordos-core-boot-net",
                None,
            )

        bridge_mock.assert_has_calls(
            [
                mock.call(name="exordos-core-net", bridge="br-core"),
                mock.call(name="exordos-core-boot-net", bridge="br-core"),
            ],
            any_order=True,
        )


class TestAgentSetup:
    """Tests for the local universal agent setup helpers:
    install_agent_venv, write_agent_config, install_agent_systemd_unit.

    All privileged filesystem/systemctl operations must go through sudo:
    `exordos bootstrap` runs as a regular, sudo-capable user, not root.
    """

    def test_generate_node_private_key_base64_produces_32_byte_key(self) -> None:
        key_base64 = hv_commands.generate_node_private_key_base64()

        assert len(base64.b64decode(key_base64)) == 32

    def test_reset_agent_meta_file_removes_it_via_sudo(self) -> None:
        with mock.patch.object(hv_commands, "run_command") as run_mock:
            hv_commands.reset_agent_meta_file("/opt/exordos-hyper-agent/pool_meta.json")

        run_mock.assert_called_once_with(
            ["sudo", "rm", "-f", "/opt/exordos-hyper-agent/pool_meta.json"]
        )

    def test_install_agent_venv_creates_venv_and_symlinks_when_standard(
        self, tmp_path
    ) -> None:
        """No venv at the standard path yet: create one fresh, owned by
        the current user, plus the /usr/bin symlink."""
        venv_path = str(tmp_path / "agent-home" / "venv")
        with (
            mock.patch.object(hv_commands, "run_command") as run_mock,
            mock.patch.object(hv_commands, "STANDARD_AGENT_VENV_PATH", venv_path),
            mock.patch.object(
                hv_commands, "STANDARD_AGENT_BIN_SYMLINK", "/usr/bin/fake"
            ),
        ):
            hv_commands.install_agent_venv(venv_path)

        assert run_mock.call_args_list == [
            mock.call(["sudo", "mkdir", "-p", str(tmp_path / "agent-home")]),
            mock.call(
                ["sudo", "chown", getpass.getuser(), str(tmp_path / "agent-home")]
            ),
            mock.call(["python3", "-m", "venv", venv_path]),
            mock.call([f"{venv_path}/bin/pip", "install", "gcl_sdk[libvirt]"]),
            mock.call(
                [
                    "sudo",
                    "ln",
                    "-sf",
                    f"{venv_path}/bin/exordos-universal-agent",
                    "/usr/bin/fake",
                ]
            ),
        ]

    def test_install_agent_venv_creates_venv_without_symlink_when_custom(
        self, tmp_path
    ) -> None:
        """A custom-named agent's fresh venv must not hijack the
        standard agent's /usr/bin symlink - it may belong to an agent
        this code isn't managing."""
        venv_path = str(tmp_path / "agent-home" / "venv")
        with (
            mock.patch.object(hv_commands, "run_command") as run_mock,
            mock.patch.object(
                hv_commands, "STANDARD_AGENT_VENV_PATH", "/opt/other/.venv"
            ),
        ):
            hv_commands.install_agent_venv(venv_path)

        assert run_mock.call_args_list == [
            mock.call(["sudo", "mkdir", "-p", str(tmp_path / "agent-home")]),
            mock.call(
                ["sudo", "chown", getpass.getuser(), str(tmp_path / "agent-home")]
            ),
            mock.call(["python3", "-m", "venv", venv_path]),
            mock.call([f"{venv_path}/bin/pip", "install", "gcl_sdk[libvirt]"]),
        ]

    def test_install_agent_venv_extends_existing_venv_via_sudo_pip(
        self, tmp_path
    ) -> None:
        """A venv already exists at this path (this host already runs the
        standard universal agent): just add libvirt-python to it via
        sudo, don't touch ownership or recreate anything."""
        venv_path = tmp_path / "agent-home" / "venv"
        venv_path.mkdir(parents=True)

        with mock.patch.object(hv_commands, "run_command") as run_mock:
            hv_commands.install_agent_venv(str(venv_path))

        run_mock.assert_called_once_with(
            ["sudo", f"{venv_path}/bin/pip", "install", "gcl_sdk[libvirt]"]
        )

    def test_install_agent_venv_adds_rawstor_wheel_when_with_rawstor(
        self, tmp_path
    ) -> None:
        """The rawstor option pulls in rawstor's abi3 wheel alongside
        gcl_sdk[libvirt], so the exordos_local_hyper driver can
        `import rawstor` straight out of the venv."""
        venv_path = tmp_path / "agent-home" / "venv"
        venv_path.mkdir(parents=True)

        with (
            mock.patch.object(hv_commands, "run_command") as run_mock,
            mock.patch.object(
                hv_commands, "prepare_rawstor_wheel", return_value="/tmp/rawstor.whl"
            ),
        ):
            hv_commands.install_agent_venv(str(venv_path), with_rawstor=True)

        run_mock.assert_called_once_with(
            [
                "sudo",
                f"{venv_path}/bin/pip",
                "install",
                "gcl_sdk[libvirt]",
                "/tmp/rawstor.whl",
            ]
        )

    def test_install_agent_systemd_unit_writes_enables_and_restarts(
        self, tmp_path
    ) -> None:
        unit_path = str(tmp_path / "systemd" / "agent.service")
        with (
            mock.patch.object(hv_commands, "write_root_owned_file") as write_mock,
            mock.patch.object(hv_commands, "run_command") as run_mock,
        ):
            hv_commands.install_agent_systemd_unit(
                config_path="/etc/exordos_universal_agent/exordos_universal_agent.conf",
                unit_path=unit_path,
                unit_name="exordos-universal-agent.service",
            )

        write_call = write_mock.call_args[0]
        assert write_call[1] == unit_path
        assert write_mock.call_args.kwargs == {"mode": "644"}
        assert run_mock.call_args_list == [
            mock.call(["sudo", "systemctl", "daemon-reload"]),
            mock.call(
                ["sudo", "systemctl", "enable", "exordos-universal-agent.service"]
            ),
            mock.call(
                ["sudo", "systemctl", "restart", "exordos-universal-agent.service"]
            ),
        ]

    def test_install_agent_systemd_unit_overwrites_a_stale_existing_unit(
        self, tmp_path
    ) -> None:
        """A unit already exists at this path - from either a genuinely
        pre-existing standard agent or a stale earlier run of this same
        code - either way it gets rewritten with the current template
        rather than left untouched."""
        unit_path = tmp_path / "systemd" / "agent.service"
        unit_path.parent.mkdir(parents=True)
        unit_path.write_text("[Unit]\nold stale content\n")

        with (
            mock.patch.object(hv_commands, "write_root_owned_file") as write_mock,
            mock.patch.object(hv_commands, "run_command") as run_mock,
        ):
            hv_commands.install_agent_systemd_unit(
                config_path="/etc/exordos_universal_agent/exordos_universal_agent.conf",
                unit_path=str(unit_path),
                unit_name="exordos-universal-agent.service",
            )

        write_call = write_mock.call_args[0]
        assert write_call[1] == str(unit_path)
        assert write_mock.call_args.kwargs == {"mode": "644"}
        assert run_mock.call_args_list == [
            mock.call(["sudo", "systemctl", "daemon-reload"]),
            mock.call(
                ["sudo", "systemctl", "enable", "exordos-universal-agent.service"]
            ),
            mock.call(
                ["sudo", "systemctl", "restart", "exordos-universal-agent.service"]
            ),
        ]


class TestInstallRawstorPackages:
    """Tests for install_rawstor_packages: downloads and installs the
    given rawstor .deb packages with dependencies via apt-get."""

    def test_downloads_and_installs_each_package(self) -> None:
        version = hv_commands.RAWSTOR_VERSION
        base_url = f"{hv_commands.RAWSTOR_RELEASES_URL}/v{version}"
        deb_dir = "/tmp/rawstor-packages-private"

        with (
            mock.patch.object(hv_commands, "run_command") as run_mock,
            mock.patch.object(hv_commands, "RAWSTOR_ARTIFACT_RUN", ""),
        ):
            run_mock.return_value.stdout = "/tmp/rawstor-packages-private"
            hv_commands.install_rawstor_packages(["librawstor", "rawstor-ost"])

        assert run_mock.call_args_list == [
            mock.call(["mktemp", "-d", "-t", "rawstor-packages-XXXXXXXX"], sudo=False),
            mock.call(
                [
                    "wget",
                    f"{base_url}/librawstor_{version}_amd64.deb",
                    "-O",
                    f"{deb_dir}/librawstor_{version}_amd64.deb",
                ],
                sudo=False,
            ),
            mock.call(
                [
                    "wget",
                    f"{base_url}/rawstor-ost_{version}_amd64.deb",
                    "-O",
                    f"{deb_dir}/rawstor-ost_{version}_amd64.deb",
                ],
                sudo=False,
            ),
            mock.call(
                [
                    "apt-get",
                    "install",
                    "--reinstall",
                    "-y",
                    f"{deb_dir}/librawstor_{version}_amd64.deb",
                    f"{deb_dir}/rawstor-ost_{version}_amd64.deb",
                ],
                env=dict(DEBIAN_FRONTEND="noninteractive"),
                sudo=False,
            ),
            mock.call(["rm", "-rf", "--", deb_dir], sudo=False),
        ]

    def test_passes_sudo_through(self) -> None:
        with (
            mock.patch.object(hv_commands, "run_command") as run_mock,
            mock.patch.object(hv_commands, "RAWSTOR_ARTIFACT_RUN", ""),
        ):
            run_mock.return_value.stdout = "/tmp/rawstor-packages-private"
            hv_commands.install_rawstor_packages(["librawstor"], add_sudo=True)

        assert all(c.kwargs.get("sudo") is True for c in run_mock.call_args_list)


class TestAddLibvirtQemuToRawstorGroup:
    """Tests for add_libvirt_qemu_to_rawstor_group: lets QEMU (always run
    by libvirt as the libvirt-qemu user) connect to rawstor-vhost's
    group-owned, mode-0660 vhost-user sockets."""

    def test_adds_libvirt_qemu_to_the_rawstor_group(self) -> None:
        with mock.patch.object(hv_commands, "run_command") as run_mock:
            hv_commands.add_libvirt_qemu_to_rawstor_group()

        run_mock.assert_called_once_with(
            ["usermod", "-a", "-G", "rawstor", "libvirt-qemu"], sudo=False
        )

    def test_passes_sudo_through(self) -> None:
        with mock.patch.object(hv_commands, "run_command") as run_mock:
            hv_commands.add_libvirt_qemu_to_rawstor_group(add_sudo=True)

        run_mock.assert_called_once_with(
            ["usermod", "-a", "-G", "rawstor", "libvirt-qemu"], sudo=True
        )


class TestInstallAndConfigureRawstor:
    """Tests for install_and_configure_rawstor: `hypervisors init
    `'s job of installing rawstor's packages and granting
        QEMU access to them."""

    def test_installs_packages_then_grants_qemu_access(self) -> None:
        with (
            mock.patch.object(hv_commands, "install_rawstor_packages") as install_mock,
            mock.patch.object(
                hv_commands, "add_libvirt_qemu_to_rawstor_group"
            ) as group_mock,
            mock.patch.object(
                hv_commands, "allow_apparmor_access_to_rawstor_sockets"
            ) as apparmor_mock,
        ):
            hv_commands.install_and_configure_rawstor(add_sudo=True)

        install_mock.assert_called_once_with(["librawstor", "rawstor-vhost"], True)
        group_mock.assert_called_once_with(True)
        apparmor_mock.assert_called_once_with(True)


class TestStoragePoolExists:
    def test_true_when_pool_name_is_in_the_listing(self) -> None:
        result = mock.MagicMock(output="default\ndefault-pool\n")
        with mock.patch.object(hv_commands.run, "runsh") as runsh_mock:
            runsh_mock.return_value.raise_on_result.return_value = result
            assert hv_commands.storage_pool_exists("default-pool") is True

    def test_false_when_pool_name_is_not_in_the_listing(self) -> None:
        result = mock.MagicMock(output="default\n")
        with mock.patch.object(hv_commands.run, "runsh") as runsh_mock:
            runsh_mock.return_value.raise_on_result.return_value = result
            assert hv_commands.storage_pool_exists("default-pool") is False


class TestAgentVenvExists:
    def test_true_only_when_runtime_dependencies_import(self, tmp_path) -> None:
        (tmp_path / "bin").mkdir()
        (tmp_path / "bin/python").touch()
        with (
            mock.patch.object(
                hv_commands, "_agent_venv_path", return_value=str(tmp_path)
            ),
            mock.patch.object(hv_commands, "run_command") as run,
        ):
            run.return_value.returncode = 0
            assert hv_commands.agent_venv_exists("exordos-agent") is True
            run.return_value.returncode = 1
            assert hv_commands.agent_venv_exists("exordos-agent") is False

    def test_false_when_the_venv_directory_is_missing(self, tmp_path) -> None:
        with mock.patch.object(
            hv_commands, "_agent_venv_path", return_value=str(tmp_path / "missing")
        ):
            assert hv_commands.agent_venv_exists("exordos-agent") is False


class TestAllowApparmorAccessToRawstorSockets:
    """Tests for allow_apparmor_access_to_rawstor_sockets: libvirt's
    per-domain AppArmor profile has no rule for a vhostuser disk's unix
    socket, so QEMU's connect() to it is denied unless this drop-in
    grants it explicitly."""

    def test_writes_the_dropin_and_reloads_apparmor(self) -> None:
        with (
            mock.patch.object(hv_commands, "write_root_owned_file") as write_mock,
            mock.patch.object(hv_commands, "run_command") as run_mock,
        ):
            hv_commands.allow_apparmor_access_to_rawstor_sockets()

        write_mock.assert_called_once_with(
            "/run/rawstor/*.sock rw,\n",
            hv_commands.APPARMOR_RAWSTOR_DROPIN_PATH,
            mode="644",
        )
        run_mock.assert_called_once_with(
            ["systemctl", "reload", "apparmor"], sudo=False
        )

    def test_passes_sudo_through(self) -> None:
        with (
            mock.patch.object(hv_commands, "write_root_owned_file"),
            mock.patch.object(hv_commands, "run_command") as run_mock,
        ):
            hv_commands.allow_apparmor_access_to_rawstor_sockets(add_sudo=True)

        run_mock.assert_called_once_with(["systemctl", "reload", "apparmor"], sudo=True)


class TestReadExistingConfig:
    """Tests for _read_existing_config: missing vs present vs root-only
    readable (falls back to sudo cat, matching local_agent_node_uuid's
    established pattern for a root-only-readable path).
    """

    def test_returns_none_when_missing(self, tmp_path) -> None:
        assert hv_commands._read_existing_config(str(tmp_path / "missing")) is None

    def test_reads_content_directly_when_readable(self, tmp_path) -> None:
        config_path = tmp_path / "exordos_universal_agent.conf"
        config_path.write_text("[universal_agent]\n")

        assert (
            hv_commands._read_existing_config(str(config_path)) == "[universal_agent]\n"
        )

    def test_falls_back_to_sudo_cat_on_permission_error(self, tmp_path) -> None:
        config_path = tmp_path / "exordos_universal_agent.conf"
        config_path.write_text("[universal_agent]\n")

        fake_result = mock.MagicMock(stdout="[universal_agent]\nfrom sudo cat\n")
        with (
            mock.patch.object(
                hv_commands, "open", side_effect=PermissionError, create=True
            ),
            mock.patch.object(
                hv_commands, "run_command", return_value=fake_result
            ) as run_mock,
        ):
            content = hv_commands._read_existing_config(str(config_path))

        assert content == "[universal_agent]\nfrom sudo cat\n"
        run_mock.assert_called_once_with(["sudo", "cat", str(config_path)])


class TestWriteAgentConfig:
    """Tests for write_agent_config: fresh-install vs merge-into-existing."""

    @pytest.mark.parametrize("existing_payload", [None, "/custom/payload.json"])
    def test_storage_agent_has_its_own_payload(self, tmp_path, existing_payload):
        config_path = tmp_path / "agent.conf"
        content = "[universal_agent]\ncaps_drivers = LocalPoolAgentDriver\n"
        if existing_payload:
            content += f"payload_path = {existing_payload}\n"
        config_path.write_text(content)
        with mock.patch.object(hv_commands, "write_root_owned_file") as write:
            hv_commands.write_agent_config(
                orch_endpoint="http://core:11011",
                status_endpoint="http://core:11012",
                config_path=str(config_path),
                meta_file="/var/lib/exordos/storage-agent/storage_node_meta.json",
                driver_name="StorageNodeAgentDriver",
                agent_uuid="11111111-1111-1111-1111-111111111111",
            )
        result = write.call_args.args[0]
        expected = existing_payload or "/var/lib/exordos/storage-agent/payload.json"
        assert f"payload_path = {expected}" in result
        assert "uuid = 11111111-1111-1111-1111-111111111111" in result
        assert "LocalPoolAgentDriver" in result
        assert "StorageNodeAgentDriver" in result

    def test_writes_fresh_config_when_none_exists(self, tmp_path) -> None:
        config_path = str(tmp_path / "exordos_universal_agent.conf")
        written = {}

        def fake_run(cmd):
            if cmd[:2] == ["sudo", "install"]:
                written["content"] = open(cmd[4]).read()

        with mock.patch.object(crypto, "run_command", side_effect=fake_run):
            private_key_path = hv_commands.write_agent_config(
                orch_endpoint="http://10.20.0.2:11011",
                status_endpoint="http://10.20.0.2:11012",
                config_path=config_path,
                meta_file="/var/lib/exordos/universal_agent/pool_meta.json",
            )

        assert private_key_path == hv_commands.AGENT_PRIVATE_KEY_PATH
        assert "caps_drivers = LocalPoolAgentDriver" in written["content"]
        assert "orch_endpoint = http://10.20.0.2:11011" in written["content"]

    def test_merges_local_pool_driver_into_existing_config(self, tmp_path) -> None:
        """This host already runs the standard agent for other
        capabilities (it's also a registered compute node): add
        LocalPoolAgentDriver to its caps_drivers, leave orch_endpoint
        and its own private_key_path untouched."""
        config_path = tmp_path / "exordos_universal_agent.conf"
        config_path.write_text(
            "[universal_agent]\n"
            "orch_endpoint = http://core.local.genesis-core.tech:11011\n"
            "status_endpoint = http://core.local.genesis-core.tech:11012\n"
            "private_key_path = /var/lib/exordos/universal_agent/private_key\n"
            "caps_drivers = \n"
            "    SSHKeyCapabilityDriver,\n"
            "    GuestMachineCapabilityDriver\n"
        )
        written = {}

        def fake_run(cmd):
            if cmd[:2] == ["sudo", "install"]:
                written["content"] = open(cmd[4]).read()

        with mock.patch.object(crypto, "run_command", side_effect=fake_run):
            private_key_path = hv_commands.write_agent_config(
                orch_endpoint="http://10.20.0.2:11011",
                status_endpoint="http://10.20.0.2:11012",
                config_path=str(config_path),
                meta_file="/var/lib/exordos/universal_agent/pool_meta.json",
            )

        assert private_key_path == "/var/lib/exordos/universal_agent/private_key"
        content = written["content"]
        assert "SSHKeyCapabilityDriver" in content
        assert "GuestMachineCapabilityDriver" in content
        assert "LocalPoolAgentDriver" in content
        assert "core.local.genesis-core.tech" in content
        assert "[LocalPoolAgentDriver]" in content
        assert "meta_file = /var/lib/exordos/universal_agent/pool_meta.json" in content

    def test_merge_is_idempotent_if_local_pool_driver_already_present(
        self, tmp_path
    ) -> None:
        config_path = tmp_path / "exordos_universal_agent.conf"
        config_path.write_text(
            "[universal_agent]\n"
            "caps_drivers = SSHKeyCapabilityDriver, LocalPoolAgentDriver\n"
        )
        written = {}

        def fake_run(cmd):
            if cmd[:2] == ["sudo", "install"]:
                written["content"] = open(cmd[4]).read()

        with mock.patch.object(crypto, "run_command", side_effect=fake_run):
            hv_commands.write_agent_config(
                orch_endpoint="http://10.20.0.2:11011",
                status_endpoint="http://10.20.0.2:11012",
                config_path=str(config_path),
                meta_file="/var/lib/exordos/universal_agent/pool_meta.json",
            )

        parser = configparser.ConfigParser()
        parser.read_string(written["content"])
        drivers = [
            d.strip()
            for d in parser.get("universal_agent", "caps_drivers").split(",")
            if d.strip()
        ]
        assert drivers.count("LocalPoolAgentDriver") == 1


class TestAgentNamingHelpers:
    """Tests for the per-agent-name path builders."""

    def test_standard_name_maps_to_the_exordos_base_conventions(self) -> None:
        assert (
            hv_commands._agent_venv_path(hv_commands.DEFAULT_AGENT_NAME)
            == "/opt/universal_agent/.venv"
        )
        assert (
            hv_commands._agent_config_path(hv_commands.DEFAULT_AGENT_NAME)
            == "/etc/exordos_universal_agent/exordos_universal_agent.conf"
        )
        assert (
            hv_commands._agent_unit_name(hv_commands.DEFAULT_AGENT_NAME)
            == "exordos-universal-agent.service"
        )
        assert (
            hv_commands._agent_exec_path(hv_commands.DEFAULT_AGENT_NAME, "/x/.venv")
            == hv_commands.STANDARD_AGENT_BIN_SYMLINK
        )

    def test_custom_name_gets_parallel_paths_and_no_symlink(self) -> None:
        assert hv_commands._agent_venv_path("hyper1_pool") == "/opt/hyper1_pool/.venv"
        assert (
            hv_commands._agent_config_path("hyper1_pool")
            == "/etc/exordos_universal_agent/exordos_hyper1_pool.conf"
        )
        assert (
            hv_commands._agent_unit_name("hyper1_pool") == "exordos-hyper1-pool.service"
        )
        assert (
            hv_commands._agent_exec_path("hyper1_pool", "/opt/hyper1_pool/.venv")
            == "/opt/hyper1_pool/.venv/bin/exordos-universal-agent"
        )


class TestEndpointIdentity:
    """Tests for _endpoint_identity: resolving a URL's host to an IP so
    a DNS name and the literal IP it resolves to compare equal.
    """

    def test_resolves_hostname_to_ip(self) -> None:
        with mock.patch.object(
            hv_commands.socket, "gethostbyname", return_value="10.100.0.2"
        ):
            assert hv_commands._endpoint_identity(
                "http://core.local.genesis-core.tech:11011"
            ) == ("10.100.0.2", 11011)

    def test_falls_back_to_raw_hostname_when_resolution_fails(self) -> None:
        with mock.patch.object(
            hv_commands.socket, "gethostbyname", side_effect=OSError
        ):
            assert hv_commands._endpoint_identity("http://unresolvable:11011") == (
                "unresolvable",
                11011,
            )

    def test_empty_host_is_not_resolved(self) -> None:
        # socket.gethostbyname("") resolves to "0.0.0.0" instead of
        # raising - resolving it would make two differently-broken
        # (hostless) endpoints compare equal, defeating the "erring
        # towards different core" default.
        with mock.patch.object(
            hv_commands.socket, "gethostbyname"
        ) as gethostbyname_mock:
            identity = hv_commands._endpoint_identity("http:///no-host-here")

        gethostbyname_mock.assert_not_called()
        assert identity == ("", None)


class TestResolveAgentInstallTarget:
    """Tests for resolve_agent_install_target: fresh/matching vs a
    foreign agent already configured for a different core.
    """

    def test_no_existing_config_resolves_the_named_paths(self, tmp_path) -> None:
        config_path = str(tmp_path / "exordos_universal_agent.conf")
        with mock.patch.object(hv_commands, "AGENT_CONFIG_DIR", str(tmp_path)):
            target = hv_commands.resolve_agent_install_target(
                agent_name=hv_commands.DEFAULT_AGENT_NAME,
                orch_endpoint="http://10.20.0.2:11011",
                status_endpoint="http://10.20.0.2:11012",
            )

        assert target.config_path == config_path
        assert target.venv_path == "/opt/universal_agent/.venv"
        assert target.exec_path == hv_commands.STANDARD_AGENT_BIN_SYMLINK

    def test_existing_config_for_the_same_core_is_accepted(self, tmp_path) -> None:
        config_path = tmp_path / "exordos_universal_agent.conf"
        config_path.write_text(
            "[universal_agent]\n"
            "orch_endpoint = http://10.20.0.2:11011\n"
            "status_endpoint = http://10.20.0.2:11012\n"
        )
        with mock.patch.object(hv_commands, "AGENT_CONFIG_DIR", str(tmp_path)):
            target = hv_commands.resolve_agent_install_target(
                agent_name=hv_commands.DEFAULT_AGENT_NAME,
                orch_endpoint="http://10.20.0.2:11011",
                status_endpoint="http://10.20.0.2:11012",
            )

        assert target.config_path == str(config_path)

    def test_dns_name_and_literal_ip_for_the_same_core_are_accepted(
        self, tmp_path
    ) -> None:
        """The exordos-base image's own agent config points at a DNS
        name (e.g. core.local.genesis-core.tech); this code computes a
        literal IP from --endpoint. Both must be recognized as the same
        core when the name resolves to that IP, not rejected as a
        string mismatch."""
        config_path = tmp_path / "exordos_universal_agent.conf"
        config_path.write_text(
            "[universal_agent]\n"
            "orch_endpoint = http://core.local.genesis-core.tech:11011\n"
            "status_endpoint = http://core.local.genesis-core.tech:11012\n"
        )
        with (
            mock.patch.object(hv_commands, "AGENT_CONFIG_DIR", str(tmp_path)),
            mock.patch.object(
                hv_commands.socket, "gethostbyname", return_value="10.100.0.2"
            ),
        ):
            target = hv_commands.resolve_agent_install_target(
                agent_name=hv_commands.DEFAULT_AGENT_NAME,
                orch_endpoint="http://10.100.0.2:11011",
                status_endpoint="http://10.100.0.2:11012",
            )

        assert target.config_path == str(config_path)

    def test_existing_config_for_a_different_core_raises(self, tmp_path) -> None:
        """A machine that's also a compute node of some other, unrelated
        exordos deployment must not have its agent silently
        reconfigured to point at our core instead."""
        config_path = tmp_path / "exordos_universal_agent.conf"
        config_path.write_text(
            "[universal_agent]\n"
            "orch_endpoint = http://core.local.genesis-core.tech:11011\n"
            "status_endpoint = http://core.local.genesis-core.tech:11012\n"
        )
        with (
            mock.patch.object(hv_commands, "AGENT_CONFIG_DIR", str(tmp_path)),
            mock.patch.object(hv_commands.socket, "gethostbyname", side_effect=OSError),
            pytest.raises(click.ClickException, match="different core"),
        ):
            hv_commands.resolve_agent_install_target(
                agent_name=hv_commands.DEFAULT_AGENT_NAME,
                orch_endpoint="http://10.20.0.2:11011",
                status_endpoint="http://10.20.0.2:11012",
            )


class TestZfsSnapshotCommands:
    @pytest.mark.parametrize("output", [b"pool/b@s2\npool/a@s1\n", b""])
    def test_snapshot_list_lists_all_snapshots(self, output):
        with mock.patch.object(
            backup_commands.subprocess, "check_output", return_value=output
        ) as listing:
            result = testing.CliRunner().invoke(backup_commands.snapshot_list_cmd)
        assert result.exit_code == 0
        listing.assert_called_once_with(
            ["sudo", "zfs", "list", "-H", "-t", "snapshot", "-o", "name"]
        )
        if output:
            assert result.output == "pool/a@s1\npool/b@s2\n"
        else:
            assert "No ZFS snapshots found" in result.output

    @pytest.mark.parametrize("args", [[], ["--all", "pool/a@s1"]])
    def test_snapshot_delete_rejects_invalid_selection(self, args):
        with mock.patch.object(backup_commands.subprocess, "check_output") as listing:
            result = testing.CliRunner().invoke(
                backup_commands.snapshot_delete_cmd, args
            )
        assert result.exit_code == 2
        listing.assert_not_called()

    @pytest.mark.parametrize(
        "args,answer,expected",
        [
            (["--all", "--yes"], None, ["pool/a@s1", "pool/b@s2"]),
            (["pool/a@s1", "pool/a@s1", "--yes"], None, ["pool/a@s1"]),
            (["--all"], "y\n", ["pool/a@s1", "pool/b@s2"]),
            (["--all"], "n\n", []),
            (["pool/a@s1", "pool/missing@s1", "--yes"], None, []),
        ],
    )
    def test_snapshot_delete_only_destroys_selected_confirmed_snapshots(
        self, args, answer, expected
    ):
        with (
            mock.patch.object(
                backup_commands.subprocess,
                "check_output",
                return_value=b"pool/b@s2\npool/a@s1\n",
            ),
            mock.patch.object(backup_commands.subprocess, "check_call") as destroy,
        ):
            result = testing.CliRunner().invoke(
                backup_commands.snapshot_delete_cmd, args, input=answer
            )
        assert result.exit_code == (
            0 if expected else (2 if "pool/missing@s1" in args else 1)
        )
        assert destroy.call_args_list == [
            mock.call(["sudo", "zfs", "destroy", name]) for name in expected
        ]

    def test_snapshot_delete_all_handles_empty_list(self):
        with (
            mock.patch.object(
                backup_commands.subprocess, "check_output", return_value=b""
            ),
            mock.patch.object(backup_commands.subprocess, "check_call") as destroy,
        ):
            result = testing.CliRunner().invoke(
                backup_commands.snapshot_delete_cmd, ["--all"]
            )
        assert result.exit_code == 0
        assert "No ZFS snapshots found" in result.output
        destroy.assert_not_called()


class TestRawstorArtifacts:
    def test_default_packages_and_wheel_use_release_assets(self):
        with mock.patch.object(hv_commands, "run_command") as run:
            run.return_value.stdout = "/tmp/rawstor-packages-private"
            hv_commands.install_rawstor_packages(["librawstor", "rawstor-vhost"])
            wheel = hv_commands.prepare_rawstor_wheel()
        downloads = [c.args[0][1] for c in run.call_args_list if c.args[0][0] == "wget"]
        base = "https://github.com/rawstor/librawstor/releases/download/v0.3.8/"
        assert downloads == [
            base + "librawstor_0.3.8_amd64.deb",
            base + "rawstor-vhost_0.3.8_amd64.deb",
        ]
        assert (
            wheel
            == base
            + "rawstor-0.3.8-cp39-abi3-manylinux1_x86_64.manylinux_2_5_x86_64.whl"
        )

    def test_ci_artifact_packages_use_the_pinned_run_and_install_dependencies(self):
        with (
            mock.patch.object(hv_commands, "RAWSTOR_VERSION", "99.0.0"),
            mock.patch.object(hv_commands, "RAWSTOR_ARTIFACT_RUN", "44297955553"),
            mock.patch.object(
                hv_commands,
                "RAWSTOR_DEB_URL",
                "https://nightly.link/rawstor/librawstor/actions/artifacts/14425078163.zip",
            ),
            mock.patch.object(hv_commands, "run_command") as run,
        ):
            run.return_value.stdout = "/tmp/rawstor-packages-private"
            hv_commands.install_rawstor_packages(["librawstor", "rawstor-ost"], True)
        commands = [c.args[0] for c in run.call_args_list]
        assert [
            "wget",
            "https://nightly.link/rawstor/librawstor/actions/artifacts/14425078163.zip",
            "-O",
            "/tmp/rawstor-packages-private/librawstor.deb.zip",
        ] in commands
        assert [
            "python3",
            "-m",
            "zipfile",
            "-e",
            "/tmp/rawstor-packages-private/librawstor.deb.zip",
            "/tmp/rawstor-packages-private",
        ] in commands
        assert commands[-2] == [
            "apt-get",
            "install",
            "--reinstall",
            "-y",
            "/tmp/rawstor-packages-private/librawstor_99.0.0_amd64.deb",
            "/tmp/rawstor-packages-private/rawstor-ost_99.0.0_amd64.deb",
        ]

    def test_ci_wheel_is_extracted_before_pip_installs_it(self):
        with (
            mock.patch.object(hv_commands, "RAWSTOR_ARTIFACT_RUN", "44297955553"),
            mock.patch.object(hv_commands, "RAWSTOR_WHEEL_VERSION", "99.0.0+0.eee4365"),
            mock.patch.object(
                hv_commands,
                "RAWSTOR_WHEEL_URL",
                "https://nightly.link/rawstor/librawstor/actions/artifacts/14425391229.zip",
            ),
            mock.patch.object(
                hv_commands.tempfile, "mkdtemp", return_value="/tmp/rawstor-wheel-test"
            ),
            mock.patch.object(hv_commands, "run_command") as run,
        ):
            wheel = hv_commands.prepare_rawstor_wheel()
        assert wheel.endswith(
            "rawstor-99.0.0+0.eee4365-cp39-abi3-manylinux1_x86_64.manylinux_2_5_x86_64.whl"
        )
        assert [
            "wget",
            "https://nightly.link/rawstor/librawstor/actions/artifacts/14425391229.zip",
            "-O",
            "/tmp/rawstor-wheel-test/python3-rawstor.whl.zip",
        ] in [mock.call.args[0] for mock.call in run.call_args_list]
        assert run.call_args.args[0][:4] == ["python3", "-m", "zipfile", "-e"]


def test_rawstor_package_staging_is_removed_after_download_failure():
    def command(args, **kwargs):
        if args[0] == "wget":
            raise RuntimeError("download failed")
        return mock.MagicMock(stdout="/tmp/rawstor-packages-private\n")

    with mock.patch.object(hv_commands, "run_command", side_effect=command) as run:
        with pytest.raises(RuntimeError, match="download failed"):
            hv_commands.install_rawstor_packages(["librawstor"], add_sudo=True)
    assert run.call_args == mock.call(
        ["rm", "-rf", "--", "/tmp/rawstor-packages-private"], sudo=True
    )
