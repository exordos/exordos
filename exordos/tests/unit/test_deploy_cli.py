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
from __future__ import annotations

import contextlib
import ipaddress
import json
import pathlib
from unittest import mock
import uuid as sys_uuid

from bazooka import exceptions as bazooka_exc
import click
from click import testing
import pytest

from exordos.cmd.deploy import commands as deploy_commands
from exordos.common import cmd_context
from exordos.repo import utils as repo_utils


def _make_build_output(tmp_path: pathlib.Path) -> pathlib.Path:
    elements_dir = tmp_path / "output" / "exordos-elements"
    elements_dir.mkdir(parents=True)
    inventory = {
        "elements": {
            "foo": {
                "1.0.0": {
                    "name": "foo",
                    "version": "1.0.0",
                    "images": [],
                    "manifests": [],
                    "configs": [],
                    "templates": [],
                    "artifacts": [],
                }
            }
        }
    }
    (elements_dir / "inventory.json").write_text(json.dumps(inventory))
    return tmp_path / "output"


def _obj() -> cmd_context.ContextObject:
    return cmd_context.ContextObject(
        auth_data={"endpoint": "http://10.20.0.2:11010"},
        cfg_path=None,
        developer_key_path=None,
        cfg={},
        need_update=None,
    )


class TestLoadBuildInventory:
    def test_missing_build_raises(self, tmp_path: pathlib.Path) -> None:
        with pytest.raises(click.ClickException, match="Run `exordos build` first"):
            deploy_commands._load_build_inventory(tmp_path / "output")

    def test_loads_inventory(self, tmp_path: pathlib.Path) -> None:
        output_dir = _make_build_output(tmp_path)
        result = deploy_commands._load_build_inventory(output_dir)
        assert list(result.keys()) == ["foo"]
        assert list(result["foo"].keys()) == ["1.0.0"]


class TestIsLocalRealm:
    def test_no_current_realm_returns_false(self) -> None:
        assert deploy_commands._is_local_realm({}) is False

    def test_no_realm_config_returns_false(self) -> None:
        assert deploy_commands._is_local_realm({"current-realm": "foo"}) is False

    def test_not_local_returns_false(self) -> None:
        config = {"current-realm": "foo", "realms": {"foo": {"local": False}}}
        assert deploy_commands._is_local_realm(config) is False

    def test_local_without_cidr_returns_true(self) -> None:
        config = {"current-realm": "foo", "realms": {"foo": {"local": True}}}
        assert deploy_commands._is_local_realm(config) is True

    def test_local_with_cidr_and_matching_ip_returns_true(self) -> None:
        config = {
            "current-realm": "foo",
            "realms": {"foo": {"local": True, "meta": {"cidr": "10.20.0.0/22"}}},
        }
        with mock.patch.object(
            deploy_commands,
            "_find_local_ip_in_network",
            return_value=ipaddress.IPv4Address("10.20.0.5"),
        ):
            assert deploy_commands._is_local_realm(config) is True

    def test_local_with_cidr_but_no_matching_ip_returns_false(self) -> None:
        config = {
            "current-realm": "foo",
            "realms": {"foo": {"local": True, "meta": {"cidr": "10.20.0.0/22"}}},
        }
        with mock.patch.object(
            deploy_commands, "_find_local_ip_in_network", return_value=None
        ):
            assert deploy_commands._is_local_realm(config) is False


class TestGetLocalHostBind:
    def test_no_realm_raises(self) -> None:
        with pytest.raises(click.ClickException, match="Unable to determine"):
            deploy_commands._get_local_host_bind({})

    def test_realm_with_cidr_and_matching_ip_returns_ip(self) -> None:
        config = {
            "current-realm": "foo",
            "realms": {"foo": {"meta": {"cidr": "10.20.0.0/22"}}},
        }
        with mock.patch.object(
            deploy_commands,
            "_find_local_ip_in_network",
            return_value=ipaddress.IPv4Address("10.20.0.5"),
        ):
            assert deploy_commands._get_local_host_bind(config) == "10.20.0.5"

    def test_realm_with_cidr_but_no_matching_ip_raises(self) -> None:
        config = {
            "current-realm": "foo",
            "realms": {"foo": {"meta": {"cidr": "10.20.0.0/22"}}},
        }
        with mock.patch.object(
            deploy_commands, "_find_local_ip_in_network", return_value=None
        ):
            with pytest.raises(click.ClickException, match="Unable to determine"):
                deploy_commands._get_local_host_bind(config)


