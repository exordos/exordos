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

import copy
import typing as tp

import pytest

from exordos.spec import schema


def make_scheme(model: tp.Dict[str, tp.Any]) -> tp.Dict[str, tp.Any]:
    return {
        "properties": {
            "resources": {
                "properties": {
                    "$core.nodes": {
                        "additionalProperties": {
                            "$ref": "#/components/schemas/Node",
                        },
                    },
                },
            },
        },
        "components": {"schemas": {"Node": model}},
    }


class TestSearchParameterExample:
    def test_search_parameter_example_direct_property(self) -> None:
        scheme = make_scheme({"properties": {"uuid": {"example": "node-uuid"}}})

        assert (
            schema.search_parameter_example(scheme, "$core.nodes", "uuid")
            == "node-uuid"
        )

    def test_search_parameter_example_one_of_with_properties(self) -> None:
        scheme = make_scheme(
            {
                "properties": {
                    "spec": {
                        "oneOf": [
                            {"properties": {"uuid": {"example": "node-uuid"}}},
                        ],
                    },
                },
            }
        )

        assert (
            schema.search_parameter_example(scheme, "$core.nodes", "uuid")
            == "node-uuid"
        )

    def test_search_parameter_example_one_of_with_ref(self) -> None:
        scheme = make_scheme(
            {
                "properties": {
                    "spec": {"oneOf": [{"$ref": "#/components/schemas/Spec"}]},
                },
            }
        )
        scheme["components"]["schemas"]["Spec"] = {
            "properties": {"uuid": {"example": "node-uuid"}},
        }

        assert (
            schema.search_parameter_example(scheme, "$core.nodes", "uuid")
            == "node-uuid"
        )

    def test_search_parameter_example_one_of_without_properties(self) -> None:
        scheme = make_scheme(
            {
                "properties": {
                    "spec": {"oneOf": [{"type": "string"}, {"type": "null"}]},
                },
            }
        )

        assert schema.search_parameter_example(scheme, "$core.nodes", "uuid") is None

    def test_search_parameter_example_model_without_properties(self) -> None:
        scheme = make_scheme({"type": "object"})

        assert schema.search_parameter_example(scheme, "$core.nodes", "uuid") is None

    @pytest.mark.parametrize(
        "field,path",
        [
            ({"properties": {"value": {"example": "nested"}}}, ("spec", "value")),
            (
                {"type": "array", "items": {"example": "nested"}},
                ("spec", 0),
            ),
            (
                {"oneOf": [{"$ref": "#/components/schemas/Spec"}]},
                ("spec", "value"),
            ),
        ],
    )
    def test_search_parameter_example_nested_path(self, field, path) -> None:
        scheme = make_scheme({"properties": {"spec": field}})
        scheme["components"]["schemas"]["Spec"] = {
            "properties": {"value": {"example": "nested"}},
        }

        assert (
            schema.search_parameter_example(scheme, "$core.nodes", "value", path)
            == "nested"
        )


class TestMutateManifest:
    def test_mutate_manifest_nested_callback_variable(self) -> None:
        scheme = make_scheme(
            {
                "type": "object",
                "properties": {
                    "callback": {
                        "type": "object",
                        "example": {"key": "value"},
                        "oneOf": [
                            {
                                "type": "object",
                                "properties": {
                                    "kind": {
                                        "type": "string",
                                        "enum": ["callback_uri"],
                                    },
                                    "callback": {
                                        "type": "string",
                                        "example": "any_string",
                                    },
                                },
                            },
                        ],
                    },
                },
            }
        )
        manifest = {
            "resources": {
                "$core.nodes": {
                    "grafana_idp": {
                        "callback": {
                            "kind": "callback_uri",
                            "callback": 'f"{$core.vs.variables.$var_grafana_root_url:value}/login/generic_oauth"',
                        },
                    },
                },
            },
        }

        mutated = schema.mutate_manifest(manifest, scheme)

        assert mutated["resources"]["$core.nodes"]["grafana_idp"]["callback"] == {
            "kind": "callback_uri",
            "callback": "any_string/login/generic_oauth",
        }
        schema.validate_yaml(mutated, scheme)


