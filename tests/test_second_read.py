"""
test_second_read.py

What a second read of every page turned up, 30 November: an import that
re-dated the attachments, an out-of-date Admin Panel acting on another
account, names left behind by a rename, dropdowns and reports that did not
follow other devices, a lock that parallel sign-ins walked past, and the
smaller ones with them.
"""

import asyncio
import csv
import inspect
import io
import json
import tempfile
import zipfile
from datetime import datetime
from types import SimpleNamespace

import pytest
from nicegui.client import Client
from nicegui.page import page

import home_page
import idle
import import_export
import models
import utils
from models import (
    Agents,
    AuditLog,
    Cases,
    Evidence,
    Notes,
    Rooms,
    UploadedFiles,
    Users,
    get_session,
    get_users_session,
    record_audit,
)
from parts import (
    admin_users,
    agents_page,
    case_transfer,
    crud_dialogs,
    evidence_page,
    reports_page,
    rooms_page,
)
from parts.case_summary import scene_checks
from parts.crud_widgets import _make_widget


@pytest.fixture
def out_dir(tmp_path, monkeypatch):
    temp_root = tmp_path / "temp"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp_root))
    destination = tmp_path / "exports"
    destination.mkdir()
    return destination


@pytest.fixture(autouse=True)
def said(monkeypatch):
    messages = []
    monkeypatch.setattr(import_export.ui, "notify",
                        lambda message, **kw: messages.append(str(message)))
    return messages


@pytest.fixture
def client():
    with Client(page("")) as drawn:
        yield drawn


def _round_trip(how, out_dir):
    if how == "csv":
        archive = import_export.export_vector_to_csv(destination=out_dir).zip_path
        import_export.import_vector_from_csv(str(archive))
    else:
        exported = import_export.export_vector_to_json(destination=out_dir).zip_path
        import_export.import_vector_from_json(str(exported))


# ----- An import keeps when each attachment was added -----

WHEN = datetime(2026, 9, 10, 8, 5, 30)


@pytest.mark.parametrize("how", ["csv", "json"])
def test_an_import_keeps_the_upload_time_and_the_note(populated, out_dir, how):
    with get_session() as session:
        session.add(UploadedFiles(
            FILENAME="p.jpg", FILESIZE=3, FILEUPLOADEDBY="x", FILEDATA=b"abc",
            FILEUPLOADDATE=WHEN, FILENOTE="front door"))
    _round_trip(how, out_dir)
    with get_session() as session:
        file = session.query(UploadedFiles).one()
        assert (file.FILEUPLOADDATE, file.FILENOTE) == (WHEN, "front door")


@pytest.mark.parametrize("details, expected", [
    ({"FILEUPLOADDATE": "2026-09-10T08:05:30"}, WHEN),
    ({"FILEUPLOADDATE": "2026-09-10T04:05:30-04:00"}, WHEN),
    ({"FILEHASHEDDATETIME": "2026-09-10T08:05:30Z"}, WHEN),
    ({"FILEHASHEDDATETIME": "09-10-2026 04:05:30 -0400"}, WHEN),
    ({"FILEUPLOADDATE": "nonsense", "FILEHASHEDDATETIME": "2026-09-10T08:05:30Z"}, WHEN),
])
def test_an_older_export_is_dated_by_its_fingerprint(details, expected):
    assert import_export.upload_moment(details) == expected


def test_with_neither_the_time_is_blank_not_the_time_of_the_import(populated, out_dir):
    with get_session() as session:
        session.add(UploadedFiles(FILENAME="p.jpg", FILESIZE=3, FILEUPLOADEDBY="x",
                                  FILEDATA=b"abc"))
    exported = import_export.export_vector_to_json(destination=out_dir).zip_path
    payload = json.loads(exported.read_text(encoding="utf-8"))
    del payload["files"]["records"][0]["FILEUPLOADDATE"]
    exported.write_text(json.dumps(payload), encoding="utf-8")
    import_export.import_vector_from_json(str(exported))
    with get_session() as session:
        assert session.query(UploadedFiles).one().FILEUPLOADDATE is None
        created = session.query(AuditLog).filter_by(
            action="CREATE", table_name="FILES").order_by(AuditLog.id.desc()).first()
        assert json.loads(created.after)["FILEUPLOADDATE"] is None
        assert reports_page.files_report_rows(session)[0]["FILEUPLOADDATE"] == ""


