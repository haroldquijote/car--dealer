# Car Dealer System

Small staff-facing car dealer system (inventory, sales, trade-ins, financing, payments)
built in Django as a three-discipline portfolio project: software engineering, data
engineering, and DevOps.

## Roles and artifacts

| Discipline | Artifacts |
|---|---|
| Software engineering | `dealership/` Django app: Manager, Agent, Customer, Car, CarPhoto, Sale; staff CRUD; services; tests |
| Data engineering | `analytics/` package (DuckDB marts + ETL), `refresh_analytics` command, `/reports/` dashboard |
| DevOps | Dockerfile + compose, GitHub Actions (lint, tests, image to GHCR, deploy), backups/restore scripts, runbook; AWS phase (EC2 + RDS via Terraform) last |

## Status

- [x] Phase 1a: project skeleton (settings, app shell, templates, smoke tests)
- [x] Phase 1b: models + migrations + admin + seed_demo
- [x] Phase 1c: staff UI (dashboard, cars + photos, sales, customers)
- [x] Phase 2: analytics ETL + DuckDB marts + reports dashboard
- [x] Phase 3: Docker, CI, GHCR, self-hosted runner deploy, backups
- [ ] Phase 4: AWS Free plan (EC2 + RDS via Terraform)

## Layout

```
config/          Django project (settings/base, dev, prod; urls; wsgi)
dealership/      Main Django app (models, views, templates, tests, commands)
analytics/       Analytics app (DuckDB ETL, report queries, /reports/ view, refresh_analytics command)
templates/       Global templates (base, registration, dealership, analytics)
static/          Static assets
data/            Generated report database (analytics.duckdb), gitignored
Dockerfile       Production image (python:3.12-slim, Gunicorn, non-root user)
docker-compose.yml  db (Postgres 17) + web stack with named volumes
docker/          Container entrypoint (runs migrations)
scripts/         Backup and restore scripts
docs/runbook.md  Deployment, runner, HTTPS tunnel, cron, backup/restore runbook
.github/workflows/ci.yml  Lint, test, GHCR build, self-hosted deploy
```

## Quickstart (PowerShell)

```powershell
.\.venv\Scripts\Activate.ps1
python manage.py migrate
python manage.py seed_demo
python manage.py refresh_analytics
python manage.py createsuperuser
python manage.py runserver
python manage.py test dealership analytics
ruff check .
```

Copy `.env.example` to `.env` and set a real `SECRET_KEY` for anything beyond local dev.

## Run with Docker

```powershell
$env:DJANGO_SECURE_COOKIES = "false"   # local HTTP only
docker compose up -d --build
docker compose exec web python manage.py seed_demo --reset
docker compose exec web python manage.py refresh_analytics
docker compose exec web python manage.py createsuperuser
```

Then open http://localhost:8000/. See `docs/runbook.md` for CI/CD, server
deployment, Cloudflare Tunnel, cron jobs, and backup/restore.

## Environment variables

| Variable | Purpose | Default |
|---|---|---|
| `SECRET_KEY` | Django secret key | dev-only insecure fallback (prod requires it) |
| `DATABASE_URL` | Database connection (sqlite locally, Postgres in prod) | `sqlite:///db.sqlite3` |
| `ALLOWED_HOSTS` | Comma-separated hosts (prod) | `localhost,127.0.0.1` |
| `LOG_LEVEL` | Root log level (prod) | `INFO` |
| `ANALYTICS_DB_PATH` | DuckDB report database file (gitignored) | `data/analytics.duckdb` |
| `POSTGRES_PASSWORD` | Database password for the compose `db` service (docker compose only) | `car_dealer` |
| `DJANGO_SECURE_COOKIES` | Secure flag for session/CSRF cookies in prod | `True` (set `false` only for local Docker over HTTP) |
| `WEB_IMAGE` | Image used by compose `web` service (docker compose only) | local build (`car-dealer-web:local`); CI deploys pass the GHCR tag |
