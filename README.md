# Car Dealer System

Small staff-facing car dealer system (inventory, sales, trade-ins, financing, payments)
built in Django as a three-discipline portfolio project: software engineering, data
engineering, and DevOps.

## Roles and artifacts

| Discipline | Artifacts |
|---|---|
| Software engineering | `dealership/` Django app: Manager, Agent, Customer, Car, CarPhoto, Sale; staff CRUD; services; tests |
| Data engineering | (planned) analytics ETL + DuckDB marts + `/reports/` dashboard |
| DevOps | (planned) Dockerfile + compose, GitHub Actions, backups/restore, AWS phase last |

## Status

- [x] Phase 1a: project skeleton (settings, app shell, templates, smoke tests)
- [x] Phase 1b: models + migrations + admin + seed_demo
- [x] Phase 1c: staff UI (dashboard, cars + photos, sales, customers)
- [ ] Phase 2: analytics ETL + DuckDB marts + reports dashboard
- [ ] Phase 3: Docker, CI, GHCR, self-hosted runner deploy, backups
- [ ] Phase 4: AWS Free plan (EC2 + RDS via Terraform)

## Layout

```
config/          Django project (settings/base, dev, prod; urls; wsgi)
dealership/      Main Django app (models, views, templates, tests, commands)
templates/       Global templates (base, registration, dealership)
static/          Static assets
```

## Quickstart (PowerShell)

```powershell
.\.venv\Scripts\Activate.ps1
python manage.py migrate
python manage.py seed_demo
python manage.py createsuperuser
python manage.py runserver
python manage.py test dealership
ruff check .
```

Copy `.env.example` to `.env` and set a real `SECRET_KEY` for anything beyond local dev.

## Environment variables

| Variable | Purpose | Default |
|---|---|---|
| `SECRET_KEY` | Django secret key | dev-only insecure fallback (prod requires it) |
| `DATABASE_URL` | Database connection (sqlite locally, Postgres in prod) | `sqlite:///db.sqlite3` |
| `ALLOWED_HOSTS` | Comma-separated hosts (prod) | `localhost,127.0.0.1` |
| `LOG_LEVEL` | Root log level (prod) | `INFO` |
