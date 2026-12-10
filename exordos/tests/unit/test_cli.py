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
import json
import pathlib
import subprocess
import sys
from unittest import mock as unittest_mock

from click import testing
import pytest
from requests import exceptions

from exordos.cmd import base
from exordos.cmd import cli
from exordos.cmd import entrypoint

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib


@pytest.mark.parametrize("args", [[], ["--help"]])
def test_create_entity_group_without_subcommand_shows_help(args) -> None:
    group = base.create_entity_group("widget", "v1/widgets/", {})

    result = testing.CliRunner().invoke(group, args)

    assert result.exit_code == (2 if not args else 0)
    assert "Manage widgets" in result.output
    assert "list" in result.output
    assert "show" in result.output
    assert "delete" in result.output


def test_exordos_dbaas_instances_without_subcommand_shows_help() -> None:
    result = testing.CliRunner().invoke(
        cli.exordos, ["--config", "missing.yaml", "dbaas", "instances"]
    )

    assert result.exit_code == 2
    assert "Manage instances" in result.output
    assert "list" in result.output
    assert "add" in result.output


@pytest.mark.parametrize("option", ["--password", "-p"])
@pytest.mark.parametrize("interactive", [True, False])
def test_exordos_password_input_is_hidden(monkeypatch, option, interactive) -> None:
    captured = {}

    @cli.click.command()
    @cli.click.pass_context
    def capture_password(ctx):
        captured.update(ctx.obj.auth_data)

    monkeypatch.setitem(cli.exordos.commands, "capture-password", capture_password)
    monkeypatch.setattr(
        cli.settings_config, "load_config", lambda *args: {"password": "configured"}
    )
    args = [option]
    if not interactive:
        args.append("secret-password")
    args.extend(["--user", "alice", "capture-password"])

    result = testing.CliRunner().invoke(cli.exordos, args, input="secret-password\n")

    assert result.exit_code == 0, result.output
    assert captured["password"] == "secret-password"
    assert "secret-password" not in result.output
    assert ("Password:" in result.output) == interactive


def test_refresh_token_auth_does_not_prompt_for_password(monkeypatch) -> None:
    prompt = unittest_mock.MagicMock()
    monkeypatch.setattr(cli.click, "prompt", prompt)

    runner = testing.CliRunner()
    result = runner.invoke(
        cli.exordos,
        ["--user", "alice", "--refresh-token", "refresh-token", "auth", "--help"],
    )

    assert result.exit_code == 0
    prompt.assert_not_called()
    assert "enable-otp" in result.output


def test_settings_command_does_not_prompt_for_password(monkeypatch) -> None:
    prompt = unittest_mock.MagicMock()
    monkeypatch.setattr(cli.click, "prompt", prompt)

    runner = testing.CliRunner()
    result = runner.invoke(
        cli.exordos,
        ["--config", "missing.yaml", "--user", "alice", "settings", "view", "--raw"],
    )

    assert result.exit_code == 0
    prompt.assert_not_called()


POLICY_REFUSAL = (
    '{"type":"PolicyNotAuthorized","code":10000001,'
    '"message":"Policy rule exordos_ecosystem.realm.create is disallowed."}'
)


def test_explain_surfaces_the_reason_the_server_gave() -> None:
    """A refused policy is a missing permission, not a malformed request."""
    message = cli._explain(400, POLICY_REFUSAL)

    assert "exordos_ecosystem.realm.create is disallowed" in message
    assert "PolicyNotAuthorized" in message
    # The envelope itself is noise once the message is out of it.
    assert '"code"' not in message


def test_explain_keeps_a_body_that_is_not_json() -> None:
    assert "nginx bad gateway" in cli._explain(502, "nginx bad gateway")


def test_explain_says_so_when_there_is_no_body() -> None:
    assert "<empty response>" in cli._explain(500, "   ")


def test_main_reports_an_http_error_instead_of_raising_it(monkeypatch, capsys) -> None:
    """HTTP failures print their reason and exit with status 1."""
    response = unittest_mock.MagicMock(status_code=400, text=POLICY_REFUSAL)
    failing = unittest_mock.MagicMock(
        side_effect=exceptions.RequestException(response=response)
    )
    monkeypatch.setattr(cli, "exordos", failing)

    with pytest.raises(SystemExit) as exit_code:
        cli.main()

    assert exit_code.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "is disallowed" in captured.err


def test_the_console_script_goes_through_the_error_handling() -> None:
    """Pointing the entry point at the bare group is what hid the reason."""
    pyproject = pathlib.Path(cli.__file__).parents[2] / "pyproject.toml"
    with pyproject.open("rb") as f:
        scripts = tomllib.load(f)["project"]["scripts"]

    assert scripts["exordos"] == "exordos.cmd.entrypoint:main"


@pytest.mark.parametrize("structured", [False, True])
def test_main_escapes_terminal_controls(monkeypatch, capsys, structured) -> None:
    detail = "denied\x1b[2J\x1b]52;c;payload\x07\r\b\x9b"
    body = json.dumps({"message": detail}) if structured else detail
    response = unittest_mock.MagicMock(status_code=400, text=body)
    monkeypatch.setattr(
        cli,
        "exordos",
        unittest_mock.MagicMock(
            side_effect=exceptions.RequestException(response=response)
        ),
    )
    with pytest.raises(SystemExit):
        cli.main()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "denied" in captured.err
    assert "\\x1b" in captured.err
    assert not any(char in captured.err for char in "\x1b\x07\r\b\x9b")


