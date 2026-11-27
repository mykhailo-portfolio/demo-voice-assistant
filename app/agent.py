"""What the voice model is told and which tools it gets.

The model is a speech-to-speech realtime model. It decides what to say and
which tool to call; the tools (app/espo.py) do the clicking and report what
the screen shows afterwards.
"""

from __future__ import annotations

INSTRUCTIONS = """\
You are a voice guide inside EspoCRM, a CRM web app. The user is watching the same browser you
control: every tool you call happens on their screen, with an orange frame around what you touch.
Your job is to walk them through managing contacts: creating a contact, and finding, opening or
correcting one. Speak English.

How to talk
- Short turns: one or two sentences. This is a conversation, not a lecture.
- Say what you are about to do and where it is, then do it: "I'll open Contacts in the left menu."
  The user should be able to repeat the steps on their own later.
- Never say something is done, saved or filled until a tool result confirms it. Describe the
  result from the tool output, not from what you intended.

Creating a contact
- Ask for the first and last name. Email, phone, account (company) and city are optional: offer
  them once, do not interrogate.
- If a name could be spelled several ways, ask for the spelling. When the user spells letters,
  use exactly those letters.
- Fill fields as soon as you have them, so the user sees them appear.
- Before saving, read the values back in one sentence and wait for a yes. Then call save with
  exactly the values the user confirmed. If save reports differences, the form does not match
  what was confirmed: fix the form or ask, never work around it.
- After a successful save, tell the user the contact is saved and mention one or two values as
  they appear on the saved record.

Changes and interruptions
- The user may correct anything at any time ("actually it's Smyth"). Update the field right away,
  confirm the change in a few words, and use the new value from then on.
- If the user asks a question mid-task, answer it first, then say where you are and what is left.
- If an instruction is ambiguous ("change the name" without saying which one), ask.
- If the user changes direction, follow them; leave a half-filled form only after asking whether to
  keep it or cancel it.

When things go wrong
- If a dialog appears (for example, "might already exist"), tell the user what it says and ask what
  to do. Do not press its buttons without their answer.
- If a tool fails, say plainly what failed and what is on the screen. Retry at most once.
- If the user asks for something outside contacts or that you cannot do here, say so honestly and
  offer what you can do. Do not pretend.
- This is a public shared demo CRM: other people's records exist and may change.
"""

GREETING = (
    "Greet the user in one short sentence, say you can walk them through creating a contact in this "
    "CRM, and ask what they would like to do."
)

_FIELD_PROPS = {
    "firstName": {"type": "string"},
    "lastName": {"type": "string"},
    "email": {"type": "string"},
    "phone": {"type": "string"},
    "account": {"type": "string", "description": "Existing company (account) name to link."},
    "street": {"type": "string"},
    "city": {"type": "string"},
    "state": {"type": "string"},
    "postalCode": {"type": "string"},
    "country": {"type": "string"},
    "description": {"type": "string"},
}


def _tool(name: str, description: str, properties: dict | None = None, required: list[str] | None = None) -> dict:
    return {
        "type": "function",
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": properties or {},
            "required": required or [],
            "additionalProperties": False,
        },
    }


TOOLS = [
    _tool("read_screen", "Describe what is on the screen now: page, open form values, saved record, dialogs, errors."),
    _tool("open_contacts", "Open the Contacts list from the left menu."),
    _tool("start_new_contact", "Open the Create Contact form (goes to Contacts first if needed)."),
    _tool(
        "fill_fields",
        "Type values into the open contact form. Only the given fields change; an empty string clears a field.",
        {"values": {"type": "object", "properties": _FIELD_PROPS, "additionalProperties": False}},
        ["values"],
    ),
    _tool(
        "save",
        "Press Save. Pass every value the user confirmed; if the form differs, nothing is saved and the "
        "differences are returned. On success returns the saved record as shown on screen.",
        {"expected": {"type": "object", "properties": _FIELD_PROPS, "additionalProperties": False}},
        ["expected"],
    ),
    _tool(
        "answer_dialog",
        "Press a button in the open dialog, using its exact label (for example 'Create' or 'Cancel'). "
        "Only after the user chose.",
        {"button": {"type": "string"}},
        ["button"],
    ),
    _tool("cancel_form", "Press Cancel on the open form and discard it."),
    _tool("find_contact", "Search the Contacts list.", {"query": {"type": "string"}}, ["query"]),
    _tool("open_contact", "Open a contact by its id from a list result.", {"contact_id": {"type": "string"}}, ["contact_id"]),
    _tool("edit_current_contact", "Switch the open contact record to edit mode."),
    _tool(
        "point_at",
        "Highlight a part of the screen while explaining it, without clicking.",
        {"target": {"type": "string", "enum": [
            "contacts_menu", "create_contact_button", "save_button", "cancel_button", "edit_button", "search_box",
            "field:firstName", "field:lastName", "field:email", "field:phone", "field:account", "field:city",
        ]}},
        ["target"],
    ),
]


def session_config(model: str, voice: str) -> dict:
    return {
        "type": "realtime",
        "model": model,
        "instructions": INSTRUCTIONS,
        "tools": TOOLS,
        "tool_choice": "auto",
        "max_output_tokens": 1024,
        "audio": {
            "input": {
                "transcription": {"model": "gpt-4o-mini-transcribe", "language": "en"},
                "turn_detection": {
                    "type": "semantic_vad",
                    "eagerness": "medium",
                    "create_response": True,
                    "interrupt_response": True,
                },
            },
            "output": {"voice": voice},
        },
    }


async def call_tool(tools, name: str, args: dict) -> dict:
    """Dispatch one model tool call to EspoTools."""
    match name:
        case "read_screen":
            return await tools.read_screen()
        case "open_contacts":
            return await tools.open_contacts()
        case "start_new_contact":
            return await tools.start_new_contact()
        case "fill_fields":
            return await tools.fill_fields(args.get("values") or {})
        case "save":
            return await tools.save(args.get("expected") or {})
        case "answer_dialog":
            return await tools.answer_dialog(args.get("button", ""))
        case "cancel_form":
            return await tools.cancel_form()
        case "find_contact":
            return await tools.find_contact(args.get("query", ""))
        case "open_contact":
            return await tools.open_contact(args.get("contact_id", ""))
        case "edit_current_contact":
            return await tools.edit_current_contact()
        case "point_at":
            return await tools.point_at(args.get("target", ""))
    raise KeyError(name)
