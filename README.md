# LEARNING MANAGEMENT SYSTEM BACKEND

Gracious University Learning Management System — Django REST backend.

## Stack

- Python 3.12 · Django 5 · Django REST Framework
- PostgreSQL (primary datastore)
- Redis (cache + broker + channel layer)
- Celery (background tasks) · Django Channels (WebSockets)
- Daphne (ASGI) · drf-spectacular (OpenAPI)

For the cross-system feature overview, architecture, and local workflow, see
the [system overview](docs/system-overview.md). The frontend is maintained in a
separate repository.

## Local development with Docker Compose

The combined local workspace has a `docker-compose.yml` one level above this
repository; that file is not tracked by the backend repository. If it is
available, run these commands from the workspace root and create the backend
development environment file:

```bash
cp backend/.env.example backend/.env
docker compose up --build
```

On Windows PowerShell, use:

```powershell
Copy-Item backend\.env.example backend\.env
docker compose up --build
```

Compose starts the frontend, backend, PostgreSQL, Redis, Celery worker, and
Celery Beat. The backend container applies migrations at startup. Create an
administrator interactively when required:

```bash
docker compose exec backend python manage.py createsuperuser
```

For development fixtures only, seed sample users, academic structure, course
delivery, and learning data:

```bash
docker compose exec backend python manage.py seed_all
```

`seed_all --reset` deletes seeded data before recreating it; do not use it
against data you need to keep.

## Backend domains

The API is versioned under `/api/v1/`. Its Django apps cover accounts and RBAC,
university structure, academic periods, courses and enrollment, content and
files, announcements and discussions, assignments and peer review, assessments,
grading, analytics, audit, notifications, and calendar events.

OpenAPI endpoints are served at `/api/schema/`, `/api/docs/` (Swagger UI), and
`/api/redoc/`. Notification WebSockets are served through the ASGI application
and use authenticated JWT sessions.

## Tests

With the development requirements installed, run from `backend/`:

```bash
python -m pytest
```

## Academic period rollover

Celery Beat synchronizes the current academic year and semester daily at 00:05
in the configured institutional timezone. It selects periods whose start and
end dates include today (inclusive), updates current flags and statuses, and
preserves the academic records themselves. Keep both the `celery` worker and
`celery-beat` services running for automatic rollover.

The schedule must identify exactly one academic year and one semester across
the system, and the semester must belong to that year and fit within its dates.
If dates leave a gap, overlap, or point to an archived period, synchronization
logs an error and leaves the existing current flags and statuses unchanged.
Correct the dates or archive status in the admin screens; a later run will
apply the corrected schedule. Manual “Set current” actions remain available,
but automatic synchronization will follow the configured dates on its next run.

## Session timeout and peer review

The Security & Policies session-timeout value is enforced as an idle limit for
each login session. Authenticated API requests refresh that session's activity
timestamp; both access-token authentication and refresh-token rotation reject
sessions that have been idle past the configured limit.

Peer review requires the global Feature Flags master switch and lecturer opt-in
on an assignment. After its due date, the system automatically assigns each
on-time submitter up to two submissions to review (excluding their own work).
Reviews are comments only, due one week after the assignment deadline, and do
not affect grades. Students cannot see reviewer or submitter identities; course
staff with grading access can inspect the feedback and assignment mapping. The
Celery Beat service must run for scheduled matching; opening the peer-review
page also initializes matching if the scheduled task has not run yet.

## Deployment notes

**Static files (WhiteNoise).** Production settings (`config.settings.production`)
serve all Django static assets — admin CSS/JS, DRF assets — straight from the
Daphne/ASGI process via WhiteNoise's `CompressedManifestStaticFilesStorage`.
They do **not** go to R2, and the bucket should stay private. Because the
manifest backend needs the collected output, `collectstatic` must run before
startup or admin pages will 404 their assets:

```bash
python manage.py collectstatic --noinput --clear
```

`Dockerfile.prod` already does this at build time; run it again on every deploy
that changes static files. Output lands in `backend/staticfiles/` (ignored by git).

**User uploads (R2).** With `STORAGE_PROVIDER=R2` (see `.env.example`), all user
files — materials, submissions, profile pictures, imports — are stored in the
Cloudflare R2 bucket under the folders `uploads/`, `profiles/`, `materials/`,
and `submissions/`. Uploads and downloads use short-lived presigned URLs, so the
bucket itself must **not** be made publicly readable. `MEDIA_ROOT`/`MEDIA_URL`
are only used by the local dev flow (`STORAGE_PROVIDER=LOCAL`).