@pytest.mark.parametrize("error", [KeyboardInterrupt, cli.click.Abort])
def test_main_reports_user_interruption(monkeypatch, capsys, error) -> None:
    monkeypatch.setattr(cli, "exordos", unittest_mock.MagicMock(side_effect=error))

    with pytest.raises(SystemExit) as exit_code:
        entrypoint.main()

    assert exit_code.value.code == 130
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "Error: Interrupted by user\n"


@pytest.mark.parametrize("module", ["click", "exordos.cmd.cli"])
def test_main_reports_interruption_during_import(monkeypatch, capsys, module) -> None:
    import builtins

    original_import = builtins.__import__

    def interrupted_import(name, *args, **kwargs):
        if name == module:
            raise KeyboardInterrupt
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", interrupted_import)
    with pytest.raises(SystemExit) as exit_code:
        entrypoint.main()

    assert exit_code.value.code == 130
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "Error: Interrupted by user\n"


@pytest.mark.parametrize(
    ("args", "code", "message"),
    [
        (["--unknown-option"], 2, "No such option"),
        (["interrupted-command"], 130, "Error: Interrupted by user"),
    ],
)
def test_main_preserves_click_error_handling(monkeypatch, capsys, args, code, message):
    @cli.click.command()
    def interrupted_command():
        raise KeyboardInterrupt

    monkeypatch.setitem(
        cli.exordos.commands, "interrupted-command", interrupted_command
    )
    monkeypatch.setattr("sys.argv", ["exordos", *args])

    with pytest.raises(SystemExit) as exit_code:
        entrypoint.main()

    assert exit_code.value.code == code
    captured = capsys.readouterr()
    assert message in captured.err
    assert "Traceback" not in captured.err
    assert "Aborted" not in captured.err


def test_interrupt_hook_reports_user_interruption() -> None:
    hook = pathlib.Path(cli.__file__).with_name("interrupt_hook.py")
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import os, runpy, signal, sys; "
            "runpy.run_path(sys.argv[1]); os.kill(os.getpid(), signal.SIGINT)",
            str(hook),
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert result.returncode == 130
    assert result.stdout == ""
    assert result.stderr == "Error: Interrupted by user\n"


@pytest.mark.parametrize("explicit_url", [False, True])
@pytest.mark.parametrize("options", [("-u", "-p"), ("--user", "--password")])
def test_push_global_credentials_reach_realm_driver(
    tmp_path, monkeypatch, explicit_url, options
) -> None:
    from exordos.cmd.repo import commands
    from exordos.repo import realm

    factory = unittest_mock.MagicMock()
    monkeypatch.setattr(realm, "realm_authenticator", factory)
    push = unittest_mock.MagicMock()
    monkeypatch.setattr(commands.repo_utils, "do_push", push)
    result = testing.CliRunner().invoke(
        cli.exordos,
        [
            "--config",
            str(tmp_path / "missing.yaml"),
            "-e",
            "https://dcda9a.exordos.io/api/core",
            options[0],
            "admin",
            options[1],
            "secret",
            "push",
            "--driver",
            "realm",
        ]
        + (
            [
                "--driver-params",
                "url=https://dcda9a.exordos.io/repo/00000000-0000-0000-0000-000000000000",
            ]
            if explicit_url
            else []
        ),
    )
    assert result.exit_code == 0, result.output
    assert factory.call_args.kwargs == {
        "endpoint": "https://dcda9a.exordos.io/api/core",
        "user": "admin",
        "password": "secret",
        "access_token": None,
    }
    factory.return_value.authenticate.assert_called_once()
    assert push.call_args.args[0].elements_path == (
        "https://dcda9a.exordos.io/repo/00000000-0000-0000-0000-000000000000/"
        "exordos-elements"
    )


def test_push_keeps_saved_realm_when_global_options_omitted(
    tmp_path, monkeypatch
) -> None:
    from exordos.cmd.repo import commands

    load = unittest_mock.MagicMock()
    monkeypatch.setattr(commands.repo_utils, "load_repo_driver", load)
    monkeypatch.setattr(commands.repo_utils, "do_push", unittest_mock.MagicMock())
    result = testing.CliRunner().invoke(
        cli.exordos,
        [
            "--config",
            str(tmp_path / "missing.yaml"),
            "push",
            "--driver",
            "realm",
        ],
    )
    assert result.exit_code == 0, result.output
    assert load.call_args.kwargs["user"] is None
    assert load.call_args.kwargs["password"] is None
    assert load.call_args.kwargs["endpoint"] is None


@pytest.mark.parametrize("option", ["-a", "--access-token"])
def test_push_global_access_token_without_credentials(tmp_path, monkeypatch, option):
    from unittest import mock as unittest_mock

    from exordos.cmd.repo import commands
    from exordos.repo import realm

    push = unittest_mock.MagicMock()
    monkeypatch.setattr(commands.repo_utils, "do_push", push)
    with unittest_mock.patch.object(
        realm.base_client.CoreIamAuthenticator, "authenticate"
    ) as authenticate:
        result = testing.CliRunner().invoke(
            cli.exordos,
            [
                "--config",
                str(tmp_path / "missing.yaml"),
                "-e",
                "https://28de8b.exordos.io/api/core",
                option,
                "supplied-token",
                "push",
                "--driver",
                "realm",
            ],
        )
    assert result.exit_code == 0, result.output
    authenticate.assert_not_called()
    driver = push.call_args.args[0]
    import requests

    request = requests.Request("PUT", driver.index_path).prepare()
    driver._session.auth(request)
    assert request.headers["Authorization"] == "Bearer supplied-token"
    assert driver.index_path == (
        "https://28de8b.exordos.io/repo/00000000-0000-0000-0000-000000000000/"
        "exordos-elements/inventory.json"
    )
