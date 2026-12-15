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
from unittest import mock
import uuid as sys_uuid

import click
from click import testing
import pytest

from exordos import constants as c
from exordos import utils
from exordos.builder import base as builder_base
from exordos.cmd.em.elements import commands as em_elements
from exordos.cmd.repo import commands as repo_commands
from exordos.cmd.repo.elements import commands as repo_elements
from exordos.common import cmd_context
from exordos.repo import utils as repo_utils


class TestRepositoryClear:
    def test_clear_repository_deletes_only_elements(self):
        client = mock.MagicMock()
        repository_uuid = str(sys_uuid.uuid4())
        element_uuids = [str(sys_uuid.uuid4()), str(sys_uuid.uuid4())]
        client.filter.return_value = [{"uuid": uuid} for uuid in element_uuids]
        with mock.patch(
            "exordos.cmd.repo.commands.base_client.get_user_api_client",
            return_value=client,
        ):
            result = testing.CliRunner().invoke(
                repo_commands.repository_group,
                ["clear", repository_uuid, "--yes"],
                obj=mock.MagicMock(),
            )

        assert result.exit_code == 0, result.output
        client.filter.assert_called_once_with(
            c.REPOSITORY_ELEMENT_COLLECTION,
            repository=f"{c.REPOSITORY_COLLECTION}{repository_uuid}",
        )
        assert client.delete.call_args_list == [
            mock.call(c.REPOSITORY_ELEMENT_COLLECTION, uuid=uuid)
            for uuid in element_uuids
        ]
        assert f"repository {repository_uuid} cleared" in result.output

    def test_clear_repository_declined_confirmation(self):
        client = mock.MagicMock()
        with (
            mock.patch(
                "exordos.cmd.repo.commands.base_client.get_user_api_client",
                return_value=client,
            ),
            mock.patch("questionary.confirm") as confirm,
        ):
            confirm.return_value.ask.return_value = False
            result = testing.CliRunner().invoke(
                repo_commands.repository_group,
                ["clear", str(sys_uuid.uuid4())],
                obj=mock.MagicMock(),
            )

        assert result.exit_code == 0, result.output
        client.filter.assert_not_called()
        client.delete.assert_not_called()


class TestRepositoryDelete:
    def test_delete_repository_elements_before_repository(self):
        client = mock.MagicMock()
        repository_uuid = str(sys_uuid.uuid4())
        element_uuid = str(sys_uuid.uuid4())
        client.filter.return_value = [{"uuid": element_uuid}]
        with mock.patch(
            "exordos.cmd.repo.commands.base_client.get_user_api_client",
            return_value=client,
        ):
            result = testing.CliRunner().invoke(
                repo_commands.repository_group,
                ["delete", repository_uuid, "--yes"],
                obj=mock.MagicMock(),
            )

        assert result.exit_code == 0, result.output
        client.filter.assert_called_once_with(
            c.REPOSITORY_ELEMENT_COLLECTION,
            repository=f"{c.REPOSITORY_COLLECTION}{repository_uuid}",
        )
        assert client.delete.call_args_list == [
            mock.call(c.REPOSITORY_ELEMENT_COLLECTION, uuid=element_uuid),
            mock.call(c.REPOSITORY_COLLECTION, uuid=repository_uuid),
        ]

    def test_delete_repository_by_name_without_elements(self):
        client = mock.MagicMock()
        repository_uuid = str(sys_uuid.uuid4())
        client.filter.side_effect = [
            [{"uuid": repository_uuid, "name": "upload"}],
            [],
        ]
        with mock.patch(
            "exordos.cmd.repo.commands.base_client.get_user_api_client",
            return_value=client,
        ):
            result = testing.CliRunner().invoke(
                repo_commands.repository_group,
                ["delete", "upload", "--yes"],
                obj=mock.MagicMock(),
            )

        assert result.exit_code == 0, result.output
        client.delete.assert_called_once_with(
            c.REPOSITORY_COLLECTION, uuid=repository_uuid
        )

    def test_delete_repository_declined_confirmation(self):
        client = mock.MagicMock()
        with (
            mock.patch(
                "exordos.cmd.repo.commands.base_client.get_user_api_client",
                return_value=client,
            ),
            mock.patch("questionary.confirm") as confirm,
        ):
            confirm.return_value.ask.return_value = False
            result = testing.CliRunner().invoke(
                repo_commands.repository_group,
                ["delete", str(sys_uuid.uuid4())],
                obj=mock.MagicMock(),
            )

        assert result.exit_code == 0, result.output
        client.filter.assert_not_called()
        client.delete.assert_not_called()