class TestFindOrUpdateRepository:
    def test_creates_when_missing_and_project_id_given(self) -> None:
        client = mock.MagicMock()
        client.filter.return_value = []
        project_id = sys_uuid.uuid4()

        with mock.patch.object(
            deploy_commands.base_client,
            "add_entity",
            return_value={"uuid": "new"},
        ) as add_entity:
            result = repo_utils.ensure_repository(
                client,
                "exordos-dev-repo",
                {"kind": "nginx", "url": "http://host:1/exordos-elements/"},
                project_id,
                4096,
                sync_mode="copy",
            )

        assert result == {"uuid": "new"}
        _, _, data = add_entity.call_args[0]
        assert data["project_id"] == str(project_id)
        assert data["driver_spec"] == {
            "kind": "nginx",
            "url": "http://host:1/exordos-elements/",
        }
        assert data["sync_mode"] == "copy"
        # The dev repo must not carry a live refresh timer: its driver_spec
        # points at an ephemeral server, so a non-zero rate becomes a retry
        # storm against a dead URL. 0 is the core's "disabled" sentinel.
        assert data["refresh_rate"] == 0

    def test_creates_when_missing_with_default_project_id(self) -> None:
        client = mock.MagicMock()
        client.filter.return_value = []
        project_id = sys_uuid.UUID(int=0)

        with mock.patch.object(
            deploy_commands.base_client,
            "add_entity",
            return_value={"uuid": "new"},
        ) as add_entity:
            result = repo_utils.ensure_repository(
                client,
                "exordos-dev-repo",
                {"kind": "nginx", "url": "http://host/"},
                project_id,
                4096,
                sync_mode="copy",
            )

        assert result == {"uuid": "new"}
        _, _, data = add_entity.call_args[0]
        assert data["project_id"] == str(project_id)

    def test_updates_existing(self) -> None:
        client = mock.MagicMock()
        client.filter.return_value = [{"uuid": "existing"}]

        with mock.patch.object(
            deploy_commands.base_client,
            "update_entity",
            return_value={"uuid": "existing"},
        ) as update_entity:
            result = repo_utils.ensure_repository(
                client,
                "exordos-dev-repo",
                {"kind": "nginx", "url": "http://host/"},
                None,
                100,
                sync_mode="lazy",
            )

        assert result == {"uuid": "existing"}
        args, _ = update_entity.call_args
        assert args[2] == "existing"
        assert args[3]["priority"] == 100
        assert args[3]["sync_mode"] == "lazy"
        # Re-pointing an existing dev repo must keep refresh disabled.
        assert args[3]["refresh_rate"] == 0

    def test_multiple_matches_raises(self) -> None:
        client = mock.MagicMock()
        client.filter.return_value = [{"uuid": "a"}, {"uuid": "b"}]
        with pytest.raises(click.ClickException, match="Multiple repositories"):
            repo_utils.ensure_repository(
                client,
                "exordos-dev-repo",
                {"kind": "nginx", "url": "http://host/"},
                None,
                100,
                sync_mode="lazy",
            )


class TestWaitForRepositoryActive:
    def test_returns_when_active(self) -> None:
        client = mock.MagicMock()
        client.get.return_value = {"status": "ACTIVE"}
        repo_utils.wait_for_repository_active(client, str(sys_uuid.uuid4()), timeout=5)

    def test_raises_on_error_status(self) -> None:
        client = mock.MagicMock()
        client.get.return_value = {"status": "ERROR"}
        with pytest.raises(click.ClickException, match="is ERROR"):
            repo_utils.wait_for_repository_active(
                client, str(sys_uuid.uuid4()), timeout=5
            )

    def test_times_out_while_new(self) -> None:
        client = mock.MagicMock()
        client.get.return_value = {"status": "NEW"}
        with pytest.raises(click.ClickException, match="Timed out"):
            repo_utils.wait_for_repository_active(
                client, str(sys_uuid.uuid4()), timeout=-1
            )


