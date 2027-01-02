# Deployment Runbook

This runbook covers the Phase 3 DevOps setup: running the stack locally with
Docker, the GitHub Actions pipeline, deploying to a server with a self-hosted
runner, HTTPS with Cloudflare Tunnel, scheduled jobs, and backups/restores.

## What runs

`docker-compose.yml` defines two services:

| Service | Image | Purpose |
|---|---|---|
| `db` | `postgres:17-alpine` | PostgreSQL database, data in volume `car-dealer_pgdata` |
| `web` | built from `Dockerfile`, or `WEB_IMAGE` when set | Gunicorn + Django (`config.settings.prod`), static files via WhiteNoise |

`web` mounts two named volumes: `car-dealer_media` (`/app/media`, uploaded car
photos) and `car-dealer_analytics` (`/app/data`, the DuckDB report database).
On start the container runs `python manage.py migrate --noinput` through
`docker/entrypoint.sh`, then starts Gunicorn.

Health endpoints: `/healthz/` returns `200 {"status": "ok"}` after a database
round-trip (`503` if the database is unreachable); the `web` healthcheck in
compose calls it.

## Run locally with Docker (PowerShell)

```powershell
Copy-Item .env.example .env   # once; set a real SECRET_KEY
$env:DJANGO_SECURE_COOKIES = "false"   # local HTTP only; see note below
docker compose up -d --build
docker compose ps
docker compose exec web python manage.py seed_demo --reset
docker compose exec web python manage.py refresh_analytics
docker compose exec web python manage.py createsuperuser
```

Open http://localhost:8000/healthz/ and http://localhost:8000/ and log in.

- `DJANGO_SECURE_COOKIES=false` is needed only because local Docker serves
  plain HTTP; production stays `true` (compose default) and runs behind HTTPS.
- On Linux/macOS: `DJANGO_SECURE_COOKIES=false docker compose up -d --build`.
- Stop with `docker compose down`. Add `-v` to also delete the database, media,
  and analytics volumes.

## CI pipeline (`.github/workflows/ci.yml`)

| Job | When | What it does |
|---|---|---|
| `lint` | every push and PR | `ruff check .` and `ruff format --check .` |
| `test` | every push and PR | starts Postgres 17 service, checks `makemigrations --check --dry-run`, runs `python manage.py test dealership analytics` |
| `e2e` | every push and PR, after `lint` and `test` | starts the Docker stack and runs the browser tests; a failure blocks `build` |
| `build` | push to `main` | builds `Dockerfile`, pushes to GHCR as `ghcr.io/<owner>/<repo>:latest` and `:<commit-sha>` |
| `deploy` | push to `main`, only if repo variable `DEPLOY_ENABLED=true` | logs in to GHCR, updates `/opt/car-dealer`, pulls the new image, restarts `web` |

## One-time GitHub setup

1. Create an empty GitHub repository (e.g. `car-dealer`) and push `main`:

   ```powershell
   git remote add origin https://github.com/<owner>/car-dealer.git
   git push -u origin main
   ```

2. Watch the first workflow run under the repo's **Actions** tab. The image
   name for GHCR is `ghcr.io/<owner>/<repo>` (lowercased automatically).
3. If the `build` job cannot push, check **Settings -> Actions -> General ->
   Workflow permissions** and make sure workflows can write packages.

## Production server setup (self-hosted runner)

Target: a small Linux VM (1 vCPU / 1 GB RAM is enough) with Docker Engine +
Compose plugin and `git`. No app build happens on the server; it pulls images.

1. Create a user `deploy` and add it to the `docker` group, then reconnect so
   the group applies:

   ```bash
   sudo useradd -m -s /bin/bash deploy
   sudo usermod -aG docker deploy
   ```

2. Create the deployment directory owned by `deploy` and clone the repo:

   ```bash
   sudo mkdir -p /opt/car-dealer
   sudo chown deploy:deploy /opt/car-dealer
   sudo -u deploy git clone https://github.com/<owner>/car-dealer.git /opt/car-dealer
   ```

3. Create `/opt/car-dealer/.env` (owned by `deploy`, mode `600`). This file is
   untracked and survives every deploy:

   ```
   SECRET_KEY=<long random string>
   POSTGRES_PASSWORD=<strong database password>
   ALLOWED_HOSTS=cars.example.com
   LOG_LEVEL=INFO
   DJANGO_SECURE_COOKIES=true
   WEB_IMAGE=ghcr.io/<owner>/car-dealer:latest
   ```

   Generate secrets with e.g.
   `python3 -c "import secrets; print(secrets.token_urlsafe(50))"`.
   If a value contains `$`, wrap it in single quotes (`KEY='a$b'`) so Docker
   Compose does not treat it as a variable reference. `DATABASE_URL` and
   `ANALYTICS_DB_PATH` are set by compose; do not set them in `.env`.

