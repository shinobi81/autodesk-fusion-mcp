"""The schema gate: refuse arguments a tool's own JSON Schema forbids.

Stdlib only, because the embedded MCP endpoint runs inside Fusion's interpreter,
which cannot import ``jsonschema``.  It covers the keywords the 106 tool schemas use
(``type``, ``properties``, ``required``, ``enum``, ``minimum``, ``maximum``,
``minItems``, ``maxItems``, ``items``, ``additionalProperties``, ``oneOf``) and keeps
the refusal messages the package's older ``jsonschema`` gate produced, so a caller
reads the same error whichever transport answered.
"""

from __future__ import annotations

import re

from . import hints as _hints
from .tools import get_tool_by_name


class SchemaViolation:
    """One validation failure, shaped like the ``jsonschema`` error it replaced."""

    __slots__ = (
        "absolute_path",
        "instance",
        "message",
        "path",
        "validator",
        "validator_value",
    )

    def __init__(
        self,
        message: str,
        validator: str,
        validator_value: object,
        instance: object,
        path: tuple[object, ...] = (),
    ) -> None:
        self.message = message
        self.validator = validator
        self.validator_value = validator_value
        self.instance = instance
        self.path = list(path)
        self.absolute_path = self.path


def _json_equal(left: object, right: object) -> bool:
    """JSON equality: booleans are not numbers, and 1 equals 1.0."""
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            _json_equal(a, b) for a, b in zip(left, right, strict=True)
        )
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(
            _json_equal(left[key], right[key]) for key in left
        )
    return type(left) is type(right) and left == right


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _matches_type(value: object, expected: object) -> bool:
    if isinstance(expected, list):
        return any(_matches_type(value, item) for item in expected)
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        if isinstance(value, bool):
            return False
        if isinstance(value, int):
            return True
        return isinstance(value, float) and value.is_integer()
    if expected == "number":
        return _is_number(value)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    return True


def _error(
    message: str,
    validator: str,
    value: object,
    instance: object,
    path: tuple[object, ...],
) -> SchemaViolation:
    return SchemaViolation(message, validator, value, instance, path)


def _validate_type(value, instance, _schema, path):
    if _matches_type(instance, value):
        return None
    if isinstance(value, list):
        listed = ", ".join(repr(item) for item in value)
        return _error(
            f"{instance!r} is not of type {listed}", "type", value, instance, path
        )
    return _error(
        f"{instance!r} is not of type {value!r}", "type", value, instance, path
    )


def _validate_enum(value, instance, _schema, path):
    if any(_json_equal(instance, allowed) for allowed in value):
        return None
    return _error(
        f"{instance!r} is not one of {value!r}", "enum", value, instance, path
    )


def _validate_minimum(value, instance, _schema, path):
    if _is_number(instance) and instance < value:
        return _error(
            f"{instance} is less than the minimum of {value}",
            "minimum",
            value,
            instance,
            path,
        )
    return None


def _validate_maximum(value, instance, _schema, path):
    if _is_number(instance) and instance > value:
        return _error(
            f"{instance} is greater than the maximum of {value}",
            "maximum",
            value,
            instance,
            path,
        )
    return None


def _validate_min_items(value, instance, _schema, path):
    if isinstance(instance, list) and len(instance) < value:
        return _error(
            f"{instance!r} is too short", "minItems", value, instance, path
        )
    return None


def _validate_max_items(value, instance, _schema, path):
    if isinstance(instance, list) and len(instance) > value:
        return _error(f"{instance!r} is too long", "maxItems", value, instance, path)
    return None


def _validate_required(value, instance, _schema, path):
    if not isinstance(instance, dict):
        return None
    for name in value:
        if name not in instance:
            return _error(
                f"{name!r} is a required property", "required", value, instance, path
            )
    return None


def _validate_properties(value, instance, _schema, path):
    if not isinstance(instance, dict) or not isinstance(value, dict):
        return None
    for name, subschema in value.items():
        if name in instance:
            found = first_error(subschema, instance[name], (*path, name))
            if found is not None:
                return found
    return None


def _validate_additional_properties(value, instance, schema, path):
    if not isinstance(instance, dict):
        return None
    declared = schema.get("properties") or {}
    extra = sorted(name for name in instance if name not in declared)
    if not extra:
        return None
    if value is False:
        listed = ", ".join(repr(name) for name in extra)
        verb = "was" if len(extra) == 1 else "were"
        return _error(
            f"Additional properties are not allowed ({listed} {verb} unexpected)",
            "additionalProperties",
            value,
            instance,
            path,
        )
    if isinstance(value, dict):
        for name in extra:
            found = first_error(value, instance[name], (*path, name))
            if found is not None:
                return found
    return None


