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

import copy
import dataclasses
import os
import re
import typing as tp
from urllib import parse

import rich_click as click
import yaml

from exordos import utils
from exordos.clients import repo
from exordos.common import version as version_lib

REGEXP = re.compile(r"\$(.+?)(?:\:(.+))?$")
INTERPOLATED_REFERENCE = re.compile(
    r"\$[\w-]+(?:\.\$?[\w-]+)+:"
    r"(?:[\w.-]+|(?:get_uri|to_str|index|join)\s*\([^):{}]*\))"
)


@dataclasses.dataclass
class Parsed:
    input_string: str
    valid: bool = True
    error: str | None = None
    resource_type: str | None = None
    element_name: str | None = None
    resource_paths: list[str] | None = None
    resource_name: str | None = None
    value: str | None = None
    is_variable: bool = False
    is_resource: bool = False
    is_resource_type: bool = False
    is_imported: bool = False


def validate_yaml(data: dict, schema: tp.Optional[dict]) -> None:
    try:
        from jsonschema import exceptions
        import openapi_schema_validator

        if data and schema:
            try:
                openapi_schema_validator.validate(
                    data, schema, cls=openapi_schema_validator.OAS30Validator
                )
            except exceptions.ValidationError as err:
                raise ValueError(f"{err.message} in {err.json_path}")
            except exceptions._WrappedReferencingError as err:
                raise ValueError(f"Not found {err.ref} in schema")
    except ModuleNotFoundError:
        pass
    return None


def load_base_manifest_schema() -> dict:
    with open(
        os.path.join(utils.PROJECT_PATH, "exordos", "spec", "base_manifest_spec.yaml"),
        "r",
    ) as f:
        return yaml.safe_load(f)


def update_manifest_schema(base_manifest_schema: dict, user_api_spec: dict) -> dict:
    base_manifest_schema["components"]["schemas"].update(
        user_api_spec.get("components", {}).get("schemas", {})
    )
    for path, path_obj in user_api_spec.get("paths", {}).items():
        path_parts = path.split("/")
        post_path = path_obj.get("post")
        if post_path:
            operation_id = post_path.get("operationId")
            if operation_id and operation_id.startswith("Create_v1"):
                schema_ref = post_path["requestBody"]["content"]["application/json"][
                    "schema"
                ]
                ref = schema_ref.get("$ref")
                if not ref:
                    continue
                refs = ref.split("/")
                if not refs:
                    continue
                model_name = refs[-1]
                api_parts = ".".join(
                    [
                        path_part
                        for path_part in path_parts[2:]
                        if path_part and not path_part.startswith("{")
                    ]
                )
                model = (
                    user_api_spec.get("components", {})
                    .get("schemas", {})
                    .get(model_name)
                )
                if not model:
                    continue
                resource = f"$core.{api_parts}"
                model["path"] = path
                base_manifest_schema["components"]["schemas"][model_name] = model
                base_manifest_schema["properties"]["resources"]["properties"][
                    resource
                ] = {
                    "type": "object",
                    "additionalProperties": schema_ref,
                }
    return base_manifest_schema


def resolve_schema_ref(scheme: dict, schema: dict) -> dict:
    schemas = scheme.get("components", {}).get("schemas", {})
    seen = set()
    while ref := schema.get("$ref"):
        if ref in seen:
            return {}
        seen.add(ref)
        schema = schemas.get(ref.rsplit("/", 1)[-1], {})
    return schema


def search_nested_example(scheme: dict, model: dict, path: tuple) -> tp.Any:
    model = resolve_schema_ref(scheme, model)
    if not path:
        example = model.get("example")
        if example is not None:
            return example
    else:
        key, *remaining = path
        child = (
            model.get("items", {})
            if isinstance(key, int)
            else model.get("properties", {}).get(key, {})
        )
        example = search_nested_example(scheme, child, tuple(remaining))
        if example is not None:
            return example
    for composition in ("oneOf", "allOf", "anyOf"):
        for variant in model.get(composition, []):
            example = search_nested_example(scheme, variant, path)
            if example is not None:
                return example
    return None


