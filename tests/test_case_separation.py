"""
test_case_separation.py

One case kept apart from the next, and the other findings of the review of
30 November: an export carries only its own case's part of the audit
trail; deleted data does not stay readable in the database file; a one-time
password stays on screen; a note is timed when it is added; a password
longer than bcrypt can take is refused in words; and a case that cannot be
identified is equal to no other.
"""

import csv
import hashlib
import inspect
import io
import json
import sqlite3
import tempfile
import zipfile
from pathlib import Path

import bcrypt
import pytest
from sqlalchemy import text

import import_export
import models
import utils
from models import (
    APP_DB_PATH,
    AuditLog,
    CASE_BEGINS_AFTER,
    Cases,
    Persons,
    UploadedFiles,
    case_audit_entries,
    case_audit_start,
    case_generation,
    get_session,
    record_audit,
)
from utils import delete_all_data

SECRET = "Earliercase Suspectname"


@pytest.fixture
def out_dir(tmp_path, monkeypatch):
    temp_root = tmp_path / "temp"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp_root))
    destination = tmp_path / "exports"
    destination.mkdir()
    return destination


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    said = []
    monkeypatch.setattr(import_export.ui, "notify",
                        lambda message, **kw: said.append(str(message)))
    return said


def _open_case(number):
    with get_session() as session:
        session.add(Cases(CASENUMBER=number, LOCATION="1 Road",
                          JURISDICTION="Arlington County",
                          CASEDATETIMEBEGIN="11-30-2026 09:00"))


def _add_person(name):
    with get_session() as session:
        session.add(Persons(PERSONNAME=name, PERSONNOTE="present"))


def _delete_person(name):
    """One deleted record keeps its whole row in the trail."""
    with get_session() as session:
        session.delete(session.query(Persons).filter_by(PERSONNAME=name).one())


def _earlier_then_new_case():
    _open_case("26-EARLIER")
    _add_person(SECRET)
    _delete_person(SECRET)
    delete_all_data()
    _open_case("26-NEW")
    _add_person("Newcase, Person")


def _json_export(out_dir):
    return import_export.export_vector_to_json(destination=out_dir).zip_path


def _csv_export(out_dir):
    return import_export.export_vector_to_csv(destination=out_dir).zip_path


def _everything_in(archive) -> str:
    with zipfile.ZipFile(archive) as z:
        return "\n".join(z.read(n).decode("utf-8", "replace") for n in z.namelist())


# ----- 1: an export carries its own case's part of the trail -----

def test_a_csv_export_says_nothing_of_the_case_before(out_dir):
    _earlier_then_new_case()
    contents = _everything_in(_csv_export(out_dir))
    assert SECRET not in contents and "26-EARLIER" not in contents
    assert "26-NEW" in contents and "Newcase, Person" in contents


def test_a_json_export_says_nothing_of_the_case_before(out_dir):
    _earlier_then_new_case()
    contents = Path(_json_export(out_dir)).read_text(encoding="utf-8")
    assert SECRET not in contents and "26-EARLIER" not in contents
    assert "26-NEW" in contents


def test_this_machines_own_trail_still_holds_both_cases():
    _earlier_then_new_case()
    with get_session() as session:
        told = " ".join(f"{e.before} {e.after}" for e in session.query(AuditLog))
    assert SECRET in told and "26-EARLIER" in told


def test_a_first_case_exports_its_whole_trail():
    _open_case("26-ONLY")
    _add_person("Only, Person")
    with get_session() as session:
        assert len(case_audit_entries(session)) == session.query(AuditLog).count()


def test_an_imported_case_keeps_its_own_entries_and_no_others(out_dir):
    """The import's records are written before its IMPORT entry, in the
    same transaction, and are still the imported case's."""
    _open_case("26-TRAVELS")
    _add_person("Travels, Person")
    archive = _csv_export(out_dir)
    delete_all_data()
    _open_case("26-EARLIER")
    _add_person(SECRET)

    import_export.import_vector_from_csv(str(archive))
    with get_session() as session:
        entries = case_audit_entries(session)
        told = " ".join(f"{e.summary} {e.before} {e.after}" for e in entries)
        actions = [e.action for e in entries]
    assert SECRET not in told and "26-EARLIER" not in told
    assert "Travels, Person" in told
    assert actions.count("IMPORT") == 1 and "CREATE" in actions
    assert "DELETE_ALL" not in actions


