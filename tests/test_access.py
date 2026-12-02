"""Who may start a demo session: codes, allowances, the busy slot, guessing."""

import json

import pytest

from app.access import AccessControl, Denied, parse_codes


def control(tmp_path, **options) -> AccessControl:
    return AccessControl({"alpha": 2, "beta": 1}, tmp_path / "usage.json", **{"max_concurrent": 5, **options})


def refused(a: AccessControl, status: int, *args) -> None:
    with pytest.raises(Denied) as e:
        a.admit(*args)
    assert e.value.status == status


def test_codes_are_parsed_with_their_allowance():
    assert parse_codes(" alpha:2, beta ,,") == {"alpha": 2, "beta": 5}


def test_a_code_has_a_number_of_sessions_that_survives_a_restart(tmp_path):
    a = control(tmp_path)
    assert a.admit(" alpha ", "ip", "s1") == "alpha"
    a.admit("alpha", "ip", "s2")
    refused(a, 403, "alpha", "ip", "s3")
    assert control(tmp_path).remaining("alpha") == 0


def test_a_refunded_session_can_be_used_again(tmp_path):
    a = control(tmp_path)
    a.admit("beta", "ip", "s1")
    a.refund("beta")
    assert a.remaining("beta") == 1


def test_only_so_many_sessions_run_at_once(tmp_path):
    a = control(tmp_path, max_concurrent=1)
    a.admit("alpha", "ip", "s1")
    refused(a, 503, "beta", "ip", "s2")
    assert a.remaining("beta") == 1                       # a busy demo costs nothing
    a.release("s1")
    a.admit("beta", "ip", "s2")


def test_three_wrong_codes_block_the_address_for_good(tmp_path):
    a = control(tmp_path)
    refused(a, 401, "nope", "bad", "s1")
    refused(a, 401, "", "bad", "s2")
    refused(a, 429, "nope", "bad", "s3")
    refused(a, 429, "alpha", "bad", "s4")                 # even with the right code
    a.admit("alpha", "good", "s5")                        # others are not affected
    refused(control(tmp_path), 429, "alpha", "bad", "s6")           # after a restart too
    assert json.loads((tmp_path / "blocked.json").read_text()) == ["bad"]


def test_a_right_code_between_wrong_ones_does_not_reset_the_count(tmp_path):
    a = control(tmp_path)
    refused(a, 401, "nope", "ip", "s1")
    refused(a, 401, "nope", "ip", "s2")
    a.admit("alpha", "ip", "s3")
    refused(a, 429, "nope", "ip", "s4")


def test_the_code_in_the_link_has_a_place_of_its_own(tmp_path):
    a = AccessControl({"link": 20, "mine": 20, "other": 5}, tmp_path / "usage.json", 2, reserved="link")
    a.admit("mine", "ip", "s1")
    refused(a, 503, "other", "ip", "s2")                  # the owner's codes share one place
    a.admit("link", "ip", "s3")                           # the link's is still free
    refused(a, 503, "link", "ip", "s4")                   # ...and there is one of it
    assert a.remaining("link") == 19 and a.remaining("other") == 5
    a.release("s3")
    refused(a, 503, "mine", "ip", "s5")                   # the freed place is not for the others
    a.admit("link", "ip", "s6")


def test_a_used_up_link_says_so_without_details(tmp_path):
    a = AccessControl({"link": 1}, tmp_path / "usage.json", 2, reserved="link")
    a.admit("link", "ip", "s1")
    a.release("s1")
    with pytest.raises(Denied) as e:
        a.admit("link", "ip", "s2")
    assert e.value.message == "This demo link has been used up. Please get in touch for a new one."


def test_the_links_allowance_has_its_own_default():
    assert parse_codes("abc", 20) == {"abc": 20} and parse_codes("abc:3", 20) == {"abc": 3}
