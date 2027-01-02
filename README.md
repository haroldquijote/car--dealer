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
- A car is Sold exactly when it has a sale that counts (one not cancelled): staff cannot set a car to Sold by hand, and a car with a sale cannot be changed to Available.
- **Reserved is not set by hand.** A car is Reserved exactly while a current reservation holds it (see *Reservations* below). The car form and the admin do not offer Reserved. A car with an old hand-set Reserved label shows as Available everywhere, and can be sold or reserved.
- **Cancelling:** a manager opens a sale and clicks *Cancel sale*, gives a reason, and confirms. The sale stays in the history, marked Cancelled with who, when and why. The car becomes Available and can be sold again. A cancelled sale leaves the reports, including the month it was made in. Nobody can delete a sale, including in the admin.
- **Customer's agent:** each new sale remembers the customer's agent from before it, including "no agent", and the agent it gave the customer. Correcting the sale's agent in the admin does not change this. Cancelling returns the customer to that agent, or leaves them with no agent. The agent stays as it is if the customer's agent was changed after the sale, if they have a later sale that still counts, if the earlier agent is now inactive, or for sales recorded before this change. The cancel page says what will happen. Changing a sale's customer in the admin forgets the remembered agent.
- **Several sales for one customer:** once all of a run of their sales is cancelled, in any order, the customer ends with the agent from before the first of them, unless staff changed the customer's agent in between.
- **Two sales at once:** if two people try to sell the same car at once, the second sees "This car is already marked as sold." on the form, with nothing else changed.
- **Cancelled sales are locked:** the admin shows them read-only, even to a superuser. A sale that counts can still be corrected.
- **Managers:** a login is a manager if it is in the *Managers* group, or is an active superuser. To make a login a manager, open the admin, go to Users, pick the login, and add it to the *Managers* group. The group is created by the migration with nobody in it. Roles are explained in *Staff logins and roles* below.
- **Rollback limit:** migrations `0003` (remembered agents) and `0002` (cancellations) can be reversed only while no sale has ever been cancelled. The reverse is refused otherwise, and nothing is changed. Migrating back to `0001` is refused at `0003`, before anything is dropped. Take a backup before deploying them.
- **Reservations (`0005`):** the migration only adds the reservations table, and changes no existing data. Older code keeps running with the table in place. Reversing it deletes every reservation, so take a backup first. Rolling back the code (to any image from before CD-21) also leaves reservations unused: older code ignores them, so a held car can be sold to anyone, and cars with an old hand-set Reserved label show Reserved again. Before rolling back, list the current reservations (admin, Reservations, with *ended how* empty and an end date of today or later) and tell the staff which cars are held and for whom.
- **CD-20a image:** rolling it back does not reverse the migrations. It cancels sales and handles cancelled sales correctly, but when it cancels a sale it does not return the customer's agent. It runs on the `0003` schema.
- **Image from before CD-20a:** it cannot cancel sales, and it treats a cancelled sale as a sale that counts: its car stays locked as Sold in the car form, and the car page of a resold car returns an error. Recording a sale still works for cars that were never cancelled, but a car with a cancelled sale is refused with "Sale with this Car already exists".
- **Remembered agents:** an agent that a sale remembers (as its earlier agent, or as the agent it gave the customer) can't be deleted, because the sale protects it. Staff can see these fields in the admin, read-only, but can't edit them.

## Car details, search and pages

- **VIN:** exactly 17 letters and numbers, with no I, O or Q. Spaces at the ends are removed, and small letters are saved as capitals, so a VIN typed in small letters can't add a car twice. Cars with no standard 17-character VIN (for example a surplus import with a short chassis number) can't be added. The check digit is not checked, because many cars sold outside North America don't use one.
- **Year:** from 1981 to next year, in Manila time. Next year is allowed because new models are sold early.
- **Price:** above zero.
- **Where it is checked:** the car form, the admin and the database. The database checks the VIN, the year from 1981, and the price. The database does not check the newest year, because it moves every year. The form and the admin check it, and migration `0006` checks it once for the cars already saved.
- **Search:** the car, customer and sales lists have a search box. The typed words are split on spaces, and every word must match something in the record, in any case. Cars: make, model, VIN, colour and year. Customers: name, email, phone and agent. Sales: the car's make, model, year and VIN, the customer and the agent. Cancelled sales are still listed. A phone number matches however it is typed (`0917...`, `+63 917...`, with spaces, dashes or brackets). Each group of digits is matched by itself, so `Team 2 0919 222 3333` finds Team 2 by its name and phone, and `0917 4567` finds every number that contains both parts. A typed `+63` is read as the country code, and so is `0063` or `63` before a whole number. Any other digits are matched as typed, so `634` finds a number that contains 634.
- **Search and agents:** an agent searches only its own customers and sales. A search for another agent's record gives the same "nothing found" message as a name that does not exist.
- **Pages:** each list shows 20 records per page, with Previous, Next and page numbers. Page links keep the search and the status filter. A new search starts at page 1. A page number that is too high shows the last page; zero, negative or not a number shows the first page.
- **Existing cars (`0006`):** the migration checks every saved car before it changes anything. Demo cars with a VIN of `DEMO` and 13 digits become `DEM0` and the same 13 digits, and keep their sales, reservations and photos. Any other car that breaks a rule, including a year after next year, stops the update: nothing is changed, and the error lists each car and what is wrong. Correct those cars in the older version, then update again. On PostgreSQL the whole change is one transaction.
- **Reversing `0006`** drops the three database checks. The converted demo VINs stay converted.