# ----- The Admin Panel acts on the account it showed -----

def test_a_number_handed_out_again_is_not_the_account_that_was_shown():
    with get_users_session() as session:
        session.query(Users).delete()
        session.add(Users(USERNAME="shown", PASSWORDHASH="x"))
        session.flush()
        row = {"Z_PK": session.query(Users).one().Z_PK, "USERNAME": "shown"}
        assert admin_users.account_shown(session, row) is not None
    with get_users_session() as session:
        session.delete(session.query(Users).one())
    try:
        with get_users_session() as session:
            session.add(Users(USERNAME="another", PASSWORDHASH="x"))
            session.flush()
            # The number really is used again.
            assert session.query(Users).one().Z_PK == row["Z_PK"]
            assert admin_users.account_shown(session, row) is None
    finally:
        with get_users_session() as session:
            session.query(Users).delete()


def test_reset_and_delete_both_look_the_account_up_that_way():
    source = inspect.getsource(admin_users.users_table)
    assert source.count("account_shown(session, row)") == 2
    assert 'filter_by(Z_PK=row["Z_PK"])' not in source


# ----- The roster -----

@pytest.fixture
def roster(tmp_path, monkeypatch):
    path = tmp_path / "agents.json"
    monkeypatch.setattr(utils, "AGENTS_JSON_PATH", path)
    return path


@pytest.mark.parametrize("content", [b"\xff\xfe\x00bad", b'"text"', b"{}", b"[1]", b"{ not"])
def test_a_damaged_roster_stops_nothing_and_is_kept(roster, content):
    roster.write_bytes(content)
    assert utils.load_agent_names_for_page() == []
    agents_page._remember_agent({"AGENTNAME": "New, Person"})
    assert utils.load_agent_names_for_page() == ["New, Person"]
    kept = list(roster.parent.glob("agents.json.damaged-*"))
    assert [path.read_bytes() for path in kept] == [content]


def test_an_odd_entry_in_the_roster_is_not_a_failed_save(roster):
    roster.write_text('[{"AGENTNAME": 12, "AGENTPHONE": 5}]', encoding="utf-8")
    agents_page._remember_agent({"AGENTNAME": "New, Person"})
    assert utils.load_agent_names_for_page() == ["12"]


def test_a_good_roster_is_added_to_and_nothing_is_left_beside_it(roster):
    agents_page._remember_agent({"AGENTNAME": "One, Agent"})
    agents_page._remember_agent({"AGENTNAME": "Two, Agent"})
    assert utils.load_agent_names_for_page() == ["One, Agent", "Two, Agent"]
    assert [path.name for path in roster.parent.iterdir()] == ["agents.json"]


def test_a_write_that_fails_leaves_the_old_roster(roster, monkeypatch):
    agents_page._remember_agent({"AGENTNAME": "One, Agent"})

    def cut_off(*_args, **_kwargs):
        raise OSError("power cut")

    monkeypatch.setattr(utils.json, "dump", cut_off)
    agents_page._remember_agent({"AGENTNAME": "Two, Agent"})
    assert utils.load_agent_names_for_page() == ["One, Agent"]


def test_an_agency_that_is_not_on_the_list_fills_in(client, monkeypatch):
    monkeypatch.setattr(agents_page, "get_agent_dict", lambda: [{
        "AGENTNAME": "Brand, New", "AGENTPARENTAGENCY": "Test County Police",
        "AGENTPHONE": "1", "AGENTEMAIL": "e"}])
    widgets = {f.name: _make_widget(f) for f in agents_page.SPEC.fields if f.in_form}
    agents_page._autofill_from_roster(widgets)
    widgets["AGENTNAME"].set_options(["Brand, New"], value="Brand, New")
    assert widgets["AGENTPARENTAGENCY"].value == "Test County Police"


# ----- Triage -----

def test_an_item_not_triaged_names_nobody():
    for hook in (evidence_page.SPEC.on_before_update, evidence_page._take_next_number):
        values = {"EVIDTRIAGED": "No", "EVIDTRIAGEDBY": "Doe, John"}
        hook(values)
        assert values["EVIDTRIAGEDBY"] == ""
    values = {"EVIDTRIAGED": "Yes", "EVIDTRIAGEDBY": "Doe, John"}
    evidence_page.SPEC.on_before_update(values)
    assert values["EVIDTRIAGEDBY"] == "Doe, John"