class TestDoUpload:
    @staticmethod
    def _manifest(tmp_path: pathlib.Path) -> pathlib.Path:
        manifest = tmp_path / "foo.yaml"
        manifest.write_text("name: foo\nversion: 1.0.0\n")
        return manifest

    def test_uploads_once_repository_is_active(self, tmp_path: pathlib.Path) -> None:
        client = mock.MagicMock()
        client.get.return_value = {"status": "ACTIVE"}
        with mock.patch.object(repo_utils.base_client, "action_entity") as action:
            repo_utils.do_upload(
                client, str(sys_uuid.uuid4()), self._manifest(tmp_path)
            )
        assert action.call_count == 1

    def test_does_not_upload_into_a_new_repository(
        self, tmp_path: pathlib.Path
    ) -> None:
        client = mock.MagicMock()
        client.get.return_value = {"status": "NEW"}
        with mock.patch.object(repo_utils.base_client, "action_entity") as action:
            with pytest.raises(click.ClickException, match="Timed out"):
                repo_utils.do_upload(
                    client, str(sys_uuid.uuid4()), self._manifest(tmp_path), timeout=-1
                )
        action.assert_not_called()


def test_cleanup_existing_repo_elements_filters_by_repository_uri() -> None:
    repo_uuid = str(sys_uuid.uuid4())
    client = mock.MagicMock()
    client.filter.return_value = []

    deploy_commands._cleanup_existing_repo_elements(
        client, {"uuid": repo_uuid}, "foo", "1.0.0", timeout=5, force=False
    )

    client.filter.assert_called_once_with(
        "/v1/repo/elements/",
        name="foo",
        version="1.0.0",
        repository=f"/v1/repo/repositories/{repo_uuid}",
    )


class TestWaitForRepoElement:
    def test_returns_matching_element(self) -> None:
        repo_uuid = str(sys_uuid.uuid4())
        client = mock.MagicMock()
        client.filter.return_value = [
            {
                "name": "foo",
                "version": "1.0.0",
                "uuid": "e1",
                "status": "AVAILABLE",
                "repository": f"/v1/repo/repositories/{repo_uuid}",
            }
        ]
        result = repo_utils.wait_for_repo_element(
            client, repo_uuid, "foo", "1.0.0", "AVAILABLE", timeout=5
        )
        assert result["uuid"] == "e1"

    def test_times_out_when_not_found(self) -> None:
        client = mock.MagicMock()
        client.filter.return_value = []
        with pytest.raises(click.ClickException, match="Timed out"):
            repo_utils.wait_for_repo_element(
                client, "repo-uuid", "foo", "1.0.0", "AVAILABLE", timeout=-1
            )


def _bad_request(text: str) -> bazooka_exc.BadRequestError:
    cause = mock.MagicMock()
    cause.response.status_code = 400
    cause.response.text = text
    return bazooka_exc.BadRequestError(cause)


class TestInstallElement:
    def test_install_element_success(self) -> None:
        client = mock.MagicMock()
        repo_utils.install_element(client, "e1")
        client.do_action.assert_called_once()

    def test_install_element_already_installed(self) -> None:
        client = mock.MagicMock()
        client.do_action.side_effect = _bad_request(
            '{"type":"ValidateException","code":10000001,'
            '"message":"validate error: Element must be uninstalled"}'
        )
        repo_utils.install_element(client, "e1")

    def test_install_element_other_bad_request(self) -> None:
        client = mock.MagicMock()
        client.do_action.side_effect = _bad_request('{"message":"other error"}')
        with pytest.raises(bazooka_exc.BadRequestError):
            repo_utils.install_element(client, "e1")


