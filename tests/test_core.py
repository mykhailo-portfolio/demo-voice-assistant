"""Core logic on a fake page: no browser, no network."""

import pytest

from app.espo import EspoTools, ToolError, compare_form, full_phone
from tests.fake_driver import FakeDriver

SAVE = 'button[data-action="save"]'


def tools(d: FakeDriver) -> EspoTools:
    return EspoTools(d, "http://stand/")


def goes_to_record(record_id: str):
    def handler(d: FakeDriver) -> None:
        d.screen.update(view="contact_record", hash=f"#Contact/view/{record_id}", editing=False,
                        shown={"name": f"{d.form.get('firstName', '')} {d.form.get('lastName', '')}".strip()})
    return handler


async def test_save_refuses_when_form_differs_and_does_not_click():
    d = FakeDriver(form={"firstName": "Jon", "lastName": "Smith"})
    r = await tools(d).save({"firstName": "John", "lastName": "Smith"})
    assert r["saved"] is False
    assert r["differences"] == {"firstName": {"confirmed": "John", "on_screen": "Jon"}}
    assert not d.clicked(SAVE)


async def test_save_success_is_judged_from_the_record_page():
    d = FakeDriver(form={"firstName": "John", "lastName": "Smith"})
    d.on_click[SAVE] = goes_to_record("abc123def456")
    r = await tools(d).save({"firstName": "John", "lastName": "Smith"})
    assert r["saved"] is True and r["record_id"] == "abc123def456"
    assert r["shown"]["name"] == "John Smith"


async def test_server_error_on_save_is_not_reported_as_saved():
    d = FakeDriver(form={"firstName": "John", "lastName": "Smith"})
    d.on_click[SAVE] = lambda d: d.screen.update(messages=["Error 500: Internal Server Error"])
    r = await tools(d).save({"firstName": "John", "lastName": "Smith"})
    assert r["saved"] is False
    assert r["messages"] == ["Error 500: Internal Server Error"]


async def test_duplicate_dialog_stops_the_save_and_is_described():
    d = FakeDriver(form={"firstName": "John", "lastName": "Smith"})
    d.on_click[SAVE] = lambda d: d.screen.update(
        dialog={"text": "The record you are creating might already exist", "buttons": ["Create", "Cancel"]})
    r = await tools(d).save({"firstName": "John", "lastName": "Smith"})
    assert r["saved"] is False and r["reason"] == "a dialog appeared"
    assert r["dialog"]["buttons"] == ["Create", "Cancel"]


async def test_answer_dialog_rejects_a_button_that_is_not_there():
    d = FakeDriver(screen={"dialog": {"text": "might already exist", "buttons": ["Create", "Cancel"]}})

    async def no_such_button(css, text=None):
        return text in ("Create", "Cancel")
    d.visible = no_such_button
    with pytest.raises(ToolError, match="no 'Delete everything' button"):
        await tools(d).answer_dialog("Delete everything")


async def test_fill_fields_rejects_unknown_fields_before_typing_anything():
    d = FakeDriver()
    with pytest.raises(ToolError, match="unknown fields"):
        await tools(d).fill_fields({"lastName": "Smith", "salary": "1000"})
    assert d.actions == []


async def test_fill_fields_needs_an_open_form():
    d = FakeDriver(screen={"view": "contact_list", "editing": False})
    with pytest.raises(ToolError, match="no contact form is open"):
        await tools(d).fill_fields({"lastName": "Smith"})


async def test_correction_overwrites_the_field_and_save_then_passes():
    d = FakeDriver()
    d.on_click[SAVE] = goes_to_record("abc123def456")
    t = tools(d)
    await t.fill_fields({"firstName": "Jon", "lastName": "Smith"})
    await t.fill_fields({"firstName": "John"})           # "actually it's John"
    r = await t.save({"firstName": "John", "lastName": "Smith"})
    assert r["saved"] is True


def test_compare_form_ignores_email_case_and_spacing():
    assert compare_form({"email": " John@Example.com"}, {"email": "john@example.com"}) == {}
    assert compare_form({"lastName": "Smyth"}, {"lastName": "Smith"})


@pytest.mark.parametrize("confirmed,on_screen,differs", [
    ("+1 617 555 0142", "+1 617-555-0142", False),     # formatting only
    ("+1 (617) 555-0142", "+16175550142", False),
    ("+380 617 555 0142", "+1 617-555-0142", True),    # same digits after the code, other country
    ("+1 617 555 0142", "+1 617-555-0143", True),
    ("617 555 0142", "+1 617-555-0142", True),         # country never confirmed
])
def test_phones_are_compared_whole(confirmed, on_screen, differs):
    assert bool(compare_form({"phone": confirmed}, {"phone": on_screen})) is differs


def test_unconfirmed_country_code_gets_a_hint_for_the_agent():
    d = compare_form({"phone": "617 555 0142"}, {"phone": "+1 617-555-0142"})
    assert "country" in d["phone"]["hint"]
    assert "hint" not in compare_form({"phone": "+380 617 555 0142"}, {"phone": "+1 617-555-0142"})["phone"]


def test_full_phone_joins_the_separate_country_code():
    assert full_phone("44 123 4567", "+380") == "+380 44 123 4567"   # EspoCRM 9
    assert full_phone("+1 555 0100", "") == "+1 555 0100"           # older EspoCRM, code in the field
    assert full_phone("+1 555 0100", "+380") == "+1 555 0100"


async def test_form_reads_the_phone_with_its_country_code():
    d = FakeDriver(screen={"phoneDialCode": "+380"}, form={"lastName": "Shevchenko", "phone": "44 123 4567"})
    s = await tools(d).read_screen()
    assert s["form"]["phone"] == "+380 44 123 4567"
