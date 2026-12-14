"""Note update contract (spec 039, release 0.3.2).

* ``PUT /job/{jobDisplayId}/note/{id}`` binds the server's ``TaskNoteModel``:
  ``comments`` and ``taskCode`` are required.
* ``PUT /note/{id}`` and ``PUT /job/{jobDisplayId}/note/{id}`` answer
  ``200 text/plain`` with a bare message (``Saved successfully.``); both
  ``update`` methods return that string.
* Note requests and responses keep every attribute they carry, including
  calendar dates and timestamp offsets.

Live behaviour is exercised by ``tests/integration/test_job_note_update.py``.
"""

from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError

from ab.api.endpoints.jobs.note import _UPDATE as JOB_NOTE_UPDATE
from ab.api.endpoints.jobs.note import JobNoteEndpoint
from ab.api.endpoints.notes import _CREATE as NOTE_CREATE
from ab.api.endpoints.notes import _UPDATE as NOTE_UPDATE
from ab.api.endpoints.notes import NotesEndpoint
from ab.api.models.jobs import JobNote, JobNoteCreateRequest, JobNoteUpdateRequest
from ab.api.models.notes import GlobalNote, NoteRequest
from ab.auth.base import Token, TokenStorage
from ab.config import ABConnectSettings
from ab.exceptions import RequestError
from ab.http import HttpClient

SWAGGER = Path(__file__).resolve().parents[2] / "ab" / "api" / "schemas" / "acportal.json"
SAVED = "Saved successfully."


def _schema(name: str) -> dict:
    return json.loads(SWAGGER.read_text())["components"]["schemas"][name]


def _aliases(model) -> set[str]:
    return {f.alias or n for n, f in model.model_fields.items()}


def _required_aliases(model) -> set[str]:
    return {f.alias or n for n, f in model.model_fields.items() if f.is_required()}


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------


class TestJobNoteUpdateRequest:
    def test_requires_task_code_and_comments(self):
        with pytest.raises(ValidationError) as exc:
            JobNoteUpdateRequest.model_validate({"isCompleted": True})
        missing = {e["loc"][0] for e in exc.value.errors() if e["type"] == "missing"}
        assert missing == {"comments", "taskCode"}

    def test_serializes_task_code_alias(self):
        body = JobNoteUpdateRequest(comments="Pickup confirmed.", task_code="PU", is_completed=True)
        assert JobNoteUpdateRequest.check(body) == {
            "comments": "Pickup confirmed.",
            "taskCode": "PU",
            "isCompleted": True,
        }

    def test_unknown_keys_are_still_rejected(self):
        with pytest.raises(ValidationError) as exc:
            JobNoteUpdateRequest.model_validate({"comments": "x", "taskCode": "PU", "assignedUsers": []})
        assert any(e["type"] == "extra_forbidden" for e in exc.value.errors())

    @pytest.mark.parametrize("comments", ["", "x" * 8001])
    def test_comments_length_matches_server(self, comments):
        with pytest.raises(ValidationError):
            JobNoteUpdateRequest(comments=comments, task_code="PU")

    def test_empty_task_code_is_rejected(self):
        with pytest.raises(ValidationError):
            JobNoteUpdateRequest(comments="x", task_code="")

    def test_due_date_is_a_calendar_date(self):
        body = JobNoteUpdateRequest(comments="x", task_code="PU", due_date="2026-12-20")
        assert body.due_date == date(2026, 12, 20)
        assert JobNoteUpdateRequest.check(body)["dueDate"] == "2026-12-20"

    def test_every_attribute_round_trips(self):
        wire = {
            "comments": "Pickup confirmed.",
            "taskCode": "PU",
            "isImportant": False,
            "isCompleted": True,
            "dueDate": "2026-12-20",
        }
        assert JobNoteUpdateRequest.check(wire) == wire

    def test_fields_are_a_subset_of_task_note_model(self):
        schema = _schema("TaskNoteModel")
        assert _aliases(JobNoteUpdateRequest) <= set(schema["properties"])
        assert set(schema["required"]) <= _required_aliases(JobNoteUpdateRequest)


