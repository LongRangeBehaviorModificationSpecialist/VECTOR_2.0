#!/usr/bin/env python3

"""
utils.py

File containing various functions used throughout the application.
"""
import clock
import settings
from datetime import datetime
import filetype
from functools import wraps
from inspect import iscoroutinefunction
import json
from nicegui import ui
import mimetypes
import re
from models import (
    case_generation,
    check_case_info,
    get_session,
    has_active_case,
    record_audit,
    scrub_deleted_data,
    Agents,
    AuditLog,
    Cases,
    Evidence,
    Rooms,
    Persons,
    Notes,
    UploadedFiles,
)
from pathlib import Path
from program.inc.agent_role import AGENT_ROLE_LIST
from program.inc.agency_list import AGENCY_LIST
from program.inc.jurisdictions import JURISDICTIONS
from sqlalchemy import exists, func, inspect
from typing import Callable, Optional


WARN_TIMEOUT = 6000
CONFIRM_TIMEOUT = 3500
ZERO_TIMEOUT = 0

AGENTS_JSON_PATH = Path(__file__).parent / "parts/agents.json"


# Types with no magic number, so only the extension can identify them.
_EXTENSION_ONLY = {
    "text/plain",
    "text/rtf",
    "application/rtf",
    "image/svg+xml",
}

# Allowed MIME types for images, videos, and documents
ALLOWED_MIME_TYPES = {
    # Images
    "image/jpeg",
    "image/png",
    "image/gif",
    "image/bmp",
    "image/webp",
    "image/svg+xml",
    "image/tiff",
    # iPhones and iPads save photographs as HEIC. A browser uploading one
    # from the camera usually converts it to JPEG; one copied from a
    # phone or a Mac arrives as it is, and was refused.
    "image/heic",
    "image/heif",
    # Videos
    "video/mp4",
    "video/quicktime",
    "video/x-msvideo",
    "video/x-ms-wmv",
    "video/webm",
    "video/mpeg",
    "video/x-flv",
    "video/3gpp",
    # Documents
    "application/pdf",
    "application/msword",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-powerpoint",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "text/plain",
    "text/rtf",
    "application/rtf",
    # Archives / Containers
    "application/zip",
    "application/x-zip-compressed",
    "application/x-7z-compressed",
    "application/x-tar",
    "application/gzip",
    "application/x-gzip",
    "application/vnd.rar",
    # What derive_mime_type() calls a RAR file, from its content.
    "application/x-rar-compressed",
    "application/x-bzip2",
    "application/x-xz",
}

# Ensure uncommon archive types are recognized
mimetypes.add_type("application/x-7z-compressed", ".7z")
mimetypes.add_type("application/x-tar", ".tar")
mimetypes.add_type("application/gzip", ".gz")
mimetypes.add_type("application/gzip", ".tgz")
mimetypes.add_type("application/vnd.rar", ".rar")
mimetypes.add_type("application/x-bzip2", ".bz2")
mimetypes.add_type("application/x-xz", ".xz")
mimetypes.add_type("image/heic", ".heic")
mimetypes.add_type("image/heif", ".heif")


def derive_mime_type(file_name: str, data: bytes) -> str:
    """MIME type from the file's content, never from the browser."""
    kind = filetype.guess(data[:8192])
    if kind:
        return kind.mime
    guessed, _ = mimetypes.guess_type(file_name)
    if guessed in _EXTENSION_ONLY:
        return guessed
    return "application/octet-stream"  # not in the allowlist, so rejected


def get_current_timestamp(format: str = "") -> str:
    """The time now on this machine's clock, with its offset from UTC.

    Both forms used to be UTC, so a note written at 08:45 at the scene read
    12:45. `format` is still accepted from older callers; every stamp now
    has the one form, "09-15-2026 08:45:12 UTC-04:00".
    """
    return clock.stamp()


def get_print_date_time() -> str:
    """When a report is printed, in the date format the rest of it uses."""
    moment = clock.now()
    return f"{moment.strftime('%m-%d-%Y %H:%M')} {clock.zone_label(moment)}"


def required_input(label: str, **kwargs):
    """Creates a ui.input with a red asterisk in the label."""
    req_input = ui.input(**kwargs)
    req_input.props("label-slot")
    req_input.add_slot(
        "label",
        f'{label}<span style="color:#ef4444;"> *</span>'
    )
    return req_input


def required_select(label: str, options: list, **kwargs):
    """Creates a ui.select with a red asterisk in the label."""
    req_select = ui.select(options=options, **kwargs)
    req_select.props("label-slot")
    req_select.add_slot(
        "label",
        f'{label}<span style="color:#ef4444;"> *</span>'
    )
    return req_select


def required_textarea(label: str, **kwargs):
    """Creates a ui.textarea with a red asterisk in the label."""
    req_textarea = ui.textarea(**kwargs)
    req_textarea.props("label-slot")
    req_textarea.add_slot(
        "label",
        f'{label}<span style="color:#ef4444;"> *</span>'
    )
    return req_textarea


