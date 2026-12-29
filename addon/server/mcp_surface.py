"""MCP payload definitions shared by the embedded endpoint and mock stdio mode.

Stdlib only: everything here runs inside Fusion's interpreter as well as the package.
Results are plain MCP wire dictionaries (``content``/``isError``, resource and prompt
definitions), so the embedded endpoint and mock mode emit the same wire shapes from
the same canonical data.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable

from . import hints as _hints

# Fields surfaced at the top of the formatted text block.  Everything else
# in the result dict is rendered below as ``key: value`` pairs.
_SPECIAL_KEYS = {
    "ok",
    "error_kind",
    "error_message",
    "hints",
    "traceback",
    "deltas",
    "image_base64",
}


def _grams(value: object) -> str:
    """A mass field: three decimals, or ``unknown`` for a non-number."""
    return f"{value:.3f}" if isinstance(value, (int, float)) else "unknown"


def _count(value: object) -> str:
    """A body-count field: the number, or ``unknown`` - never Python's ``None``."""
    return str(value) if value is not None else "unknown"


def _format_deltas(deltas: dict) -> list[str]:
    """Render the deltas sub-dict as indented bullet lines."""
    lines = ["  deltas:"]
    bc_before = deltas.get("body_count_before")
    bc_after = deltas.get("body_count_after")
    bc_delta = deltas.get("body_count_delta")
    if (bc_before is not None or bc_after is not None) and bc_delta is not None:
        # ``int``: a third-party envelope can spell a count as 1.0, and ``:+d`` raises
        # on a float.  A body count is an integer by nature, so the cast is the value.
        lines.append(
            f"    body_count: {_count(bc_before)} → {_count(bc_after)}"
            f" (Δ{int(bc_delta):+d})"
        )
    elif bc_before is not None or bc_after is not None:
        lines.append(
            f"    body_count: {_count(bc_before)} → {_count(bc_after)} (Δ unknown)"
        )
    mg_before = deltas.get("mass_g_before")
    mg_after = deltas.get("mass_g_after")
    mg_delta = deltas.get("mass_g_delta")
    # ``isinstance`` rather than a ``None`` test: a third-party envelope can spell a
    # mass as a string, and ``:.3f`` raises on one.  ``_grams`` renders that as unknown.
    measured = all(
        isinstance(value, (int, float)) for value in (mg_before, mg_after, mg_delta)
    )
    if measured:
        lines.append(
            f"    mass_g:     {mg_before:.3f} → {mg_after:.3f} (Δ{mg_delta:+.3f})"
        )
    elif any(key in deltas for key in ("mass_g_before", "mass_g_after")):
        # A design whose mass could not be read answers null, and saying nothing would
        # read as "no mass", which is a different fact.  The add-in blanks the delta
        # whenever either side is null; this covers a caller-supplied dict too.
        known = [_grams(value) for value in (mg_before, mg_after)]
        lines.append(f"    mass_g:     {known[0]} → {known[1]} (Δ unknown)")
    if deltas.get("bbox_before") is not None:
        lines.append(f"    bbox_before: {deltas['bbox_before']}")
    if deltas.get("bbox_after") is not None:
        lines.append(f"    bbox_after:  {deltas['bbox_after']}")
    return lines


def _text_result(lines: list[str], *, is_error: bool) -> dict:
    return {
        "content": [{"type": "text", "text": "\n".join(lines)}],
        "isError": is_error,
    }


def _error_result(
    name: str,
    error_kind: str,
    error_message: str,
    hints: list[str] | None = None,
    traceback_text: str = "",
) -> dict:
    lines = [f"**{name}** ERROR ({error_kind})", f"  {error_message}"]
    if hints:
        lines.append("  hints:")
        lines.extend(f"    - {hint}" for hint in hints)
    if traceback_text:
        lines.append("")
        lines.append("traceback:")
        lines.append(traceback_text)
    return _text_result(lines, is_error=True)


def format_fusion_error(
    name: str,
    error_kind: str,
    error_message: str,
    hints: list[str] | None = None,
    traceback_text: str = "",
) -> dict:
    """Render a structured add-in failure as an ``isError`` MCP result."""
    return _error_result(name, error_kind, error_message, hints, traceback_text)


def unknown_tool_result(name: str) -> dict:
    """The MCP result for a call naming a tool that is not registered."""
    return _text_result([f"Unknown tool: {name}"], is_error=True)


