#!/usr/bin/env python3

"""
agents_page.py

Everyone working the scene.

Agents are also kept in parts/agents.json, so the same team
auto-populates at the next warrant rather than being retyped.
"""

from auth import get_current_user_name, get_is_admin
from failures import log
from models import Agents, Evidence, Rooms, get_session
from navbar import build_navbar
from parts.crud import CrudSpec, Field, build_crud_page, options_including
from utils import (
    format_phone,
    get_agent_dict,
    get_current_timestamp,
    is_duplicate_agent_in_json,
    load_agency_options,
    load_agent_names_for_page,
    load_agents_from_json,
    load_role_options,
    save_agent_to_json,
    validate_agent_entry,
)


def _validate(stage: str, values: dict, row: dict | None) -> bool:
    return validate_agent_entry(
        stage=stage,
        AGENTNAME=values.get("AGENTNAME", ""),
        AGENTPARENTAGENCY=values.get("AGENTPARENTAGENCY", ""),
        AGENTPRIMARYROLE=values.get("AGENTPRIMARYROLE", ""),
        AGENTROLESECONDARY=values.get("AGENTROLESECONDARY", ""),
        row=row,
    )


def _remember_agent(values: dict) -> None:
    """Adds a newly entered agent to the reusable roster.

    The agent is already saved to the case when this runs. A roster that
    cannot be written -- the program folder is read-only, say -- is noted
    in the console and nothing more: raising here skipped the "added"
    message and left the form filled in, as if the save had failed.
    """
    try:
        _add_to_roster(values)
    except Exception:
        log.warning("Could not add %s to the agent roster",
                    values.get("AGENTNAME", ""), exc_info=True)


def _add_to_roster(values: dict) -> None:
    if is_duplicate_agent_in_json(
        AGENTNAME=values.get("AGENTNAME", ""),
        AGENTPHONE=values.get("AGENTPHONE", ""),
        AGENTEMAIL=values.get("AGENTEMAIL", ""),
    ):
        return

    roster = load_agents_from_json()
    roster.append(
        {
            "AGENTNAME": values.get("AGENTNAME", ""),
            "AGENTPARENTAGENCY": values.get("AGENTPARENTAGENCY", ""),
            "AGENTPHONE": values.get("AGENTPHONE", ""),
            "AGENTEMAIL": values.get("AGENTEMAIL", ""),
        }
    )
    save_agent_to_json(agents=roster)


def _autofill_from_roster(widgets: dict) -> None:
    """Fills agency, phone and email when a known name is picked."""

    def on_name_change(event) -> None:
        selected = event.value
        if not selected:
            return

        known = {a["AGENTNAME"]: a for a in get_agent_dict()}
        details = known.get(selected)

        if details:
            # Their agency may have been typed in rather than picked, and
            # a dropdown left blank a value that is not one of its options.
            agency = details.get("AGENTPARENTAGENCY") or None
            box = widgets["AGENTPARENTAGENCY"]
            box.set_options(
                options_including(box.options, agency), value=agency
            )
            widgets["AGENTPHONE"].value = details.get("AGENTPHONE") or ""
            widgets["AGENTEMAIL"].value = details.get("AGENTEMAIL") or ""
        else:
            # A name typed in fresh: clear rather than leave the previous
            # agent's contact details attached to it.
            widgets["AGENTPARENTAGENCY"].value = None
            widgets["AGENTPHONE"].value = ""
            widgets["AGENTEMAIL"].value = ""

    widgets["AGENTNAME"].on_value_change(on_name_change)


# Where an agent is named: rooms and evidence hold the name as text, not a
# link to the agent.
_NAMED_IN = [
    (Rooms, ("ROOMFIRSTAGENT", "ROOMSECONDAGENT")),
    (Evidence, ("EVIDFOUNDBY", "EVIDFOUNDBYWITNESS", "EVIDTRIAGEDBY")),
]


def _carry_rename(session, before: dict, after: dict) -> None:
    """Keeps rooms and evidence naming an agent whose name is corrected.

    They went on naming the old one, who was no longer on the Agent List.
    As with a room's name, each change is an ordinary edit, in the audit
    trail. Notes are signed with an account, not an agent, and are left.
    """
    old, new = before.get("AGENTNAME"), after.get("AGENTNAME")
    if not old or not new or old == new:
        return
    for model, columns in _NAMED_IN:
        for column in columns:
            for record in session.query(model).filter_by(**{column: old}):
                setattr(record, column, new)


def _still_named(names: list) -> str:
    """What deleting these agents leaves behind them."""
    with get_session() as session:
        counts = []
        for model, columns in _NAMED_IN:
            counts.append(sum(
                1 for record in session.query(model)
                if any(getattr(record, c) in names for c in columns)
            ))
    rooms, items = counts
    if not rooms and not items:
        return ""
    return (
        f"Named in {rooms} {'room' if rooms == 1 else 'rooms'} and "
        f"{items} {'item' if items == 1 else 'items'}, which will go on "
        "showing the name."
    )


def _all_still_named() -> str:
    with get_session() as session:
        names = [name for (name,) in session.query(Agents.AGENTNAME)]
    return _still_named(names)


SPEC = CrudSpec(
    model=Agents,
    title="Agents",
    entity="agent",
    label_field="AGENTNAME",
    table_title="Agents List",
    id_label="Agent #",
    submit_label="Add Agent",
    order_by="AGENTNAME",
    validate=_validate,
    on_created=_remember_agent,
    on_form_ready=_autofill_from_roster,
    on_update=_carry_rename,
    delete_note=lambda row: _still_named([row.get("AGENTNAME")]),
    delete_all_note=_all_still_named,
    fields=[
        Field(
            "AGENTNAME",
            "Agent Name",
            kind="select",
            required=True,
            options=load_agent_names_for_page,
            new_values=True,
            props="autofocus",
        ),
        Field(
            "AGENTPARENTAGENCY",
            "Agency",
            table_label="Agency",
            kind="select",
            required=True,
            options=load_agency_options,
            new_values=True,
        ),
        Field(
            "AGENTPRIMARYROLE",
            "Primary Role",
            kind="select",
            required=True,
            options=load_role_options,
        ),
        Field(
            "AGENTROLESECONDARY",
            "Secondary Role",
            kind="select",
            options=load_role_options,
        ),
        # No input mask: one forced exactly ten digits, so an extension
        # or a foreign number could not be typed. A US number is tidied
        # to (703) 555-1234 when it is saved; anything else is kept.
        Field(
            "AGENTPHONE",
            "Phone Number",
            placeholder="(703) 555-1234 x12",
            tidy=format_phone,
            ),
        Field(
            "AGENTEMAIL",
            "Email",
            placeholder="email@agency.com",
            ),
        Field("AGENTNOTE", "Notes"),
        Field(
            "ENTEREDDATETIME",
            "Entered",
            in_form=False,
            in_edit=False,
            default=lambda: get_current_timestamp(format="entry"),
        ),
    ],
)


def build_agents_page() -> None:
    """Builds the full Agents page UI."""
    build_navbar(
        is_admin=get_is_admin(),
        username=get_current_user_name(),
    )
    build_crud_page(SPEC)