def like_pattern(text: str) -> str:
    """A LIKE pattern matching text anywhere, with % and _ taken literally.

    Use with ilike(pattern, escape="\\\\"). Without the escaping, a search
    for "100%" matched every row.
    """
    escaped = (
        text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    )
    return f"%{escaped}%"


def get_case_info() -> dict | None:
    """Returns the single active case info (or None if no case exists).

    The first case by row, as check_case_info() reads it: VECTOR holds one
    case, and every reader of it has to agree which.
    """
    with get_session() as session:
        case = session.query(Cases).order_by(Cases.Z_PK).first()

        if not case:
            return None

        return {
            "CASENUMBER": case.CASENUMBER or "",
            "LOCATION": case.LOCATION or "",
            "JURISDICTION": case.JURISDICTION or "",
            "CASEDATETIMEBEGIN": (
                str(case.CASEDATETIMEBEGIN)
                if case.CASEDATETIMEBEGIN else ""
            ),
            "CASEDATETIMEEND": (
                str(case.CASEDATETIMEEND)
                if case.CASEDATETIMEEND else ""
            ),
        }


def load_jurisdiction_options() -> list[str]:
    """Reads values from the JURISDICTIONS list.

    Handles both plain-string and (value, label) tuple formats.

    Returns:
        jurisdiction choices from JURISDICTIONS.
    """
    if not JURISDICTIONS:
        return []
    if isinstance(JURISDICTIONS[0], tuple):
        return [j[1] for j in JURISDICTIONS]
    return list(JURISDICTIONS)


def _read_roster() -> list[dict] | None:
    """The agents in agents.json, or None when it cannot be read as a
    list of them: damaged, or not a roster at all."""
    try:
        with open(AGENTS_JSON_PATH, "r", encoding="utf-8") as f:
            stored = json.load(f)
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        # ValueError covers both text that is not JSON and bytes that are
        # not text; the second stopped the Agents page opening.
        return None
    if isinstance(stored, dict) and stored:
        stored = [stored]
    if not isinstance(stored, list) or not all(
        isinstance(agent, dict) for agent in stored
    ):
        return None
    return stored


def load_agents_from_json() -> list[dict]:
    """Loads the agents list from agents.json; [] when it cannot be read."""
    return _read_roster() or []


def save_agent_to_json(agents: list) -> None:
    """Saves the agents list to agents.json with proper formatting.

    Written beside it and then put in its place, so a power cut leaves the
    old roster rather than half of the new one. One that cannot be read is
    set aside first, not written over.
    """
    if AGENTS_JSON_PATH.exists() and _read_roster() is None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        AGENTS_JSON_PATH.replace(
            AGENTS_JSON_PATH.with_name(
                f"{AGENTS_JSON_PATH.name}.damaged-{stamp}"
            )
        )
    nearly = AGENTS_JSON_PATH.with_name(f"{AGENTS_JSON_PATH.name}.writing")
    with open(nearly, "w", encoding="utf-8") as file:
        json.dump(
            agents,
            file,
            indent=4,
            ensure_ascii=False)
    nearly.replace(AGENTS_JSON_PATH)


def get_agent_dict() -> list[dict]:
    """Loads agent data from agents.json file.

    Returns:
        rows as dicts for auto-population.
    """
    return [
        {
            "AGENTNAME": str(a.get("AGENTNAME") or ""),
            "AGENTPARENTAGENCY": a.get("AGENTPARENTAGENCY", "") or "",
            "AGENTPHONE": a.get("AGENTPHONE", "") or "",
            "AGENTEMAIL": a.get("AGENTEMAIL", "") or "",
        }
        for a in load_agents_from_json()
    ]


def load_agent_names_for_page() -> list[str]:
    """Returns sorted list of unique names from agents.json."""
    all_agents = get_agent_dict()
    seen = set()
    unique_names = []
    for a in all_agents:
        if a["AGENTNAME"] and a["AGENTNAME"] not in seen:
            seen.add(a["AGENTNAME"])
            unique_names.append(a["AGENTNAME"])
    return sorted(unique_names)


def load_role_options() -> list[str]:
    """Flattens AGENT_ROLE_LIST for NiceGUI select components."""
    if AGENT_ROLE_LIST:
        return (
            [
                role[1]
                if isinstance(role, tuple)
                else role for role in AGENT_ROLE_LIST
            ]
        )
    return []


def load_agency_options() -> list[str]:
    """Returns AGENCY_LIST for the agency select component."""
    if AGENCY_LIST:
        if isinstance(AGENCY_LIST[0], tuple):
            return [a[1] for a in AGENCY_LIST]
        return list(AGENCY_LIST)
    return []