def search_parameter_example(
    scheme: dict, resource_type: str, parameter: str, path: tp.Optional[tuple] = None
) -> tp.Any:
    resource_type = scheme["properties"]["resources"]["properties"].get(resource_type)
    if not resource_type:
        return None
    ref = resource_type.get("additionalProperties", {}).get("$ref")
    if not ref:
        return None
    model_name = ref.split("/")[-1]
    model = scheme["components"]["schemas"].get(model_name)
    if model:
        if path is not None:
            return search_nested_example(scheme, model, path)
        model = resolve_schema_ref(scheme, model)
        properties = model.get("properties", {})
        example = properties.get(parameter, {}).get("example")
        if example is not None:
            return example
        for prop in properties.values():
            for one_of in prop.get("oneOf", []):
                one_of = resolve_schema_ref(scheme, one_of)
                example = one_of.get("properties", {}).get(parameter, {}).get("example")
                if example is not None:
                    return example
    return None


def parse_variable(var: str, manifest: dict) -> Parsed:

    res = re.findall(REGEXP, var)

    result = Parsed(input_string=var)
    if not res or len(res[0]) == 0:
        result.valid = False
        result.error = "Invalid format"
        return result

    parts = res[0][0].split(".")

    if len(parts) <= 1:
        result.valid = False
        result.error = "Invalid format"
        return result

    value, resource_parts, resource_name, resource_type = None, None, None, None
    is_variable, is_resource, is_resource_type, is_imported = False, False, False, False
    element_name = parts[0]

    if len(parts) == 2:
        is_resource_type = True
        resource_parts = parts[1:]
    elif len(parts) == 3:
        if parts[-1].startswith("$"):
            resource_name = parts[-1][1:]
            resource_parts = parts[1:-1]
            is_resource = True
            if parts[1] == "imports":
                is_imported = True
                if resource_name not in manifest.get("imports", {}):
                    result.valid = False
                    result.error = f"Resource {resource_name} not found in imports"
                else:
                    import_var = parse_variable(
                        manifest["imports"][resource_name]["link"], manifest
                    )
                    if import_var.valid:
                        resource_type = (
                            remove_middle_parts(import_var.resource_type)
                            if import_var.resource_type
                            else None
                        )
                        value = res[0][1] or None
                        is_variable = True
                    else:
                        result.valid = False
                        result.error = import_var.error
            else:
                resource_type = f"${element_name}.{'.'.join(resource_parts)}"
        else:
            is_resource_type = True
            resource_parts = parts[1:]
    elif len(parts) > 3:
        if len(res[0]) == 2 and res[0][1]:
            value = res[0][1]

        if parts[-1].startswith("$"):
            resource_name = parts[-1][1:]
            resource_parts = parts[1:-1]
            is_resource = True
            is_variable = True if value else False
            resource_type = f"${element_name}.{'.'.join(resource_parts)}"
        elif value:
            result.valid = False
            result.error = "Not found resource"
            return result
        else:
            is_resource_type = True
            resource_parts = parts[1:]

    result.element_name = element_name
    result.resource_paths = resource_parts
    result.resource_name = resource_name
    result.value = value
    result.is_variable = is_variable
    result.is_resource = is_resource
    result.is_resource_type = is_resource_type
    result.resource_type = resource_type
    result.is_imported = is_imported

    return result


def interpolation_example(value: str, manifest: dict, example: tp.Any) -> str:
    """Keep fixed text and string type while substituting dynamic fragments."""
    body = value[2:-1]
    matches = list(re.finditer(r"\\?\{(.*?)}", body))
    references = []
    for match in matches:
        if match.group().startswith("\\"):
            continue
        reference = match.group(1)
        parsed = parse_variable(reference, manifest)
        if (
            not INTERPOLATED_REFERENCE.fullmatch(reference)
            or not parsed.valid
            or not parsed.is_resource
        ):
            raise ValueError(f"Invalid interpolated reference: {reference}")
        references.append(match)
    if "{$" in re.sub(r"\\?\{.*?}", "", body):
        raise ValueError(f"Invalid interpolation: {value}")

    if example is None:
        return value if references else body

    # Match the destination example against the fixed parts of the expression.
    # Only captured dynamic fragments may be replaced; literals stay intact.
    pattern, offset = "", 0
    for match in references:
        pattern += re.escape(body[offset : match.start()]) + "(.*?)"
        offset = match.end()
    pattern += re.escape(body[offset:])
    candidate = str(example)
    scheme_prefix = re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*://", body)
    if scheme_prefix:
        candidate = re.sub(
            r"^[a-zA-Z][a-zA-Z0-9+.-]*://", scheme_prefix.group(), candidate
        )
    matched = re.fullmatch(pattern, candidate)
    fragments = [str(example)] * len(references)
    if matched:
        fragments = list(matched.groups())
    elif scheme_prefix:
        # A fixed path may be absent from the example. Extract the authority
        # for host references instead of embedding a complete URL as a host.
        authority_end = re.search(r"[/#?]", body[scheme_prefix.end() :])
        authority_end = (
            scheme_prefix.end() + authority_end.start() if authority_end else len(body)
        )
        authority = parse.urlsplit(str(example)).netloc
        if authority:
            for i, match in enumerate(references):
                if match.start() < authority_end:
                    fragments[i] = authority
    fragments = iter(fragments)
    result, offset = "", 0
    for match in references:
        result += body[offset : match.start()] + next(fragments)
        offset = match.end()
    result += body[offset:]
    return re.sub(r"\\(\{.*?})", r"\1", result)