def format_result(name: str, result: dict | object) -> dict:
    """Render an addon/mock result as an MCP ``CallToolResult`` wire dictionary.

    * Error responses (``ok: False``) -> text block with hints and ``isError``.
    * ``render_view`` success -> text metadata + image block for the PNG.
    * Everything else -> text block listing result fields (+ deltas if any).
    """
    # Non-dict fallback (shouldn't happen, but stay robust).
    if not isinstance(result, dict):
        return _text_result([f"**{name}** OK", f"  {result}"], is_error=False)

    # Error path (application-level failure classified by the addon).
    if result.get("ok") is False:
        return _error_result(
            name,
            str(result.get("error_kind", "UNKNOWN")),
            str(result.get("error_message", "(no message)")),
            list(result.get("hints") or []),
            str(result.get("traceback") or ""),
        )

    # Success path.
    lines = [f"**{name}** OK"]
    for key, value in result.items():
        if key in _SPECIAL_KEYS:
            continue
        lines.append(f"  {key}: {value}")
    # A successful call can still carry guidance (undo's issued-but-unverified
    # branch); the error path renders hints, so the success path must too.
    hints = result.get("hints") or []
    if hints:
        lines.append("  hints:")
        lines.extend(f"    - {hint}" for hint in hints)
    deltas = result.get("deltas")
    if isinstance(deltas, dict):
        lines.extend(_format_deltas(deltas))

    content: list[dict] = [{"type": "text", "text": "\n".join(lines)}]

    # render_view: attach the PNG as an image block so vision models can see it.
    image_b64 = result.get("image_base64")
    if isinstance(image_b64, str) and image_b64:
        img_format = result.get("image_format", "png")
        content.append(
            {
                "type": "image",
                "data": image_b64,
                "mimeType": f"image/{img_format}",
            }
        )
    return {"content": content, "isError": False}


# -- resources, resource templates and prompts --------------------------------

RESOURCES: tuple[dict, ...] = (
    {
        "uri": "autodesk-fusion-mcp://status",
        "name": "Connection Status",
        "description": (
            "Check whether the add-in is reachable (answered in-process; use "
            "the health tool to prove Fusion's main thread ran)."
        ),
        "mimeType": "application/json",
    },
    {
        "uri": "autodesk-fusion-mcp://design",
        "name": "Design Tree",
        "description": ("Full design tree: bodies, sketches, features, components"),
        "mimeType": "application/json",
    },
    {
        "uri": "autodesk-fusion-mcp://parameters",
        "name": "User Parameters",
        "description": "All user-defined parameters in the design",
        "mimeType": "application/json",
    },
)

_RESOURCE_COMMANDS = {
    "autodesk-fusion-mcp://design": ("get_scene_info", None),
    "autodesk-fusion-mcp://parameters": ("get_parameters", None),
}

RESOURCE_TEMPLATES = {
    re.compile(r"^autodesk-fusion-mcp://body/(.+)$"): (
        "get_object_info",
        {
            "uriTemplate": "autodesk-fusion-mcp://body/{name}",
            "name": "Body Info",
            "description": "Detailed info about a named body",
            "mimeType": "application/json",
        },
    ),
    re.compile(r"^autodesk-fusion-mcp://component/(.+)$"): (
        "get_object_info",
        {
            "uriTemplate": "autodesk-fusion-mcp://component/{name}",
            "name": "Component Info",
            "description": "Info about a named component",
            "mimeType": "application/json",
        },
    ),
}


# The unknown-resource/prompt errors are typed refusals so the add-in's refusal
# audit sees a named kind; the package maps them to JSON-RPC INVALID_PARAMS.
UnknownResource = _hints.Refusal
UnknownPrompt = _hints.Refusal


def list_resources() -> list[dict]:
    """The three fixed resources, as MCP wire dictionaries."""
    return [dict(resource) for resource in RESOURCES]


def list_resource_templates() -> list[dict]:
    """The two resource templates, in the order the read dispatches."""
    return [dict(template) for _command, template in RESOURCE_TEMPLATES.values()]


