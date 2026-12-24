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
import types
from unittest import mock

from bazooka import exceptions as bazooka_exc
from click import testing
import pytest
import yaml

from exordos.cmd.em.elements import commands

EMPTY = {"uuid": "e1", "name": "empty", "version": "0.0.14", "status": "ACTIVE"}
DEPENDENT = {"uuid": "e2", "name": "dependent", "version": "1.0.0", "status": "ACTIVE"}


@pytest.mark.parametrize("target", ["empty", "11111111-1111-1111-1111-111111111111"])
@pytest.mark.parametrize("suffix", ["", "/"])
def test_manifest_cmd_prints_only_manifest(target, suffix) -> None:
    manifest = {
        "name": "empty",
        "version": "0.0.14",
        "resources": {"$core.compute.nodes": {"node": {"name": "example"}}},
        "requirements": [],
    }
    with (
        mock.patch.object(commands.base_client, "get_user_api_client") as get_client,
        mock.patch.object(
            commands.base_client,
            "get_entity",
            side_effect=[
                {**EMPTY, "manifest": f"/v1/em/manifests/manifest-id{suffix}"},
                {"uuid": "manifest-id", "manifest": manifest},
            ],
        ) as get_entity,
    ):
        result = testing.CliRunner().invoke(
            commands.ee_group,
            ["manifest", target],
            obj=types.SimpleNamespace(auth_data={}),
        )
    assert result.exit_code == 0, result.output
    assert yaml.safe_load(result.output) == manifest
    assert result.output.startswith("name: empty\n")
    assert get_entity.call_args_list == [
        mock.call(get_client.return_value, commands.c.ELEMENT_COLLECTION, target),
        mock.call(
            get_client.return_value,
            commands.c.REPOSITORY_ELEMENT_COLLECTION,
            "manifest-id",
        ),
    ]


def test_manifest_cmd_missing_manifest_reference() -> None:
    with (
        mock.patch.object(commands.base_client, "get_user_api_client"),
        mock.patch.object(
            commands.base_client, "get_entity", return_value=EMPTY
        ) as get_entity,
    ):
        result = testing.CliRunner().invoke(
            commands.ee_group,
            ["manifest", "empty"],
            obj=types.SimpleNamespace(auth_data={}),
        )
    assert result.exit_code == 1
    assert "Element empty has no manifest reference" in result.output
    get_entity.assert_called_once()


def test_list_cmd_orders_elements_by_name() -> None:
    with (
        mock.patch.object(commands.base_client, "get_user_api_client"),
        mock.patch.object(
            commands.base_client, "list_entities", return_value=[EMPTY, DEPENDENT]
        ),
    ):
        result = testing.CliRunner().invoke(
            commands.ee_group, ["list"], obj=types.SimpleNamespace(auth_data={})
        )

    assert result.exit_code == 0, result.output
    assert result.output.index("dependent") < result.output.index("empty")


def _invoke_clear(listings: list, action_side_effect=None, args=()) -> tuple:
    with (
        mock.patch.object(commands.base_client, "get_user_api_client"),
        mock.patch.object(
            commands.base_client, "list_entities", side_effect=listings
        ) as list_entities,
        mock.patch.object(
            commands.base_client, "action_entity", side_effect=action_side_effect
        ) as action_entity,
        mock.patch.object(commands.time, "sleep"),
    ):
        result = testing.CliRunner().invoke(
            commands.clear, ["-y", *args], obj=types.SimpleNamespace(auth_data={})
        )
    return result, list_entities, action_entity


def test_clear_waits_for_async_uninstall() -> None:
    result, list_entities, action_entity = _invoke_clear(
        [[EMPTY], [EMPTY], [EMPTY], [{**EMPTY, "status": "AVAILABLE"}]]
    )

    assert result.exit_code == 0, result.output
    assert "successfully uninstalled" in result.output
    assert list_entities.call_count == 4
    action_entity.assert_called_once()


