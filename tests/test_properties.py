"""Property-based tests for the place arbitrary text reaches a regex.

`hints.classify` runs over whatever Fusion puts in an exception message — which
includes user-authored names, paths and geometry expressions — and its rules are
regexes. A pattern that raises, or a classification that depends on call order,
would turn one bad message into a broken error envelope.
"""

from __future__ import annotations

import pytest

# hypothesis is a declared dev dependency (pyproject [dependency-groups]); the
# checker here resolves imports against its own environment, not this repo's .venv.
from hypothesis import given, settings  # pyright: ignore[reportMissingImports]
from hypothesis import strategies as st  # pyright: ignore[reportMissingImports]

from autodesk_fusion_mcp.hints import classify

TEXT = st.text(max_size=200)
NOISY = st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=200)


class TestClassifyProperties:
    @settings(max_examples=300, deadline=None)
    @given(text=TEXT)
    def test_never_raises_and_returns_a_well_formed_result(self, text):
        result = classify(text)

        assert isinstance(result, tuple) and len(result) == 2
        kind, hints = result
        assert isinstance(kind, str) and kind
        assert isinstance(hints, list)
        assert all(isinstance(h, str) and h for h in hints)

    @settings(max_examples=300, deadline=None)
    @given(text=TEXT)
    def test_hints_accompany_every_known_kind(self, text):
        """UNKNOWN carries no hints; anything the table matched must carry some."""
        kind, hints = classify(text)

        if kind == "UNKNOWN":
            assert hints == []
        else:
            assert hints, f"{kind} matched without hints"

    @settings(max_examples=200, deadline=None)
    @given(text=TEXT)
    def test_classification_is_deterministic(self, text):
        assert classify(text) == classify(text)

    @pytest.mark.parametrize(
        "message,kind",
        [
            ("no profiles in sketch", "PROFILE_NOT_CLOSED"),
            ("no active design", "NO_ACTIVE_DESIGN"),
            ("Body 'Body7' not found", "BODY_NOT_FOUND"),
            ("Sketch 'Sketch1' not found", "SKETCH_NOT_FOUND"),
            ("Body 'Sketch1' not found", "BODY_NOT_FOUND"),
            ("Sketch 'Body1' not found", "SKETCH_NOT_FOUND"),
            ("operation timeout after 30s", "TIMEOUT"),
            (
                "AutoConstrain is not available since user is restricted",
                "NOT_ENTITLED",
            ),
        ],
    )
    def test_known_messages_classify_exactly(self, message, kind):
        """Including the case where a body is *named* after the other kind.

        Found by the property below: `sketch.*not found` used to span the whole
        message, so `Body 'Sketch1' not found` came back as SKETCH_NOT_FOUND.
        """
        assert classify(message)[0] == kind

    @settings(max_examples=300, deadline=None)
    @given(noise=NOISY)
    def test_arbitrary_text_around_a_phrase_still_gets_classified(self, noise):
        """Surrounding text must not push a real failure into UNKNOWN.

        The exact kind is deliberately not asserted: the table is
        first-match-wins, so text carrying two triggers is decided by rule order.
        """
        assert classify(f"{noise} operation timeout after 30s {noise}")[0] != "UNKNOWN"

    @settings(max_examples=200, deadline=None)
    @given(text=TEXT)
    def test_classify_accepts_exceptions_the_same_way(self, text):
        from_exc = classify(RuntimeError(text))
        from_str = classify(text) if text else classify("RuntimeError")
        assert from_exc[0] == from_str[0]