class TestRepoElementsDelete:
    @pytest.mark.parametrize("command", ["delete", "d"])
    def test_delete_multiple_elements(self, command):
        client = mock.MagicMock()
        uuids = [str(sys_uuid.uuid4()), str(sys_uuid.uuid4())]
        with mock.patch(
            "exordos.cmd.base.base_client.get_user_api_client", return_value=client
        ):
            result = testing.CliRunner().invoke(
                repo_elements.elements_group,
                [command, *uuids, "--yes"],
                obj=mock.MagicMock(),
            )
        assert result.exit_code == 0, result.output
        assert client.delete.call_count == 2
        for uuid in uuids:
            client.delete.assert_any_call(
                c.REPOSITORY_ELEMENT_COLLECTION, uuid=uuid
            )

    def test_delete_declined_confirmation(self):
        client = mock.MagicMock()
        with (
            mock.patch(
                "exordos.cmd.base.base_client.get_user_api_client", return_value=client
            ),
            mock.patch("questionary.confirm") as confirm,
        ):
            confirm.return_value.ask.return_value = False
            result = testing.CliRunner().invoke(
                repo_elements.elements_group,
                ["delete", str(sys_uuid.uuid4())],
                obj=mock.MagicMock(),
            )
        assert result.exit_code == 0, result.output
        confirm.assert_called_once()
        client.delete.assert_not_called()


class TestUrn:
    """Tests for exordos.utils.urn."""

    def test_urn_format(self) -> None:
        assert utils.urn("images", "abc-123") == "urn:images:abc-123"

    def test_urn_namespace(self) -> None:
        assert utils.urn("foo", "bar") == "urn:foo:bar"


class TestBuildDriverSpec:
    """Tests for exordos.cmd.repo.commands._build_driver_spec."""

    def test_none_url_returns_none(self) -> None:
        assert repo_commands._build_driver_spec(None, "u", "p") is None

    def test_url_only(self) -> None:
        spec = repo_commands._build_driver_spec("https://example.com/", None, None)
        assert spec == {"kind": "nginx", "url": "https://example.com/"}

    def test_url_with_username(self) -> None:
        spec = repo_commands._build_driver_spec("https://example.com/", "bob", None)
        assert spec == {
            "kind": "nginx",
            "url": "https://example.com/",
            "username": "bob",
        }

    def test_url_with_password(self) -> None:
        spec = repo_commands._build_driver_spec("https://example.com/", None, "secret")
        assert spec == {
            "kind": "nginx",
            "url": "https://example.com/",
            "password": "secret",
        }

    def test_url_with_credentials(self) -> None:
        spec = repo_commands._build_driver_spec("https://example.com/", "bob", "secret")
        assert spec == {
            "kind": "nginx",
            "url": "https://example.com/",
            "username": "bob",
            "password": "secret",
        }


class TestExtractRepositoryUuid:
    """Tests for exordos.cmd.repo.elements.commands._extract_repository_uuid."""

    def test_empty_when_no_repository(self) -> None:
        assert repo_elements._extract_repository_uuid({}) == ""

    def test_empty_when_repository_empty(self) -> None:
        assert repo_elements._extract_repository_uuid({"repository": ""}) == ""

    def test_extracts_uuid_from_ref(self) -> None:
        u = "12345678-1234-1234-1234-123456789abc"
        ref = f"/v1/repo/repositories/{u}"
        result = repo_elements._extract_repository_uuid({"repository": ref})
        assert result == str(sys_uuid.UUID(u))

    def test_returns_raw_when_not_uuid(self) -> None:
        # A non-UUID tail is returned as-is
        result = repo_elements._extract_repository_uuid({"repository": "some-name"})
        assert result == "some-name"


class TestFilterAndSortElements:
    """Tests for exordos.cmd.repo.elements.commands._filter_and_sort_elements."""

    def _elem(self, name, version, status=None):
        elem = {"name": name, "version": version, "uuid": str(sys_uuid.uuid4())}
        if status is not None:
            elem["status"] = status
        return elem

    def test_filters_dev_versions_by_default(self) -> None:
        entities = [
            self._elem("a", "1.0.0"),
            self._elem("a", "1.0.0-dev+abc.12345678"),
            self._elem("b", "2.0.0"),
        ]
        result = repo_elements._filter_and_sort_elements(entities, {})
        versions = [e["version"] for e in result]
        assert "1.0.0-dev+abc.12345678" not in versions
        assert set(versions) == {"1.0.0", "2.0.0"}

    def test_dev_flag_keeps_all(self) -> None:
        entities = [
            self._elem("a", "1.0.0"),
            self._elem("a", "1.0.0-dev+abc.12345678"),
        ]
        result = repo_elements._filter_and_sort_elements(entities, {"dev": True})
        assert len(result) == 2

    def test_sorted_by_name_then_version(self) -> None:
        entities = [
            self._elem("b", "1.0.0"),
            self._elem("a", "2.0.0"),
            self._elem("a", "1.0.0"),
        ]
        result = repo_elements._filter_and_sort_elements(entities, {})
        assert [(e["name"], e["version"]) for e in result] == [
            ("a", "1.0.0"),
            ("a", "2.0.0"),
            ("b", "1.0.0"),
        ]

    def test_keeps_non_release_with_non_hidden_status(self) -> None:
        entities = [
            self._elem("a", "1.0.0-dev+abc", status="ERROR"),
            self._elem("a", "1.0.0-dev+def", status="ACTIVE"),
            self._elem("a", "1.0.0-dev+ghi", status="IN_PROGRESS"),
        ]
        result = repo_elements._filter_and_sort_elements(entities, {})
        assert {e["version"] for e in result} == {
            "1.0.0-dev+abc",
            "1.0.0-dev+def",
            "1.0.0-dev+ghi",
        }

    def test_filters_non_release_with_new_or_available_status(self) -> None:
        entities = [
            self._elem("a", "1.0.0-dev+abc", status="NEW"),
            self._elem("a", "1.0.0-dev+def", status="AVAILABLE"),
            self._elem("a", "1.0.0"),
        ]
        result = repo_elements._filter_and_sort_elements(entities, {})
        assert [e["version"] for e in result] == ["1.0.0"]

    def test_keeps_release_regardless_of_status(self) -> None:
        entities = [
            self._elem("a", "1.0.0", status="NEW"),
            self._elem("a", "2.0.0", status="AVAILABLE"),
        ]
        result = repo_elements._filter_and_sort_elements(entities, {})
        assert {e["version"] for e in result} == {"1.0.0", "2.0.0"}