def test_clear_retries_failed_uninstall() -> None:
    result, _, action_entity = _invoke_clear(
        [[EMPTY, DEPENDENT], [EMPTY], []],
        action_side_effect=[RuntimeError("depends"), None, None],
    )

    assert result.exit_code == 0, result.output
    assert action_entity.call_count == 3
    assert "Uninstall of empty rejected, will retry: depends" in result.output
    assert "Waiting for 1 element(s) to be uninstalled" in result.output


def test_clear_fails_fast_when_all_uninstalls_rejected() -> None:
    result, list_entities, _ = _invoke_clear(
        [[EMPTY]], action_side_effect=RuntimeError("403 Forbidden")
    )

    assert result.exit_code == 1
    assert "Remaining: empty (403 Forbidden)" in result.output
    list_entities.assert_called_once()


def test_clear_timeout() -> None:
    with mock.patch.object(commands.time, "monotonic", side_effect=[0, 0, 11]):
        result, _, action_entity = _invoke_clear(
            [[EMPTY], [EMPTY]], args=("--timeout", "10")
        )

    assert result.exit_code == 1
    assert "Remaining: empty" in result.output
    action_entity.assert_called_once()


def test_clear_timeout_reports_uninstall_error() -> None:
    with mock.patch.object(commands.time, "monotonic", side_effect=[0, 0, 11]):
        result, _, _ = _invoke_clear(
            [[{**EMPTY, "status": "IN_PROGRESS"}]] * 2,
            action_side_effect=RuntimeError("409 Conflict"),
            args=("--timeout", "10"),
        )

    assert result.exit_code == 1
    assert "Remaining: empty (409 Conflict)" in result.output


def test_clear_waits_for_uninstall_requested_earlier() -> None:
    requested = {**EMPTY, "installation_state": "UNINSTALLED"}
    result, _, action_entity = _invoke_clear(
        [[requested], [requested], []],
        action_side_effect=RuntimeError("Element must be installed"),
    )

    assert result.exit_code == 0, result.output
    action_entity.assert_not_called()


def test_install_cmd_accepts_names_uuid_and_manifest_in_order(tmp_path) -> None:
    element_uuid = "c4474e80-cc6a-4657-a333-c5be65f81eb4"
    manifest = tmp_path / "element.yaml"
    manifest.write_text("name: local\nversion: 2.0.0\n")
    with (
        mock.patch.object(commands.base_client, "list_entities", return_value=[]),
        mock.patch.object(commands.base_client, "get_user_api_client") as get_client,
        mock.patch.object(
            commands, "_select_element_by_name", side_effect=[EMPTY, DEPENDENT]
        ) as select,
        mock.patch.object(
            commands.repo_utils, "ensure_repository", return_value={"uuid": "repo"}
        ),
        mock.patch.object(commands.repo_utils, "do_upload") as upload,
        mock.patch.object(
            commands.repo_utils, "wait_for_repo_element", return_value={"uuid": "local"}
        ),
        mock.patch.object(commands.repo_utils, "install_element") as install,
    ):
        client = get_client.return_value
        client.get.return_value = {**EMPTY, "uuid": element_uuid}
        result = testing.CliRunner().invoke(
            commands.install_cmd,
            ["empty", str(manifest), element_uuid, "dependent", "--version", "1.0.0"],
            obj=types.SimpleNamespace(auth_data={}),
        )
    assert result.exit_code == 0, result.output
    assert install.call_args_list == [
        mock.call(client, "e1"),
        mock.call(client, "local"),
        mock.call(client, element_uuid),
        mock.call(client, "e2"),
    ]
    assert select.call_args_list == [
        mock.call(client, "empty", "1.0.0", dev=False),
        mock.call(client, "dependent", "1.0.0", dev=False),
    ]
    upload.assert_called_once()
    assert result.output.count("was installed successfully") == 4