@pytest.mark.parametrize("in_list", [False, True])
@pytest.mark.parametrize(
    "url",
    [
        'f"https://{$core.vs.variables.$oidc_ui_domain:value}"',
        'f"https://{$core.nodes.$node:name}/{$core.nodes.$node:uuid}"',
    ],
)
def test_mutate_manifest_interpolated_redirect_url(in_list, url) -> None:
    expected = (
        "https://example.com/path" if "$core.nodes" in url else "https://example.com"
    )
    url_schema = {
        "type": "string",
        "pattern": "^https://[a-z.]+(?:/path)?$",
        "example": expected,
    }
    action_schema = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["redirect"]},
            "url": ({"type": "array", "items": url_schema} if in_list else url_schema),
            "code": {"type": "integer", "minimum": 300, "maximum": 399},
        },
    }
    scheme = make_scheme(
        {
            "properties": {
                "condition": {
                    "oneOf": [
                        {
                            "properties": {
                                "actions": {"type": "array", "items": action_schema},
                            },
                        }
                    ],
                },
            },
        }
    )
    action = {"kind": "redirect", "url": [url] if in_list else url, "code": 301}
    manifest = {
        "resources": {
            "$core.nodes": {
                "redirect": {"condition": {"actions": [action]}},
            }
        }
    }

    with pytest.raises(ValueError, match="does not match"):
        schema.validate_yaml(manifest, scheme)
    schema.mutate_manifest(manifest, scheme)

    assert action["url"] == ([expected] if in_list else expected)
    schema.validate_yaml(manifest, scheme)
    action["code"] = 400
    with pytest.raises(ValueError, match="400 is greater than the maximum of 399"):
        schema.validate_yaml(manifest, scheme)


def test_mutate_manifest_literal_invalid_url() -> None:
    scheme = make_scheme(
        {
            "properties": {
                "url": {
                    "type": "string",
                    "pattern": "^https://",
                    "example": "https://example.com",
                }
            }
        }
    )
    manifest = {"resources": {"$core.nodes": {"redirect": {"url": "invalid"}}}}

    schema.mutate_manifest(manifest, scheme)

    with pytest.raises(ValueError, match="does not match"):
        schema.validate_yaml(manifest, scheme)


@pytest.mark.parametrize("in_list", [False, True])
@pytest.mark.parametrize(
    "value,field",
    [
        ('f"https://{$bad}"', {"type": "string", "example": "https://example.com"}),
        (
            'f"https://{$core.vs.variables.$domain:value"',
            {"type": "string", "example": "https://example.com"},
        ),
        ('f"{$core.vs.variables.$code:value}"', {"type": "integer", "example": 301}),
        (
            'f"http://{$core.vs.variables.$domain:value}"',
            {
                "type": "string",
                "pattern": "^https://",
                "example": "https://example.com",
            },
        ),
    ],
)
def test_mutate_manifest_invalid_interpolation(in_list, value, field):
    scheme = make_scheme(
        {
            "properties": {
                "value": {"type": "array", "items": field} if in_list else field
            }
        }
    )
    manifest = {
        "resources": {"$core.nodes": {"node": {"value": [value] if in_list else value}}}
    }
    with pytest.raises(
        ValueError, match="Invalid interpolat|is not of type 'integer'|does not match"
    ):
        schema.mutate_manifest(manifest, scheme)
        schema.validate_yaml(manifest, scheme)


@pytest.mark.parametrize("composition", ["allOf", "anyOf", "oneOf"])
@pytest.mark.parametrize("in_list", [False, True])
def test_mutate_manifest_interpolation_composed_schema(composition, in_list):
    field = {composition: [{"$ref": "#/components/schemas/Url"}]}
    scheme = make_scheme(
        {
            "properties": {
                "value": {"type": "array", "items": field} if in_list else field
            }
        }
    )
    scheme["components"]["schemas"]["Url"] = {
        "type": "string",
        "pattern": "^https://",
        "example": "https://example.com",
    }
    value = 'f"https://{$core.vs.variables.$domain:value}"'
    manifest = {
        "resources": {"$core.nodes": {"node": {"value": [value] if in_list else value}}}
    }
    schema.mutate_manifest(manifest, scheme)
    schema.validate_yaml(manifest, scheme)
    assert manifest["resources"]["$core.nodes"]["node"]["value"] == (
        ["https://example.com"] if in_list else "https://example.com"
    )


def test_interpolation_example_preserves_scheme_with_http_example():
    value = 'f"https://{$core.vs.variables.$domain:value}"'
    assert (
        schema.interpolation_example(value, {}, "http://example.com")
        == "https://example.com"
    )


@pytest.mark.parametrize("selector", ["join(ipsv4)", "index(ipsv4, 0)"])
def test_interpolation_example_accepts_resource_methods(selector):
    manifest = {
        "imports": {"communal_s3": {"link": "$s3aas.types.s3.instances.$communal_s3"}}
    }
    value = (
        f'f"http://{{$notification_pg_backup.imports.$communal_s3:{selector}}}:9000"'
    )

    assert schema.interpolation_example(
        value, manifest, "http://s3.example.com:9000"
    ) == ("http://s3.example.com:9000")


