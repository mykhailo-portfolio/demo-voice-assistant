"""The maps are data; these tests keep them consistent with each other and with the code."""

from pathlib import Path

import pytest
import yaml

from app import maps
from app.espo import CHOICES, FIELD_CELLS, FIELDS, LANDMARKS, LINKS, SECTION_LINKS

M = maps.default()
MAP_FIELDS = M.fillable()


def test_maps_load():
    assert "lastName" in M.workflow("create_contact")["fields"]


def test_only_the_last_name_is_required_as_in_the_crm():
    assert [f for f, r in M.process["fields"].items() if r["need"] == "required"] == ["lastName"]


def test_every_map_landmark_has_a_selector_and_back():
    in_map = set(M.landmarks())
    in_code = {k for k in LANDMARKS if not k.startswith(("field:", "section:"))}
    assert in_map - in_code == set(), "landmarks in the map without a selector in code"
    assert in_code - in_map == set(), "selectors in code that the map does not describe"


def test_every_section_has_its_menu_item_and_back():
    assert set(M.app["sections"]) == set(SECTION_LINKS)
    assert {k.split(":", 1)[1] for k in LANDMARKS if k.startswith("section:")} == set(SECTION_LINKS)


def test_form_fields_match_the_code():
    assert MAP_FIELDS == set(FIELDS) | set(CHOICES) | set(LINKS)


def test_every_field_in_the_glossary_can_be_pointed_at_and_back():
    assert set(M.app["fields"]) == set(FIELD_CELLS)
    assert {k.split(":", 1)[1] for k in LANDMARKS if k.startswith("field:")} == set(FIELD_CELLS)


def test_screen_ideas_are_workflows():
    assert M.idea("contact_create") == "create_contact"
    assert M.idea("contact_list") is None


def test_process_fields_cover_form_fields():
    covered = {f for name in M.process["fields"] for f in M.form_fields(name)}
    assert covered == MAP_FIELDS


def test_address_is_one_group():
    assert M.form_fields("address") == ["city", "street", "state", "postalCode", "country"]
    assert M.field_rules("address")["need"] == "recommended"


def _broken(tmp_path: Path, edit) -> Path:
    app = yaml.safe_load((maps.HERE / "app.yaml").read_text(encoding="utf-8"))
    process = yaml.safe_load((maps.HERE / "process.yaml").read_text(encoding="utf-8"))
    edit(app, process)
    (tmp_path / "app.yaml").write_text(yaml.safe_dump(app), encoding="utf-8")
    (tmp_path / "process.yaml").write_text(yaml.safe_dump(process), encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("edit, message", [
    (lambda a, p: p["fields"]["email"].update(need="maybe"), "need must be one of"),
    (lambda a, p: p["workflows"]["create_contact"].pop("readback"), "readback must be one of"),
    (lambda a, p: p["workflows"]["create_contact"]["fields"].append("salary"), "has no rules"),
    (lambda a, p: a["screens"]["home"]["landmarks"]["contacts_menu"].pop("where"), "has no 'where'"),
    (lambda a, p: a["fields"]["teams"].update(agent="maybe"), "agent must be one of"),
    (lambda a, p: a["sections"]["Leads"].pop("what"), "section Leads"),
    (lambda a, p: a["screens"]["contact_create"].update(idea="world_peace"), "is not a workflow"),
    (lambda a, p: a["screens"]["contact_create"]["shows"].append("salary"), "not in fields"),
])
def test_broken_maps_fail_on_load(tmp_path, edit, message):
    d = _broken(tmp_path, edit)
    with pytest.raises(maps.MapError, match=message):
        maps.load(d / "app.yaml", d / "process.yaml")
