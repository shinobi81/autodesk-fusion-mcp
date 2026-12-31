"""Fixtures shared by the add-in tests.

``handler_module`` is the whole harness: it injects the fake API into the add-in's
adapter (``addon/server/fusion_api.py``), imports ``command_handler.py`` as an ordinary
module, and restores the adapter when the test module finishes.  It is module-scoped, so
each test module gets a clean runtime and no fake leaks into the next one.

``bound_handler`` wires a handler to a fake design without a Fusion application,
which is how most add-in tests reach a method.
"""

from __future__ import annotations

import logging

import pytest

from tests.fakes.runtime import fake_runtime


@pytest.fixture(autouse=True)
def _clean_addin_run_owner():
    """The add-in's process-wide run owner must not leak between tests."""
    import sys

    sys.__dict__.pop("_autodesk_fusion_mcp_owner", None)
    yield
    sys.__dict__.pop("_autodesk_fusion_mcp_owner", None)


@pytest.fixture
def clean_logging():
    """``configure()`` is deliberately global; restore everything it changes.

    Three things outlive a test that calls it: the handlers (the file handler stays
    open, pointing at a finished test's temp path), the level it forces to ``DEBUG``,
    and the ``functools.cache`` that makes the second call a no-op.
    """
    import addon.server as server

    logger = logging.getLogger("autodeskfusionmcp")
    saved_handlers = logger.handlers[:]
    saved_level = logger.level
    yield
    for handler in logger.handlers[:]:
        if handler not in saved_handlers:
            handler.close()
    logger.handlers[:] = saved_handlers
    logger.setLevel(saved_level)
    server.configure.cache_clear()


@pytest.fixture(scope="module")
def handler_module():
    """``command_handler.py``, imported once per test module against fake adsk."""
    with fake_runtime() as module:
        yield module


@pytest.fixture
def bound_handler(handler_module):
    """``bound_handler(design, app=None)`` -> a CommandHandler for that design."""

    def factory(design, app=None, ui=None):
        # Construct, rather than ``__new__``: ``__init__`` builds the dispatch table,
        # and a second copy of that comprehension would pass a handler that cannot
        # dispatch.
        handler = handler_module.CommandHandler()
        handler._design = lambda: design
        handler._root = lambda: design.rootComponent
        # ``execute_code`` hands both to the script's namespace, so a handler
        # without them fails on the attributes rather than on the behaviour the
        # test is about.
        handler.app = app if app is not None else object()
        handler.ui = ui if ui is not None else object()
        return handler

    return factory