@pytest.mark.parametrize("triaged, enabled", [("Yes", True), ("No", False), ("", False)])
def test_the_edit_window_follows_the_item(client, populated, triaged, enabled):
    widgets = {
        f.name: _make_widget(f, {"EVIDTRIAGED": triaged, "EVIDTRIAGEDBY": "Doe, John"}[f.name])
        for f in evidence_page.SPEC.fields if f.name in ("EVIDTRIAGED", "EVIDTRIAGEDBY")
    }
    evidence_page.SPEC.on_edit_ready(widgets)
    assert widgets["EVIDTRIAGEDBY"].enabled is enabled
    assert widgets["EVIDTRIAGEDBY"].value == "Doe, John"   # opening changes nothing
    widgets["EVIDTRIAGED"].value = "Yes" if triaged != "Yes" else "No"
    assert widgets["EVIDTRIAGEDBY"].enabled is not enabled
    assert "spec.on_edit_ready(edit_widgets)" in inspect.getsource(crud_dialogs.open_edit_dialog)


# ----- A spreadsheet runs nothing -----

@pytest.mark.parametrize("typed", [
    '=HYPERLINK("http://x")', "+44 20 7946 0958", "-", "@SUM(A1)", "\t=1", "'=already",
    "''=twice", "'quoted'", "plain", "", "1=2",
])
def test_a_cell_never_starts_a_formula_and_comes_back_as_typed(typed):
    cell = import_export.csv_cell(typed)
    assert not cell.startswith(("=", "+", "-", "@", "\t", "\r"))
    assert import_export.csv_text(cell, True) == typed


def test_a_number_is_left_a_number():
    assert import_export.csv_cell(-5) == "-5"


def test_an_export_and_import_keep_text_that_looks_like_a_formula(populated, out_dir):
    with get_session() as session:
        session.query(Evidence).filter_by(EVIDNUM="1").one().EVIDDESC = "=1+1"
        session.query(Evidence).filter_by(EVIDNUM="2").one().EVIDDESC = "'=1+1"
    archive = import_export.export_vector_to_csv(destination=out_dir).zip_path
    with zipfile.ZipFile(archive) as z:
        rows = list(csv.DictReader(io.StringIO(z.read("EVIDENCE.csv").decode("utf-8"))))
    assert rows[0]["EVIDDESC"] == "'=1+1"
    import_export.import_vector_from_csv(str(archive))
    with get_session() as session:
        kept = {e.EVIDNUM: e.EVIDDESC for e in session.query(Evidence)}
    assert (kept["1"], kept["2"]) == ("=1+1", "'=1+1")


def test_an_export_from_before_is_read_as_it_is():
    assert import_export.csv_text("'=1+1", False) == "'=1+1"


# ----- The checklist -----

def test_a_new_case_never_exported_says_so(case):
    with get_session() as session:
        record_audit(session, action="EXPORT", table_name="(all case tables)")
    utils.delete_all_data()
    with get_session() as session:
        session.add(Cases(CASENUMBER="N", LOCATION="x", JURISDICTION="y",
                          CASEDATETIMEBEGIN="z"))
    assert any("has not been exported yet" in check.text for check in scene_checks())


# ----- The end-time button -----

def test_the_end_time_button_checks_the_session_and_the_case():
    source = inspect.getsource(reports_page._remind_about_end_time)
    button = source.index("def fill_in_now")
    assert source[:button].rstrip().endswith("@require_session")
    assert source.index("opened_on = case_token()") < button
    assert (button < source.index("case_changed_since(opened_on")
            < source.index("fill_case_end_time()", button))


# ----- Signing in -----