class TestWaitForElementActive:
    @pytest.mark.parametrize("code", [502, 503, 504])
    def test_retries_gateway_errors_and_resets_active_streak(self, code) -> None:
        cause = mock.MagicMock()
        cause.response.status_code = code
        client = mock.MagicMock()
        active = [{"name": "core", "status": "ACTIVE"}]
        client.filter.side_effect = [
            active,
            bazooka_exc.BaseHTTPException(cause),
            active,
            active,
        ]
        with mock.patch("exordos.repo.utils.time.sleep"):
            repo_utils.wait_for_element_active(
                client, "core", "1.0.0", timeout=30, stable_checks=2
            )
        assert client.filter.call_count == 4

    @pytest.mark.parametrize("code", [400, 401, 403, 500])
    def test_does_not_retry_other_http_errors(self, code) -> None:
        cause = mock.MagicMock()
        cause.response.status_code = code
        client = mock.MagicMock()
        client.filter.side_effect = bazooka_exc.BaseHTTPException(cause)
        with pytest.raises(bazooka_exc.BaseHTTPException):
            repo_utils.wait_for_element_active(client, "core", "1.0.0", timeout=30)
        assert client.filter.call_count == 1

    def test_returns_when_active(self) -> None:
        client = mock.MagicMock()
        client.filter.return_value = [{"name": "foo", "status": "ACTIVE"}]
        repo_utils.wait_for_element_active(client, "foo", "1.0.0", timeout=5)

    def test_waits_for_api_after_core_restart(self):
        import requests

        response = requests.Response()
        response.status_code = 502
        unavailable = bazooka_exc.BaseHTTPException(
            requests.HTTPError(response=response)
        )
        client = mock.MagicMock()
        client.filter.side_effect = [
            [{"status": "ACTIVE"}],
            unavailable,
            requests.ConnectionError("core restarting"),
            [{"status": "ACTIVE"}],
            [{"status": "ACTIVE"}],
        ]
        with mock.patch("exordos.repo.utils.time.sleep"):
            repo_utils.wait_for_element_active(
                client, "core", "dev", 30, stable_checks=2
            )
        assert client.filter.call_count == 5

    def test_unavailable_api_still_obeys_deadline(self):
        import requests

        client = mock.MagicMock()
        client.filter.side_effect = requests.ConnectionError("core restarting")
        with pytest.raises(click.ClickException, match="Timed out"):
            repo_utils.wait_for_element_active(client, "core", "dev", timeout=-1)

    def test_raises_on_error_status(self) -> None:
        client = mock.MagicMock()
        client.filter.return_value = [{"name": "foo", "status": "ERROR"}]
        with pytest.raises(click.ClickException, match="failed to install"):
            repo_utils.wait_for_element_active(client, "foo", "1.0.0", timeout=5)

    def test_times_out(self) -> None:
        client = mock.MagicMock()
        client.filter.return_value = [{"name": "foo", "status": "IN_PROGRESS"}]
        with pytest.raises(click.ClickException, match="Timed out"):
            repo_utils.wait_for_element_active(client, "foo", "1.0.0", timeout=-1)

    def test_stable_checks_returns_after_consecutive_active(self) -> None:
        client = mock.MagicMock()
        client.filter.return_value = [{"name": "foo", "status": "ACTIVE"}]
        with mock.patch("exordos.repo.utils.time.sleep"):
            repo_utils.wait_for_element_active(
                client, "foo", "1.0.0", timeout=30, stable_checks=3
            )
        assert client.filter.call_count == 3

    def test_stable_checks_resets_on_non_active(self) -> None:
        statuses = [
            {"name": "foo", "status": "ACTIVE"},
            {"name": "foo", "status": "ACTIVE"},
            {"name": "foo", "status": "IN_PROGRESS"},
            {"name": "foo", "status": "ACTIVE"},
            {"name": "foo", "status": "ACTIVE"},
            {"name": "foo", "status": "ACTIVE"},
        ]
        client = mock.MagicMock()
        client.filter.side_effect = [
            [{"name": "foo", "status": s["status"]}] for s in statuses
        ]
        with mock.patch("exordos.repo.utils.time.sleep"):
            repo_utils.wait_for_element_active(
                client, "foo", "1.0.0", timeout=30, stable_checks=3
            )
        assert client.filter.call_count == 6