def test_a_json_import_marks_where_its_case_began_too(out_dir):
    _open_case("26-TRAVELS")
    exported = _json_export(out_dir)
    delete_all_data()
    _open_case("26-EARLIER")
    _add_person(SECRET)
    import_export.import_vector_from_json(str(exported))
    with get_session() as session:
        entries = case_audit_entries(session)
        told = " ".join(f"{e.summary} {e.before} {e.after}" for e in entries)
        first = entries[0].action
    assert SECRET not in told and "26-TRAVELS" in told
    assert first == "CREATE"


@pytest.mark.parametrize("how", ["admin panel", "command line"])
def test_the_demo_case_keeps_its_own_entries_and_no_others(how):
    from parts.admin_users import load_demo_case
    from tools import make_demo_case
    _open_case("26-EARLIER")
    _add_person(SECRET)
    if how == "admin panel":
        load_demo_case("admin")
    else:
        make_demo_case.rebuild_case()
    with get_session() as session:
        entries = case_audit_entries(session)
        told = " ".join(f"{e.summary} {e.before} {e.after}" for e in entries)
        actions = [e.action for e in entries]
    assert SECRET not in told and "26-DEMO-001" in told
    assert "DELETE_ALL" not in actions
    assert actions[-1] == "DEMO_SEED" and actions.count("CREATE") > 20


def test_an_import_recorded_before_this_never_lets_the_earlier_case_through():
    """It does not say where its case began, so only what is certainly the
    new case's is taken -- even with an older wipe further back."""
    delete_all_data()
    _open_case("26-EARLIER")
    _add_person(SECRET)
    with get_session() as session:
        record_audit(session, action="IMPORT", table_name="(all case tables)",
                     summary="1 rows, 0 files", after={"source": "case.zip"})
    _add_person("After, Import")
    with get_session() as session:
        entries = case_audit_entries(session)
        told = " ".join(f"{e.summary} {e.after}" for e in entries)
        first = entries[0].action
    assert first == "IMPORT"
    assert SECRET not in told and "After, Import" in told


@pytest.mark.parametrize("marker", ["x", -1, 0, 10 ** 9, True, None, [1]])
def test_a_start_that_makes_no_sense_is_not_believed(marker):
    _open_case("26-EARLIER")
    with get_session() as session:
        record_audit(session, action="IMPORT", table_name="t",
                     after={CASE_BEGINS_AFTER: marker})
    with get_session() as session:
        newest = session.query(AuditLog).order_by(AuditLog.id.desc()).first()
        assert case_audit_start(session) == newest.id


def test_the_exported_part_can_still_be_checked(out_dir):
    """It is one unbroken run, and the export gives the fingerprint the
    first entry in it was chained onto."""
    _earlier_then_new_case()
    payload = json.loads(Path(_json_export(out_dir)).read_text(encoding="utf-8"))
    previous = payload["export_metadata"]["audit_trail"]["previous_fingerprint"]
    records = payload["tables"]["AUDIT"]["records"]
    assert records
    for record in records:
        entry = AuditLog(**record)
        assert models.audit_fingerprint(previous, entry) == entry.chain
        previous = entry.chain


def test_the_manifest_counts_the_entries_it_carries(out_dir):
    _earlier_then_new_case()
    with zipfile.ZipFile(_csv_export(out_dir)) as z:
        manifest = json.loads(z.read("export_manifest.json"))
        rows = list(csv.DictReader(io.StringIO(z.read("AUDIT.csv").decode("utf-8"))))
    listed = next(t for t in manifest["tables"] if t["name"] == "AUDIT")
    assert listed["records"] == len(rows) > 0
    assert manifest["audit_trail"]["first_entry"] == int(rows[0]["id"])
    assert manifest["audit_trail"]["last_entry"] == int(rows[-1]["id"])


# ----- 2: deleted data does not stay in the database file -----

PHOTO = b"\xff\xd8\xff\xe0" + b"UNMISTAKABLE-PHOTO-BYTES" * 4000


def _on_disk() -> bytes:
    """Every byte of the database and its write-ahead log."""
    found = b""
    for suffix in ("", "-wal"):
        path = APP_DB_PATH.with_name(APP_DB_PATH.name + suffix)
        if path.exists():
            found += path.read_bytes()
    return found