class TestGetSortKey:
    """Tests for exordos.cmd.em.elements.commands._get_sort_key."""

    def test_priority_from_repository_ref(self) -> None:
        u = "12345678-1234-1234-1234-123456789abc"
        element = {
            "version": "1.0.0",
            "repository": f"/v1/repo/repositories/{u}",
        }
        repo_priorities = {u: 100}
        priority, version = em_elements._get_sort_key(element, repo_priorities)
        assert priority == 100
        assert str(version) == "1.0.0"

    def test_default_priority_zero(self) -> None:
        element = {"version": "2.0.0"}
        priority, _ = em_elements._get_sort_key(element, {})
        assert priority == 0

    def test_unknown_repo_uuid_defaults_to_zero(self) -> None:
        u = "12345678-1234-1234-1234-123456789abc"
        element = {
            "version": "1.0.0",
            "repository": f"/v1/repo/repositories/{u}",
        }
        priority, _ = em_elements._get_sort_key(element, {})
        assert priority == 0

    def test_invalid_repository_ref_defaults_to_zero(self) -> None:
        element = {"version": "1.0.0", "repository": "not-a-uuid"}
        priority, _ = em_elements._get_sort_key(element, {})
        assert priority == 0

    def test_priority_outranks_version(self) -> None:
        u = "12345678-1234-1234-1234-123456789abc"
        newer = {"version": "0.0.35", "repository": ""}
        older = {"version": "0.0.6", "repository": f"/v1/repo/repositories/{u}"}
        repo_priorities = {u: 4096}
        assert em_elements._get_sort_key(
            older, repo_priorities
        ) > em_elements._get_sort_key(newer, repo_priorities)