def is_duplicate_agent_in_json(
        AGENTNAME: str,
        AGENTPHONE: str,
        AGENTEMAIL: str = ""
) -> bool:
    """Checks if an agent with the same name, phone, or email already
    exists in agents.json.

    Returns:
        True if duplicate found, False otherwise.
    """

    def digits_only(value: str) -> str:
        return "".join(ch for ch in (value or "") if ch.isdigit())

    agents = load_agents_from_json()

    name_lower = (AGENTNAME or "").strip().lower()
    phone_clean = digits_only(AGENTPHONE)
    email_lower = (AGENTEMAIL or "").strip().lower()

    # The loop variable used to be named AGENTNAME as well, shadowing the
    # argument. It happened to work because name_lower is computed first,
    # but any later use of the parameter inside the loop read a dict.
    for existing in agents:
        if (existing.get("AGENTNAME") or "").strip().lower() == name_lower:
            return True

        existing_phone = digits_only(existing.get("AGENTPHONE"))
        if existing_phone and phone_clean and existing_phone == phone_clean:
            return True

        existing_email = (existing.get("AGENTEMAIL") or "").strip().lower()
        if email_lower and existing_email and existing_email == email_lower:
            return True

    return False


def _case_is_open() -> bool:
    """True when a case is open; otherwise says so and returns False."""
    if has_active_case():
        return True

    ui.notify(
        "No active case!  Start a case before proceeding.",
        type="warning",
        timeout=WARN_TIMEOUT,
        position="center",
        close_button="OK",
    )

    return False


def require_active_case(func):
    """Stops an add, edit or delete when no case has been opened.

    Agents, rooms, evidence and the rest belong to a case, and every
    report is headed by one. An async handler -- the file upload -- stays
    async, so NiceGUI still awaits it.
    """
    if iscoroutinefunction(func):
        @wraps(func)
        async def async_guarded(*args, **kwargs):
            if not _case_is_open():
                return None
            return await func(*args, **kwargs)

        return async_guarded

    @wraps(func)
    def guarded(*args, **kwargs):
        if not _case_is_open():
            return None
        return func(*args, **kwargs)

    return guarded


CASE_CHANGED = (
    "The case on this computer changed after this page was opened, so "
    "this was not done. Reload the page to work in the case that is open "
    "now. Anything typed here is still on screen to copy."
)


def _still_the_same_case(opened_on: str) -> bool:
    """True while the case is the one a page was opened on; otherwise
    says so and returns False."""
    if case_generation() == opened_on:
        return True

    ui.notify(
        CASE_CHANGED,
        type="warning",
        multi_line=True,
        classes="multi-line-notification",
        timeout=ZERO_TIMEOUT,
        position="center",
        close_button="OK",
    )

    return False


def require_same_case(opened_on: str):
    """Stops a page's add, edit, delete or upload once Start New Case, an
    import or the demo case has put a different case on this computer.

    opened_on is models.case_generation() as the page was drawn. Without
    this a page left open on a tablet wrote into whatever case was open
    when its button was pressed.
    """
    def decorate(func):
        if iscoroutinefunction(func):
            @wraps(func)
            async def async_guarded(*args, **kwargs):
                if not _still_the_same_case(opened_on):
                    return None
                return await func(*args, **kwargs)

            return async_guarded

        @wraps(func)
        def guarded(*args, **kwargs):
            if not _still_the_same_case(opened_on):
                return None
            return func(*args, **kwargs)

        return guarded

    return decorate


def case_still_open_and_same(opened_on: str) -> bool:
    """For an action that waited part-way through, for an upload to
    arrive say: True while a case is open and it is still the one the
    page was opened on; otherwise says which and returns False."""
    return _case_is_open() and _still_the_same_case(opened_on)


# ----- Confirmation windows -----
# A window that warns about one case -- Start New Case, Delete All Data,
# an import, the demo case -- can stand open while another device
# replaces that case or starts one. Confirming it then erased, or
# replaced, a case nobody was warned about. Each window notes which case
# it warned about when it opens, and acts only if that is still the case
# when its button is pressed: the case generation, which moves whenever
# the case is replaced even under a number typed the same, and the open
# case's number, since saving a first case moves no generation.
def case_token() -> tuple:
    """Which case a confirmation window is about."""
    return case_generation(), (get_case_info() or {}).get("CASENUMBER")


def case_changed_since(opened_on: tuple, nothing_done: str) -> bool:
    """True, having said so, when the case is no longer the one a
    confirmation window warned about. nothing_done finishes "so ...",
    as in "nothing was deleted"."""
    if case_token() == opened_on:
        return False

    ui.notify(
        "The case on this computer changed while this was open, so "
        f"{nothing_done}. Open it again to see what it would affect now.",
        type="warning",
        multi_line=True,
        classes="multi-line-notification",
        timeout=ZERO_TIMEOUT,
        position="center",
        close_button="OK",
    )
    return True


