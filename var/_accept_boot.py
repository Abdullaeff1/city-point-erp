"""Boot isolated accept stack (DBs + ERP). Website/worker started separately on host."""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SECRETS = ROOT / "var" / "_accept_secrets.json"
WEB = Path(r"C:\Projects\citypoint-web")


def run(cmd: list[str], check: bool = True, **kwargs):
    print("+", " ".join(cmd))
    return subprocess.run(cmd, check=check, **kwargs)


def main() -> int:
    sec = json.loads(SECRETS.read_text(encoding="utf-8"))
    # Refresh cutover to ~5 minutes ago so new form submits are eligible.
    from datetime import datetime, timedelta, timezone

    sec["CUTOVER"] = (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    SECRETS.write_text(json.dumps(sec), encoding="utf-8")
    print("CUTOVER", sec["CUTOVER"])

    for name in [
        "cp-web-accept-worker",
        "cp-web-accept",
        "cp-erp-accept",
        "cp-web-accept-db",
        "cp-erp-accept-db",
    ]:
        run(["docker", "rm", "-f", name], check=False)

    run(["docker", "network", "rm", "cp-accept-net"], check=False)
    run(["docker", "network", "create", "cp-accept-net"])

    run(
        [
            "docker",
            "run",
            "-d",
            "--name",
            "cp-web-accept-db",
            "--network",
            "cp-accept-net",
            "-e",
            "POSTGRES_DB=citypoint_web_iso",
            "-e",
            "POSTGRES_USER=cpwebiso",
            "-e",
            "POSTGRES_PASSWORD=cpwebiso",
            "-p",
            "127.0.0.1:5435:5432",
            "postgres:17-alpine",
        ]
    )
    run(
        [
            "docker",
            "run",
            "-d",
            "--name",
            "cp-erp-accept-db",
            "--network",
            "cp-accept-net",
            "-e",
            "POSTGRES_DB=citypoint_erp_iso",
            "-e",
            "POSTGRES_USER=cperpiso",
            "-e",
            "POSTGRES_PASSWORD=cperpiso",
            "-p",
            "127.0.0.1:5436:5432",
            "postgres:16-alpine",
        ]
    )

    for name, user in (
        ("cp-web-accept-db", "cpwebiso"),
        ("cp-erp-accept-db", "cperpiso"),
    ):
        for _ in range(40):
            p = run(["docker", "exec", name, "pg_isready", "-U", user], check=False)
            if p.returncode == 0:
                break
            time.sleep(2)
        else:
            raise SystemExit(f"{name} not ready")

    for sql in sorted((WEB / "drizzle").glob("*.sql")):
        print("migrate", sql.name)
        subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                "cp-web-accept-db",
                "psql",
                "-v",
                "ON_ERROR_STOP=1",
                "-U",
                "cpwebiso",
                "-d",
                "citypoint_web_iso",
            ],
            input=sql.read_text(encoding="utf-8"),
            text=True,
            check=True,
        )

    erp_env = [
        "-e",
        "DJANGO_SECRET_KEY=accept-erp-secret-not-for-prod",
        "-e",
        "DJANGO_DEBUG=1",
        "-e",
        "DJANGO_ALLOWED_HOSTS=*",
        "-e",
        "DJANGO_CSRF_TRUSTED_ORIGINS=http://127.0.0.1:3012,http://localhost:3012",
        "-e",
        "POSTGRES_DB=citypoint_erp_iso",
        "-e",
        "POSTGRES_USER=cperpiso",
        "-e",
        "POSTGRES_PASSWORD=cperpiso",
        "-e",
        "POSTGRES_HOST=cp-erp-accept-db",
        "-e",
        "POSTGRES_PORT=5432",
        "-e",
        "CP_OFFLINE=1",
        "-e",
        "SEED_DEMO=0",
        "-e",
        "CRM_OFFER_SEND_EMAIL=0",
        "-e",
        "EMAIL_BACKEND=django.core.mail.backends.filebased.EmailBackend",
        "-e",
        "EMAIL_FILE_PATH=/app/var/mail_outbox",
        "-e",
        f"CITYPOINT_ERP_LEADS_TOKEN={sec['TOKEN']}",
        "-e",
        "CITYPOINT_ERP_LEADS_OWNER_EMAIL=sales-accept@citypoint.test",
        "-e",
        f"SALES_PASS={sec['SALES_PASS']}",
        "-e",
        "AXTRAX_POLL_ON_START=0",
        "-e",
        "AXTRAX_BOOTSTRAP_ON_START=0",
        "-e",
        "AXTRAX_PEOPLE_SYNC_INTERVAL=0",
        "-e",
        "GUEST_CHECKOUT_OVERDUE_POLL_ON_START=0",
        "-e",
        "CRM_REMINDER_POLL_ON_START=0",
        "-e",
        "TICKET_SLA_POLL_ON_START=0",
        "-e",
        "LEASE_LIFECYCLE_POLL_ON_START=0",
        "-e",
        "ZOHO_POLL_ON_START=0",
        "-e",
        "OUTLOOK_POLL_ON_START=0",
    ]

    common = [
        "docker",
        "run",
        "--rm",
        "--network",
        "cp-accept-net",
        "-v",
        f"{ROOT}:/app:ro",
        *erp_env,
        "-w",
        "/app",
        "--entrypoint",
        "python",
        "citypoint-dev-web:latest",
    ]
    run(common + ["manage.py", "migrate", "--noinput"])
    # DEBUG=1 serves app static files; skip collectstatic on a read-only mount.
    run(
        common
        + [
            "manage.py",
            "shell",
            "-c",
            (
                "import os; from django.contrib.auth import get_user_model; "
                "from apps.accounts.models import Role; U=get_user_model(); "
                "u,_=U.objects.update_or_create(username='sales-accept', defaults={"
                "'email':'sales-accept@citypoint.test','role':Role.SALES,'is_staff':True,'is_active':True}); "
                "u.set_password(os.environ['SALES_PASS']); u.must_set_password=False; "
                "u.first_name='Satış'; u.last_name='Sınaq'; u.save(); print('seeded', u.pk)"
            ),
        ]
    )

    run(
        [
            "docker",
            "run",
            "-d",
            "--name",
            "cp-erp-accept",
            "--network",
            "cp-accept-net",
            "-p",
            "127.0.0.1:3012:8000",
            "-v",
            f"{ROOT}:/app:ro",
            "--tmpfs",
            "/app/var:rw,mode=1777",
            "--tmpfs",
            "/app/staticfiles:rw,mode=1777",
            "--tmpfs",
            "/app/media:rw,mode=1777",
            *erp_env,
            "-w",
            "/app",
            "--entrypoint",
            "python",
            "citypoint-dev-web:latest",
            "manage.py",
            "runserver",
            "0.0.0.0:8000",
            "--noreload",
        ]
    )

    for _ in range(40):
        try:
            import urllib.request

            urllib.request.urlopen("http://127.0.0.1:3012/login/", timeout=3)
            print("ERP ready")
            break
        except Exception:
            time.sleep(2)
    else:
        raise SystemExit("ERP not ready")

    print("BOOT_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