## Reservations

A reservation holds a car for one customer for 7 days. It is made on the car page, by *Reserve*.

- **Dates:** the last day held is 7 days after the day it was made, in Manila time. Reserved on Jan 1 means held through Jan 8, and free from 12:00 AM on Jan 9. Nothing has to run for the car to become free: the site checks the date each time it shows a car, and each report refresh does too.
- **One at a time:** a car has at most one open reservation. A sold car can't be reserved. A customer may have several cars reserved.
- **Sale:** only the customer the car is reserved for can buy it, under the usual sale rules. A sale to anyone else is refused with "This car is reserved for another customer.", without saying who the holder is. When the reserved customer buys the car, the reservation ends, recorded as sold.
- **Extend:** only a manager, to a later date, with no maximum. An ended reservation can't be extended.
- **Release:** a manager can release any reservation. An agent can release only one under its own name. The car is free at once. The car page asks first.
- **After a release or the end date,** an agent can't reserve that car again for the same customer. Only a manager can. Whichever agent made the earlier one. The refusal says to ask a manager, and does not name anyone.
- **Cancelling a sale does not bring a reservation back.** The car is Available and the reservation stays in the history.
- **If an agent is made inactive,** its reservations stay until their end date. A manager can release them.
- **History:** reservations are never deleted, including in the admin. Each one records who made it, when, and how and by whom it ended. A lapsed reservation that nobody ended is recorded as *expired*, with no person. The admin can show reservations but not add, change or delete them.
- **Who sees what:** everyone sees that a car is Reserved and until when. An agent sees who it is for only when the reservation is under its own name or the customer is its own. A manager sees it always.
- **Demo data:** `seed_demo` makes six reservations. They have no maker login, because the demo creates no logins, so their *made by* is empty.

## Staff logins and roles

Each person signs in with their own login. What a login can do depends on its role:

| | Agent | Manager |
|---|---|---|
| See cars | All | All |
| Add or edit cars, prices and photos | No | Yes |
| See sales | Their own | All |
| Record a sale | Under their own name, for cars assigned to them, to their own customers | For any active agent assigned to the car |
| Reserve a car | Under their own name, for cars assigned to them, for their own customers | For any customer, under any active agent assigned to the car |
| Extend a reservation | No | Yes |
| Release a reservation | Only their own | Any |
| Cancel a sale | No | Yes |
| See and edit customers | Their own | All |
| Add a customer | Yes, always as their own | Yes, for any agent |
| Change a customer's agent | No | Yes |
| See reports | No | Yes |

- **Manager:** a login in the *Managers* group, or an active superuser. Managers see everything, not only their own team.
- **Agent:** a login linked to one active agent. The link is the *Login* field on the agent's page in the admin. One login is linked to at most one agent.
- **No role:** a login that is neither sees only a "Not set up yet" page, on every page including reports and photos. It can still log out. Making an agent inactive stops its login on the next page.
- **Other people's records:** an agent opening another agent's customer or sale gets "not found", so it does not reveal that the record exists. Manager-only pages show "Managers only".
- **Sold cars:** an agent sees that a car is sold. The buyer, price and sale link show only for the agent's own sale.
- **Customers who changed agent:** the earlier agent still sees its own sale, with the customer's name but no link. An agent sees only the sales it made on a customer's page.
- **Customers already in the system:** a phone number matches however it is typed (`0917...`, `+63 917...`, `63917...`, with spaces, dashes or brackets), and an email matches in capitals or small letters. An agent who adds or edits a customer that matches another customer is refused: "A customer with this phone number or email is already in the system. Please ask a manager." The message does not say who the customer is. A manager sees a warning and can press *Save anyway* on the same form, because family members can share a number. Agents must enter a phone number or an email.
- **Failed logins:** after 5 wrong passwords for one username within 15 minutes, that username is blocked for 15 minutes, even with the right password. This covers the site login and the admin login. The message is the same whether or not the username exists. The count is kept in the `FailedLogin` table (names only, never passwords) so both server processes share it. A superuser clears a block in the admin, under *Failed logins*, by deleting the rows.
- **Passwords:** the "forgot password" pages are removed, because the site has no email set up. Logging in, logging out and changing your own password still work. A superuser resets a password in the admin.
- **Admin:** the admin does not follow these rules. Agent logins must not have *Staff status*.

### Set up an agent login

1. Open the admin, go to **Users**, and choose **Add user**. Enter a username and a password. Leave *Staff status* off.
2. Go to **Agents**, open the agent, and pick the user in the **Login** field. Save. The agent must be active. Only a superuser can change this field.
3. Sign in as that user. The dashboard shows the agent's own recent sales.

To unlink a login, clear **Login** on the agent. A login that is not a manager and is not linked to an agent stops working until it is linked. A superuser login is not affected.

### Rollback

1. Turn off the agent logins first. In the admin, go to **Users**, open each agent's login, and untick **Active**. Deactivate these users; do not delete them, and keep them deactivated while the older version runs. The older version has no role limits, so a working agent login would see everything. Clearing **Login** on the agent or making the agent inactive does not protect anything on the older version.
2. Revert the commit. The older version runs with the new column and table in place, so migration `0004` can stay.
3. Reversing `0004` deletes the links between logins and agents and the failed-login table. Nothing else of value is lost.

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

Browser tests start a throwaway Docker stack (production settings) and remove it afterwards. The stack gets a superuser (the manager login) and an agent login linked to one seeded agent, both with test-only passwords. `python scripts/e2e.py up` leaves the stack running and prints both logins:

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
