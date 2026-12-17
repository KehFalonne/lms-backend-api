# GU-LMS System Overview

GU-LMS is Gracious University's web-based learning management system. It brings
academic administration, course delivery, assessment, grading, and student
learning activity into one application.

> **Project status:** Development environment. No production deployment has
> been performed.

## What the system includes

- **Identity and access:** user accounts, JWT-backed sessions, role-based
  permissions, user profiles, and session idle-timeout enforcement.
- **Institutional administration:** faculties, departments, programmes,
  academic years, semesters, users, roles, permissions, feature flags, and
  institution settings.
- **Course delivery:** course catalogue, course offerings, instructor
  assignments, enrollment and rosters, course materials, and announcements.
- **Teaching and learning:** assignments, submissions, optional peer review,
  assessments and question banks, computer-based tests, grading, grade appeals,
  discussions, calendar events, and notifications.
- **Operations and oversight:** role-aware dashboards, analytics, audit logs,
  and administrative shortcuts. The admin dashboard groups matching recent
  audit events, shows instructor staffing status, and previews five offerings.
- **Institution branding:** an administrator can upload or remove the
  institution logo from Settings; the sidebar falls back to the default mark
  when no logo is configured. PNG, JPEG, and WebP files up to 5 MB are
  supported.

The seeded roles are Super Administrator, University Administrator, Faculty
Administrator, Dean, Department Administrator, Head of Department, Lecturer,
Teaching Assistant, Student, and Parent / Guardian. Permissions determine
which screens and actions each account can use; backend authorization remains
the enforcement boundary.

## Architecture

```text
Browser ── UI ───────────────> Next.js frontend
Browser ── REST / WebSocket ─> Django REST / Channels (ASGI)
                                ├── PostgreSQL: application records
                                ├── Redis: cache, Channels, Celery broker
                                ├── Celery worker + Beat: background/scheduled work
                                └── File storage: local development or S3-compatible storage
```

The frontend is a Next.js App Router application. The backend exposes the
versioned REST API under `/api/v1/` and authenticated notification WebSockets.
The API schema and interactive documentation are generated with
drf-spectacular.

## Local development

The backend and frontend are maintained in separate Git repositories. The
current combined local workspace also contains a root-level `docker-compose.yml`
that runs both repositories with PostgreSQL, Redis, Celery, and the web
applications. That compose file is outside both Git roots, so it is not included
when either repository is cloned by itself.

When that local compose file is available, create the backend development
environment file from the workspace root:

```powershell
Copy-Item backend\.env.example backend\.env
docker compose up --build
```

The backend container applies migrations at startup. The frontend is available
at `http://localhost:3000`; the backend API is at `http://localhost:8000/api/v1/`.
Interactive API documentation is available at `/api/docs/` (Swagger UI) and
`/api/redoc/`; the schema is at `/api/schema/`.

Create an administrator interactively when needed:

```powershell
docker compose exec backend python manage.py createsuperuser
```

For disposable local development data, run:

```powershell
docker compose exec backend python manage.py seed_all
```

`seed_all` creates sample academic and course data and is safe to rerun. Its
`--reset` option deletes seeded data before recreating it; use that option only
with a local development database.

The compose file uses development defaults. Do not reuse its database
credentials, debug settings, or local storage configuration for production.

## Security and privacy

- Keep private course, assessment, grade, profile, and administration data
  behind authentication and backend permission checks.
- SEO `noindex` and `robots.txt` directives are crawler guidance, **not access
  control**.
- In production, user uploads should use private object storage and
  short-lived presigned URLs. Do not make the storage bucket publicly readable.
- Audit records are intended to capture sensitive administrative and security
  events. Configure retention and fail-closed behavior deliberately.

## Search visibility

Only the public landing page is currently intended for indexing. Authentication
and signed-in routes are marked `noindex`; private route prefixes are excluded
from `robots.txt`. The sitemap contains only the public landing page.

The school's planned production domain is `https://gueduc.org`. Set
`NEXT_PUBLIC_SITE_URL` to the deployed HTTPS origin before building the
frontend. This enables canonical URLs, absolute social-image URLs, and the
sitemap's public URL. No public course or programme catalogue is currently
exposed for indexing.

## Repository map

```text
backend/   Django APIs, domain models, services, tasks, and tests
frontend/  Next.js routes, features, components, and browser tests
```

The frontend has its own README for its local setup and test commands. Backend
operations and additional details are documented in [the backend README](../README.md).