4. Register the self-hosted runner as the `deploy` user: GitHub repo
   **Settings -> Actions -> Runners -> New self-hosted runner** (Linux x64),
   run the download commands as `deploy`, then:

   ```bash
   ./config.sh --url https://github.com/<owner>/car-dealer --token <runner-token> --labels linux --name prod-1
   sudo ./svc.sh install deploy
   sudo ./svc.sh start
   ```

5. In **Settings -> Secrets and variables -> Actions -> Variables** add
   `DEPLOY_ENABLED=true` (optional `DEPLOY_DIR`, default `/opt/car-dealer`).
6. Push a commit to `main` (or re-run the workflow). The `deploy` job fetches
   the latest code, pulls the new image, and restarts `web`. The entrypoint
   applies migrations automatically.
7. First-time data setup on the server:

   ```bash
   cd /opt/car-dealer
   docker compose exec web python manage.py createsuperuser
   # optional, for a portfolio demo with sample data:
   docker compose exec web python manage.py seed_demo
   docker compose exec web python manage.py refresh_analytics
   ```

## HTTPS with Cloudflare Tunnel

Cloudflare Tunnel publishes the app over HTTPS without opening inbound ports on
the server. TLS terminates at Cloudflare, so production keeps
`DJANGO_SECURE_COOKIES=true` (safe cookies over HTTPS). `prod.py` trusts the
`X-Forwarded-Proto` header from the tunnel.

1. Install `cloudflared` on the server and authenticate:
   `cloudflared tunnel login`
2. Create the tunnel: `cloudflared tunnel create car-dealer`
3. Point DNS at it: `cloudflared tunnel route dns car-dealer cars.example.com`
4. Create `/etc/cloudflared/config.yml`:

   ```yaml
   tunnel: <tunnel-id>
   credentials-file: /root/.cloudflared/<tunnel-id>.json
   ingress:
     - hostname: cars.example.com
       service: http://localhost:8000
     - service: http_status:404
   ```

5. Install as a service: `sudo cloudflared service install` (or
   `sudo systemctl enable --now cloudflared`).
6. Set `ALLOWED_HOSTS=cars.example.com` in `/opt/car-dealer/.env` and restart:
   `docker compose up -d`.
7. Verify https://cars.example.com/healthz/ returns `{"status": "ok"}`.

## Scheduled jobs (cron on the server)

As the `deploy` user (`crontab -e`):

```cron
0 2 * * * cd /opt/car-dealer && docker compose exec -T web python manage.py refresh_analytics >> /home/deploy/etl.log 2>&1
15 2 * * * cd /opt/car-dealer && BACKUP_DIR=/home/deploy/backups bash scripts/backup.sh >> /home/deploy/backup.log 2>&1
```

The reports page reads the DuckDB file, so the nightly ETL keeps it fresh.
Backups land in `/home/deploy/backups`; copy them off the server regularly
(e.g. to object storage) because a server loss takes local backups with it.

## Backups and restore

Check that backups can actually be restored (reads the database, never changes
it):

```bash
bash scripts/restore_drill.sh
```

`scripts/backup.sh` writes two files into `BACKUP_DIR` (default `backups/`):

- `db-<UTC timestamp>.dump`: PostgreSQL custom-format dump (`pg_dump`)
- `media-<UTC timestamp>.tar.gz`: contents of `/app/media`

Files older than `RETENTION_DAYS` (default 14) are deleted. The analytics
warehouse is not backed up because it is derived data: after a restore, run
`python manage.py refresh_analytics`.

Restore drill (from the directory containing `docker-compose.yml`, with `.env`
and a running `db` service):

```bash
bash scripts/restore.sh backups/db-20260101-021500.dump backups/media-20260101-021500.tar.gz
docker compose exec web python manage.py refresh_analytics
```

The restore script stops `web`, reloads the database with `pg_restore --clean
--if-exists --no-owner`, extracts media into the volume, and starts `web`
again (migrations run through the entrypoint). Log in afterwards and check the
dashboard, a car photo, and `/reports/`.

## Operations

