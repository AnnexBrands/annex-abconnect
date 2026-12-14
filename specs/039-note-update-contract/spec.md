# 039 — Note update contract (handoff)

**Status:** implemented in 0.3.2 (see Implementation notes). **Requested by:** a downstream consumer. **Target release:** 0.3.2.
**Scope rule:** fix only what is below. Every other notes behaviour stays as it is.

## Problem

Two update routes do not match the API's real contract.

1. `PUT /api/job/{jobDisplayId}/note/{id}` binds the server's `TaskNoteModel`, which **requires `taskCode`** (and `comments`). The SDK's `JobNoteUpdateRequest` (`ab/api/models/jobs.py`) has no `taskCode` and forbids extra fields, so this route **cannot be called successfully from the SDK**:
   - Without `taskCode`: HTTP 400 `{"taskCode":["You should select Task Code"]}`.
   - With `taskCode`: pydantic `extra_forbidden`, raised before the request is sent.
2. `PUT /api/note/{id}` and `PUT /api/job/{jobDisplayId}/note/{id}` answer `200 text/plain` with the body `Saved successfully.` (swagger: `string`). The routes declare `response_model="GlobalNote"` / `"JobNote"`, so a successful update raises `RequestError` ("not valid JSON"). Callers catch that error to detect success.

Both were reproduced against staging on 2026-12-13.

## Why it matters

The job-scoped update is the only note write that records the acting user as `ModifiedBy` while preserving the note's assignees. The global `PUT /api/note/{id}` records no modifier and deletes any assignee left out of the body. The downstream consumer needs the job route for completing and reopening notes.

## Required changes

1. `JobNoteUpdateRequest`:
   - `comments: str` required, 1–8000 characters. The server overwrites comments on every PUT.
   - `task_code: str` required, `alias="taskCode"`.
   - Keep `is_important` and `is_completed` optional.
   - Optional `due_date` (`dueDate`, a date), to match `InitialNoteModel`.
2. `JobNoteCreateRequest`: add an optional `is_completed` (`isCompleted`). Make `due_date` a `date`, to match `InitialNoteModel`.
3. Routes:
   - `ab/api/endpoints/notes.py` `_UPDATE` → `response_model="str"`.
   - `ab/api/endpoints/jobs/note.py` `_UPDATE` → `response_model="str"`.
   - Both methods return the server's message string.
4. Docstrings:
   - `jobs.note.update`: the server sets `ModifiedBy` from the token, updates only comments, isImportant and isCompleted, and leaves assignees untouched.
   - `notes.update`: it is a full replace; an omitted `assignedUsers` deletes the assignees; it records no modifier.

## Tests

- Model tests:
  - `JobNoteUpdateRequest` requires `taskCode` and `comments`, and serializes the `taskCode` alias.
  - The extra-field rule still holds for unknown keys.
- Unit tests: both update methods return `str` when the mocked response is `text/plain`.
- Live test (`live` marker, staging, `AB_RUN_MUTATIONS=1`):
  1. Create a job note.
  2. `jobs.note.update(..., is_completed=True)`.
  3. Read it back through `notes.list(job_id=...)` and check `isCompleted`.
  4. Close it.
- `FIXTURES.md`: record the plain-text update response.

## Acceptance

- `pytest -m "not live"` and `ruff` are green.
- The live test passes on staging.
- `CHANGELOG.md` has a 0.3.2 entry naming both fixes.
- A consumer's workaround (catching `RequestError` on HTTP 200) can be deleted once it pins 0.3.2; that follow-up belongs to the consumer.

## Out of scope

- `CodeResolver` null caching and its fixed production host (tracked separately).
- Any change to how notes are listed.
- New endpoints.

## Implementation notes (0.3.2)

- `JobNoteCreateRequest` matches `TaskNoteModel` field for field (a unit test checks
  it against the bundled Swagger), so it also gains the optional `job_id`.
- Plain-text success bodies: `HttpClient.request(text_ok=True)` returns a 2xx body
  that is not JSON as text. `BaseEndpoint._request` sets it only for routes whose
  response model is `str`; every other route still raises `RequestError`.
- `examples/notes.py` updates the note it created instead of a fixed note, and both
  note examples read the note back after the update.

### Live findings (8_01 staging, 2026-12-13)

Exercised on test notes created for this purpose, without assignees, and left
completed. `tests/integration/test_job_note_update.py` repeats the job-route check.

| Behaviour | Observed |
|---|---|
| `jobs.note.update` / `notes.update` response | `200 text/plain` `Saved successfully.` |
| `jobs.note.update` with `is_completed=True` | `isCompleted` reads back `true` |
| Omitted `isImportant` or `isCompleted` on `jobs.note.update` | Reset to `false` (an omitted `isCompleted` reopens the note) |
| `dueDate` on `jobs.note.update` | Accepted, not applied; the stored due date is kept |
| Category, due date, franchise, creator, created date on `jobs.note.update` | Unchanged |
| `notes.update` (full replace, no `assignedUsers`) | `franchiseID` cleared to null; no modifier recorded |
| `modifiedBy` / `modifiyDate` after either update | Null in `GET /note` and `GET /job/{jobDisplayId}/note/{id}` |
| `createdBy` | The token's user |
| Timestamps | ISO 8601 without a UTC offset; the SDK keeps them naive |

**Divergence from this spec:** the Problem section says the job-scoped update
records the acting user as `ModifiedBy`. No note read shows a modifier after
either update, so the SDK docstrings do not claim it. The assignee behaviour
(job route keeps them; global route deletes omitted ones) is taken from this
spec's reproduction; the 0.3.2 live checks use notes without assignees.
