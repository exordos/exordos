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
from unittest import mock
import uuid as sys_uuid

from click.testing import CliRunner

from exordos.cmd.compute.nodes import commands as nodes_commands
from exordos.common import cmd_context


def _obj() -> cmd_context.ContextObject:
    return cmd_context.ContextObject(
        auth_data={"endpoint": "http://10.20.0.2/api/core"},
        cfg_path=None,
        developer_key_path=None,
        cfg={},
        need_update=None,
    )


class TestAddCmdDiskSpec:
    """`--disk-type` (disk_kind) was replaced by --tier/--ephemeral,
    matching RootDiskSpec's real tier/ephemeral fields directly.
    """

    def test_defaults_to_warm_and_ephemeral(self) -> None:
        runner = CliRunner()
        with (
            mock.patch.object(nodes_commands.base_client, "get_user_api_client"),
            mock.patch.object(nodes_commands.base_client, "add_entity") as add_mock,
        ):
            add_mock.return_value = {"status": "NEW"}
            result = runner.invoke(
                nodes_commands.add_cmd,
                [
                    "--project-id",
                    str(sys_uuid.uuid4()),
                    "--image",
                    "ubuntu_24.04",
                ],
                obj=_obj(),
            )

        assert result.exit_code == 0, result.output
        data = add_mock.call_args.args[2]
        assert data["disk_spec"]["tier"] == "WARM"
        assert data["disk_spec"]["ephemeral"] is True
        assert "disk_kind" not in data["disk_spec"]

    def test_tier_and_ephemeral_are_forwarded(self) -> None:
        runner = CliRunner()
        with (
            mock.patch.object(nodes_commands.base_client, "get_user_api_client"),
            mock.patch.object(nodes_commands.base_client, "add_entity") as add_mock,
        ):
            add_mock.return_value = {"status": "NEW"}
            result = runner.invoke(
                nodes_commands.add_cmd,
                [
                    "--project-id",
                    str(sys_uuid.uuid4()),
                    "--image",
                    "ubuntu_24.04",
                    "--tier",
                    "HOT",
                    "--ephemeral",
                ],
                obj=_obj(),
            )

        assert result.exit_code == 0, result.output
        data = add_mock.call_args.args[2]
        assert data["disk_spec"]["tier"] == "HOT"
        assert data["disk_spec"]["ephemeral"] is True


def test_root_disk_resize_preserves_placement_and_other_disks():
    uuid = str(sys_uuid.uuid4())
    disks = {
        "kind": "disks",
        "disks": [
            {
                "image": "https://example.com/root.raw",
                "size": 10,
                "tier": "COLD",
                "ephemeral": False,
            },
            {"image": None, "size": 5, "tier": "HOT", "ephemeral": True},
        ],
    }
    with (
        mock.patch.object(nodes_commands.base_client, "get_user_api_client"),
        mock.patch.object(
            nodes_commands.base_client,
            "get_entity",
            return_value={"uuid": uuid, "disk_spec": disks},
        ),
        mock.patch.object(
            nodes_commands.base_client,
            "update_entity",
            return_value={"status": "IN_PROGRESS"},
        ) as update,
        mock.patch.object(nodes_commands.table, "show_data"),
    ):
        result = CliRunner().invoke(
            nodes_commands.update_cmd, ["-u", uuid, "--root-disk", "20"], obj=_obj()
        )
    assert result.exit_code == 0, result.output
    spec = update.call_args.args[3]["disk_spec"]
    assert spec["disks"][0] == {
        "image": "https://example.com/root.raw",
        "size": 20,
        "tier": "COLD",
        "ephemeral": False,
    }
    assert spec["disks"][1]["size"] == 5