def _attach():
    with get_session() as session:
        session.add(UploadedFiles(
            FILENAME="scene.jpg", FILESIZE=len(PHOTO), FILEMIMETYPE="image/jpeg",
            FILEUPLOADEDBY="x", FILEDATA=PHOTO,
            FILESHA256=hashlib.sha256(PHOTO).hexdigest().upper()))


def test_a_photograph_cannot_be_read_after_start_new_case():
    _open_case("26-EARLIER")
    _attach()
    assert b"UNMISTAKABLE-PHOTO-BYTES" in _on_disk()
    delete_all_data()
    assert b"UNMISTAKABLE-PHOTO-BYTES" not in _on_disk()


def test_a_photograph_cannot_be_read_after_an_import(out_dir):
    _open_case("26-TRAVELS")
    archive = _csv_export(out_dir)
    _attach()
    import_export.import_vector_from_csv(str(archive))
    with get_session() as session:
        assert session.query(UploadedFiles).count() == 0
    assert b"UNMISTAKABLE-PHOTO-BYTES" not in _on_disk()


@pytest.mark.parametrize("how", ["admin panel", "command line"])
def test_a_photograph_cannot_be_read_after_the_demo_case(how):
    from parts.admin_users import load_demo_case
    from tools import make_demo_case
    _open_case("26-EARLIER")
    _attach()
    load_demo_case("admin") if how == "admin panel" else make_demo_case.rebuild_case()
    assert b"UNMISTAKABLE-PHOTO-BYTES" not in _on_disk()


def test_every_connection_overwrites_what_it_deletes():
    for target in (models.engine, models.users_engine):
        with target.connect() as connection:
            assert connection.execute(text("PRAGMA secure_delete")).scalar() == 1


def test_a_database_from_before_is_cleaned_once(tmp_path):
    """Deleted without secure_delete, as every version until now did."""
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    # Some systems' SQLite, Ubuntu's among them, has it on from the start.
    old.execute("PRAGMA secure_delete=OFF")
    old.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, data BLOB)")
    old.execute("INSERT INTO t (data) VALUES (?)", (PHOTO,))
    old.commit()
    old.execute("DELETE FROM t")
    old.commit()
    old.close()
    assert b"UNMISTAKABLE-PHOTO-BYTES" in path.read_bytes()

    from sqlalchemy import create_engine, event
    engine = create_engine(models._sqlite_url(path))
    event.listen(engine, "connect", models._enable_wal)
    assert models.scrub_deleted_data(target_engine=engine)
    with engine.connect() as connection:
        version = connection.execute(text("PRAGMA user_version")).scalar()
    engine.dispose()
    assert version == models.SCRUBBED_VERSION
    assert b"UNMISTAKABLE-PHOTO-BYTES" not in path.read_bytes()


def test_the_start_cleans_a_database_that_needs_it():
    def version():
        with models.engine.connect() as connection:
            return connection.execute(text("PRAGMA user_version")).scalar()

    with models.engine.connect() as connection:
        connection.execute(text("PRAGMA user_version=0"))
    models.init_db()
    assert version() == models.SCRUBBED_VERSION


def test_a_clean_up_that_cannot_finish_is_left_for_the_next_start(tmp_path):
    from sqlalchemy import create_engine, event
    path = tmp_path / "busy.db"
    engine = create_engine(models._sqlite_url(path))
    event.listen(engine, "connect", models._enable_wal)

    @event.listens_for(engine, "connect")
    def impatient(connection, _record):
        connection.execute("PRAGMA busy_timeout=50")

    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE t (id INTEGER PRIMARY KEY)"))
        connection.execute(text("INSERT INTO t DEFAULT VALUES"))
    assert models.scrub_deleted_data(target_engine=engine)

    reader = sqlite3.connect(path, isolation_level=None)
    reader.execute("BEGIN")
    reader.execute("SELECT count(*) FROM t").fetchone()
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO t DEFAULT VALUES"))
    assert models.scrub_deleted_data(target_engine=engine) is False
    reader.close()
    with engine.connect() as connection:
        assert connection.execute(text("PRAGMA user_version")).scalar() == 0
    engine.dispose()


def test_a_wipe_is_not_undone_by_a_clean_up_that_fails(monkeypatch, case):
    monkeypatch.setattr(utils, "scrub_deleted_data", lambda: False)
    delete_all_data()
    with get_session() as session:
        assert session.query(Cases).count() == 0


# ----- 3: a one-time password stays on screen -----