class TestJobNoteCreateRequest:
    def test_matches_task_note_model(self):
        schema = _schema("TaskNoteModel")
        assert _aliases(JobNoteCreateRequest) == set(schema["properties"])
        assert _required_aliases(JobNoteCreateRequest) == set(schema["required"])

    def test_every_attribute_round_trips(self):
        wire = {
            "comments": "Pickup confirmed.",
            "taskCode": "PU",
            "dueDate": "2026-12-20",
            "isImportant": True,
            "isCompleted": False,
            "jobId": "00000000-0000-4000-8000-000000000001",
            "sendNotification": False,
        }
        assert JobNoteCreateRequest.check(wire) == wire

    def test_due_date_rejects_a_time_of_day(self):
        # The server's dueDate is a calendar date; a time would be silently dropped.
        with pytest.raises(ValidationError):
            JobNoteCreateRequest(comments="x", task_code="PU", due_date="2026-12-20T15:30:00")

    def test_explicit_false_flags_are_sent(self):
        body = JobNoteCreateRequest(comments="x", task_code="PU", is_completed=False, is_important=False)
        assert JobNoteCreateRequest.check(body) == {
            "comments": "x",
            "taskCode": "PU",
            "isCompleted": False,
            "isImportant": False,
        }


# ---------------------------------------------------------------------------
# Routes: both update methods return the server's text/plain message
# ---------------------------------------------------------------------------


class _Storage(TokenStorage):
    def __init__(self):
        self._token = Token(access_token="t", expires_at=9_999_999_999)

    def get_token(self):
        return self._token

    def save_token(self, token):
        self._token = token

    def clear_token(self):
        self._token = None


@pytest.fixture
def http() -> HttpClient:
    env = {
        "ABCONNECT_USERNAME": "u",
        "ABCONNECT_PASSWORD": "p",
        "ABCONNECT_CLIENT_ID": "c",
        "ABCONNECT_CLIENT_SECRET": "s",
    }
    with patch.dict(os.environ, env, clear=False):
        settings = ABConnectSettings()
    return HttpClient("https://example.test/api", settings, _Storage())


def _text_response(body: str = SAVED, status: int = 200) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status
    resp.headers = {"Content-Type": "text/plain; charset=utf-8"}
    resp.content = body.encode()
    resp.text = body
    resp.json.side_effect = json.JSONDecodeError("Expecting value", body, 0)
    return resp


def test_routes_declare_str_responses():
    assert JOB_NOTE_UPDATE.response_model == "str"
    assert NOTE_UPDATE.response_model == "str"


def test_job_note_update_returns_server_message(http):
    with patch.object(http._session, "request", return_value=_text_response()) as req:
        out = JobNoteEndpoint(http).update(
            1234, "56", data=JobNoteUpdateRequest(comments="Pickup confirmed.", task_code="PU", is_completed=True)
        )
    assert out == SAVED
    assert isinstance(out, str)
    kwargs = req.call_args.kwargs
    assert kwargs["method"] == "PUT"
    assert kwargs["url"].endswith("/job/1234/note/56")
    assert kwargs["json"] == {"comments": "Pickup confirmed.", "taskCode": "PU", "isCompleted": True}


def test_global_note_update_returns_server_message(http):
    with patch.object(http._session, "request", return_value=_text_response()):
        out = NotesEndpoint(http).update("56", data=NoteRequest(comments="x", category="cat", is_completed=True))
    assert out == SAVED


def test_update_error_still_raises(http):
    resp = _text_response('{"taskCode":["You should select Task Code"]}', status=400)
    resp.json.side_effect = None
    resp.json.return_value = {"taskCode": ["You should select Task Code"]}
    with patch.object(http._session, "request", return_value=resp):
        with pytest.raises(RequestError) as exc:
            JobNoteEndpoint(http).update(1234, "56", data={"comments": "x", "taskCode": "PU"})
    assert exc.value.status_code == 400


def test_text_body_on_a_model_route_still_raises(http):
    # Only routes whose response model is ``str`` accept a plain-text body.
    assert NOTE_CREATE.response_model == "GlobalNote"
    with patch.object(http._session, "request", return_value=_text_response()):
        with pytest.raises(RequestError, match="not valid JSON"):
            NotesEndpoint(http).create(data=NoteRequest(comments="x", category="cat"))