class TestSelectElementByName:
    """Tests for exordos.cmd.em.elements.commands._select_element_by_name."""

    def _client(self, elements, repositories=None):
        client = mock.MagicMock()

        def fake_filter(collection, **filters):
            if collection.endswith("/repositories/"):
                return repositories or []
            return elements

        client.filter.side_effect = fake_filter
        return client

    def test_no_elements_raises(self) -> None:
        client = self._client([])
        with pytest.raises(click.ClickException, match="No elements found"):
            em_elements._select_element_by_name(client, "foo", None)

    @pytest.mark.parametrize("version_filter", [None, "2.0.0"])
    def test_select_element_by_name_only_current_version(self, version_filter) -> None:
        client = self._client([{"name": "foo", "version": "1.0.0", "uuid": "u"}])
        if version_filter is None:
            assert (
                em_elements._select_element_by_name(
                    client, "foo", None, exclude_uuid="u", newer_than="1.0.0"
                )
                is None
            )
        else:
            with pytest.raises(click.ClickException, match="No elements found"):
                em_elements._select_element_by_name(
                    client, "foo", version_filter, exclude_uuid="u"
                )

    def test_no_stable_versions_raises(self) -> None:
        client = self._client(
            [{"name": "foo", "version": "1.0.0-dev+abc.12345678", "uuid": "u"}]
        )
        with pytest.raises(click.ClickException, match="No stable versions"):
            em_elements._select_element_by_name(client, "foo", None)

    def _patch_select(self, chosen):
        select_mock = mock.MagicMock()
        select_mock.return_value.ask.return_value = chosen
        return mock.patch("questionary.select", select_mock), select_mock

    def test_asks_user_when_several_versions_available(self) -> None:
        u_low = "11111111-1111-1111-1111-111111111111"
        u_high = "22222222-2222-2222-2222-222222222222"
        elements = [
            {
                "name": "foo",
                "version": "1.0.0",
                "uuid": "u1",
                "repository": f"/v1/repo/repositories/{u_low}",
            },
            {
                "name": "foo",
                "version": "2.0.0",
                "uuid": "u2",
                "repository": f"/v1/repo/repositories/{u_high}",
            },
            {
                "name": "foo",
                "version": "1.5.0",
                "uuid": "u3",
                "repository": f"/v1/repo/repositories/{u_low}",
            },
        ]
        repositories = [
            {"uuid": u_low, "priority": 10},
            {"uuid": u_high, "priority": 4096},
        ]
        client = self._client(elements, repositories)
        patcher, select_mock = self._patch_select(elements[2])
        with patcher:
            selected = em_elements._select_element_by_name(client, "foo", None)
        assert selected["uuid"] == "u3"
        offered = [c.value["version"] for c in select_mock.call_args.kwargs["choices"]]
        assert offered == ["2.0.0", "1.5.0", "1.0.0"]

    def test_single_repository_selects_latest_without_asking(self) -> None:
        """All versions live in one repository: take the latest, don't ask."""
        u_repo = "11111111-1111-1111-1111-111111111111"
        elements = [
            {
                "name": "foo",
                "version": "0.0.12",
                "uuid": "u1",
                "repository": f"/v1/repo/repositories/{u_repo}",
            },
            {
                "name": "foo",
                "version": "0.0.13",
                "uuid": "u2",
                "repository": f"/v1/repo/repositories/{u_repo}",
            },
        ]
        repositories = [{"uuid": u_repo, "priority": 10}]
        client = self._client(elements, repositories)
        patcher, select_mock = self._patch_select(elements[0])
        with patcher:
            selected = em_elements._select_element_by_name(client, "foo", None)
        assert selected["uuid"] == "u2"
        select_mock.assert_not_called()

    def _requested_collections(self, client) -> list[str]:
        return [call.args[0] for call in client.filter.call_args_list]

    def test_single_repository_skips_repositories_request(self) -> None:
        """Repository priorities are irrelevant for one repo: don't fetch them."""
        u_repo = "11111111-1111-1111-1111-111111111111"
        elements = [
            {
                "name": "foo",
                "version": "0.0.12",
                "uuid": "u1",
                "repository": f"/v1/repo/repositories/{u_repo}",
            },
            {
                "name": "foo",
                "version": "0.0.13",
                "uuid": "u2",
                "repository": f"/v1/repo/repositories/{u_repo}",
            },
        ]
        client = self._client(elements, [{"uuid": u_repo, "priority": 10}])
        em_elements._select_element_by_name(client, "foo", None)
        assert not [
            collection
            for collection in self._requested_collections(client)
            if collection.endswith("/repositories/")
        ]

    def test_several_repositories_fetch_repositories_once(self) -> None:
        """Priorities are needed to rank across repos, so they are fetched."""
        u_low = "11111111-1111-1111-1111-111111111111"
        u_high = "22222222-2222-2222-2222-222222222222"
        elements = [
            {
                "name": "foo",
                "version": "1.0.0",
                "uuid": "u1",
                "repository": f"/v1/repo/repositories/{u_low}",
            },
            {
                "name": "foo",
                "version": "1.0.0",
                "uuid": "u2",
                "repository": f"/v1/repo/repositories/{u_high}",
            },
        ]
        repositories = [
            {"uuid": u_low, "priority": 10},
            {"uuid": u_high, "priority": 100},
        ]
        client = self._client(elements, repositories)
        selected = em_elements._select_element_by_name(client, "foo", None)
        assert selected["uuid"] == "u2"
        assert [
            collection
            for collection in self._requested_collections(client)
            if collection.endswith("/repositories/")
        ] == ["/v1/repo/repositories/"]

    def test_element_query_requests_only_selection_fields(self) -> None:
        """The embedded manifest must stay out of the selection response."""
        elements = [{"name": "foo", "version": "1.0.0", "uuid": "u1", "repository": ""}]
        client = self._client(elements)
        em_elements._select_element_by_name(client, "foo", None)
        collection = self._requested_collections(client)[0]
        base, _, query = collection.partition("?")
        assert base == "/v1/repo/elements/"
        assert sorted(query.split("&")) == sorted(
            f"fields={field}" for field in em_elements.SELECTION_FIELDS
        )
        assert "fields=manifest" not in collection

    def test_aborts_when_version_selection_is_cancelled(self) -> None:
        u_low = "11111111-1111-1111-1111-111111111111"
        u_high = "22222222-2222-2222-2222-222222222222"
        elements = [
            {
                "name": "foo",
                "version": "1.0.0",
                "uuid": "u1",
                "repository": f"/v1/repo/repositories/{u_low}",
            },
            {
                "name": "foo",
                "version": "2.0.0",
                "uuid": "u2",
                "repository": f"/v1/repo/repositories/{u_high}",
            },
        ]
        repositories = [
            {"uuid": u_low, "priority": 10},
            {"uuid": u_high, "priority": 4096},
        ]
        client = self._client(elements, repositories)
        patcher, _ = self._patch_select(None)
        with patcher, pytest.raises(click.Abort):
            em_elements._select_element_by_name(client, "foo", None)

    def test_auto_select_takes_highest_priority_repo(self) -> None:
        u_low = "11111111-1111-1111-1111-111111111111"
        u_high = "22222222-2222-2222-2222-222222222222"
        elements = [
            {
                "name": "foo",
                "version": "2.0.0",
                "uuid": "u1",
                "repository": f"/v1/repo/repositories/{u_low}",
            },
            {
                "name": "foo",
                "version": "1.0.0",
                "uuid": "u2",
                "repository": f"/v1/repo/repositories/{u_high}",
            },
        ]
        repositories = [
            {"uuid": u_low, "priority": 10},
            {"uuid": u_high, "priority": 4096},
        ]
        client = self._client(elements, repositories)
        selected = em_elements._select_element_by_name(
            client, "foo", None, auto_select=True
        )
        assert selected["uuid"] == "u2"

    def test_newer_than_drops_older_candidates(self) -> None:
        elements = [
            {"name": "foo", "version": "1.0.0", "uuid": "u1", "repository": ""},
            {"name": "foo", "version": "2.0.0", "uuid": "u2", "repository": ""},
        ]
        client = self._client(elements)
        selected = em_elements._select_element_by_name(
            client, "foo", None, newer_than="1.0.0"
        )
        assert selected["uuid"] == "u2"

    def test_newer_than_returns_none_without_candidates(self) -> None:
        elements = [
            {"name": "foo", "version": "1.0.0", "uuid": "u1", "repository": ""},
            {"name": "foo", "version": "2.0.0", "uuid": "u2", "repository": ""},
        ]
        client = self._client(elements)
        assert (
            em_elements._select_element_by_name(client, "foo", None, newer_than="2.0.0")
            is None
        )

    def test_selects_higher_priority_repo(self) -> None:
        u_low = "11111111-1111-1111-1111-111111111111"
        u_high = "22222222-2222-2222-2222-222222222222"
        elements = [
            {
                "name": "foo",
                "version": "1.0.0",
                "uuid": "u1",
                "repository": f"/v1/repo/repositories/{u_low}",
            },
            {
                "name": "foo",
                "version": "1.0.0",
                "uuid": "u2",
                "repository": f"/v1/repo/repositories/{u_high}",
            },
        ]
        repositories = [
            {"uuid": u_low, "priority": 10},
            {"uuid": u_high, "priority": 100},
        ]
        client = self._client(elements, repositories)
        selected = em_elements._select_element_by_name(client, "foo", None)
        assert selected["uuid"] == "u2"

    def test_asks_user_about_newer_version_in_lower_priority_repo(self) -> None:
        u_low = "11111111-1111-1111-1111-111111111111"
        u_high = "22222222-2222-2222-2222-222222222222"
        elements = [
            {
                "name": "foo",
                "version": "0.0.35",
                "uuid": "u1",
                "repository": f"/v1/repo/repositories/{u_low}",
            },
            {
                "name": "foo",
                "version": "0.0.6",
                "uuid": "u2",
                "repository": f"/v1/repo/repositories/{u_high}",
            },
        ]
        repositories = [
            {"uuid": u_low, "priority": 10, "name": "extra"},
            {"uuid": u_high, "priority": 4096, "name": "main"},
        ]
        client = self._client(elements, repositories)
        patcher, select_mock = self._patch_select(elements[0])
        with patcher:
            selected = em_elements._select_element_by_name(client, "foo", None)
        assert selected["uuid"] == "u1"
        titles = [c.title for c in select_mock.call_args.kwargs["choices"]]
        assert titles == ["0.0.35 (repo: extra)", "0.0.6 (repo: main)"]

    def test_version_filter_exact_match(self) -> None:
        elements = [
            {"name": "foo", "version": "1.0.0", "uuid": "u1", "repository": ""},
            {"name": "foo", "version": "2.0.0", "uuid": "u2", "repository": ""},
        ]
        client = self._client(elements)
        selected = em_elements._select_element_by_name(client, "foo", "1.0.0")
        assert selected["uuid"] == "u1"

    def test_version_filter_no_match_raises(self) -> None:
        elements = [
            {"name": "foo", "version": "1.0.0", "uuid": "u1", "repository": ""},
        ]
        client = self._client(elements)
        with pytest.raises(click.ClickException, match="No elements found"):
            em_elements._select_element_by_name(client, "foo", "9.9.9")

    def test_version_filter_allows_dev(self) -> None:
        """Explicit version filter allows selecting development versions."""
        elements = [
            {
                "name": "foo",
                "version": "1.0.0-dev+abc.12345678",
                "uuid": "u1",
                "repository": "",
            },
        ]
        client = self._client(elements)
        selected = em_elements._select_element_by_name(
            client, "foo", "1.0.0-dev+abc.12345678"
        )
        assert selected["uuid"] == "u1"


