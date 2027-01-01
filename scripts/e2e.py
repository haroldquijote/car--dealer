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
    "E2E_AGENT_USERNAME": "e2e-agent",
    "E2E_AGENT_PASSWORD": "e2e-only-agent-password",
    "DJANGO_SUPERUSER_PASSWORD": "e2e-only-password",
}


# Signs an agent login in to the first seeded agent that has no login. Prints that agent's name.
AGENT_LOGIN_CODE = """
import os
from django.contrib.auth import get_user_model
from dealership.models import Agent
agent = Agent.objects.filter(is_active=True, user__isnull=True).order_by("id").first()
login = get_user_model().objects.create_user(
    os.environ["E2E_AGENT_USERNAME"], password=os.environ["E2E_AGENT_PASSWORD"]
)
agent.user = login
agent.save(update_fields=["user"])
print(agent.name)
"""


def run(*command):
    subprocess.run(command, cwd=ROOT, env=ENV, check=True)


def compose_command(*args):
    return ["docker", "compose", "-p", PROJECT, "-f", "docker-compose.yml", *args]


def compose(*args):
    run(*compose_command(*args))


def manage(*args, env=()):
    options = [item for name in env for item in ("-e", name)]
    compose("exec", "-T", *options, "web", "python", "manage.py", *args)


def create_agent_login():
    """Create the agent login, linked to a seeded agent. Returns that agent's name."""
    result = subprocess.run(
        compose_command(
            "exec",
            "-T",
            "-e",
            "E2E_AGENT_USERNAME",
            "-e",
            "E2E_AGENT_PASSWORD",
            "web",
            "python",
            "manage.py",
            "shell",
            "-c",
            AGENT_LOGIN_CODE,
        ),
        cwd=ROOT,
        env=ENV,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip().splitlines()[-1]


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
    ENV["E2E_AGENT_NAME"] = create_agent_login()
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
            print(f"Manager login: {ENV['E2E_USERNAME']} / {ENV['E2E_PASSWORD']}")
            print(f"Agent login: {ENV['E2E_AGENT_USERNAME']} / {ENV['E2E_AGENT_PASSWORD']}")
            print(f"Agent: {ENV['E2E_AGENT_NAME']}")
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
