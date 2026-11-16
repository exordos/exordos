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

import io

from rich import console as rich_console

from exordos.common import table as table_utils

UUID = "04ae8c93-a744-43fd-be24-94a9a9d1f0e2"
NAME = "dbaas-dp-6d7cc758-ea58-4ee5-b1c2-0123456789ab"


def _console(width: int) -> rich_console.Console:
    return rich_console.Console(file=io.StringIO(), width=width)


def _render(table, width: int) -> str:
    console = _console(width)
    console.print(table)
    return console.file.getvalue()


def _columns_text(output: str) -> list:
    # Folded values are split over lines, so join every column's lines
    rows = [
        line.strip("\u2502").split("\u2502")
        for line in output.splitlines()
        if line.startswith("\u2502")
    ]
    return ["".join(cell.strip() for cell in col) for col in zip(*rows, strict=False)]


def test_fill_table_narrow_terminal_uuid_and_name_not_truncated():
    entities = [
        {
            "uuid": UUID,
            "name": NAME,
            "image": "https://repo.exordos.com/exordos/images/some-long-image",
            "status": "ACTIVE",
        }
    ]
    fields_map = {"UUID": "uuid", "Name": "name", "Image": "image", "Status": "status"}

    output = _render(table_utils.fill_table(entities, fields_map), width=120)

    columns = _columns_text(output)
    assert columns[0] == UUID
    assert columns[1] == NAME


def test_get_table_other_columns_wrap():
    table = table_utils.get_table("UUID", "Name", "Image")

    assert [c.overflow for c in table.columns] == ["fold", "fold", "ellipsis"]
    assert [c.no_wrap for c in table.columns] == [True, False, False]
    assert table.columns[2].min_width == len("Image")


def test_fill_table_80_columns_other_columns_visible():
    entities = [
        {
            "uuid": UUID,
            "name": NAME,
            "image": "https://repo.exordos.com/exordos/images/some-long-image",
            "status": "ACTIVE",
        }
    ]
    fields_map = {"UUID": "uuid", "Name": "name", "Image": "image", "Status": "status"}

    output = _render(table_utils.fill_table(entities, fields_map), width=80)

    assert "Image" in output
    assert "Status" in output
    columns = _columns_text(output)
    assert columns[0] == UUID
    assert columns[1] == NAME


def _wide_table():
    headers = [
        "UUID",
        "Name",
        "Project",
        "Cores",
        "RAM",
        "Status",
        "IP",
        "Image",
        "Created",
    ]
    table = table_utils.get_table(*headers)
    table.add_row(
        UUID,
        NAME,
        "12345678-c625-4fee-81d5-f691897b0000",
        "4",
        "2048",
        "ACTIVE",
        "10.20.0.24",
        "https://repo.exordos.com/exordos/images/some-long-image",
        "2026-09-30T05:00:00",
    )
    return table


def test_fit_table_to_width_wide_console_keeps_uuid_no_wrap():
    table = _wide_table()

    table_utils.fit_table_to_width(table, _console(140))

    assert table.columns[0].no_wrap is True


def test_fit_table_to_width_narrow_console_folds_uuid():
    table = _wide_table()

    table_utils.fit_table_to_width(table, _console(60))

    assert table.columns[0].no_wrap is False


def test_fit_table_to_width_9_columns_at_100_not_cropped():
    table = _wide_table()

    table_utils.fit_table_to_width(table, _console(100))
    output = _render(table, width=100)

    lines = output.splitlines()
    assert all(len(line) <= 100 for line in lines)
    # The right border is present, so no column is cropped off
    assert all(line[-1] in "┓┃┩│┘" for line in lines)
    assert "Created" in output
    columns = _columns_text(output)
    assert columns[0] == UUID
    assert columns[1] == NAME


def test_show_resource_json_preserves_native_types(capsys):
    import json

    entity = {
        "name": "узел",
        "cores": 2,
        "enabled": False,
        "parent": None,
        "network": {"ipv4": "192.0.2.1"},
        "disks": [{"size": 10}],
    }
    table_utils.show_resource(entity, output="json")

    assert json.loads(capsys.readouterr().out) == entity


def test_show_data_json_keeps_field_value_rows(capsys):
    import json

    table_utils.show_data({"cores": 2, "spec": {"enabled": True}}, output="json")

    assert json.loads(capsys.readouterr().out) == [
        {"field": "cores", "value": "2"},
        {"field": "spec", "value": "{'enabled': True}"},
    ]


class TestFillTable:
    def test_callable_field_returning_a_bool_is_rendered(self) -> None:
        fields_map = {
            "Ephemeral": lambda e: e["ephemeral"],
        }

        result = table_utils.fill_table([{"ephemeral": False}], fields_map)

        assert list(result.columns[0].cells) == ["False"]

    def test_callable_field_returning_an_int_is_rendered(self) -> None:
        fields_map = {
            "Total": lambda e: e["total"],
        }

        result = table_utils.fill_table([{"total": 100}], fields_map)

        assert list(result.columns[0].cells) == ["100"]