def _validate_items(value, instance, _schema, path):
    if not isinstance(instance, list):
        return None
    if isinstance(value, dict):
        for index, item in enumerate(instance):
            found = first_error(value, item, (*path, index))
            if found is not None:
                return found
    elif isinstance(value, list):
        for index, (subschema, item) in enumerate(
            zip(value, instance, strict=False)
        ):
            found = first_error(subschema, item, (*path, index))
            if found is not None:
                return found
    return None


def _validate_one_of(value, instance, _schema, path):
    if not isinstance(value, list):
        return None
    matches = [
        subschema
        for subschema in value
        if first_error(subschema, instance, path) is None
    ]
    if len(matches) == 0:
        return _error(
            f"{instance!r} is not valid under any of the given schemas",
            "oneOf",
            value,
            instance,
            path,
        )
    if len(matches) > 1:
        listed = ", ".join(repr(schema) for schema in matches)
        return _error(
            f"{instance!r} is valid under each of {listed}",
            "oneOf",
            value,
            instance,
            path,
        )
    return None


_KEYWORDS = {
    "additionalProperties": _validate_additional_properties,
    "enum": _validate_enum,
    "items": _validate_items,
    "maxItems": _validate_max_items,
    "maximum": _validate_maximum,
    "minItems": _validate_min_items,
    "minimum": _validate_minimum,
    "oneOf": _validate_one_of,
    "properties": _validate_properties,
    "required": _validate_required,
    "type": _validate_type,
}


def first_error(
    schema: object, instance: object, path: tuple[object, ...] = ()
) -> SchemaViolation | None:
    """The first constraint *instance* breaks, in schema order like jsonschema."""
    if schema is True:
        return None
    if schema is False:
        return SchemaViolation(
            f"False schema does not allow {instance!r}",
            "False",
            False,
            instance,
            path,
        )
    if not isinstance(schema, dict):
        return None
    for keyword, value in schema.items():
        validate = _KEYWORDS.get(keyword)
        if validate is None:
            continue
        found = validate(value, instance, schema, path)
        if found is not None:
            return found
    return None


def gate_message(err: object) -> str:
    """Describe the rejected field in the add-in's voice where the shape is known.

    Mirrors the old ``_gate_message``: property names come from the last string in
    the error path; an unshaped constraint keeps the validator's own sentence.
    """
    path = getattr(err, "absolute_path", ()) or ()
    prop = next((part for part in reversed(path) if isinstance(part, str)), "")
    validator = getattr(err, "validator", None)
    validator_value = getattr(err, "validator_value", None)
    instance = getattr(err, "instance", None)
    message = str(getattr(err, "message", ""))
    if validator == "enum" and isinstance(validator_value, (list, tuple)):
        allowed = ", ".join(str(value) for value in validator_value)
        return f"Unknown {prop}: {instance!r}. Expected one of: {allowed}"
    if validator == "minimum":
        return f"{prop} must be at least {validator_value}, got {instance}"
    if validator == "maximum":
        return f"{prop} must be at most {validator_value}, got {instance}"
    if validator == "type":
        return f"{prop} must be of type {validator_value}, got {instance!r}"
    if validator == "minItems":
        return f"{prop} needs at least {validator_value} items"
    if validator == "maxItems":
        return f"{prop} allows at most {validator_value} items"
    if validator == "required":
        missing = re.search(r"'([^']+)'", message)
        return f"{missing.group(1) if missing else message} is required"
    return f"{prop}: {message}" if prop else message


def schema_refusal(command_type: str, params: dict) -> dict | None:
    """Refuse arguments the tool's own schema forbids, before either mode sees them."""
    spec = get_tool_by_name(command_type)
    if spec is None:
        return None
    schema = spec.get("inputSchema") or {}
    if "properties" not in schema:
        return None
    violation = first_error(schema, params)
    if violation is None:
        return None
    return {
        "ok": False,
        "error_kind": "INVALID_INPUT",
        "error_message": gate_message(violation),
        "hints": list(_hints._KIND_HINTS["INVALID_INPUT"]),
        "traceback": "",
    }


# Old private names the package shim and tests used; one implementation.
_validate = first_error
_gate_message = gate_message
_schema_refusal = schema_refusal