def test_install_cmd_stops_on_first_failure() -> None:
    with (
        mock.patch.object(commands.base_client, "get_user_api_client"),
        mock.patch.object(
            commands, "_select_element_by_name", return_value=EMPTY
        ) as select,
        mock.patch.object(
            commands.repo_utils, "install_element", side_effect=RuntimeError("failed")
        ) as install,
    ):
        result = testing.CliRunner().invoke(
            commands.install_cmd,
            ["empty", "dependent"],
            obj=types.SimpleNamespace(auth_data={}),
        )
    assert result.exit_code != 0
    assert str(result.exception) == "failed"
    select.assert_called_once()
    install.assert_called_once()


def test_install_cmd_preserves_interactive_selection() -> None:
    with (
        mock.patch.object(commands.base_client, "get_user_api_client"),
        mock.patch.object(commands.base_client, "list_entities", return_value=[EMPTY]),
        mock.patch("questionary.select") as picker,
        mock.patch.object(commands, "_select_element_by_name", return_value=EMPTY),
        mock.patch.object(commands.repo_utils, "install_element") as install,
    ):
        picker.return_value.ask.return_value = "empty"
        result = testing.CliRunner().invoke(
            commands.install_cmd, [], obj=types.SimpleNamespace(auth_data={})
        )
    assert result.exit_code == 0, result.output
    install.assert_called_once()


@pytest.mark.parametrize(
    "pattern", ["ecosystem_ui_*", "ecosystem_ui_?", "ecosystem_ui_[ab]"]
)
def test_install_cmd_expands_name_globs(pattern) -> None:
    elements = [
        {"name": "ecosystem_ui_b", "version": "1.0.0", "uuid": "b"},
        {"name": "ecosystem_ui_a", "version": "1.0.0", "uuid": "a"},
        {"name": "Ecosystem_ui_c", "version": "1.0.0", "uuid": "c"},
    ]
    with (
        mock.patch.object(commands.base_client, "get_user_api_client") as get_client,
        mock.patch.object(
            commands.base_client, "list_entities", return_value=elements + elements
        ) as listing,
        mock.patch.object(
            commands, "_select_element_by_name", side_effect=[elements[1], elements[0]]
        ) as select,
        mock.patch.object(commands.repo_utils, "install_element") as install,
    ):
        result = testing.CliRunner().invoke(
            commands.install_cmd,
            [pattern, "ecosystem_ui_*", "ecosystem_ui_a", "--version", "1.0.0"],
            obj=types.SimpleNamespace(auth_data={}),
        )
    assert result.exit_code == 0, result.output
    listing.assert_called_once()
    assert select.call_args_list == [
        mock.call(get_client.return_value, name, "1.0.0", dev=False)
        for name in ("ecosystem_ui_a", "ecosystem_ui_b")
    ]
    assert install.call_args_list == [
        mock.call(get_client.return_value, uuid) for uuid in ("a", "b")
    ]


@pytest.mark.parametrize(
    "args, expected",
    [
        (["--dev", "empty"], "dev_new"),
        (["empty"], "stable"),
    ],
)
def test_install_cmd_selects_release_channel(args, expected) -> None:
    candidates = [
        {**EMPTY, "uuid": "stable", "version": "2.0.0"},
        {**EMPTY, "uuid": "dev_old", "version": "1.0.0-dev+20260101.abc"},
        {**EMPTY, "uuid": "dev_new", "version": "1.0.0-dev+20260201.def"},
    ]
    with (
        mock.patch.object(commands.base_client, "get_user_api_client") as get_client,
        mock.patch.object(
            commands.base_client, "list_entities", return_value=candidates
        ),
        mock.patch.object(commands.repo_utils, "install_element") as install,
    ):
        result = testing.CliRunner().invoke(
            commands.install_cmd, args, obj=types.SimpleNamespace(auth_data={})
        )
    assert result.exit_code == 0, result.output
    install.assert_called_once_with(get_client.return_value, expected)
    assert "was installed successfully" in result.output