def field_declarations(scheme, resource_type, field):
    """Yield the property maps declaring a field, including composed models."""
    collection = scheme["properties"]["resources"]["properties"].get(resource_type, {})
    pending = [collection.get("additionalProperties", {})]
    seen = set()
    while pending:
        model = resolve_schema_ref(scheme, pending.pop())
        if id(model) in seen:
            continue
        seen.add(id(model))
        properties = model.get("properties", {})
        if field in properties:
            yield properties
        for composition in ("allOf", "anyOf", "oneOf"):
            pending.extend(model.get(composition, ()))


def field_constraints(field):
    # Annotation names may also be application property names. Only strip
    # annotations from schema objects, never from their property maps.
    constraints = field.copy()
    for annotation in (
        "title",
        "description",
        "example",
        "default",
        "deprecated",
        "externalDocs",
    ):
        constraints.pop(annotation, None)
    if "properties" in field:
        constraints["properties"] = {
            name: field_constraints(schema)
            for name, schema in field["properties"].items()
        }
    for key in ("items", "additionalProperties", "not"):
        if isinstance(field.get(key), dict):
            constraints[key] = field_constraints(field[key])
    for key in ("allOf", "oneOf", "anyOf"):
        if key in field:
            constraints[key] = [field_constraints(schema) for schema in field[key]]
    return constraints


def walk_replace(
    resource_type: str,
    manifest: dict,
    scheme: dict,
    node: tp.Union[dict, list, str],
    imported_fields: dict,
    path: tuple = (),
):
    if not isinstance(node, (dict, list)):
        return
    entries = node.items() if isinstance(node, dict) else enumerate(node)
    for key, value in entries:
        if not isinstance(value, str):
            walk_replace(
                resource_type, manifest, scheme, value, imported_fields, path + (key,)
            )
            continue
        if value.startswith('f"') and value.endswith('"'):
            example = search_parameter_example(
                scheme, resource_type, str(key), path + (key,)
            )
            node[key] = interpolation_example(value, manifest, example)
            continue
        parsed_var = parse_variable(value, manifest)
        if parsed_var.valid and parsed_var.is_variable:
            if (
                parsed_var.is_imported
                and not path
                and parsed_var.resource_type != "$core.vs.variables"
                and parsed_var.value
                and not any(char in parsed_var.value for char in ":()")
                and parsed_var.value != "get_uri"
                and value.startswith(f"${manifest.get('name')}.imports.$")
            ):
                field = parsed_var.value
                collections = scheme["properties"]["resources"]["properties"]
                if parsed_var.resource_type in collections:
                    sources = list(
                        field_declarations(scheme, parsed_var.resource_type, field)
                    )
                    if not sources:
                        raise ValueError(f"Unknown imported field {field!r} in {value}")
                    source_constraints = [
                        field_constraints(resolve_schema_ref(scheme, props[field]))
                        for props in sources
                    ]
                    destinations = list(field_declarations(scheme, resource_type, key))
                    compatible = bool(destinations)
                    for props in destinations:
                        target = field_constraints(
                            resolve_schema_ref(scheme, props[key])
                        )
                        for source in source_constraints:
                            source_type, target_type = (
                                source.get("type"),
                                target.get("type"),
                            )
                            if source_type == "integer" and target_type == "number":
                                source = {**source, "type": "number"}
                            elif (
                                source_type
                                and target_type
                                and source_type != target_type
                                and len(sources) == len(destinations) == 1
                            ):
                                raise ValueError(
                                    f"{value!r} has type {source_type!r}, expected {target_type!r}"
                                )
                            compatible = compatible and source == target
                    if compatible:
                        imported_fields.setdefault((resource_type, key), set()).add(
                            value
                        )
                        continue
            if parsed_var.resource_type == "$core.vs.variables":
                example = search_parameter_example(
                    scheme, resource_type, str(key), path + (key,)
                )
            else:
                example = search_parameter_example(
                    scheme, parsed_var.resource_type, parsed_var.value
                )
            if example is not None:
                node[key] = example