class TestSelectCurrentElementByName:
    """Tests for exordos.cmd.em.elements.commands._select_current_element_by_name."""

    def _client(self, elements):
        client = mock.MagicMock()
        client.filter.return_value = elements
        return client

    def test_no_installed_raises(self) -> None:
        client = self._client(
            [{"name": "foo", "version": "1.0.0", "uuid": "u1", "status": "NEW"}]
        )
        with pytest.raises(click.ClickException, match="No installed element"):
            em_elements._select_current_element_by_name(client, "foo")

    def test_selects_active(self) -> None:
        client = self._client(
            [{"name": "foo", "version": "1.0.0", "uuid": "u1", "status": "ACTIVE"}]
        )
        selected = em_elements._select_current_element_by_name(client, "foo")
        assert selected["uuid"] == "u1"

    def test_selects_in_progress(self) -> None:
        client = self._client(
            [{"name": "foo", "version": "1.0.0", "uuid": "u1", "status": "IN_PROGRESS"}]
        )
        selected = em_elements._select_current_element_by_name(client, "foo")
        assert selected["uuid"] == "u1"

    def test_selects_by_installation_state(self) -> None:
        client = self._client(
            [
                {
                    "name": "foo",
                    "version": "1.0.0",
                    "uuid": "u1",
                    "status": "NEW",
                    "installation_state": "INSTALLED",
                }
            ]
        )
        selected = em_elements._select_current_element_by_name(client, "foo")
        assert selected["uuid"] == "u1"

    def test_multiple_installed_raises(self) -> None:
        client = self._client(
            [
                {"name": "foo", "version": "1.0.0", "uuid": "u1", "status": "ACTIVE"},
                {"name": "foo", "version": "2.0.0", "uuid": "u2", "status": "ACTIVE"},
            ]
        )
        with pytest.raises(click.ClickException, match="Multiple installed"):
            em_elements._select_current_element_by_name(client, "foo")

    def test_prefers_installed_over_active_status(self) -> None:
        # Reproduces #589 Window 1: right after `ee update`, the freshly
        # installed element is INSTALLED but status=NEW, while the stale
        # element being replaced is UNINSTALLED but still status=ACTIVE.
        client = self._client(
            [
                {
                    "name": "foo",
                    "version": "0.0.12",
                    "uuid": "u_old",
                    "status": "ACTIVE",
                    "installation_state": "UNINSTALLED",
                },
                {
                    "name": "foo",
                    "version": "0.0.11",
                    "uuid": "u_new",
                    "status": "NEW",
                    "installation_state": "INSTALLED",
                },
            ]
        )
        selected = em_elements._select_current_element_by_name(client, "foo")
        assert selected["uuid"] == "u_new"

    def test_prefers_installed_in_progress_over_active(self) -> None:
        # Reproduces #589 Window 2: new element is now IN_PROGRESS, old one
        # is still ACTIVE but UNINSTALLED.
        client = self._client(
            [
                {
                    "name": "foo",
                    "version": "0.0.12",
                    "uuid": "u_old",
                    "status": "ACTIVE",
                    "installation_state": "UNINSTALLED",
                },
                {
                    "name": "foo",
                    "version": "0.0.11",
                    "uuid": "u_new",
                    "status": "IN_PROGRESS",
                    "installation_state": "INSTALLED",
                },
            ]
        )
        selected = em_elements._select_current_element_by_name(client, "foo")
        assert selected["uuid"] == "u_new"

    def test_multiple_installed_by_state_raises(self) -> None:
        client = self._client(
            [
                {
                    "name": "foo",
                    "version": "1.0.0",
                    "uuid": "u1",
                    "status": "ACTIVE",
                    "installation_state": "INSTALLED",
                },
                {
                    "name": "foo",
                    "version": "2.0.0",
                    "uuid": "u2",
                    "status": "ACTIVE",
                    "installation_state": "INSTALLED",
                },
            ]
        )
        with pytest.raises(click.ClickException, match="Multiple installed"):
            em_elements._select_current_element_by_name(client, "foo")