def test_install_cmd_dev_rejects_explicit_version() -> None:
    with mock.patch.object(commands.base_client, "get_user_api_client") as get_client:
        result = testing.CliRunner().invoke(
            commands.install_cmd, ["--dev", "--version", "1.0.0", "empty"]
        )
    assert result.exit_code == 2
    assert "--dev and --version cannot be used together" in result.output
    get_client.assert_not_called()


def test_install_cmd_dev_rejects_manifest_path(tmp_path) -> None:
    manifest = tmp_path / "element.yaml"
    manifest.write_text("name: empty\nversion: 1.0.0\n")
    result = testing.CliRunner().invoke(commands.install_cmd, ["--dev", str(manifest)])
    assert result.exit_code == 2
    assert "--dev cannot be used with manifest paths" in result.output


def test_update_cmd_glob_only_updates_installed_elements() -> None:
    elements = [
        {"name": "ui_current", "installation_state": "INSTALLED", "status": "NEW"},
        {
            "name": "ui_available",
            "installation_state": "UNINSTALLED",
            "status": "ACTIVE",
        },
        {"name": "ui_legacy", "status": "IN_PROGRESS"},
        {"name": "ui_unused", "status": "AVAILABLE"},
    ]
    with (
        mock.patch.object(commands.base_client, "get_user_api_client") as get_client,
        mock.patch.object(commands.base_client, "list_entities", return_value=elements),
        mock.patch.object(commands, "_select_current_element_by_name") as current,
        mock.patch.object(commands, "_select_element_by_name") as select,
        mock.patch.object(commands.base_client, "action_entity") as upgrade,
    ):
        current.side_effect = [
            {"name": name, "version": "1.0.0", "uuid": name}
            for name in ("ui_current", "ui_legacy")
        ]
        select.side_effect = [{"uuid": "new", "version": "2.0.0"}, None]
        result = testing.CliRunner().invoke(
            commands.update_cmd, ["-y", "ui_*"], obj=types.SimpleNamespace(auth_data={})
        )
    assert result.exit_code == 0, result.output
    assert current.call_args_list == [
        mock.call(get_client.return_value, name) for name in ("ui_current", "ui_legacy")
    ]
    upgrade.assert_called_once_with(
        get_client.return_value,
        commands.c.REPOSITORY_ELEMENT_COLLECTION,
        "upgrade",
        "ui_current",
        target="new",
    )
    assert "already up to date" in result.output


@pytest.mark.parametrize("command", [commands.install_cmd, commands.update_cmd])
def test_install_update_cmd_unmatched_glob_fails_before_changes(command) -> None:
    with (
        mock.patch.object(commands.base_client, "get_user_api_client"),
        mock.patch.object(commands.base_client, "list_entities", return_value=[EMPTY]),
        mock.patch.object(commands.repo_utils, "install_element") as install,
        mock.patch.object(commands, "_update_element_by_uuid_or_name") as update,
    ):
        result = testing.CliRunner().invoke(
            command, ["empty", "missing_*"], obj=types.SimpleNamespace(auth_data={})
        )
    assert result.exit_code == 1
    assert "No elements match pattern 'missing_*'" in result.output
    install.assert_not_called()
    update.assert_not_called()


def test_install_cmd_literal_manifest_with_glob_characters(tmp_path) -> None:
    manifest = tmp_path / "element[1].yaml"
    manifest.write_text("name: local\nversion: 1.0.0\n")
    with mock.patch.object(commands.base_client, "list_entities") as listing:
        assert commands._expand_element_targets(mock.Mock(), [str(manifest)]) == [
            (str(manifest), False)
        ]
    listing.assert_not_called()