class TestDeployCmdPushMode:
    def test_rejects_non_http_driver(self, tmp_path: pathlib.Path) -> None:
        output_dir = _make_build_output(tmp_path)
        fake_driver = mock.MagicMock()
        fake_driver.elements_path = str(tmp_path / "some" / "local" / "path")

        runner = testing.CliRunner()
        with (
            mock.patch.object(
                deploy_commands.base_client,
                "get_user_api_client",
                return_value=mock.MagicMock(),
            ),
            mock.patch.object(
                deploy_commands.repo_utils,
                "load_repo_driver_from_settings",
                return_value=fake_driver,
            ),
            mock.patch.object(deploy_commands.repo_utils, "do_push") as do_push_mock,
        ):
            result = runner.invoke(
                deploy_commands.deploy_cmd,
                ["-e", str(output_dir), "-t", "my-target"],
                obj=_obj(),
            )

        assert result.exit_code != 0
        assert "network-reachable" in result.output
        do_push_mock.assert_called_once()

    def test_pushes_then_deploys_when_http(self, tmp_path: pathlib.Path) -> None:
        output_dir = _make_build_output(tmp_path)
        fake_driver = mock.MagicMock()
        fake_driver.elements_path = "http://repo.example.com/exordos-elements"

        runner = testing.CliRunner()
        with (
            mock.patch.object(
                deploy_commands.base_client,
                "get_user_api_client",
                return_value=mock.MagicMock(),
            ),
            mock.patch.object(
                deploy_commands.repo_utils,
                "load_repo_driver_from_settings",
                return_value=fake_driver,
            ),
            mock.patch.object(deploy_commands.repo_utils, "do_push") as do_push_mock,
            mock.patch.object(
                deploy_commands.repo_utils,
                "ensure_repository",
                return_value={"uuid": "repo-uuid"},
            ) as find_repo_mock,
            mock.patch.object(
                deploy_commands, "_deploy_element"
            ) as deploy_elements_mock,
        ):
            result = runner.invoke(
                deploy_commands.deploy_cmd,
                ["-e", str(output_dir), "-t", "my-target"],
                obj=_obj(),
            )

        assert result.exit_code == 0, result.output
        do_push_mock.assert_called_once()
        find_repo_mock.assert_called_once()
        assert find_repo_mock.call_args[0][2] == {
            "kind": "nginx",
            "url": "http://repo.example.com/exordos-elements/",
        }
        assert find_repo_mock.call_args[1]["sync_mode"] == "lazy"
        deploy_elements_mock.assert_called_once()

    def _invoke_push_mode(
        self, output_dir: pathlib.Path, args: list[str], deploy_side_effect=None
    ):
        fake_driver = mock.MagicMock()
        fake_driver.elements_path = "http://repo.example.com/exordos-elements"
        with (
            mock.patch.object(
                deploy_commands.base_client,
                "get_user_api_client",
                return_value=mock.MagicMock(),
            ),
            mock.patch.object(
                deploy_commands.repo_utils,
                "load_repo_driver_from_settings",
                return_value=fake_driver,
            ),
            mock.patch.object(deploy_commands.repo_utils, "do_push"),
            mock.patch.object(
                deploy_commands.repo_utils,
                "ensure_repository",
                return_value={"uuid": "repo-uuid"},
            ),
            mock.patch.object(
                deploy_commands, "_deploy_element", side_effect=deploy_side_effect
            ),
        ):
            return testing.CliRunner().invoke(
                deploy_commands.deploy_cmd,
                ["-e", str(output_dir), "-t", "my-target", *args],
                obj=_obj(),
            )

    def test_deploy_cmd_delete_output(self, tmp_path: pathlib.Path) -> None:
        output_dir = _make_build_output(tmp_path)
        result = self._invoke_push_mode(output_dir, ["--delete-output"])
        assert result.exit_code == 0, result.output
        assert not output_dir.exists()

    def test_deploy_cmd_keeps_output_by_default(self, tmp_path: pathlib.Path) -> None:
        output_dir = _make_build_output(tmp_path)
        result = self._invoke_push_mode(output_dir, [])
        assert result.exit_code == 0, result.output
        assert output_dir.exists()

    def test_deploy_cmd_delete_output_keeps_dir_on_failure(
        self, tmp_path: pathlib.Path
    ) -> None:
        output_dir = _make_build_output(tmp_path)
        result = self._invoke_push_mode(
            output_dir,
            ["--delete-output"],
            deploy_side_effect=click.ClickException("install failed"),
        )
        assert result.exit_code != 0
        assert output_dir.exists()