@pytest.mark.parametrize("selector", ["unknown(ipsv4)", "join(ipsv4"])
def test_interpolation_example_rejects_invalid_resource_methods(selector):
    value = f'f"http://{{$s3aas.types.s3.instances.$communal_s3:{selector}}}:9000"'

    with pytest.raises(ValueError, match="Invalid interpolated reference"):
        schema.interpolation_example(value, {}, "http://s3.example.com:9000")


@pytest.mark.parametrize("in_list", [False, True])
@pytest.mark.parametrize("example", ["http://example.com", "https://example.com/other"])
def test_mutate_manifest_interpolated_url_fixed_path(in_list, example):
    field = {
        "type": "string",
        "pattern": r"^https://[a-z.]+/login/callback\?next=/home$",
        "example": example,
    }
    scheme = make_scheme(
        {
            "properties": {
                "url": {"type": "array", "items": field} if in_list else field,
            }
        }
    )
    value = 'f"https://{$core.vs.variables.$domain:value}/login/callback?next=/home"'
    manifest = {
        "resources": {
            "$core.nodes": {
                "node": {
                    "url": [value] if in_list else value,
                }
            }
        }
    }

    schema.mutate_manifest(manifest, scheme)

    expected = "https://example.com/login/callback?next=/home"
    assert manifest["resources"]["$core.nodes"]["node"]["url"] == (
        [expected] if in_list else expected
    )
    schema.validate_yaml(manifest, scheme)


@pytest.mark.parametrize("schema_alias", [False, True], ids=["direct", "alias"])
@pytest.mark.parametrize(
    "selector,sibling,error",
    [
        ("condition", True, None),
        ("default_condition", True, None),
        ("uuid", True, "has type 'string', expected 'object'"),
        ("conditoin", True, "Unknown imported field 'conditoin'"),
        ("condition", "bad boolean", "bad boolean"),
    ],
)
def test_validate_manifest_imported_route_field(
    monkeypatch, selector, sibling, error, schema_alias
):
    route_type = "$core.network.lb.$core_lb.vhosts.$web.routes"
    manifest = {
        "name": "3dsnake_publication",
        "description": "Public HTTP route",
        "version": "0.1.0",
        "api_version": "v1",
        "schema_version": 1,
        "requirements": {"core": {"from_version": "0.0.0"}},
        "imports": {
            "route_ui": {
                "element": "$3dsnake",
                "kind": "resource",
                "link": route_type + ".$ui",
            }
        },
        "resources": {
            route_type: {
                "ui_public": {
                    "condition": f"$3dsnake_publication.imports.$route_ui:{selector}",
                    "enabled": sibling,
                }
            }
        },
    }
    route = {
        "type": "object",
        "required": ["condition"],
        "properties": {
            "condition": {
                "type": "object",
                "required": ["kind"],
                "example": {"key": "value"},
            },
            "default_condition": {"type": "object", "example": {"kind": "prefix"}},
            "uuid": {"type": "string"},
            "enabled": {"type": "boolean"},
        },
    }
    schemas = {"Route": route}
    if schema_alias:
        schemas = {
            "Route": {"$ref": "#/components/schemas/Route_Get"},
            "Route_Get": route,
        }
    spec = {
        "components": {"schemas": schemas},
        "paths": {
            "/v1/network/lb/{lb}/vhosts/{host}/routes/": {
                "post": {
                    "operationId": "Create_v1_route",
                    "requestBody": {
                        "content": {
                            "application/json": {
                                "schema": {"$ref": "#/components/schemas/Route"}
                            }
                        }
                    },
                }
            }
        },
    }
    monkeypatch.setattr(
        schema.repo.Repository, "get_versions", lambda *a, **kw: ["1.0.0"]
    )
    monkeypatch.setattr(schema.repo.Repository, "openapi_spec", lambda *a: spec)

    original = copy.deepcopy(manifest)
    if error:
        with pytest.raises(ValueError, match=error):
            schema.validate_manifest(manifest, "https://repo")
    else:
        schema.validate_manifest(manifest, "https://repo")

    assert manifest == original


def test_resolve_schema_ref_cyclic_alias():
    ref = {"$ref": "#/components/schemas/Node"}
    scheme = make_scheme({"$ref": "#/components/schemas/Node_Get"})
    scheme["components"]["schemas"]["Node_Get"] = ref

    assert schema.resolve_schema_ref(scheme, ref) == {}