def case_changed_banner(opened_on: str) -> Callable[[], None]:
    """A line across the top of a page, shown once the case it was opened
    on has been replaced. Returns what shows or hides it, for the page's
    live refresh to call."""
    with ui.row().classes(
        "w-full max-w-3xl mx-auto items-center gap-3 p-3 my-2 rounded "
        "border border-[#F5B027]"
    ) as banner:
        ui.icon("sync_problem", color="warning").classes("text-2xl")
        ui.label(
            "The case on this computer has changed since this page was "
            "opened. Reload it before entering anything."
        ).classes("text-sm text-[#F5B027] grow")
        ui.button(
            "Reload",
            on_click=ui.navigate.reload,
            color="var(--vsp-blue)",
        ).props("push dense").classes("px-3 hover-border-white")
    banner.set_visibility(False)

    def settle() -> None:
        banner.set_visibility(case_generation() != opened_on)

    return settle


@require_active_case
def confirm_delete_all(action: str, callback):
    """Shows a confirmation dialog before executing a destructive action."""
    with ui.dialog() as dialog, ui.card().classes("max-w-sm p-6"):

        ui.label("Warning!").classes("text-lg font-bold mb-2 text-[#1C69A8]")

        ui.label(
            f"This will permanently delete ALL {action} from the database. "
            "This action cannot be undone."
        ).classes("mb-4 text-base text-[var(--vsp-gray)]")

        with ui.row().classes("w-full justify-end gap-2"):
            ui.button(
                "Cancel",
                on_click=dialog.close
            ).props("flat").classes("p-3 hover-border-blue")

            def on_confirm():
                callback()
                dialog.close()

            ui.button(
                "Delete All",
                on_click=on_confirm,
                color="#ef4444",
            ).props("push").classes("p-3 hover-border-white")

    dialog.open()


# ----- Order -----
# Item numbers and room labels are stored as text, and sorted as text the
# return copy listed items 1, 10, 11, 12, 2 -- and room AA came between A
# and B.
def natural_key(value) -> tuple:
    """Sorts text the way a person reads the numbers in it.

    2 comes before 10, and a hand-entered 12A straight after 12.
    """
    parts = re.split(r"(\d+)", str(value or "").strip().lower())
    return tuple(
        (0, int(part)) if part.isdigit() else (1, part)
        for part in parts
        if part
    )


evidence_number_key = natural_key


def room_label_key(label) -> tuple:
    """Orders room labels A to Z, then AA, AB -- as they are handed out."""
    text = str(label or "").strip().upper()
    if text.isalpha():
        return (0, len(text), text)
    return (1, natural_key(text))


def room_display(label, description) -> str:
    """A room as the evidence form shows it, and as evidence records it."""
    return f"Room {label} ({description})"


_ROOM_DISPLAY = re.compile(r"^Room (\S+) \(")


def room_display_key(display) -> tuple:
    """Orders "Room A (Hall)" style names by their room label."""
    match = _ROOM_DISPLAY.match(str(display or ""))
    if match:
        return room_label_key(match.group(1))
    return (2, natural_key(display))


def load_room_labels() -> list[str]:
    """Returns every room as the evidence form shows it, in label order."""
    with get_session() as session:
        rows = session.query(Rooms.ROOMLABEL, Rooms.ROOMDESC).all()
    rows.sort(key=lambda row: room_label_key(row[0]))
    return [room_display(row[0], row[1]) for row in rows]


def get_next_evid_num() -> str:
    """Gets the highest evidence number in use and increments it.

    EVIDNUM is a text column, so it must be compared numerically rather
    than by sort order: sorted as text, "9" comes after "10", which made
    this hand back a number already in use as soon as a case reached ten
    items. EVIDNUM is unique, so the save then failed with nothing to
    explain why.

    Values that are not plain integers -- a hand-entered "12A", say --
    are skipped rather than resetting the count.

    Returns:
        "1" if no numeric evidence numbers exist yet.
    """
    with get_session() as session:
        raw_numbers = [
            row[0] for row in session.query(Evidence.EVIDNUM).all()
        ]

    highest = 0
    for value in raw_numbers:
        try:
            highest = max(highest, int(str(value).strip()))
        except (TypeError, ValueError):
            continue

    return str(highest + 1)


def load_agent_names() -> list[str]:
    """Returns a list of all agent names from the Agents table."""
    with get_session() as session:
        rows = (
            session.query(Agents.AGENTNAME)
            .order_by(Agents.AGENTNAME)
            .all()
        )
        return [r[0] for r in rows]


def label_for_position(position: int) -> str:
    """Converts a 1-based position into a spreadsheet-style label.

    1 -> "A", 26 -> "Z", 27 -> "AA". Incrementing the last label's
    character code instead produced "[" after "Z", and raised TypeError
    on any label that had been edited to more than one character.
    """
    label = ""
    while position > 0:
        position, remainder = divmod(position - 1, 26)
        label = chr(ord("A") + remainder) + label
    return label


