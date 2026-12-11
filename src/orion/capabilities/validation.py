"""Strict, dependency-free validation for capability input schemas."""

from __future__ import annotations

from typing import Any

_SUPPORTED = {
    "type",
    "properties",
    "required",
    "additionalProperties",
    "items",
    "enum",
    "minimum",
    "maximum",
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
}

_SCHEMA_TYPES = {"object", "array", "string", "integer", "number", "boolean", "null"}


def schema_problems(schema: Any, *, path: str = "$") -> list[str]:
    """Validate a capability schema *structure* at registration time.

    Only the documented JSON-schema subset is accepted: an unsupported keyword
    or a missing ``type`` would otherwise fail closed at execution time, long
    after the capability was registered. An empty schema means "no contract".
    """
    if not isinstance(schema, dict):
        return [f"{path}: schema must be an object"]
    if not schema:
        return []
    problems: list[str] = []
    unsupported = set(schema) - _SUPPORTED
    if unsupported:
        problems.append(f"{path}: unsupported schema keywords: {', '.join(sorted(unsupported))}")
    kind = schema.get("type")
    if kind not in _SCHEMA_TYPES:
        problems.append(f"{path}: missing or unsupported type {kind!r}")
        return problems
    if kind == "object":
        properties = schema.get("properties", {})
        if not isinstance(properties, dict):
            problems.append(f"{path}: properties must be an object")
        else:
            for key, child in properties.items():
                problems.extend(schema_problems(child, path=f"{path}.{key}"))
        required = schema.get("required", [])
        if not isinstance(required, list) or any(not isinstance(item, str) for item in required):
            problems.append(f"{path}: required must be a list of strings")
    elif kind == "array" and "items" in schema:
        problems.extend(schema_problems(schema["items"], path=f"{path}[]"))
    if "enum" in schema and not isinstance(schema["enum"], list):
        problems.append(f"{path}: enum must be a list")
    return problems


def validate_capability_input(schema: dict[str, Any], value: dict[str, Any]) -> list[str]:
    """Return validation problems; unsupported schema keywords fail closed."""
    if not schema:
        return []
    problems: list[str] = []
    _validate(schema, value, "$", problems)
    return problems


def validate_capability_output(schema: dict[str, Any], value: Any) -> list[str]:
    """Validate a handler result against a capability's declared output schema.

    This is the evidence half of verification: a handler claiming success with
    an output that does not match its declared contract is reported as a
    failure rather than trusted as a verified success. An empty schema means
    no output contract was declared, which is reported by the caller as
    'unverified' rather than 'verified'.
    """
    if not schema:
        return []
    problems: list[str] = []
    _validate(schema, value, "$", problems)
    return problems


def _validate(schema: dict[str, Any], value: Any, path: str, problems: list[str]) -> None:
    if not isinstance(schema, dict) or set(schema) - _SUPPORTED:
        problems.append(f"{path}: unsupported capability input schema")
        return
    kind = schema.get("type")
    valid_types = {
        "object": lambda item: isinstance(item, dict),
        "array": lambda item: isinstance(item, list),
        "string": lambda item: isinstance(item, str),
        "integer": lambda item: isinstance(item, int) and not isinstance(item, bool),
        "number": lambda item: isinstance(item, (int, float)) and not isinstance(item, bool),
        "boolean": lambda item: isinstance(item, bool),
        "null": lambda item: item is None,
    }
    if kind not in valid_types or not valid_types[kind](value):
        problems.append(f"{path}: expected {kind or 'a supported type'}")
        return
    if "enum" in schema and value not in schema["enum"]:
        problems.append(f"{path}: value is outside the allowed set")
    if kind == "object":
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        if not isinstance(properties, dict) or not isinstance(required, list):
            problems.append(f"{path}: invalid object schema")
            return
        for key in required:
            if key not in value:
                problems.append(f"{path}.{key}: required value is missing")
        if schema.get("additionalProperties", False) is False:
            for key in value.keys() - properties.keys():
                problems.append(f"{path}.{key}: additional input is not allowed")
        for key, child in value.items():
            child_schema = properties.get(key)
            if child_schema is not None:
                _validate(child_schema, child, f"{path}.{key}", problems)
    elif kind == "array":
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", 10000):
            problems.append(f"{path}: array length is out of range")
        if "items" in schema:
            for index, child in enumerate(value):
                _validate(schema["items"], child, f"{path}[{index}]", problems)
    elif kind == "string":
        if len(value) < schema.get("minLength", 0) or len(value) > schema.get("maxLength", 100000):
            problems.append(f"{path}: string length is out of range")
    elif kind in {"integer", "number"}:
        if "minimum" in schema and value < schema["minimum"]:
            problems.append(f"{path}: number is below its minimum")
        if "maximum" in schema and value > schema["maximum"]:
            problems.append(f"{path}: number exceeds its maximum")
