import threading

import pytest

from utileefy import exclusive
from utileefy.costs import DEFAULT_VISION_MODEL as M
from utileefy.costs import describe_estimate, estimate


def test_more_images_cost_more():
    assert estimate(M, 100, 0, 0)[1] > estimate(M, 10, 0, 0)[1]


def test_range_brackets_the_point():
    lo, hi = estimate(M, 10, 1000, 1000)
    assert lo < hi


def test_unknown_model_is_refused():
    with pytest.raises(KeyError):
        estimate("nope", 1, 0, 0)


def test_copy_says_rough_and_dated():
    s = describe_estimate(0.4, 1.2, "2026-11")
    assert "$0.40" in s and "$1.20" in s and "change" in s and "2026-11" in s


def test_tiny_amounts():
    assert describe_estimate(0.001, 0.004, "2026-11").startswith("under $0.01")


def test_turn_waits_and_says_so():
    entered, release = threading.Event(), threading.Event()
    messages: list[tuple[str, str]] = []

    def holder():
        with exclusive.turn("transcription", None):
            entered.set()
            release.wait(5)

    t = threading.Thread(target=holder)
    t.start()
    assert entered.wait(5)
    got_turn = threading.Event()

    def waiter():
        with exclusive.turn("transcription", lambda lvl, txt: messages.append((lvl, txt))):
            got_turn.set()

    w = threading.Thread(target=waiter)
    w.start()
    w.join(0.3)
    assert not got_turn.is_set()
    assert messages == [("info", "Waiting for another transcription to finish…")]
    release.set()
    t.join(5)
    w.join(5)
    assert got_turn.is_set()


def test_turn_does_not_report_when_free():
    messages = []
    with exclusive.turn("x", lambda *a: messages.append(a)):
        pass
    assert messages == []