class TestPushCmd:
    """Tests for exordos.cmd.repo.commands.push_cmd."""

    def _obj(self) -> cmd_context.ContextObject:
        return cmd_context.ContextObject(
            auth_data={},
            cfg_path=None,
            developer_key_path=None,
            cfg={},
            need_update=None,
        )

    def _invoke(self, args: list[str]) -> mock.MagicMock:
        with (
            mock.patch.object(
                repo_commands.repo_utils,
                "load_repo_driver",
                return_value=mock.MagicMock(),
            ),
            mock.patch.object(repo_commands.repo_utils, "do_push") as do_push_mock,
        ):
            result = testing.CliRunner().invoke(
                repo_commands.push_cmd, args, obj=self._obj()
            )
        assert result.exit_code == 0, result.output
        return do_push_mock

    @pytest.mark.parametrize("option", ["-u", "--user", "-p", "--password"])
    def test_push_cmd_rejects_local_credentials(self, option) -> None:
        result = testing.CliRunner().invoke(
            repo_commands.push_cmd,
            ["--driver", "realm", option, "secret"],
            obj=self._obj(),
        )
        assert result.exit_code == 2
        assert "No such option" in result.output

    def test_push_cmd_default_jobs(self) -> None:
        do_push_mock = self._invoke([])
        assert do_push_mock.call_args.args[-1] == 1

    def test_push_cmd_jobs_option(self) -> None:
        do_push_mock = self._invoke(["-j", "4"])
        assert do_push_mock.call_args.args[-1] == 4

    def test_push_cmd_rejects_zero_jobs(self) -> None:
        result = testing.CliRunner().invoke(
            repo_commands.push_cmd, ["-j", "0"], obj=self._obj()
        )
        assert result.exit_code != 0

    def test_push_cmd_delete_output(self, tmp_path) -> None:
        element_dir = tmp_path / "output"
        element_dir.mkdir()
        self._invoke(["-e", str(element_dir), "--delete-output"])
        assert not element_dir.exists()

    def test_push_cmd_keeps_output_by_default(self, tmp_path) -> None:
        element_dir = tmp_path / "output"
        element_dir.mkdir()
        self._invoke(["-e", str(element_dir)])
        assert element_dir.exists()

    def test_push_cmd_delete_output_keeps_dir_on_failure(self, tmp_path) -> None:
        element_dir = tmp_path / "output"
        element_dir.mkdir()
        with (
            mock.patch.object(
                repo_commands.repo_utils,
                "load_repo_driver",
                return_value=mock.MagicMock(),
            ),
            mock.patch.object(
                repo_commands.repo_utils, "do_push", side_effect=RuntimeError
            ),
        ):
            result = testing.CliRunner().invoke(
                repo_commands.push_cmd,
                ["-e", str(element_dir), "--delete-output"],
                obj=self._obj(),
            )
        assert result.exit_code != 0
        assert element_dir.exists()