@pytest.fixture
def sign_in_page(client, monkeypatch):
    """The sign-in page's own handler, with the failure list in memory and
    a password check that gives way to the others, as bcrypt's thread does."""
    import auth
    store, checked, trail = {}, [], []
    monkeypatch.setattr(auth, "_failures", lambda: dict(store))
    monkeypatch.setattr(auth, "_save_failures",
                        lambda data: store.clear() or store.update(data))

    async def io_bound(function, *args):
        checked.append(args[0])
        # Long enough for every other try to start: bcrypt takes a quarter
        # of a second, and forty requests arrive in far less.
        for _ in range(200):
            await asyncio.sleep(0)
        return function(*args)

    async def no_pause(_seconds):
        return None

    monkeypatch.setattr(home_page.run, "io_bound", io_bound)
    monkeypatch.setattr(home_page, "asyncio", SimpleNamespace(sleep=no_pause))
    monkeypatch.setattr(home_page, "sign_in", lambda *a, **k: trail.append("signed in"))
    monkeypatch.setattr(home_page.ui.navigate, "to", lambda *a, **k: None)
    monkeypatch.setattr(home_page, "unit_logo", lambda *a, **k: None)
    monkeypatch.setattr(home_page, "session_ended_notice", lambda: False)
    with get_users_session() as session:
        session.query(Users).delete()
        user = Users(USERNAME="agent", ISACTIVE=True, MUSTCHANGEPASSWORD=False)
        user.set_password("right-password")
        session.add(user)
    home_page.build_login_home()
    inputs = [e for e in client.elements.values() if isinstance(e, home_page.ui.input)]
    attempt = None
    for element in client.elements.values():
        for listener in element._event_listeners.values():
            if listener.type == "keydown.enter" or listener.type.startswith("keydown"):
                attempt = listener.handler
    assert attempt is not None and len(inputs) == 2
    yield SimpleNamespace(name=inputs[0], password=inputs[1], attempt=attempt,
                          store=store, checked=checked, trail=trail)
    with get_users_session() as session:
        session.query(Users).delete()


def test_sign_ins_sent_at_once_cannot_get_past_the_lock(sign_in_page):
    import auth

    async def started_one_after_another():
        # Each reads the boxes as it starts, so they are filled in again.
        tasks = []
        for _ in range(40):
            sign_in_page.name.value, sign_in_page.password.value = "agent", "wrong"
            tasks.append(asyncio.ensure_future(_call(sign_in_page.attempt)))
            await asyncio.sleep(0)
        await asyncio.gather(*tasks)

    asyncio.run(started_one_after_another())
    assert len(sign_in_page.checked) == auth.LOCK_AFTER_FAILURES
    assert auth.lockout_seconds_remaining("agent") > 0


async def _call(handler):
    result = handler()
    if inspect.isawaitable(result):
        await result


def test_a_right_password_is_not_left_counted_as_a_failure(sign_in_page):
    sign_in_page.name.value, sign_in_page.password.value = "agent", "right-password"
    asyncio.run(_call(sign_in_page.attempt))
    assert sign_in_page.trail == ["signed in"]
    assert sign_in_page.store == {}


def test_a_password_typed_as_a_username_is_not_written_down(sign_in_page):
    sign_in_page.name.value, sign_in_page.password.value = "My-Secret-Pass", "x"
    asyncio.run(_call(sign_in_page.attempt))
    with get_session() as session:
        entry = session.query(AuditLog).filter_by(action="LOGIN_FAILED").one()
        assert "My-Secret-Pass" not in f"{entry.actor} {entry.summary}"
        assert home_page.NOT_AN_ACCOUNT in entry.summary


def test_a_wrong_password_on_a_real_account_still_names_it(sign_in_page):
    sign_in_page.name.value, sign_in_page.password.value = "agent", "wrong"
    asyncio.run(_call(sign_in_page.attempt))
    with get_session() as session:
        entry = session.query(AuditLog).filter_by(action="LOGIN_FAILED").one()
        assert entry.actor == "agent" and entry.summary == "agent (failure 1)"


# ----- Dropdowns follow other devices -----

def test_a_room_added_on_another_device_can_be_picked(client, populated, monkeypatch):
    import parts.crud as crud
    refresh = []
    monkeypatch.setattr(crud, "refresh_on_change", refresh.append)
    crud.build_crud_page(evidence_page.SPEC)
    room = next(e for e in client.elements.values()
                if isinstance(e, crud.ui.select) and "Room A (Bedroom)" in e.options)
    room.value = "Room A (Bedroom)"
    with get_session() as session:
        session.add(Rooms(ROOMLABEL="C", ROOMDESC="Attic", ROOMFIRSTAGENT="",
                          ROOMSECONDAGENT=""))
    refresh[0]()
    assert "Room C (Attic)" in room.options and room.value == "Room A (Bedroom)"