def read_resource(uri: str, fetch: Callable[[str, dict | None], tuple]) -> dict:
    """Read one resource through *fetch* and answer an MCP ReadResourceResult.

    *fetch* returns ``(result, None)`` or ``(None, error)``; a resource degrades to an
    error document rather than raising into the protocol.  The one unknown-URI
    refusal is :class:`UnknownResource`.
    """
    if uri == "autodesk-fusion-mcp://status":
        result, error = fetch("ping", None)
        payload = (
            {"connected": False, "error": error}
            if error is not None
            else {"connected": True, "ping": result}
        )
    elif uri in _RESOURCE_COMMANDS:
        result, error = fetch(*_RESOURCE_COMMANDS[uri])
        payload = result if error is None else {"error": error}
    else:
        for pattern, (command, _template) in RESOURCE_TEMPLATES.items():
            found = pattern.match(uri)
            if found:
                result, error = fetch(command, {"name": found.group(1)})
                payload = result if error is None else {"error": error}
                break
        else:
            raise _hints.Refusal("INVALID_INPUT", f"Unknown resource: {uri}")
    return {
        "contents": [
            {
                "uri": uri,
                "text": json.dumps(payload, indent=2),
                "mimeType": "application/json",
            }
        ]
    }


def _render_box(args: dict) -> str:
    return (
        "Create a parametric box in Fusion:\n"
        + "1. create_sketch on xy plane\n"
        + f"2. draw_rectangle width={args.get('width', '5')} "
        + f"height={args.get('length', '10')}\n"
        + f"3. extrude height={args.get('height', '3')}\n"
        + "4. get_scene_info to verify"
    )


def _render_bolt(args: dict) -> str:
    desig = args.get("designation", "M10x1.5")
    return (
        f"Model a threaded bolt ({desig}):\n"
        + "1. create_sketch on xy plane\n"
        + "2. draw_circle for bolt shaft\n"
        + "3. extrude to bolt length\n"
        + f"4. create_thread designation={desig}\n"
        + "5. Create hex head sketch + extrude\n"
        + "6. chamfer head edges"
    )


def _render_enclosure(args: dict) -> str:
    length = args.get("length", "20")
    width = args.get("width", "10")
    height = args.get("height", "5")
    return (
        f"Create a sheet metal enclosure ({length}x{width}x{height} cm):\n"
        + "1. create_sketch on xy plane\n"
        + f"2. draw_rectangle {width}x{length}\n"
        + "3. create_base_flange to make the sheet-metal body\n"
        + f"4. create_flange on each edge (distance={height})\n"
        + "5. flat_pattern to verify unfold"
    )


def _prompt_definition(name: str, description: str, *arguments: dict) -> dict:
    return {
        "name": name,
        "description": description,
        "arguments": list(arguments),
    }


def _dimensions(what: str) -> list[dict]:
    """The three box/enclosure arguments, which differ only in their noun."""
    return [
        {
            "name": factor,
            "description": f"{what} {factor} in cm",
            "required": False,
        }
        for factor in ("length", "width", "height")
    ]


PROMPTS = {
    "create-box": (
        _prompt_definition(
            "create-box",
            "Guide for creating a parametric box in Fusion",
            *_dimensions("Box"),
        ),
        _render_box,
    ),
    "model-threaded-bolt": (
        _prompt_definition(
            "model-threaded-bolt",
            "Step-by-step guide for modeling a threaded bolt in Fusion",
            {
                "name": "designation",
                "description": "Thread designation (e.g. M10x1.5)",
                "required": False,
            },
        ),
        _render_bolt,
    ),
    "sheet-metal-enclosure": (
        _prompt_definition(
            "sheet-metal-enclosure",
            "Guide for creating a sheet metal enclosure",
            *_dimensions("Enclosure"),
        ),
        _render_enclosure,
    ),
}


def list_prompts() -> list[dict]:
    """The three workflow prompts, as MCP wire dictionaries."""
    return [
        {
            **prompt,
            "arguments": [dict(argument) for argument in prompt["arguments"]],
        }
        for prompt, _render in PROMPTS.values()
    ]


def get_prompt(name: str, arguments: dict | None = None) -> dict:
    """Render one prompt as an MCP GetPromptResult wire dictionary."""
    definition = PROMPTS.get(name)
    if definition is None:
        raise _hints.Refusal("INVALID_INPUT", f"Unknown prompt: {name}")
    description, render = definition
    return {
        "description": description["description"],
        "messages": [
            {
                "role": "user",
                "content": {
                    "type": "text",
                    "text": render(arguments or {}),
                },
            }
        ],
    }