class TestUpdateCmd:
    """Tests for exordos.cmd.em.elements.commands.update_cmd."""

    def _obj(self) -> cmd_context.ContextObject:
        return cmd_context.ContextObject(
            auth_data={},
            cfg_path=None,
            developer_key_path=None,
            cfg={},
            need_update=None,
        )

    def _invoke(self, args: list[str], current: dict, target: dict):
        with (
            mock.patch.object(em_elements.base_client, "get_user_api_client"),
            mock.patch.object(
                em_elements,
                "_select_current_element_by_name",
                return_value=current,
            ),
            mock.patch.object(
                em_elements, "_select_element_by_name", return_value=target
            ),
            mock.patch.object(em_elements.base_client, "action_entity") as action_mock,
        ):
            result = testing.CliRunner().invoke(
                em_elements.update_cmd, args, obj=self._obj()
            )
        assert result.exit_code == 0, result.output
        return result, action_mock

    def test_update_cmd_without_newer_candidate_is_not_proposed(self) -> None:
        # Only strictly newer candidates are considered, so the selection
        # returns nothing when the installed element is the newest one.
        current = {"name": "foo", "version": "0.0.34", "uuid": "u_cur"}
        result, action_mock = self._invoke(["foo"], current, None)
        assert "already up to date" in result.output
        action_mock.assert_not_called()

    def test_update_cmd_limits_candidates_to_newer_versions(self) -> None:
        current = {"name": "foo", "version": "0.0.33", "uuid": "u_cur"}
        target = {"name": "foo", "version": "0.0.34", "uuid": "u_new"}
        with (
            mock.patch.object(em_elements.base_client, "get_user_api_client"),
            mock.patch.object(
                em_elements,
                "_select_current_element_by_name",
                return_value=current,
            ),
            mock.patch.object(
                em_elements, "_select_element_by_name", return_value=target
            ) as select_mock,
            mock.patch.object(em_elements.base_client, "action_entity"),
        ):
            result = testing.CliRunner().invoke(
                em_elements.update_cmd, ["-y", "foo"], obj=self._obj()
            )
        assert result.exit_code == 0, result.output
        assert select_mock.call_args.kwargs["newer_than"] == "0.0.33"
        assert select_mock.call_args.kwargs["auto_select"] is True

    def test_update_cmd_newer_candidate_upgrades(self) -> None:
        current = {"name": "foo", "version": "0.0.33", "uuid": "u_cur"}
        target = {"name": "foo", "version": "0.0.34", "uuid": "u_new"}
        _, action_mock = self._invoke(["-y", "foo"], current, target)
        assert action_mock.call_args.kwargs["target"] == "u_new"

    def test_update_cmd_explicit_version_allows_downgrade(self) -> None:
        current = {"name": "foo", "version": "0.0.34", "uuid": "u_cur"}
        target = {"name": "foo", "version": "0.0.33", "uuid": "u_old"}
        _, action_mock = self._invoke(["-y", "-v", "0.0.33", "foo"], current, target)
        assert action_mock.call_args.kwargs["target"] == "u_old"