@pytest.mark.parametrize("composition", ["allOf", "anyOf", "oneOf"])
def test_mutate_manifest_imported_composed_field(composition):
    model = {
        "properties": {
            "source-field": {"type": "integer", "description": "Source count"},
            "count": {"type": "number", "title": "Published count"},
        }
    }
    scheme = make_scheme({composition: [{"$ref": "#/components/schemas/Fields"}]})
    scheme["components"]["schemas"]["Fields"] = model
    ref = "$my-app.imports.$node:source-field"
    manifest = {
        "name": "my-app",
        "imports": {"node": {"link": "$core.nodes.$original"}},
        "resources": {"$core.nodes": {"public": {"count": ref}}},
    }
    schema.mutate_manifest(manifest, scheme)
    schema.validate_yaml(manifest, scheme)
    assert manifest["resources"]["$core.nodes"]["public"]["count"] == ref


def test_mutate_manifest_unknown_import_for_additional_property():
    scheme = make_scheme({"properties": {"count": {"type": "integer"}}})
    manifest = {
        "name": "app",
        "imports": {"node": {"link": "$core.nodes.$original"}},
        "resources": {"$core.nodes": {"public": {"extra": "$app.imports.$node:typo"}}},
    }
    with pytest.raises(ValueError, match="Unknown imported field 'typo'"):
        schema.mutate_manifest(manifest, scheme)


def test_mutate_manifest_integer_import_preserves_destination_constraints():
    scheme = make_scheme(
        {
            "properties": {
                "count": {"type": "integer"},
                "positive": {"type": "number", "minimum": 1},
            }
        }
    )
    manifest = {
        "name": "app",
        "imports": {"node": {"link": "$core.nodes.$original"}},
        "resources": {
            "$core.nodes": {"public": {"positive": "$app.imports.$node:count"}}
        },
    }
    schema.mutate_manifest(manifest, scheme)
    with pytest.raises(ValueError, match="is not of type 'number'"):
        schema.validate_yaml(manifest, scheme)


@pytest.mark.parametrize("requirements", [{}, {"core": {"from_version": "0.0.0"}}])
@pytest.mark.parametrize("interpolated", [False, True])
@pytest.mark.parametrize(
    "reference,error",
    [
        ("$plantuml_server.imports.$var_default_ram:value", "namespace"),
        ("$plantuml.imports.$missing:value", "not declared"),
        ("$plantuml.imports.var_default_ram:value", "Invalid import reference"),
    ],
)
def test_validate_manifest_invalid_import_reference(
    monkeypatch, requirements, interpolated, reference, error
):
    manifest = {
        "name": "plantuml",
        "description": "PlantUML server",
        "version": "0.0.6",
        "api_version": "v1",
        "schema_version": 1,
        "requirements": requirements,
        "imports": {
            "var_default_ram": {
                "element": "$core",
                "kind": "resource",
                "link": "$core.vs.variables.$default_ram",
            }
        },
        "resources": {
            "$core.compute.nodes": {
                "plantuml_server": {
                    "nested": [
                        {
                            "value": f'f"RAM={{{reference}}}"'
                            if interpolated
                            else reference
                        }
                    ]
                }
            }
        },
    }

    def unexpected_repository(*args, **kwargs):
        pytest.fail("Import validation must run before repository access")

    monkeypatch.setattr(schema.repo, "Repository", unexpected_repository)
    original = copy.deepcopy(manifest)
    with pytest.raises(ValueError, match=error) as exc:
        schema.validate_manifest(manifest, "https://repo")
    assert reference in str(exc.value)
    assert "nested[0].value" in str(exc.value)
    assert manifest == original


@pytest.mark.parametrize(
    "value",
    [
        "$plantuml.imports.$var_default_ram:value",
        "$plantuml.imports.$var_default_ram",
        'f"RAM={$plantuml.imports.$var_default_ram:value}"',
        'f"RAM={$plantuml.imports.$var_default_ram:to_str()}"',
        "Literal {$other.imports.$missing:value}",
        r'f"Escaped \{$other.imports.$missing:value}"',
        "$core.compute.nodes.$plantuml_server:uuid",
        "$self:uuid",
    ],
)
def test_validate_manifest_valid_import_reference(value):
    manifest = {
        "name": "plantuml",
        "description": "PlantUML server",
        "version": "0.0.6",
        "api_version": "v1",
        "schema_version": 1,
        "imports": {
            "var_default_ram": {
                "element": "$core",
                "kind": "resource",
                "link": "$core.vs.variables.$default_ram",
            }
        },
        "resources": {"$core.compute.nodes": {"plantuml_server": {"ram": value}}},
    }
    original = copy.deepcopy(manifest)
    schema.validate_manifest(manifest, "https://repo")
    assert manifest == original
