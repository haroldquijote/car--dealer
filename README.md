# Car Dealer System

Small staff-facing car dealer system (inventory, sales, customers) built in Django as a
three-discipline portfolio project: software engineering, data engineering, and DevOps.

## Architecture

```mermaid
flowchart TD
    Staff[Staff browser] -->|HTTPS tunnel| App[Django + Gunicorn on EC2]
    App --> PG[(Postgres on RDS)]
    App --> S3[(Private S3 car photos)]
    App -.errors.-> Sentry[Sentry, optional]
    PG --> Pipe[Nightly pipeline: extract, dbt, tests]
    Pipe -->|only if tests pass| Duck[(DuckDB report file)]
    Duck --> App
    CI[GitHub Actions: lint, tests, browser tests] -->|image| App
```

One Django app on one server, on purpose. The trade-off is downtime if that server
fails. Kubernetes, Airflow, Celery and React are left out: none is justified by one
app and one nightly job.

## Roles and artifacts

| Discipline | Artifacts |
|---|---|
| Software engineering | `dealership/` Django app: Manager, Agent, Customer, Car, CarPhoto, Sale; staff UI for cars + photos, sales, and customers (Manager/Agent managed in admin); services; tests |
| Data engineering | `analytics/` batch pipeline (Python extract, dbt models and data tests, DuckDB), run history, `/reports/` dashboard |
| DevOps | Dockerfile + compose, GitHub Actions (lint, tests, browser tests, image to GHCR, deploy), backups, restore drill, runbook, Terraform for AWS Free plan (EC2 + RDS + ECR + SSM + budget) |

## Status

- [x] Phase 1a: project skeleton (settings, app shell, templates, smoke tests)
- [x] Phase 1b: models + migrations + admin + seed_demo
- [x] Phase 1c: staff UI (dashboard, cars + photos, sales, customers)
- [x] Phase 2: analytics ETL + DuckDB marts + reports dashboard
- [x] Phase 3: Docker, CI, GHCR, self-hosted runner deploy, backups
- [x] Phase 4: AWS Free plan (EC2 + RDS via Terraform)

## Data pipeline

`python manage.py refresh_analytics` runs a daily-style batch pipeline:

```mermaid
flowchart LR
    PG[(App database)] -->|Python extract, one snapshot| RAW[raw tables]
    RAW --> STG[staging views]
    STG --> SALES[sales]
    STG --> INV[inventory_summary]
    STG --> AGENT[agent_performance]
    SALES --> MONTH[monthly_sales]
    SALES --> MAKE[sales_by_make]
    SALES --> AGENT
    MONTH & MAKE & AGENT & INV --> GATE{dbt tests pass?}
    GATE -->|yes| PUB[(analytics.duckdb)] --> UI[/reports/]
    GATE -->|no| KEEP[keep the last good file]
```

- **Data tests:** unique sales, one sale per car, valid references, positive prices,
  no missing months, and report totals that match the app database.
- **Safe publishing:** the new file replaces the old one only if every step passes.
- **Run history:** every run, failed or not, is listed in the admin under *Pipeline runs*.
- **Privacy:** customer email, phone, address and notes are never copied.

### See a failure being caught

```powershell
python manage.py seed_demo
python manage.py refresh_analytics
python manage.py refresh_analytics --demo-bad-record
```

The last command duplicates one sale in a temporary copy. The `unique` test fails, nothing
is published, and `/reports/` still shows the previous data. The app database is not touched.

### Design choices

- **Full rebuild each run:** simple and safe to repeat; it would not suit millions of rows.
- **A timer, not Airflow:** there is one job. Airflow is worth it once several jobs depend
  on each other.
- **Pinned to dbt Core 1.x:** moving to dbt v2 is a separate, later decision.

## Sales rules and time zone

- Sale times are entered and shown in Asia/Manila (`TIME_ZONE`). They are stored in UTC.
- Reports use Manila time too: a sale counts in the month it was made in Manila, and "Last refreshed" is Manila time.
- The monthly charts show every month from the first sale to the month of the last refresh, with zero where nothing sold.
- A sale cannot be dated in the future, and an inactive agent cannot record a new sale.
- A car is Sold exactly when it has a sale that counts (one not cancelled): staff cannot set a car to Sold by hand, and a car with a sale cannot be changed to Available or Reserved.
- **Cancelling:** a manager opens a sale and clicks *Cancel sale*, gives a reason, and confirms. The sale stays in the history, marked Cancelled with who, when and why. The car becomes Available and can be sold again. A cancelled sale leaves the reports, including the month it was made in. Nobody can delete a sale, including in the admin.
- **Customer's agent:** each new sale remembers the customer's agent from before it, including "no agent", and the agent it gave the customer. Correcting the sale's agent in the admin does not change this. Cancelling returns the customer to that agent, or leaves them with no agent. The agent stays as it is if the customer's agent was changed after the sale, if they have a later sale that still counts, if the earlier agent is now inactive, or for sales recorded before this change. The cancel page says what will happen. Changing a sale's customer in the admin forgets the remembered agent.
- **Several sales for one customer:** once all of a run of their sales is cancelled, in any order, the customer ends with the agent from before the first of them, unless staff changed the customer's agent in between.
- **Two sales at once:** if two people try to sell the same car at once, the second sees "This car is already marked as sold." on the form, with nothing else changed.
- **Cancelled sales are locked:** the admin shows them read-only, even to a superuser. A sale that counts can still be corrected.
- **Managers:** a login is a manager if it is in the *Managers* group, or is an active superuser. To make a login a manager, open the admin, go to Users, pick the login, and add it to the *Managers* group. The group is created by the migration with nobody in it.
- **Rollback limit:** migrations `0003` (remembered agents) and `0002` (cancellations) can be reversed only while no sale has ever been cancelled. The reverse is refused otherwise, and nothing is changed. Migrating back to `0001` is refused at `0003`, before anything is dropped. Take a backup before deploying them.
- **CD-20a image:** rolling it back does not reverse the migrations. It cancels sales and handles cancelled sales correctly, but when it cancels a sale it does not return the customer's agent. It runs on the `0003` schema.
- **Image from before CD-20a:** it cannot cancel sales, and it treats a cancelled sale as a sale that counts: its car stays locked as Sold in the car form, and the car page of a resold car returns an error. Recording a sale still works for cars that were never cancelled, but a car with a cancelled sale is refused with "Sale with this Car already exists".
- **Remembered agents:** an agent that a sale remembers (as its earlier agent, or as the agent it gave the customer) can't be deleted, because the sale protects it. Staff can see these fields in the admin, read-only, but can't edit them.

