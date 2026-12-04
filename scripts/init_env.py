#!/usr/bin/env python3
"""Create .env from .env.example, generating strong random values for every platform
secret (JWT, internal token, database and broker passwords, admin password).
Azure values are left as placeholders for you to fill in. Never overwrites an existing .env.

    python scripts/init_env.py
    # or, without a local Python:
    docker run --rm -v "$PWD":/w -w /w python:3.12-slim python scripts/init_env.py
"""
import secrets
import string
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GENERATED = {"JWT_SECRET": 48, "INTERNAL_SERVICE_TOKEN": 40, "POSTGRES_PASSWORD": 24, "RABBITMQ_PASSWORD": 24,
             "ADMIN_PASSWORD": 16}


def token(n: int) -> str:
    alphabet = string.ascii_letters + string.digits  # URL / shell / compose safe
    return "".join(secrets.choice(alphabet) for _ in range(n))


def main() -> int:
    target = ROOT / ".env"
    if target.exists():
        print(".env already exists - not overwritten.")
        return 0
    lines = []
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        key = line.split("=", 1)[0].strip()
        if key in GENERATED:
            value = token(GENERATED[key])
            line = f"{key}={value}"
            if key == "ADMIN_PASSWORD":
                print(f"Admin login: admin@bank.local / {value}")
        lines.append(line)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("Created .env - now set the AZURE_OPENAI_* and AZURE_STORAGE_CONNECTION_STRING values.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