def test_a_list_that_has_not_changed_is_not_redrawn(client, populated, monkeypatch):
    import parts.crud as crud
    refresh = []
    monkeypatch.setattr(crud, "refresh_on_change", refresh.append)
    crud.build_crud_page(evidence_page.SPEC)
    redrawn = []
    monkeypatch.setattr(crud.ui.select, "set_options",
                        lambda self, *a, **k: redrawn.append(self))
    refresh[0]()
    assert redrawn == []


# ----- Names left behind -----

def test_correcting_an_agents_name_corrects_it_everywhere(populated):
    with get_session() as session:
        session.query(Evidence).filter_by(EVIDNUM="3").one().EVIDTRIAGEDBY = "Doe, John"
    with get_session() as session:
        agents_page.SPEC.on_update(session, {"AGENTNAME": "Doe, John"},
                                   {"AGENTNAME": "Doe, Jon"})
    with get_session() as session:
        assert {r.ROOMFIRSTAGENT for r in session.query(Rooms)} == {"Doe, Jon"}
        assert {e.EVIDFOUNDBY for e in session.query(Evidence)} == {"Doe, Jon"}
        assert {e.EVIDFOUNDBYWITNESS for e in session.query(Evidence)} == {"Roe, Jane"}
        assert session.query(Evidence).filter_by(EVIDTRIAGEDBY="Doe, Jon").count() == 1
        # A note is signed with an account.
        assert session.query(Notes).one().NOTEAUTHOR == "Doe, John"


def test_an_edit_that_keeps_the_name_changes_nothing(populated):
    before = models.data_version()
    with get_session() as session:
        agents_page.SPEC.on_update(session, {"AGENTNAME": "Doe, John"},
                                   {"AGENTNAME": "Doe, John"})
    assert models.data_version() == before


def test_deleting_says_what_still_names_it(populated):
    assert agents_page.SPEC.delete_note({"AGENTNAME": "Doe, John"}).startswith(
        "Named in 2 rooms and 12 items")
    assert agents_page.SPEC.delete_note({"AGENTNAME": "Nobody"}) == ""
    assert "2 rooms and 12 items" in agents_page.SPEC.delete_all_note()
    assert rooms_page.SPEC.delete_note(
        {"ROOMLABEL": "A", "ROOMDESC": "Bedroom"}).startswith("12 items were")
    assert rooms_page.SPEC.delete_note({"ROOMLABEL": "B", "ROOMDESC": "Bedroom"}) == ""
    assert rooms_page.SPEC.delete_all_note().startswith("12 items were")
    with get_session() as session:
        session.query(Agents).delete()
        session.query(Rooms).delete()
    assert agents_page.SPEC.delete_all_note() == rooms_page.SPEC.delete_all_note() == ""
    assert "spec.delete_all_note()" in inspect.getsource(crud_dialogs.delete_all_section)


# ----- Reports -----

@pytest.fixture
def open_report(client, populated, monkeypatch):
    follow = []
    monkeypatch.setattr(reports_page, "build_navbar", lambda **kw: None)
    monkeypatch.setattr(reports_page, "refresh_on_change", follow.append)
    reports_page.render_report_page(
        reports_page.evidence_report_html(), "Evidence List (Full)",
        rebuild=reports_page.evidence_report_html)
    sheet = next(e for e in client.elements.values()
                 if isinstance(e, reports_page.ui.html))
    button = next(e for e in client.elements.values()
                  if isinstance(e, reports_page.ui.button) and e.text == "Print Report")
    return SimpleNamespace(follow=follow[0], sheet=sheet, button=button)


def test_an_open_report_shows_what_is_saved_after_it(open_report):
    with get_session() as session:
        session.query(Evidence).filter_by(EVIDNUM="5").one().EVIDDESC = "ADDED LATER"
    open_report.follow()
    assert "ADDED LATER" in open_report.sheet.content
    assert open_report.button.enabled


def test_an_open_report_stops_printing_once_its_case_has_gone(open_report):
    before = open_report.sheet.content
    utils.delete_all_data()
    open_report.follow()
    assert not open_report.button.enabled
    assert open_report.sheet.content == before     # not the next case's


