"""Start a throwaway copy of the Docker stack, run the browser tests, then remove it.

Uses its own Compose project and port, so your normal containers and data are not touched.

    python scripts/e2e.py        run the browser tests, then clean up
    python scripts/e2e.py up     start the copy and leave it running, for testing by hand
    python scripts/e2e.py down   remove the copy and its data
"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROJECT = "car-dealer-e2e"
PORT = "8765"

ENV = {
    **os.environ,
    "SECRET_KEY": "e2e-only-secret-key",
    "POSTGRES_PASSWORD": "e2e-only",
    "ALLOWED_HOSTS": "localhost,127.0.0.1",
    "DJANGO_SECURE_COOKIES": "false",
    "WEB_IMAGE": "car-dealer-web:e2e",
    "WEB_PORT": PORT,
    "E2E_BASE_URL": f"http://localhost:{PORT}",
    "E2E_USERNAME": "e2e",
    "E2E_PASSWORD": "e2e-only-password",
    "DJANGO_SUPERUSER_PASSWORD": "e2e-only-password",
}


def run(*command):
    subprocess.run(command, cwd=ROOT, env=ENV, check=True)


def compose(*args):
    run("docker", "compose", "-p", PROJECT, "-f", "docker-compose.yml", *args)


def manage(*args, env=()):
    options = [item for name in env for item in ("-e", name)]
    compose("exec", "-T", *options, "web", "python", "manage.py", *args)


def start():
    remove()  # always begin with fresh demo data
    compose("up", "-d", "--build", "--wait")
    manage(
        "createsuperuser",
        "--noinput",
        "--username=e2e",
        "--email=e2e@example.com",
        env=["DJANGO_SUPERUSER_PASSWORD"],
    )
    manage("seed_demo")
    manage("refresh_analytics")


def remove():
    compose("down", "-v", "--remove-orphans")


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else "test"
    if action not in {"test", "up", "down"}:
        raise SystemExit("Use: e2e.py [up|down]")
    if action == "down":
        remove()
        return
    keep = False
    try:
        start()
        if action == "up":
            keep = True
            print(f"Ready: {ENV['E2E_BASE_URL']}")
            print(f"Demo login: {ENV['E2E_USERNAME']} / {ENV['E2E_PASSWORD']}")
            return
        run(sys.executable, "-m", "unittest", "-v", "e2e.test_flows")
    except subprocess.CalledProcessError:
        subprocess.run(
            ["docker", "compose", "-p", PROJECT, "logs", "--tail=60", "web"], cwd=ROOT, env=ENV
        )
        raise SystemExit(1) from None
    finally:
        if not keep:
            remove()


if __name__ == "__main__":
    main()
