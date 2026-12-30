"""The transport dispatch both MCP servers share, in one place.

The add-in's embedded HTTP endpoint and the package's mock-mode server route a tool
call through the same stages: normalise arguments against the tool's schema, refuse
what the schema forbids, answer ``report_issue`` in-process, journal every routed
call other than ``report_issue`` once and shape failures as the same envelopes.  Only
delivery differs - mock mode calls a function and may raise, the add-in submits a
command to Fusion's main thread -
so :func:`dispatch_call` accepts the delivery half as a callable and returns an
:class:`Outcome` that each adapter converts to its own return convention.

Stdlib only: the embedded endpoint runs inside Fusion's interpreter, which cannot
import the package's ``mcp`` or ``jsonschema`` wheels.
"""

from __future__ import annotations

import traceback
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any

from . import hints as _hints
from . import reporting as _reporting
from . import schema_gate as _schema_gate
from . import tools as _tools


@dataclass(frozen=True)
class Outcome:
    """What one routed call produced.

    ``result`` is the reply to hand back as data - a successful result or an error
    envelope such as a schema refusal or a refused/failed ``report_issue``.
    ``error`` is the failure record beside ``None`` for callers that do not re-raise;
    it is also set alongside ``exception`` when delivery raised.  ``exception`` is the
    original raised error for the transport that re-raises it after journaling.
    """

    result: dict | None = None
    error: dict | None = None
    exception: BaseException | None = None


@dataclass(frozen=True)
class DeliveryFailure:
    """A delivery that arrived as an error record rather than a result."""

    envelope: dict


def filter_params(name: str, params: dict | None) -> dict:
    """Drop ``None`` for schema-declared properties before the gate sees a call.

    ``params=None`` is what some callers pass; validating it as ``None`` against the
    schema's ``{"type": "object"}`` would refuse ``ping``, so it is normalised to
    ``{}``.  An explicit ``null`` for a declared optional property means the same as
    omitting it, so that ``None`` is dropped and the handler's default applies; a
    required property left ``null`` is still refused as missing.  Only declared keys
    are dropped: an undeclared key stays in the call, so ``additionalProperties: false``
    still refuses it by name however its value is spelled.
    """
    if params is None:
        return {}
    spec = _tools.get_tool_by_name(name) or {}
    declared = set((spec.get("inputSchema") or {}).get("properties") or ())
    return {
        key: value
        for key, value in params.items()
        if value is not None or key not in declared
    }


def failure_envelope(
    error_kind: str,
    error_message: str,
    hints: list[str] | None = None,
    traceback_text: str = "",
) -> dict:
    """Build the five-field failure envelope returned as tool data.

    Both transports use it for a ``report_issue`` failure; the package also uses it
    to shape the journal record for a delivery that raised.
    """
    return {
        "ok": False,
        **error_fields(error_kind, error_message, hints, traceback_text),
    }


def error_fields(
    error_kind: str,
    error_message: str,
    hints: list[str] | None = None,
    traceback_text: str = "",
) -> dict:
    """Build the four-field failure record the bridge transport returns beside None."""
    return {
        "error_kind": str(error_kind),
        "error_message": str(error_message),
        "hints": list(hints or []),
        "traceback": str(traceback_text or ""),
    }


def internal_error_envelope(exc: BaseException) -> dict:
    """A ``report_issue`` failure as data: the traceback is what the hint asks for."""
    return failure_envelope(
        "INTERNAL_ERROR",
        str(exc) or type(exc).__name__,
        list(_hints._KIND_HINTS["INTERNAL_ERROR"]),
        traceback.format_exc(),
    )


def exception_error_fields(exc: BaseException) -> dict:
    """Classify an exception the bridge raised into the four-field error record."""
    error_kind, hints = _hints.classify(exc)
    return error_fields(
        error_kind,
        str(exc) or type(exc).__name__,
        list(hints),
        traceback.format_exc(),
    )


def bridge_error_fields(envelope: dict) -> dict:
    """Normalise a bridge's ``status: error`` reply into the four-field error record."""
    message = str(envelope.get("message") or "Unknown error")
    error_kind = envelope.get("error_kind")
    raw_hints = envelope.get("hints")
    if not error_kind:
        classified_kind, classified_hints = _hints.classify(message)
        error_kind = classified_kind
        if raw_hints is None:
            raw_hints = classified_hints
    return error_fields(
        str(error_kind),
        message,
        list(raw_hints or []),
        str(envelope.get("traceback") or ""),
    )