def test_every_report_page_follows():
    import ast
    tree = ast.parse(inspect.getsource(reports_page))
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and getattr(n.func, "id", "") == "render_report_page"]
    assert len(calls) == 8
    for call in calls:
        given = {k.arg: ast.unparse(k.value) for k in call.keywords}
        assert given["html_content"] == f"{given['rebuild']}()"


def test_the_agent_list_is_in_name_order(case):
    with get_session() as session:
        for name in ("Zed, A", "Abel, B", "Moe, C"):
            session.add(Agents(AGENTNAME=name, AGENTPARENTAGENCY="x", AGENTPRIMARYROLE="y"))
    html = reports_page.agents_report_html()
    assert html.index("Abel, B") < html.index("Moe, C") < html.index("Zed, A")


# ----- Shutdown asks -----

def test_opening_the_shutdown_address_stops_nothing(client, monkeypatch):
    from nicegui import app
    stopped = []
    monkeypatch.setattr(app, "shutdown", lambda: stopped.append(True))
    monkeypatch.setattr(home_page, "is_authenticated", lambda: True)
    monkeypatch.setattr(home_page, "get_is_admin", lambda: True)
    monkeypatch.setattr(home_page, "sign_out", lambda: None)
    monkeypatch.setattr(home_page, "build_navbar", lambda **kw: None)
    inspect.unwrap(home_page.shutdown_page)()
    assert stopped == []
    labels = [e.text for e in client.elements.values()
              if isinstance(e, home_page.ui.button)]
    assert {"Cancel", "Shut down"} <= set(labels)


# ----- An export too large to come back -----

def test_an_export_that_could_not_be_imported_says_so(populated, out_dir, said, monkeypatch):
    monkeypatch.setattr(import_export.Config, "MAX_IMPORT_BYTES", 10)
    assert import_export.export_vector_to_csv(destination=out_dir) is not None
    assert any("could not import it again" in message for message in said)
    said.clear()
    assert import_export.export_vector_to_json(destination=out_dir) is not None
    assert any("could not import it again" in message for message in said)


def test_one_that_could_says_nothing(populated, out_dir, said):
    import_export.export_vector_to_csv(destination=out_dir)
    import_export.export_vector_to_json(destination=out_dir)
    assert not any("could not import it again" in message for message in said)


def test_each_limit_is_named(monkeypatch):
    config = import_export.Config
    assert "VECTOR_MAX_IMPORT_MB" in import_export.too_big_to_import(config.MAX_IMPORT_BYTES + 1)
    assert "EXPANDED" in import_export.too_big_to_import(
        1, config.MAX_IMPORT_EXPANDED_BYTES + 1)
    assert "ENTRIES" in import_export.too_big_to_import(1, 1, config.MAX_IMPORT_ENTRIES + 1)


# ----- An import window closed without importing -----

def test_closing_the_import_window_removes_the_upload(client, case, out_dir):
    case_transfer.open_import_dialog()
    dialog = next(e for e in client.elements.values()
                  if isinstance(e, case_transfer.ui.dialog))
    upload = next(e for e in client.elements.values()
                  if isinstance(e, case_transfer.ui.upload))

    class Picked:
        name = "case.zip"

        async def save(self, target):
            target.write_bytes(b"a whole case")

    event = SimpleNamespace(file=Picked())
    asyncio.run(upload._upload_handlers[0](event))
    staged = [p for p in out_dir.parent.joinpath("temp").iterdir()
              if p.name.startswith("vector_import_upload_")]
    assert len(staged) == 1
    hide = next(listener for listener in dialog._event_listeners.values()
                if listener.type == "hide")
    hide.handler(None)
    assert not staged[0].exists()
    # And one still arriving as it closed.
    asyncio.run(upload._upload_handlers[0](event))
    assert not [p for p in out_dir.parent.joinpath("temp").iterdir()
                if p.name.startswith("vector_import_upload_")]


# ----- Words -----

def test_nothing_says_typing_kept_as_a_draft_is_lost():
    assert "not yet saved will be lost" not in inspect.getsource(idle)
    assert "Unsaved form entries" not in inspect.getsource(admin_users)
