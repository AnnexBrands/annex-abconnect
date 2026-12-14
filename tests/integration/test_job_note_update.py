"""Live check of the job-scoped note update contract (spec 039, release 0.3.2).

Creates one job note on staging, completes it with ``api.jobs.note.update``,
and reads it back through ``api.notes.list(job_id=...)``. The note is left
completed. It is created without assignees and the global ``PUT /note/{id}``
is not used, so no assignee or attribute is replaced.

Opt in explicitly; this writes to staging::

    AB_RUN_MUTATIONS=1 AB_NOTE_TEST_JOB_DISPLAY_ID=<staging job> \\
        pytest tests/integration/test_job_note_update.py -m live -v
"""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta, timezone

import pytest

from ab.api.models.jobs import JobNoteCreateRequest, JobNoteUpdateRequest

pytestmark = pytest.mark.live

TASK_CODE = "PU"


@pytest.fixture(scope="module")
def staging_job(api):
    if os.environ.get("AB_RUN_MUTATIONS", "").strip().lower() not in {"1", "true", "yes", "on"}:
        pytest.skip("set AB_RUN_MUTATIONS=1 to create and complete a staging note")
    job = os.environ.get("AB_NOTE_TEST_JOB_DISPLAY_ID", "").strip()
    if not job:
        pytest.skip("set AB_NOTE_TEST_JOB_DISPLAY_ID to a staging job the test user can write notes on")
    if api._settings.environment != "staging":
        pytest.fail("note writes run against staging only")
    display_id = int(job)
    job_uuid = api.jobs.search(job_display_id=display_id).job_id
    assert job_uuid, "job search must return the job UUID that GET /note filters on"
    return display_id, job_uuid


def _read(api, job_uuid, note_id):
    rows = [n for n in api.notes.list(job_id=job_uuid) if n.note_id == note_id]
    assert len(rows) == 1, f"note {note_id} not returned by notes.list(job_id=...)"
    return rows[0]


def test_job_note_update_completes_and_keeps_other_attributes(api, staging_job):
    display_id, job_uuid = staging_job
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    due = date.today() + timedelta(days=7)

    # 1. Create the test note: no assignees, no notification.
    created = api.jobs.note.create(
        display_id,
        data=JobNoteCreateRequest(
            comments=f"SDK live test: job note update {stamp}. Safe to ignore.",
            task_code=TASK_CODE,
            is_important=True,
            due_date=due,
            send_notification=False,
        ),
    )
    assert created.id
    before = _read(api, job_uuid, created.id)
    assert before.is_completed is False
    assert before.due_date.date() == due
    assert not before.assigned_users

    # 2. Complete it. comments and is_important are sent as they are: the server
    #    overwrites comments and treats an omitted isImportant as false.
    message = api.jobs.note.update(
        display_id,
        str(created.id),
        data=JobNoteUpdateRequest(
            comments=before.comments,
            task_code=TASK_CODE,
            is_important=before.is_important,
            is_completed=True,
        ),
    )
    assert isinstance(message, str) and message

    # 3. Read it back.
    after = _read(api, job_uuid, created.id)
    assert after.is_completed is True

    # Unrelated attributes are untouched.
    unchanged = (
        "comments", "category", "job_id", "franchise_id", "due_date", "is_important",
        "created_by", "created_date", "author", "is_global", "is_shared", "is_job_level",
    )
    for field in unchanged:
        assert getattr(after, field) == getattr(before, field), field
    assert after.franchise_id is not None
    assert not after.assigned_users

    # The note is attributed to the token's user. Staging reads expose no
    # modifier (modifiedBy / modifiyDate stay null after an update), so only the
    # creator can be checked.
    claims = api.notes._client.bearer_claims()
    assert claims is not None
    assert str(after.created_by).lower() in {str(v).lower() for v in claims.payload.values()}

    # 4. The note stays completed; there is no delete route for notes.