@pytest.mark.parametrize(
    "message,expected_code,expected_calls",
    [
        ("Element with the same name is already installed", 0, 2),
        ("Other validation error", 1, 1),
    ],
)
def test_install_cmd_glob_handles_installed_name_conflict(
    message, expected_code, expected_calls
) -> None:
    elements = [
        {"name": "ecosystem_ui_a", "uuid": "a", "version": "2.0.0"},
        {"name": "ecosystem_ui_b", "uuid": "b", "version": "2.0.0"},
    ]
    cause = mock.Mock()
    cause.response.text = message
    error = bazooka_exc.BadRequestError(cause)
    with (
        mock.patch.object(commands.base_client, "get_user_api_client"),
        mock.patch.object(commands.base_client, "list_entities", return_value=elements),
        mock.patch.object(commands, "_select_element_by_name", side_effect=elements),
        mock.patch.object(
            commands.base_client, "action_entity", side_effect=[error, None]
        ) as install,
    ):
        result = testing.CliRunner().invoke(
            commands.install_cmd,
            ["ecosystem_ui_*"],
            obj=types.SimpleNamespace(auth_data={}),
        )
    assert result.exit_code == expected_code, result.output
    assert install.call_count == expected_calls
    if expected_code == 0:
        assert "ecosystem_ui_a is already installed, skipping" in result.output
        assert "ecosystem_ui_b (2.0.0) was installed successfully" in result.output
        assert "ecosystem_ui_a (2.0.0) was installed successfully" not in result.output
    else:
        assert result.exception is error