def test_a_reset_password_is_shown_in_a_window_not_a_message():
    from parts import admin_users
    source = inspect.getsource(admin_users.users_table)
    reset = source[source.index("def on_confirm_reset"):source.index("def delete_user")]
    assert "show_one_time_password(" in reset
    # In nothing that fades.
    for call in reset.split("ui.notify(")[1:]:
        assert "one_time" not in call.split("close_button")[0]
    # And not inside the table, which is cleared as it is redrawn.
    assert reset.index("with window_holder:") < reset.index("show_one_time_password(")
    assert reset.index("show_one_time_password(") < reset.rindex("refresh_users_table()")


def test_the_window_stays_until_okay_is_pressed():
    from parts import admin_users
    source = inspect.getsource(admin_users.show_one_time_password)
    assert 'ui.dialog().props("persistent")' in source
    assert "timeout" not in source
    assert "show_one_time_password(" in inspect.getsource(admin_users.add_user_card)


# ----- 4: a note is timed, and signed, when it is added -----

def test_a_note_is_timed_as_it_is_saved_not_as_its_form_opens():
    from parts.notes_page import SPEC
    stamped = next(f for f in SPEC.fields if f.name == "NOTEDATETIME")
    # Not on the form, so the builder fills it in as the record is saved.
    assert stamped.in_form is False and stamped.default is utils.get_current_timestamp


def test_a_note_is_signed_by_whoever_is_signed_in_when_it_is_added(monkeypatch):
    from parts import notes_page
    monkeypatch.setattr(notes_page, "get_current_user_name", lambda: "second.agent")
    values = {"NOTEAUTHOR": "first.agent", "NOTETEXT": "x"}
    notes_page.SPEC.on_before_create(values)
    assert values["NOTEAUTHOR"] == "second.agent"


# ----- 5: a password longer than bcrypt can take -----

def test_a_password_too_long_is_known_before_it_is_set():
    assert not models.password_too_long("a" * 72)
    assert models.password_too_long("a" * 73)
    # Counted in bytes: each of these is two.
    assert models.password_too_long("é" * 37)
    assert not models.password_too_long("é" * 36)


def test_the_longest_password_works():
    user = models.Users(USERNAME="x")
    user.set_password("a" * 72)
    assert user.check_password_correction("a" * 72)
    assert not user.check_password_correction("a" * 71)


def test_one_too_long_is_refused_in_words():
    with pytest.raises(ValueError, match="too long"):
        models.Users(USERNAME="x").set_password("a" * 73)


def test_a_long_password_set_under_an_older_bcrypt_still_signs_in():
    """Those releases stored the first 72 bytes; this one will not check a
    longer one at all."""
    stored = bcrypt.hashpw(b"a" * 72, bcrypt.gensalt(4)).decode()
    assert models.password_matches("a" * 72 + "the rest", stored)
    assert not models.password_matches("b" * 80, stored)


def test_change_password_asks_before_it_saves():
    source = (Path(models.__file__).parent / "main.py").read_text(encoding="utf-8")
    save = source[source.index("def save_new_password"):]
    assert save.index("password_too_long(new_pass.value)") < save.index("set_password(")


# ----- 6: a case that cannot be identified equals no other -----

def _no_database(monkeypatch):
    def broken():
        raise RuntimeError("disk I/O error")
    monkeypatch.setattr(models, "get_session", broken)


def test_two_unanswered_questions_are_not_the_same_case(monkeypatch):
    _no_database(monkeypatch)
    assert case_generation() != case_generation()


def test_nothing_is_written_while_the_case_cannot_be_identified(monkeypatch):
    monkeypatch.setattr(utils.ui, "notify", lambda *a, **k: None)
    _no_database(monkeypatch)
    saved = []
    utils.require_same_case(case_generation())(lambda: saved.append("note"))()
    assert saved == []


def test_a_page_drawn_then_does_not_clear_out_real_drafts(monkeypatch):
    from parts import drafts
    store = {}
    monkeypatch.setattr(drafts, "_store", lambda: store)
    monkeypatch.setattr(drafts, "_account", lambda: "agent|")
    drafts.save_draft("Notes", "41", {"NOTETEXT": "half typed"})
    _no_database(monkeypatch)
    drafts.save_draft("Notes", case_generation(), {"NOTETEXT": "other"})
    assert drafts.load_draft("Notes", "41") == {"NOTETEXT": "half typed"}
    assert len(store[drafts.DRAFTS]) == 1