class TestDoPush:
    """Tests for exordos.repo.utils.do_push."""

    def _element_dir(self, tmp_path: pathlib.Path) -> pathlib.Path:
        inventory = builder_base.ElementInventory(name="elem", version="1.0.0")
        elements_dir = tmp_path / c.ELEMENT_REPO_PATH
        elements_dir.mkdir(parents=True)
        (elements_dir / "inventory.json").write_text(
            json.dumps({"elements": {"elem": {"1.0.0": inventory.to_dict()}}})
        )
        return tmp_path

    def test_do_push_prints_pushed_element_without_tty(
        self, tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        driver = mock.MagicMock()
        driver.name = "exordos_repo"

        repo_utils.do_push(driver, self._element_dir(tmp_path), False, False)

        assert "Push elem to exordos_repo..." in capsys.readouterr().out
        driver.push.assert_called_once()

    def test_do_push_uses_spinner_on_tty(
        self, tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        driver = mock.MagicMock()
        driver.name = "exordos_repo"

        with mock.patch.object(repo_utils.sys.stdout, "isatty", return_value=True):
            repo_utils.do_push(driver, self._element_dir(tmp_path), False, False)

        # The spinner owns the output, nothing is echoed as a plain line.
        assert "Push elem to exordos_repo..." not in capsys.readouterr().out
        driver.push.assert_called_once()


class TestRepositoryRefreshCmd:
    """Tests for exordos.cmd.repo.commands.repository_refresh_cmd."""

    def _obj(self) -> cmd_context.ContextObject:
        return cmd_context.ContextObject(
            auth_data={},
            cfg_path=None,
            developer_key_path=None,
            cfg={},
            need_update=None,
        )

    def test_repository_refresh_cmd_without_name_refreshes_lazy_repos(self) -> None:
        repositories = [
            {"uuid": "u1", "name": "repo1"},
            {"uuid": "u2", "name": "repo2"},
        ]
        with (
            mock.patch.object(repo_commands.base_client, "get_user_api_client"),
            mock.patch.object(
                repo_commands.base_client,
                "list_entities",
                return_value=repositories,
            ) as list_mock,
            mock.patch.object(
                repo_commands.base_client, "action_entity"
            ) as action_mock,
        ):
            result = testing.CliRunner().invoke(
                repo_commands.repository_refresh_cmd, [], obj=self._obj()
            )
        assert result.exit_code == 0, result.output
        assert list_mock.call_args.kwargs == {"sync_mode": "lazy"}
        assert [call.args[3] for call in action_mock.call_args_list] == ["u1", "u2"]
        assert "repo1" in result.output
        assert "repo2" in result.output

    def test_repository_refresh_cmd_with_name_refreshes_one(self) -> None:
        with (
            mock.patch.object(repo_commands.base_client, "get_user_api_client"),
            mock.patch.object(
                repo_commands.base_client, "_get_entity_uuid", return_value="u1"
            ),
            mock.patch.object(repo_commands.base_client, "list_entities") as list_mock,
            mock.patch.object(
                repo_commands.base_client, "action_entity"
            ) as action_mock,
        ):
            result = testing.CliRunner().invoke(
                repo_commands.repository_refresh_cmd, ["repo1"], obj=self._obj()
            )
        assert result.exit_code == 0, result.output
        list_mock.assert_not_called()
        action_mock.assert_called_once()
        assert action_mock.call_args.args[3] == "u1"

    def test_repository_refresh_cmd_without_name_continues_after_failure(self) -> None:
        repositories = [
            {"uuid": "u1", "name": "repo1"},
            {"uuid": "u2", "name": "repo2"},
        ]
        with (
            mock.patch.object(repo_commands.base_client, "get_user_api_client"),
            mock.patch.object(
                repo_commands.base_client,
                "list_entities",
                return_value=repositories,
            ),
            mock.patch.object(
                repo_commands.base_client,
                "action_entity",
                side_effect=[RuntimeError("boom"), None],
            ) as action_mock,
        ):
            result = testing.CliRunner().invoke(
                repo_commands.repository_refresh_cmd, [], obj=self._obj()
            )
        assert result.exit_code == 1, result.output
        assert [call.args[3] for call in action_mock.call_args_list] == ["u1", "u2"]
        assert "repo1" in result.output
        assert "boom" in result.output
        assert "was refreshed successfully" in result.output


class TestRepositoryVersions:
    def _invoke(self, versions, latest="1.10.0", args=()):
        def get(url):
            if url.endswith("/demo/latest/inventory.json"):
                return json.dumps({"version": latest}).encode()
            assert url == "https://repo.exordos.com/exordos-elements/inventory.json"
            return json.dumps({"elements": {"demo": dict.fromkeys(versions)}}).encode()

        with mock.patch("exordos.clients.repo._http_get", side_effect=get):
            return testing.CliRunner().invoke(
                repo_commands.repository_group,
                ["versions", "demo", "-o", "json", *args],
            )

    def test_versions_numeric_order_and_latest_alias(self):
        result = self._invoke(["1.9.0", "1.10.0", "2.0.0", "latest", "invalid"])
        assert result.exit_code == 0, result.output
        assert json.loads(result.output) == [
            {"version": "2.0.0", "latest": False},
            {"version": "1.10.0", "latest": True},
            {"version": "1.9.0", "latest": False},
        ]

    def test_versions_stable_excludes_prereleases(self):
        result = self._invoke(
            ["1.9.0", "1.10.0", "2.0.0rc1", "2.0.0.dev1"], args=["--stable"]
        )
        assert result.exit_code == 0, result.output
        assert [e["version"] for e in json.loads(result.output)] == ["1.10.0", "1.9.0"]

    def test_versions_includes_prereleases_by_default(self):
        result = self._invoke(["1.10.0", "2.0.0rc1"])
        assert result.exit_code == 0, result.output
        assert json.loads(result.output)[0]["version"] == "2.0.0rc1"

    def test_versions_custom_repository_and_table_output(self):
        with mock.patch.object(repo_commands.repo_client, "Repository") as repository:
            repository.return_value.get_element_versions_by_inventory.return_value = [
                "1.0.0"
            ]
            repository.return_value.get_latest_version.return_value = "1.0.0"
            result = testing.CliRunner().invoke(
                repo_commands.repository_group,
                ["versions", "demo", "--repo-url", "https://example.test/elements/"],
            )
        assert result.exit_code == 0, result.output
        repository.assert_called_once_with("https://example.test/elements")
        assert "1.0.0" in result.output and "yes" in result.output

    def test_versions_repository_failure_reports_error(self):
        with mock.patch(
            "exordos.clients.repo._http_get",
            side_effect=RuntimeError("repo unavailable"),
        ):
            result = testing.CliRunner().invoke(
                repo_commands.repository_group, ["versions", "demo"]
            )
        assert result.exit_code == 1
        assert "repo unavailable" in result.output

    def test_versions_missing_element_reports_error(self):
        with mock.patch(
            "exordos.clients.repo._http_get", return_value=b'{"elements": {}}'
        ):
            result = testing.CliRunner().invoke(
                repo_commands.repository_group, ["versions", "missing"]
            )
        assert result.exit_code == 1
        assert "missing" in result.output