- Logs: `docker compose logs -f web` (also `db`).
- Health: `curl http://localhost:8000/healthz/` on the server.
- Apply env changes: edit `/opt/car-dealer/.env`, then
  `docker compose up -d --force-recreate web`.
- Roll back to a previous image: set `WEB_IMAGE=ghcr.io/<owner>/car-dealer:<sha>`
  in `.env`, run `docker compose up -d --no-build web`. (The next CI deploy
  passes the `latest` tag again, so also revert the bad commit.)
  Rolling back the image does not undo migrations `0002` or `0003`. Two older images exist:
  - The CD-20a image cancels sales and handles them correctly, but does not return the
    customer's agent when a sale is cancelled. It runs on the `0003` schema.
  - The image from before CD-20a cannot cancel sales, and treats a cancelled sale as one that
    counts:
    - Saving that car in the car form changes it from Available to Sold.
    - The cancelled sale shows in the reports. Once its car has been resold,
      `refresh_analytics` fails instead, and `/reports/` keeps the previous data.
    - The car page of a resold car returns an error.
    - Recording a sale works, except for a car with a cancelled sale: "Sale with this Car
      already exists".
- Undo migrations `0003` and `0002`: take a backup, then run `python manage.py migrate dealership 0001`
  on the new image, before changing `WEB_IMAGE` and while nobody is using the app. An older
  image can't undo it: it prints "No migrations to apply". Both are refused, and change
  nothing, once any sale has been cancelled (`0003` is refused first). Rolling back the image
  does not need either undo: an older image runs on the `0003` schema. The new image applies
  `0002` and `0003` again whenever it starts.
- Before rolling back to any image from before CD-21 (reservations): older code ignores reservations.
  A car that is held can then be sold to anyone, and cars with an old hand-set Reserved label show
  Reserved again. In the admin, open Reservations and list the ones with *ended how* empty and an end date of today or later,
  then tell the staff which cars are held and for whom before changing `WEB_IMAGE`.
- **Car rules (`0006`, CD-27).** The migration converts demo VINs (`DEMO` and 13 digits to `DEM0` and the
  same 13 digits), then adds three database checks: the VIN shape, a year from 1981, and a price above zero.
  It checks every car first, and also that no year is after next year (Manila time). The database does not
  keep checking that one. If any car breaks a rule, it stops with nothing changed, and the log lists each car
  and what is wrong. The container then does not start. To fix it:
  1. Read the whole list: `docker compose logs web | sed -n '/Migration 0006 stopped/,$p'`.
  2. Put back the previous image, which has no car rules: set `WEB_IMAGE` to its tag in `.env`, then
     `docker compose up -d --no-build web`.
  3. Correct each listed car in that older version's car form or admin: a VIN of 17 letters and numbers with
     no I, O or Q, in capitals; a year from 1981 to next year; a price above zero. The older version does not
     refuse a year that is too late, so check it yourself.
  4. Set `WEB_IMAGE` back to the `:latest` image, as in the setup step above (for example
     `WEB_IMAGE=ghcr.io/<owner>/car-dealer:latest`). Do not remove the line: `docker-compose.aws.yml` needs it,
     and the deploy job only replaces a line that is already there. Then deploy again. The migration runs again.
  To undo `0006` after it has run, take a backup, then run `python manage.py migrate dealership 0005` on the
  new image before changing `WEB_IMAGE`. It only drops the three checks. The converted demo VINs stay. While
  `0006` stays in place, an older image shows an error page instead of a message for a bad VIN, year or
  price, and its `seed_demo` fails.
- Restart everything: `docker compose restart`.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Login appears to succeed but you are bounced back to the login page (local HTTP) | Secure cookies over plain HTTP. Set `DJANGO_SECURE_COOKIES=false` for local Docker only. |
| `400 Bad Request` / `DisallowedHost` | Add the hostname to `ALLOWED_HOSTS` in `.env`, then `docker compose up -d`. |
| `password authentication failed for user "car_dealer"` | `POSTGRES_PASSWORD` changed after the `pgdata` volume was created. Restore the old password or recreate the volume (destroys data). |
| `deploy` job waits forever on a self-hosted runner | Runner is offline or labels do not match. Check the runner service: `sudo ./svc.sh status` in the runner directory. |
| `docker compose pull web` gets `denied` for GHCR | Runner login token lacked package read access, or the image belongs to another repo. Check `permissions: packages: read` and `WEB_IMAGE`. |
| Reports page says no data | Run `docker compose exec web python manage.py refresh_analytics`. |