class TestDeployCmdRealmValidation:
    def test_invalid_realm_raises(self, tmp_path: pathlib.Path) -> None:
        output_dir = _make_build_output(tmp_path)

        runner = testing.CliRunner()
        result = runner.invoke(
            deploy_commands.deploy_cmd,
            ["-e", str(output_dir), "--realm", "nonexistent"],
            obj=_obj(),
        )

        assert result.exit_code != 0
        assert "Realm 'nonexistent' not found" in result.output


class TestDeployCmdLocalMode:
    def test_errors_without_local_realm(self, tmp_path: pathlib.Path) -> None:
        output_dir = _make_build_output(tmp_path)

        runner = testing.CliRunner()
        with mock.patch.object(
            deploy_commands.base_client,
            "get_user_api_client",
            return_value=mock.MagicMock(),
        ):
            result = runner.invoke(
                deploy_commands.deploy_cmd, ["-e", str(output_dir)], obj=_obj()
            )

        assert result.exit_code != 0
        assert "not a local realm" in result.output

    def test_local_mode_deploys(self, tmp_path: pathlib.Path) -> None:
        output_dir = _make_build_output(tmp_path)

        @contextlib.contextmanager
        def fake_serve_directory(path, host, port=0):
            yield f"http://{host}:{port}/"

        runner = testing.CliRunner()
        with (
            mock.patch.object(
                deploy_commands.base_client,
                "get_user_api_client",
                return_value=mock.MagicMock(),
            ),
            mock.patch.object(deploy_commands, "_is_local_realm", return_value=True),
            mock.patch.object(
                deploy_commands, "_get_local_host_bind", return_value="192.168.1.5"
            ),
            mock.patch.object(
                deploy_commands, "_check_port_available"
            ) as port_check_mock,
            mock.patch.object(
                deploy_commands.local_server,
                "serve_directory",
                side_effect=fake_serve_directory,
            ) as serve_mock,
            mock.patch.object(
                deploy_commands.repo_utils,
                "ensure_repository",
                return_value={"uuid": "repo-uuid"},
            ) as find_repo_mock,
            mock.patch.object(
                deploy_commands, "_deploy_element"
            ) as deploy_elements_mock,
        ):
            result = runner.invoke(
                deploy_commands.deploy_cmd,
                ["-e", str(output_dir)],
                obj=_obj(),
            )

        assert result.exit_code == 0, result.output
        port_check_mock.assert_called_once_with(
            "192.168.1.5", deploy_commands.DEFAULT_PORT
        )
        serve_mock.assert_called_once_with(
            output_dir, "192.168.1.5", port=deploy_commands.DEFAULT_PORT
        )
        find_repo_mock.assert_called_once()
        assert find_repo_mock.call_args[0][2] == {
            "kind": "nginx",
            "url": f"http://192.168.1.5:{deploy_commands.DEFAULT_PORT}/exordos-elements/",
        }
        assert find_repo_mock.call_args[1]["sync_mode"] == "copy"
        deploy_elements_mock.assert_called_once()

    def test_local_mode_delete_output(self, tmp_path: pathlib.Path) -> None:
        output_dir = _make_build_output(tmp_path)

        @contextlib.contextmanager
        def fake_serve_directory(path, host, port=0):
            yield f"http://{host}:{port}/"
            # The directory must still exist while it is being served
            assert path.exists()

        with (
            mock.patch.object(
                deploy_commands.base_client,
                "get_user_api_client",
                return_value=mock.MagicMock(),
            ),
            mock.patch.object(deploy_commands, "_is_local_realm", return_value=True),
            mock.patch.object(
                deploy_commands, "_get_local_host_bind", return_value="192.168.1.5"
            ),
            mock.patch.object(deploy_commands, "_check_port_available"),
            mock.patch.object(
                deploy_commands.local_server,
                "serve_directory",
                side_effect=fake_serve_directory,
            ),
            mock.patch.object(
                deploy_commands.repo_utils,
                "ensure_repository",
                return_value={"uuid": "repo-uuid"},
            ),
            mock.patch.object(deploy_commands, "_deploy_element"),
        ):
            result = testing.CliRunner().invoke(
                deploy_commands.deploy_cmd,
                ["-e", str(output_dir), "--delete-output"],
                obj=_obj(),
            )

        assert result.exit_code == 0, result.output
        assert not output_dir.exists()

    def test_busy_port_aborts(self, tmp_path: pathlib.Path) -> None:
        output_dir = _make_build_output(tmp_path)
        port = deploy_commands.DEFAULT_PORT

        runner = testing.CliRunner()
        with (
            mock.patch.object(
                deploy_commands.base_client,
                "get_user_api_client",
                return_value=mock.MagicMock(),
            ),
            mock.patch.object(deploy_commands, "_is_local_realm", return_value=True),
            mock.patch.object(
                deploy_commands, "_get_local_host_bind", return_value="192.168.1.5"
            ),
            mock.patch.object(
                deploy_commands,
                "_check_port_available",
                side_effect=click.ClickException(
                    f"Port {port} is already in use on 192.168.1.5 "
                    "([Errno 98] Address already in use). "
                    "Stop the process holding it or rerun `exordos deploy` "
                    "with a different port via the `--port` option."
                ),
            ),
            mock.patch.object(
                deploy_commands.local_server, "serve_directory"
            ) as serve_mock,
        ):
            result = runner.invoke(
                deploy_commands.deploy_cmd,
                ["-e", str(output_dir), "--port", str(port)],
                obj=_obj(),
            )

        assert result.exit_code != 0
        assert f"Port {port} is already in use" in result.output
        serve_mock.assert_not_called()

    def test_local_deploy_uses_custom_port(self, tmp_path: pathlib.Path) -> None:
        output_dir = _make_build_output(tmp_path)
        custom_port = 8080

        @contextlib.contextmanager
        def fake_serve_directory(path, host, port=0):
            yield f"http://{host}:{port}/"

        runner = testing.CliRunner()
        with (
            mock.patch.object(
                deploy_commands.base_client,
                "get_user_api_client",
                return_value=mock.MagicMock(),
            ),
            mock.patch.object(deploy_commands, "_is_local_realm", return_value=True),
            mock.patch.object(
                deploy_commands, "_get_local_host_bind", return_value="192.168.1.5"
            ),
            mock.patch.object(
                deploy_commands, "_check_port_available"
            ) as port_check_mock,
            mock.patch.object(
                deploy_commands.local_server,
                "serve_directory",
                side_effect=fake_serve_directory,
            ) as serve_mock,
            mock.patch.object(
                deploy_commands.repo_utils,
                "ensure_repository",
                return_value={"uuid": "repo-uuid"},
            ) as find_repo_mock,
            mock.patch.object(deploy_commands, "_deploy_element"),
        ):
            result = runner.invoke(
                deploy_commands.deploy_cmd,
                ["-e", str(output_dir), "--port", str(custom_port)],
                obj=_obj(),
            )

        assert result.exit_code == 0, result.output
        port_check_mock.assert_called_once_with("192.168.1.5", custom_port)
        serve_mock.assert_called_once_with(output_dir, "192.168.1.5", port=custom_port)
        find_repo_mock.assert_called_once()
        assert find_repo_mock.call_args[0][2] == {
            "kind": "nginx",
            "url": f"http://192.168.1.5:{custom_port}/exordos-elements/",
        }

    def test_invalid_port_rejected(self, tmp_path: pathlib.Path) -> None:
        output_dir = _make_build_output(tmp_path)

        runner = testing.CliRunner()
        result = runner.invoke(
            deploy_commands.deploy_cmd,
            ["-e", str(output_dir), "--port", "70000"],
            obj=_obj(),
        )

        assert result.exit_code != 0
        assert "70000" in result.output