## Layout

```
config/          Django project (settings/base, dev, prod; urls; wsgi)
dealership/      Main Django app (models, views, templates, tests, commands)
analytics/       Reporting pipeline (etl.py, dbt/ project), report queries, /reports/ view
templates/       Global templates (base, registration, dealership, analytics)
static/          Shared styles (css/site.css), the car page script (js/car.js) and the IBM Plex Sans font files
data/            Generated report database (analytics.duckdb), gitignored
media/           Uploaded car photos, gitignored; served at /media/ to logged-in users only
Dockerfile       Production image (python:3.12-slim, Gunicorn, non-root user)
docker-compose.yml  db (Postgres 17) + web stack with named volumes
docker/          Container entrypoint (runs migrations)
scripts/         Backup, restore, restore drill and browser-test runner
e2e/             Playwright browser tests
docs/runbook.md  Deployment, runner, HTTPS tunnel, cron, backup/restore runbook
docs/aws-runbook.md  AWS Free plan (EC2 + RDS) deploy, verify, costs, destroy
infra/terraform/     Terraform: VPC, EC2 t4g.micro, RDS Postgres 17, ECR, SSM, OIDC roles, budget
docker-compose.aws.yml  Web-only compose used on the AWS host (RDS instead of compose db)
.github/workflows/ci.yml  Lint, test, browser test, GHCR build, self-hosted deploy, ECR push + SSM deploy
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

`seed_demo` skips a database that already has data. To replace older demo cars with the ones that have real photos,
run `python manage.py seed_demo --reset`. It **deletes all dealership data first**, so use it only on a local or demo setup.

Browser tests start a throwaway Docker stack (production settings) and remove it afterwards:

```powershell
pip install -r requirements-e2e.txt
playwright install chromium
python scripts/e2e.py
```

Copy `.env.example` to `.env` and set a real `SECRET_KEY` for anything beyond local dev.

## Demo photo credits

The demo car photos in `dealership/demo_photos/` come from Wikimedia Commons. `credits.json` lists the source,
photographer, licence and edits of each one. The edited photos keep the licence of the original (CC BY-SA, CC BY or CC0),
not the licence of this project's code. Two demo cars of the same model share one photo.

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

## Deploy to AWS (Free plan)

Terraform in `infra/terraform/` creates a small ARM EC2 host, a private RDS
Postgres 17 database, an ECR repository, SSM parameters, a private S3 bucket for car photos, GitHub OIDC roles, and
a monthly budget alert. Pushing to `main` builds to ECR and deploys through SSM
(no SSH, no long-lived AWS keys). `docs/aws-runbook.md` has the steps, cost
notes, quick-tunnel URL command, and teardown (`terraform destroy`).

## Environment variables

| Variable | Purpose | Default |
|---|---|---|
| `SECRET_KEY` | Django secret key | dev-only insecure fallback (prod requires it) |
| `DATABASE_URL` | Database connection (sqlite locally, Postgres in prod) | `sqlite:///db.sqlite3` |
| `ALLOWED_HOSTS` | Comma-separated hosts | dev: `localhost,127.0.0.1`; prod: empty, so it must be set |
| `MEDIA_BUCKET` | Private S3 bucket for car photos (written by Terraform on AWS) | empty: local disk |
| `SENTRY_DSN` | Sentry error reporting; no request or customer data is sent | empty: off |
| `DB_HOST` | Postgres host for `docker-compose.aws.yml` (RDS endpoint; written by Terraform) | none (required there) |
| `LOG_LEVEL` | Root log level (prod) | `INFO` |
| `ANALYTICS_DB_PATH` | DuckDB report database file (gitignored) | `data/analytics.duckdb` |
| `POSTGRES_PASSWORD` | Database password for the compose `db` service (docker compose only) | `car_dealer` |
| `DJANGO_SECURE_COOKIES` | Secure flag for session/CSRF cookies in prod | `True` (set `false` only for local Docker over HTTP) |
| `WEB_IMAGE` | Image used by compose `web` service (docker compose only) | local build (`car-dealer-web:local`); CI deploys pass the GHCR tag |