def test_json_string_body_is_still_decoded(http):
    resp = _text_response('"Saved successfully."')
    resp.headers = {"Content-Type": "application/json"}
    resp.json.side_effect = None
    resp.json.return_value = SAVED
    with patch.object(http._session, "request", return_value=resp):
        assert NotesEndpoint(http).update("56", data={"comments": "x", "category": "cat"}) == SAVED


# ---------------------------------------------------------------------------
# Responses keep every attribute, dates and timestamp offsets included
# ---------------------------------------------------------------------------

# Shape of a GET /note row as staging returns it (identifiers replaced).
_GLOBAL_NOTE_ROW = {
    "noteID": 1001,
    "isImportant": True,
    "comments": "Pickup confirmed.",
    "category": "00000000-0000-4000-8000-000000000002",
    "dueDate": "2026-12-20T00:00:00",
    "jobId": "00000000-0000-4000-8000-000000000001",
    "crmContactId": None,
    "contactId": None,
    "companyId": None,
    "userID": None,
    "importance": None,
    "author": "Example",
    "dueDates": None,
    "categoryName": "Pickup",
    "createdDate": "2026-12-14T03:26:19.797000",
    "createdBy": "00000000-0000-4000-8000-000000000003",
    "modifiedBy": None,
    "modifiyDate": None,
    "franchiseID": "00000000-0000-4000-8000-000000000004",
    "isCompleted": True,
    "isGlobal": False,
    "isShared": False,
    "assignedContactNames": None,
    "assignedUsers": [],
    "isJobLevel": False,
}


def test_global_note_keeps_every_attribute():
    note = GlobalNote.model_validate(_GLOBAL_NOTE_ROW)
    assert note.model_dump(by_alias=True, mode="json") == _GLOBAL_NOTE_ROW
    assert note.franchise_id == _GLOBAL_NOTE_ROW["franchiseID"]


def test_naive_server_timestamps_stay_naive():
    # Staging sends timestamps without an offset; the SDK does not invent one.
    note = GlobalNote.model_validate(_GLOBAL_NOTE_ROW)
    assert note.created_date == datetime(2026, 12, 14, 3, 26, 19, 797000)
    assert note.created_date.tzinfo is None


@pytest.mark.parametrize(
    "wire,offset",
    [
        ("2026-12-14T03:26:19.797Z", timedelta(0)),
        ("2026-12-14T03:26:19.797+00:00", timedelta(0)),
        ("2026-12-13T20:26:19.797-07:00", timedelta(hours=-7)),
    ],
)
def test_timestamp_offsets_are_preserved(wire, offset):
    row = {**_GLOBAL_NOTE_ROW, "createdDate": wire, "modifiyDate": wire, "dueDate": wire}
    note = GlobalNote.model_validate(row)
    for value in (note.created_date, note.modified_date, note.due_date):
        assert value.utcoffset() == offset
        assert value.astimezone(timezone.utc) == datetime(2026, 12, 14, 3, 26, 19, 797000, tzinfo=timezone.utc)
    dumped = note.model_dump(by_alias=True, mode="json")
    again = GlobalNote.model_validate(dumped)
    assert again.created_date == note.created_date
    assert again.created_date.utcoffset() == offset


def test_job_note_keeps_its_attributes():
    row = {
        "id": 1001,
        "comment": "Pickup confirmed.",
        "isImportant": True,
        "isCompleted": True,
        "author": "Example",
        "createdDate": "2026-12-14T03:26:19.797+00:00",
        "modifiyDate": "2026-12-14T04:00:00-07:00",
    }
    note = JobNote.model_validate(row)
    assert note.created_date.utcoffset() == timedelta(0)
    # ``modifiyDate`` is kept as the server's text, offset included.
    assert note.modify_date == "2026-12-14T04:00:00-07:00"
    dumped = note.model_dump(by_alias=True, mode="json", exclude_none=True)
    assert dumped["modifiyDate"] == row["modifiyDate"]
    assert JobNote.model_validate(dumped).created_date == note.created_date