def remove_middle_parts(input_string):
    parts = input_string.split(".")

    if len(parts) <= 2:
        return input_string

    result_parts = []
    for i, part in enumerate(parts):
        if i > 0 and part.startswith("$"):
            continue
        result_parts.append(part)
    return ".".join(result_parts)


def mutate_resource_types(manifest: dict) -> dict:
    mutated_map = {}
    for resource_type in manifest["resources"].keys():
        mutated_resource_type = remove_middle_parts(resource_type)
        if resource_type != mutated_resource_type:
            mutated_map[mutated_resource_type] = resource_type
    for mutated_resource_type, resource_type in mutated_map.items():
        manifest["resources"][mutated_resource_type] = manifest["resources"].pop(
            resource_type
        )
    return manifest


def mutate_manifest(manifest: dict, scheme: dict) -> dict:
    manifest = mutate_resource_types(manifest)
    imported_fields = {}
    for resource_type, resource in manifest["resources"].items():
        for resource_value in resource.values():
            walk_replace(
                resource_type, manifest, scheme, resource_value, imported_fields
            )
    # The realm supplies the value at install time. A field with the same
    # schema already satisfies the destination constraints, even
    # when the OpenAPI example is missing or fails the field's constraints.
    for (resource_type, field), references in imported_fields.items():
        for properties in field_declarations(scheme, resource_type, field):
            properties[field] = {
                "anyOf": [properties[field], {"enum": sorted(references)}]
            }
    return manifest


def validate_import_references(
    node: tp.Any, manifest: dict, path: str = "resources"
) -> None:
    """Check local import links before fetching schemas or replacing references."""
    if isinstance(node, dict):
        for key, value in node.items():
            validate_import_references(value, manifest, f"{path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            validate_import_references(value, manifest, f"{path}[{index}]")
    elif isinstance(node, str):
        if node.startswith("$"):
            references = [node]
        elif node.startswith('f"'):
            references = [
                match.group(1)
                for match in re.finditer(r"\\?\{(.*?)}", node[2 : node.rfind('"')])
                if not match.group().startswith("\\")
            ]
        else:
            return
        for reference in references:
            location = reference.partition(":")[0]
            if ".imports." not in location:
                continue
            match = re.fullmatch(r"\$([\w-]+)\.imports\.\$([\w-]+)", location)
            if not match:
                raise ValueError(f"Invalid import reference {reference!r} at {path}")
            element, name = match.groups()
            if element != manifest["name"]:
                raise ValueError(
                    f"Import reference {reference!r} at {path} uses namespace "
                    f"{element!r}; expected {manifest['name']!r}"
                )
            if name not in manifest.get("imports", {}):
                raise ValueError(
                    f"Import {name!r} is not declared for reference {reference!r} at {path}"
                )


def validate_manifest(manifest: dict, repository_url: str) -> None:
    manifest_schema = load_base_manifest_schema()
    validate_yaml(manifest, manifest_schema)
    validate_import_references(manifest.get("resources", {}), manifest)
    if not manifest.get("resources"):
        return
    if not manifest.get("requirements"):
        return
    need_full_validate = False
    repository = repo.Repository(repository_url)
    for req_element_name, req_spec in manifest.get("requirements", {}).items():
        try:
            versions = repository.get_versions(
                req_element_name,
                skip_latest=True,
                stable=True,
            )
            element_version = version_lib.get_target_version(versions, req_spec)
            user_api_spec = repository.openapi_spec(req_element_name, element_version)
            if user_api_spec:
                need_full_validate = True
                manifest_schema = update_manifest_schema(manifest_schema, user_api_spec)
        except Exception as e:
            click.secho(
                f"Error getting user api spec for {req_element_name}: {e}", fg="red"
            )
            return
    if need_full_validate:
        manifest_schema = copy.deepcopy(manifest_schema)
        mutated_manifest = mutate_manifest(copy.deepcopy(manifest), manifest_schema)
        validate_yaml(mutated_manifest, manifest_schema)