def get_next_room_ltr() -> str:
    """Suggests the next unused room label.

    Returns:
        "A" if no rooms exist yet.
    """
    with get_session() as session:
        used = {
            (row[0] or "").strip().upper()
            for row in session.query(Rooms.ROOMLABEL).all()
        }

    position = 1
    while label_for_position(position) in used:
        position += 1
    return label_for_position(position)


def get_mime_type(file_name: str, browser_type: str) -> str:
    """Determines MIME type using browser hint, then mimetypes fallback."""
    if browser_type and browser_type != "application/octet-stream":
        return browser_type
    guessed, _ = mimetypes.guess_type(file_name)
    return guessed or "application/octet-stream"


def is_allowed_file(mime_type: str) -> bool:
    """Checks if the MIME type is in the allowed set."""
    return mime_type in ALLOWED_MIME_TYPES


# An extension at the end of a number: "x12", "ext. 12", "extension 12".
_PHONE_EXTENSION = re.compile(r"\s*(?:x|ext\.?|extension)\s*(\d+)\s*$", re.IGNORECASE)


def format_phone(text: str) -> str:
    """A phone number as it is saved.

    A US number -- ten digits, or eleven starting with 1 -- is written
    the one way, (703) 555-1234, with any extension kept after it as
    x12. Anything else -- a foreign number, a four-digit internal line,
    a number with letters in it -- is kept exactly as typed. A mask on
    the field used to force ten digits, which refused extensions and
    foreign numbers and showed a number saved earlier, 555-0101, as
    "(555) 010-1".
    """
    text = (text or "").strip()
    match = _PHONE_EXTENSION.search(text)
    number, extension = (
        (text[:match.start()], match.group(1)) if match else (text, "")
    )
    if not number or re.search(r"[^\d\s().+\-]", number):
        return text
    digits = re.sub(r"\D", "", number)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) != 10:
        return text
    formatted = f"({digits[:3]}) {digits[3:6]}-{digits[6:]}"
    return f"{formatted} x{extension}" if extension else formatted