def non_object_error_fields(value: object) -> dict:
    """The bridge answered something other than an envelope object."""
    message = f"bridge returned a non-object response: {type(value).__name__}"
    return error_fields(
        "INTERNAL_ERROR",
        message,
        list(_hints._KIND_HINTS["INTERNAL_ERROR"]),
        "",
    )


def bridge_result(envelope: object) -> dict | DeliveryFailure:
    """Unwrap a bridge reply into its result dict, or a :class:`DeliveryFailure`."""
    if not isinstance(envelope, dict):
        return DeliveryFailure(non_object_error_fields(envelope))
    if envelope.get("status") == "error":
        return DeliveryFailure(bridge_error_fields(envelope))
    result = envelope.get("result", {})
    if not isinstance(result, dict):
        result = {"value": result}
    return result


def _record_error(
    reporting_module: Any,
    name: str,
    params: dict,
    envelope: dict,
    *,
    traceback_text: str | None = None,
) -> None:
    if traceback_text is None:
        traceback_text = str(envelope.get("traceback") or "")
    reporting_module.record(
        name,
        params,
        error_kind=str(envelope.get("error_kind") or ""),
        error_message=str(envelope.get("error_message") or ""),
        hints=list(envelope.get("hints") or []),
        traceback_text=traceback_text,
    )


def dispatch_call(
    name: str,
    params: dict | None,
    *,
    deliver: Callable[[str, dict], dict | DeliveryFailure],
    schema_refusal: Callable[[str, dict], dict | None] | None = None,
    reporting_module: Any | None = None,
    report_mode: str | None = None,
    report_lock: Any | None = None,
    error_builder: Callable[[BaseException], dict] | None = None,
    journal_error_traceback: bool = True,
) -> Outcome:
    """Run one routed call through the shared dispatch stages.

    ``deliver(name, params)`` performs the transport half and returns the result dict,
    or a :class:`DeliveryFailure` for a delivery that arrived as an error record; an
    exception it raises is a delivery that failed by raising.  ``error_builder`` turns
    such an exception into the failure record the journal stores - the default is
    :func:`exception_error_fields`; mock mode supplies its own so a raised
    ``FusionError`` keeps its structured kind and the raise reaches its caller through
    ``Outcome.exception``.  ``journal_error_traceback`` controls only a delivery
    exception: when false, that journal entry omits the traceback.  Delivery-error
    envelopes and refusals journal as before either way.

    Every call this function answers or fails is journalled once - a refusal, a
    delivery error and a successful reply alike - because the journal is what
    ``report_issue`` prints to the human.  ``report_issue`` itself is the exception,
    on the refusal path as much as on the draft one.  ``report_lock`` serialises the
    in-process draft and filing across the HTTP endpoint's threads.
    """
    gate = schema_refusal or _schema_gate.schema_refusal
    journal = reporting_module or _reporting
    filtered = filter_params(name, params)
    refusal = gate(name, filtered)
    if refusal is not None:
        # A refused report_issue is the exception: its arguments are the agent's own
        # prose, which journalling would put into the next draft's steps.
        if name != "report_issue":
            _record_error(journal, name, filtered, refusal, traceback_text="")
        return Outcome(result=refusal)
    if name == "report_issue":
        # Intercepted after the gate and before the mode split, so each mode journals
        # its own calls and the draft is built from them; never journalled itself.
        lock = report_lock if report_lock is not None else nullcontext()
        with lock:
            try:
                if report_mode is None:
                    result = journal.handle(filtered)
                else:
                    result = journal.handle(filtered, mode=report_mode)
            except Exception as exc:
                return Outcome(result=internal_error_envelope(exc))
        return Outcome(result=result)
    try:
        delivered = deliver(name, filtered)
    except Exception as exc:
        builder = error_builder or exception_error_fields
        envelope = builder(exc)
        journal_traceback = (
            str(envelope.get("traceback") or "")
            if journal_error_traceback
            else ""
        )
        _record_error(
            journal,
            name,
            filtered,
            envelope,
            traceback_text=journal_traceback,
        )
        return Outcome(error=envelope, exception=exc)
    if isinstance(delivered, DeliveryFailure):
        _record_error(journal, name, filtered, delivered.envelope)
        return Outcome(error=delivered.envelope)
    journal.record(name, filtered, result=delivered)
    return Outcome(result=delivered)