@pytest.mark.parametrize("command", [commands.install_cmd, commands.update_cmd])
@pytest.mark.parametrize("uuid_name", [False, True])
def test_install_update_cmd_glob_preserves_name_dispatch(
    command, uuid_name, tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    name = "11111111-1111-1111-1111-111111111111" if uuid_name else "ui_a"
    (tmp_path / name).write_text("name: unintended\nversion: 9.0.0\n")
    current = {
        "name": name,
        "uuid": "current",
        "version": "1.0.0",
        "installation_state": "INSTALLED",
    }
    target = {
        "name": name,
        "uuid": "target",
        "version": "2.0.0",
        "installation_state": "UNINSTALLED",
    }
    with (
        mock.patch.object(commands.base_client, "get_user_api_client") as get_client,
        mock.patch.object(
            commands.base_client, "list_entities", return_value=[current, target]
        ),
        mock.patch.object(commands.base_client, "action_entity") as action,
        mock.patch.object(commands.repo_utils, "do_upload") as upload,
    ):
        args = ["111*" if uuid_name else "ui_*"]
        if command is commands.update_cmd:
            args.append("-y")
        result = testing.CliRunner().invoke(
            command, args, obj=types.SimpleNamespace(auth_data={})
        )
    assert result.exit_code == 0, result.output
    get_client.return_value.get.assert_not_called()
    upload.assert_not_called()
    if command is commands.install_cmd:
        action.assert_called_once_with(
            get_client.return_value,
            commands.c.REPOSITORY_ELEMENT_COLLECTION,
            "install",
            "target",
        )
    else:
        action.assert_called_once_with(
            get_client.return_value,
            commands.c.REPOSITORY_ELEMENT_COLLECTION,
            "upgrade",
            "current",
            target="target",
        )


def test_expand_element_targets_exact_name_precedes_glob() -> None:
    with mock.patch.object(
        commands.base_client,
        "list_entities",
        return_value=[{"name": "ui_[ab]"}, {"name": "ui_a"}, {"name": "ui_b"}],
    ):
        assert commands._expand_element_targets(mock.Mock(), ["ui_[ab]"]) == [
            ("ui_[ab]", True)
        ]


def test_update_cmd_glob_continues_after_only_installed_version() -> None:
    current = {
        "name": "ui_a",
        "uuid": "a",
        "version": "1.0.0",
        "installation_state": "INSTALLED",
    }
    other = {**current, "name": "ui_b", "uuid": "b"}
    newer = {
        **other,
        "uuid": "new",
        "version": "2.0.0",
        "installation_state": "UNINSTALLED",
    }
    elements = [current, other, newer]

    def listing(client, collection, **filters):
        return [e for e in elements if not filters or e["name"] == filters["name"]]

    with (
        mock.patch.object(commands.base_client, "get_user_api_client") as get_client,
        mock.patch.object(commands.base_client, "list_entities", side_effect=listing),
        mock.patch.object(commands.base_client, "action_entity") as action,
    ):
        result = testing.CliRunner().invoke(
            commands.update_cmd, ["ui_*", "-y"], obj=types.SimpleNamespace(auth_data={})
        )
    assert result.exit_code == 0, result.output
    assert "ui_a (1.0.0) is already up to date" in result.output
    action.assert_called_once_with(
        get_client.return_value,
        commands.c.REPOSITORY_ELEMENT_COLLECTION,
        "upgrade",
        "b",
        target="new",
    )


@pytest.mark.parametrize(
    "args, expected",
    [
        (["--dev", "-y", "empty"], "dev_new"),
        (["--dev", "-y", "emp*"], "dev_new"),
        (["-y", "empty"], "stable"),
    ],
)
def test_update_cmd_selects_release_channel(args, expected) -> None:
    candidates = [
        {**EMPTY, "uuid": "stable", "version": "2.0.0"},
        {**EMPTY, "uuid": "dev_old", "version": "1.0.0-dev+20260101.abc"},
        {**EMPTY, "uuid": "dev_new", "version": "1.0.0-dev+20260201.def"},
    ]
    with (
        mock.patch.object(commands.base_client, "get_user_api_client"),
        mock.patch.object(
            commands, "_select_current_element_by_name", return_value=EMPTY
        ),
        mock.patch.object(
            commands.base_client, "list_entities", return_value=candidates
        ),
        mock.patch.object(commands.base_client, "action_entity") as action,
    ):
        result = testing.CliRunner().invoke(
            commands.update_cmd, args, obj=types.SimpleNamespace(auth_data={})
        )
    assert result.exit_code == 0, result.output
    assert action.call_args.kwargs["target"] == expected


def test_update_cmd_dev_does_not_downgrade() -> None:
    current = {**EMPTY, "version": "2.0.0"}
    with (
        mock.patch.object(commands.base_client, "get_user_api_client"),
        mock.patch.object(
            commands, "_select_current_element_by_name", return_value=current
        ),
        mock.patch.object(
            commands.base_client,
            "list_entities",
            return_value=[{**EMPTY, "uuid": "dev", "version": "1.0.0-dev+abc"}],
        ),
        mock.patch.object(commands.base_client, "action_entity") as action,
    ):
        result = testing.CliRunner().invoke(
            commands.update_cmd,
            ["--dev", "-y", "empty"],
            obj=types.SimpleNamespace(auth_data={}),
        )
    assert result.exit_code == 0, result.output
    assert "already up to date" in result.output
    action.assert_not_called()


def test_update_cmd_dev_without_development_versions() -> None:
    with mock.patch.object(commands.base_client, "list_entities", return_value=[EMPTY]):
        with pytest.raises(
            commands.click.ClickException, match="No development versions"
        ):
            commands._select_element_by_name(mock.Mock(), "empty", None, dev=True)


@pytest.mark.parametrize("newer_than", [None, "0.0.14"])
def test_select_element_by_name_invalid_version_reports_candidate(newer_than):
    candidate = {
        **EMPTY,
        "uuid": "bad-candidate",
        "version": "{{ version }}",
        "repository": "/v1/repo/repositories/source-repo/",
    }
    with mock.patch.object(
        commands.base_client, "list_entities", return_value=[candidate]
    ):
        with pytest.raises(commands.click.ClickException) as error:
            commands._select_element_by_name(
                mock.Mock(), "empty", None, newer_than=newer_than, dev=True
            )
    assert str(error.value) == (
        "Invalid version '{{ version }}' for repository element 'empty' "
        "(UUID: bad-candidate, repository: /v1/repo/repositories/source-repo/)"
    )


def test_update_cmd_invalid_installed_version_reports_element():
    with (
        mock.patch.object(commands.base_client, "get_user_api_client"),
        mock.patch.object(
            commands,
            "_select_current_element_by_name",
            return_value={**EMPTY, "version": "{{ version }}"},
        ),
        mock.patch.object(
            commands.base_client,
            "list_entities",
            return_value=[{**EMPTY, "uuid": "candidate", "version": "1.0.0-dev"}],
        ),
        mock.patch.object(commands.base_client, "action_entity") as action,
    ):
        result = testing.CliRunner().invoke(
            commands.update_cmd,
            ["--dev", "-y", "empty"],
            obj=types.SimpleNamespace(auth_data={}),
        )
    assert result.exit_code == 1
    assert (
        "Invalid version '{{ version }}' for installed element 'empty'" in result.output
    )
    assert "UUID: e1" in result.output
    action.assert_not_called()


def test_update_cmd_dev_rejects_explicit_version() -> None:
    with mock.patch.object(commands.base_client, "get_user_api_client") as get_client:
        result = testing.CliRunner().invoke(
            commands.update_cmd, ["--dev", "--version", "1.0.0", "empty"]
        )
    assert result.exit_code == 2
    assert "--dev and --version cannot be used together" in result.output
    get_client.assert_not_called()


def test_update_cmd_dev_rejects_manifest_path(tmp_path) -> None:
    manifest = tmp_path / "element.yaml"
    manifest.write_text("name: empty\nversion: 1.0.0\n")
    result = testing.CliRunner().invoke(commands.update_cmd, ["--dev", str(manifest)])
    assert result.exit_code == 2
    assert "--dev cannot be used with manifest paths" in result.output


@pytest.mark.parametrize("target", ["demo", "11111111-1111-1111-1111-111111111111"])
@pytest.mark.parametrize(
    "options,tags",
    [
        (["--tag", "env:prod", "--tag", "team a"], ["env:prod", "team a"]),
        (["--clear-tags"], []),
    ],
)
def test_update_cmd_tags_without_version_update(target, options, tags):
    with (
        mock.patch.object(commands.base_client, "get_user_api_client") as get_client,
        mock.patch.object(commands.base_client, "update_entity") as update,
        mock.patch.object(commands, "_update_element_by_uuid_or_name") as upgrade,
        mock.patch.object(commands, "show_resource"),
    ):
        result = testing.CliRunner().invoke(
            commands.ee_group,
            ["update", target, *options],
            obj=types.SimpleNamespace(auth_data={}),
        )
    assert result.exit_code == 0, result.output
    update.assert_called_once_with(
        get_client.return_value, commands.ENTITY_COLLECTION, target, {"tags": tags}
    )
    upgrade.assert_not_called()


@pytest.mark.parametrize(
    "args",
    [[], ["demo", "--clear-tags"], ["demo", "--dev"], ["demo", "--version", "1.0.0"]],
)
def test_update_cmd_tags_rejects_invalid_options_before_request(args):
    with mock.patch.object(commands.base_client, "get_user_api_client") as get_client:
        result = testing.CliRunner().invoke(
            commands.update_cmd,
            [*args, "--tag", "prod"],
            obj=types.SimpleNamespace(auth_data={}),
        )
    assert result.exit_code == 2, result.output
    get_client.assert_not_called()


def test_update_cmd_tags_rejects_manifest_before_request(tmp_path):
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text("name: demo")
    with mock.patch.object(commands.base_client, "get_user_api_client") as get_client:
        result = testing.CliRunner().invoke(
            commands.update_cmd,
            [str(manifest), "--tag", "prod"],
            obj=types.SimpleNamespace(auth_data={}),
        )
    assert result.exit_code == 2, result.output
    get_client.assert_not_called()


def test_update_cmd_tags_glob_updates_only_installed_elements_once():
    with (
        mock.patch.object(commands.base_client, "get_user_api_client"),
        mock.patch.object(
            commands.base_client,
            "list_entities",
            return_value=[
                {"name": "demo-a", "installation_state": "INSTALLED"},
                {"name": "demo-b", "installation_state": "UNINSTALLED"},
            ],
        ),
        mock.patch.object(commands.base_client, "update_entity") as update,
        mock.patch.object(commands, "_update_element_by_uuid_or_name") as upgrade,
        mock.patch.object(commands, "show_resource"),
    ):
        result = testing.CliRunner().invoke(
            commands.update_cmd,
            ["demo-*", "demo-a", "--tag", "prod"],
            obj=types.SimpleNamespace(auth_data={}),
        )
    assert result.exit_code == 0, result.output
    assert update.call_count == 1
    assert update.call_args.args[1:] == (
        commands.ENTITY_COLLECTION,
        "demo-a",
        {"tags": ["prod"]},
    )
    upgrade.assert_not_called()


@pytest.mark.parametrize("source", ["name", "uuid", "manifest", "glob"])
@pytest.mark.parametrize("operation", ["install", "update"])
def test_install_update_add_tags_with_version_change(source, operation, tmp_path):
    current = {
        "name": "demo",
        "uuid": "11111111-1111-4111-8111-111111111111",
        "version": "1.0.0",
        "installation_state": "INSTALLED",
    }
    target = {
        "name": "demo",
        "uuid": "22222222-2222-4222-8222-222222222222",
        "version": "2.0.0",
        "installation_state": "UNINSTALLED",
    }
    argument = "demo"
    if source == "uuid":
        argument = current["uuid"] if operation == "update" else target["uuid"]
    elif source == "glob":
        argument = "dem*"
    elif source == "manifest":
        manifest = tmp_path / "demo.yaml"
        manifest.write_text("name: demo\nversion: 2.0.0\n")
        argument = str(manifest)
    with (
        mock.patch.object(commands.base_client, "get_user_api_client") as get_client,
        mock.patch.object(
            commands.base_client,
            "list_entities",
            side_effect=lambda client, collection, **kw: (
                [] if collection == commands.c.ELEMENT_COLLECTION else [current, target]
            ),
        ),
        mock.patch.object(
            commands, "_select_current_element_by_name", return_value=current
        ),
        mock.patch.object(commands, "_select_element_by_name", return_value=target),
        mock.patch.object(commands.base_client, "action_entity") as action,
        mock.patch.object(
            commands.repo_utils, "ensure_repository", return_value={"uuid": "repo"}
        ),
        mock.patch.object(commands.repo_utils, "do_upload"),
        mock.patch.object(
            commands.repo_utils, "wait_for_repo_element", return_value=target
        ),
    ):
        client = get_client.return_value
        client.get.return_value = current if operation == "update" else target
        args = [argument, "--add-tag", "env:prod", "--add-tag", "team a"]
        if operation == "update":
            args.append("-y")
        result = testing.CliRunner().invoke(
            commands.update_cmd if operation == "update" else commands.install_cmd,
            args,
            obj=types.SimpleNamespace(auth_data={}),
        )
    assert result.exit_code == 0, result.output
    if operation == "install":
        action.assert_called_once_with(
            client,
            commands.c.REPOSITORY_ELEMENT_COLLECTION,
            "install",
            target["uuid"],
            add_tags=["env:prod", "team a"],
        )
    else:
        action.assert_called_once_with(
            client,
            commands.c.REPOSITORY_ELEMENT_COLLECTION,
            "upgrade",
            current["uuid"],
            target=target["uuid"],
            add_tags=["env:prod", "team a"],
        )


@pytest.mark.parametrize("options", [["--tag", "replace"], ["--clear-tags"]])
def test_update_add_tags_rejects_tag_only_options(options):
    with mock.patch.object(commands.base_client, "get_user_api_client") as client:
        result = testing.CliRunner().invoke(
            commands.update_cmd,
            ["demo", "--add-tag", "new", *options],
            obj=types.SimpleNamespace(auth_data={}),
        )
    assert result.exit_code == 2
    assert "--add-tag cannot be combined" in result.output
    client.assert_not_called()