def format_file_size(size_bytes: int) -> str:
    """Formats file size into human-readable format."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    elif size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} MB"
    else:
        return f"{size_bytes / (1024 * 1024 * 1024):.1f} GB"


def delete_all_data() -> None:
    """Deletes every row of case data from app_data.db.

    This is the single wipe path -- both "Delete All Data" and "Make New
    Case File" go through it, so the table list cannot drift between
    them and leave attachments behind.

    Raises on failure rather than reporting it here, so the caller can
    decide what the user sees. The session context manager rolls back,
    so a failure leaves the case intact.

    The audit trail is deliberately NOT cleared -- it is append-only,
    and a wipe is exactly the event it exists to record.
    """
    with get_session() as session:
        clear_case(session)

    # The rows are gone either way; this is about what they leave in the
    # file. A clean-up that cannot finish is logged and done at next start.
    scrub_deleted_data()


def clear_case(session) -> int:
    """Deletes every row of case data inside the caller's transaction,
    and records the wipe there. Returns the id of that audit entry: where
    the case before it ends and the one after it begins.

    For anything that wipes the case and puts something in its place --
    the demo case -- so the two are committed together: a wipe committed
    first, and a replacement that then failed, left no case at all.
    """
    tables = [
        (Cases, "CASES"),
        (Agents, "AGENTS"),
        (Rooms, "ROOMS"),
        (Evidence, "EVIDENCE"),
        (Persons, "PERSONS"),
        (Notes, "NOTES"),
        (UploadedFiles, "FILES"),
    ]

    # query().delete() is a bulk statement and does not raise ORM events,
    # so the flush listener never sees these. Count first, then record the
    # wipe explicitly.
    counts = {name: session.query(model).count() for model, name in tables}

    for model, _name in tables:
        session.query(model).delete()

    record_audit(
        session,
        action="DELETE_ALL",
        table_name="(all case tables)",
        summary=f"{sum(counts.values())} rows deleted",
        before=counts,
    )
    session.flush()
    return session.query(func.max(AuditLog.id)).scalar()


def set_network_access(allowed: bool, actor: str = "") -> None:
    """Turns network access on or off, and records who did it.

    The address a server listens on is fixed when the socket opens, so
    this takes effect at the next start; the page offering it says so.
    """
    was = settings.network_access()
    settings.set_network_access(allowed)

    state = "on" if allowed else "off"
    with get_session() as session:
        record_audit(
            session,
            action="SETTING_CHANGED",
            table_name="(settings)",
            summary=(
                f"network access turned {state}; "
                "takes effect at the next start"
            ),
            before={"network_access": was},
            after={"network_access": bool(allowed)},
            actor=actor or None,
        )


def set_report_print_date(on: bool, actor: str = "") -> None:
    """Turns the "Report Printed Date" line on reports on or off, and
    records who did it.
    """
    was = settings.report_print_date()
    settings.set_report_print_date(on)

    with get_session() as session:
        record_audit(
            session,
            action="SETTING_CHANGED",
            table_name="(settings)",
            summary=(
                "report printed date turned "
                f"{'on' if on else 'off'}"
            ),
            before={"report_print_date": was},
            after={"report_print_date": bool(on)},
            actor=actor or None,
        )


def set_redact_agent_report(on: bool, actor: str = "") -> None:
    """Turns redaction of agent phone numbers and emails on the Agent List
    report on or off, and records who did it.
    """
    was = settings.redact_agent_report()
    settings.set_redact_agent_report(on)

    with get_session() as session:
        record_audit(
            session,
            action="SETTING_CHANGED",
            table_name="(settings)",
            summary=(
                "Agent Report contact redaction turned "
                f"{'on' if on else 'off'}"
            ),
            before={"redact_agent_report": was},
            after={"redact_agent_report": bool(on)},
            actor=actor or None,
        )


def set_print_all(copies: dict, actor: str = "") -> None:
    """Changes what Print All on the Reports page prints, and records who
    did it."""
    was = settings.print_all_copies()
    settings.set_print_all_copies(copies)
    now = settings.print_all_copies()
    changed = {name: now[name] for name in now if now[name] != was.get(name)}
    if not changed:
        return

    with get_session() as session:
        record_audit(
            session,
            action="SETTING_CHANGED",
            table_name="(settings)",
            summary="what Print All prints: " + ", ".join(
                f"{name} {count} cop{'y' if count == 1 else 'ies'}"
                for name, count in changed.items()
            ),
            before={"print_all": {name: was.get(name) for name in changed}},
            after={"print_all": changed},
            actor=actor or None,
        )


def value_in_use(session, model, column_name, value, exclude_pk=None) -> bool:
    """Return True if `value` already exists in `model.column_name`.

    Args:
        model:       the mapped class, e.g. Agents
        column_name: name of the attribute to check, e.g. "agent_name"
        value:       the proposed value
        exclude_pk:  primary key of the row being updated (None on insert)

    Returns:
        [bool] True if the value exists in the database, else returns False
    """
    column = getattr(model, column_name)  # raises AttributeError if misspelled

    q = exists().where(column == value)

    if exclude_pk is not None:
        # Find the model's primary key column automatically
        pk_column = inspect(model).primary_key[0]
        q = q.where(pk_column != exclude_pk)

    return session.query(q).scalar()


# ----- Real dates -----
# The input masks only put digits in the right places, so a half-typed or
# impossible date -- 19-45-2026 25:99 -- was saved and printed as typed.
CASE_TIME_FORMAT = "%m-%d-%Y %H:%M"
DATE_FORMAT = "%m-%d-%Y"


def parse_entered_date(value, fmt: str) -> Optional[datetime]:
    """The date typed into a masked field, or None if it is not a real one."""
    try:
        parsed = datetime.strptime((value or "").strip(), fmt)
    except ValueError:
        return None
    # A year before 1900 is a slip of the finger, not a date anyone means.
    return parsed if parsed.year >= 1900 else None


def _refuse(message: str) -> bool:
    ui.notify(
        message,
        type="warning",
        timeout=WARN_TIMEOUT,
        position="center",
        close_button="OK",
    )
    return True


def validate_case_entry(
        stage: str,
        CASENUMBER: str,
        LOCATION: str,
        JURISDICTION: str,
        CASEDATETIMEBEGIN: str,
        row: Optional[dict] = None,
        CASEDATETIMEEND: str = "",
) -> bool:

    # One case per database. Every report reads the first case, so a
    # second would be recorded but never printed. Starting a different
    # case goes through Start New Case, which clears this one first.
    if stage == "initial":
        open_case = check_case_info()
        if open_case:
            ui.notify(
                f"Case {open_case['CASENUMBER']} is already open. To start "
                "a different case, use Start New Case on the home page — "
                "it clears the current case after a warning.",
                type="warning",
                timeout=WARN_TIMEOUT,
                position="center",
                close_button="OK",
            )
            return True

    number = (CASENUMBER or "").strip()
    location = (LOCATION or "").strip()
    jurisdiction = (JURISDICTION or "").strip()
    begin = (CASEDATETIMEBEGIN or "").strip()

    for field_label, value in [
        ("Case Number", number),
        ("Location", location),
        ("Jurisdiction", jurisdiction),
        ("Date/Time Started", begin),
    ]:
        if not value:
            ui.notify(
                f"The '{field_label}' field is required.",
                type="warning",
                timeout=WARN_TIMEOUT,
                position="center",
                close_button="OK",
            )
            return True

    started = parse_entered_date(begin, CASE_TIME_FORMAT)
    if started is None:
        return _refuse(
            "'Date/Time Started' is not a real date and time. Enter it as "
            "MM-DD-YYYY HH:MM, for example '09-15-2026 07:30'."
        )

    end = (CASEDATETIMEEND or "").strip()
    if end:
        ended = parse_entered_date(end, CASE_TIME_FORMAT)
        if ended is None:
            return _refuse(
                "'Date/Time Ended' is not a real date and time. Enter it as "
                "MM-DD-YYYY HH:MM, or leave it blank."
            )
        if ended < started:
            return _refuse(
                "'Date/Time Ended' is earlier than 'Date/Time Started'."
            )

    exclude_pk = (
        row["Z_PK"] if (stage == "update" and row is not None) else None
    )

    with get_session() as session:
        if value_in_use(session,
                        Cases,
                        "CASENUMBER",
                        number,
                        exclude_pk=exclude_pk,
        ):
            ui.notify(
                f"Case '{number}' already exists. Please use a unique case "
                "number.",
                type="warning",
                timeout=WARN_TIMEOUT,
                position="center",
                close_button="OK",
            )
            return True

    return False


def validate_agent_entry(
        stage: str,
        AGENTNAME: str = "",
        AGENTPARENTAGENCY: str ="",
        AGENTPRIMARYROLE: str ="",
        AGENTROLESECONDARY: str = "",
        row: Optional[dict] = None,
) -> bool:

    name = (AGENTNAME or "").strip()
    agency = (AGENTPARENTAGENCY or "").strip()
    primary = (AGENTPRIMARYROLE or "").strip()
    secondary = (AGENTROLESECONDARY or "").strip()

    for field_label, value in [
        ("Agent Name", name),
        ("Agency", agency),
        ("Agent Role", primary),
    ]:
        if not value:
            ui.notify(
                f"The '{field_label}' field is required.",
                type="warning",
                timeout=WARN_TIMEOUT,
                position="center",
                close_button="OK",
            )
            return True

    if primary and primary == secondary:
        ui.notify(
                f"The 'Primary Role' field and the 'Secondary Role' "
                f"field for {name} cannot be the same.",
                type="warning",
                timeout=WARN_TIMEOUT,
                position="center",
                close_button="OK",
            )
        return True

    exclude_pk = (
        row["Z_PK"] if (stage == "update" and row is not None) else None
    )

    with get_session() as session:
        if value_in_use(session,
                        Agents,
                        "AGENTNAME",
                        name,
                        exclude_pk=exclude_pk
        ):
            ui.notify(
                f"'{name}' is already in the case database. Please "
                "check the name and try again.",
                type="warning",
                timeout=WARN_TIMEOUT,
                position="center",
                close_button="OK",
            )
            return True

    return False


def validate_evid_entry(
        stage: str,
        EVIDNUM: str,
        EVIDQTY: str,
        EVIDDESC: str,
        EVIDLOCROOM: str,
        EVIDLOCROOMDETAIL: str,
        EVIDFOUNDBY: str,
        EVIDFOUNDBYWITNESS: str,
        EVIDTRIAGED: str = "",
        EVIDTRIAGEDBY: str = "",
        row: Optional[dict] = None,
) -> bool:

    # Normalise first, then validate. Assigning inside "if" guards left
    # these unbound when a field was empty, so leaving the room dropdown
    # untouched raised UnboundLocalError instead of reporting a missing
    # required field. ui.select hands back None, not "", when untouched.
    item_num = (EVIDNUM or "").strip()
    qty = (EVIDQTY or "").strip()
    desc = (EVIDDESC or "").strip()
    room = (EVIDLOCROOM or "").strip()
    loc_detail = (EVIDLOCROOMDETAIL or "").strip()
    found_by = (EVIDFOUNDBY or "").strip()
    witness = (EVIDFOUNDBYWITNESS or "").strip()
    triaged = (EVIDTRIAGED or "").strip()
    triaged_by = (EVIDTRIAGEDBY or "").strip()

    for field_label, value in [
        ("Evidence Item Number", item_num),
        ("Quantity", qty),
        ("Evidence Description", desc),
        ("Room Located", room),
        ("Where Located", loc_detail),
        ("Found By", found_by),
        ("Witnessed By", witness)
    ]:
        if not value:
            ui.notify(
                f"The '{field_label}' field is required.",
                type="warning",
                timeout=WARN_TIMEOUT,
                position="center",
                close_button="OK",
            )
            return True

    if found_by == witness:
        ui.notify(
            "The same agent cannot be listed in the 'Found By' and the "
            "'Witnessed By' fields.",
            type="warning",
            timeout=WARN_TIMEOUT,
            position="center",
            close_button="OK",
        )
        return True

    if triaged == "Yes" and not triaged_by:
        ui.notify(
            "The 'Triaged By' field is required if the 'Item Triaged?' "
            "field is set to 'Yes'.",
            type="warning",
            timeout=WARN_TIMEOUT,
            position="center",
            close_button="OK",
        )
        return True

    exclude_pk = (
        row["Z_PK"] if (stage == "update" and row is not None) else None
    )

    with get_session() as session:
        if value_in_use(session,
                        Evidence,
                        "EVIDNUM",
                        item_num,
                        exclude_pk=exclude_pk
        ):
            ui.notify(
                f"Evidence Item Number '{item_num}' is already in use.",
                type="warning",
                timeout=WARN_TIMEOUT,
                position="center",
                close_button="OK",
            )
            return True

    return False


def validate_room_entry(
        stage: str,
        ROOMLABEL: str = "",
        ROOMDESC: str = "",
        ROOMFIRSTAGENT: str = "",
        ROOMSECONDAGENT: str = "",
        row: Optional[dict] = None,
) -> bool:
    """Return True if the entry is INVALID (i.e., submission should abort).

    Rules:
        - Room Label and Room Description: always required
        - Agents: both or neither, when the room is added and when edited
        - The same agent may not occupy both agent fields
        - Room label must be unique (excluding the row being updated)
    """

    label = (ROOMLABEL or "").strip()
    desc = (ROOMDESC or "").strip()
    first = (ROOMFIRSTAGENT or "").strip()
    second = (ROOMSECONDAGENT or "").strip()

    for field_label, value in [
        ("Room Label", label),
        ("Room Description", desc)
    ]:
        if not value:
            ui.notify(
                f"The '{field_label}' field is required.",
                type="warning",
                timeout=WARN_TIMEOUT,
                position="center",
                close_button="OK",
            )
            return True

    # Both agents or neither, whether the room is new or being edited. A
    # room can be recorded before anyone is assigned to it, and demanding
    # both agents on an edit meant a room saved without them could not have
    # so much as its description corrected.
    if bool(first) != bool(second):
        ui.notify(
            "Agents must be entered as a pair -- fill both 'First Agent "
            "Name' and 'Second Agent Name' or leave both blank.",
            type="warning",
            timeout=WARN_TIMEOUT,
            position="center",
            close_button="OK",
        )
        return True

    # ----- Same agent checks -----
    if first and first == second:
        ui.notify(
            "The same agent cannot be listed in both the 'First Agent Name' "
            "and 'Second Agent Name' fields.",
            type="warning",
            timeout=WARN_TIMEOUT,
            position="center",
            close_button="OK",
        )
        return True

    exclude_pk = (
        row["Z_PK"] if (stage == "update" and row is not None) else None
    )

    with get_session() as session:
        if value_in_use(session,
                        Rooms,
                        "ROOMLABEL",
                        label,
                        exclude_pk=exclude_pk
        ):
            ui.notify(
                "That label is currently assigned to another room.",
                type="warning",
                timeout=WARN_TIMEOUT,
                position="center",
                close_button="OK",
            )
            return True

    return False


def validate_person_data(
        stage: str,
        PERSONNAME: str = "",
        PERSONNOTE: str = "",
        row: Optional[dict] = None,
        PERSONDOB: str = "",
) -> bool:

    suspect = (PERSONNAME or "").strip()
    note = (PERSONNOTE or "").strip()

    for field_label, value in [
        ("Name", suspect),
        ("Note", note)
    ]:
        if not value:
            ui.notify(
                f"The '{field_label}' field is required.",
                type="warning",
                timeout=WARN_TIMEOUT,
                position="center",
                close_button="OK",
            )
            return True

    dob = (PERSONDOB or "").strip()
    if dob:
        born = parse_entered_date(dob, DATE_FORMAT)
        if born is None or born > datetime.now():
            return _refuse(
                "'DOB' is not a real date of birth. Enter it as MM-DD-YYYY, "
                "or leave it blank."
            )

    exclude_pk = (
            row["Z_PK"] if (stage == "update" and row is not None) else None
        )

    with get_session() as session:
        if value_in_use(session,
                        Persons,
                        "PERSONNAME",
                        suspect,
                        exclude_pk=exclude_pk,
        ):
            ui.notify(
                f"'{suspect}' is already in the database. Person names "
                "must be unique.",
                type="warning",
                timeout=WARN_TIMEOUT,
                position="center",
                close_button="OK",
            )
            return True

    return False


def validate_note_data(
        NOTEAUTHOR: str,
        NOTETEXT: str,
) -> bool:

    author = (NOTEAUTHOR or "").strip()
    text = (NOTETEXT or "").strip()

    for field_label, value in [
        ("Agent Name", author),
        ("Note Text", text)
    ]:
        if not value:
            ui.notify(
                f"The '{field_label}' field is required.",
                type="warning",
                timeout=WARN_TIMEOUT,
                position="center",
                close_button="OK",
            )
            return True

    return False
