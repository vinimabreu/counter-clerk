"""Apply the migrations, set the role passwords, seed the template shop and load the manuals.

Safe to run again.
"""

import hashlib
import os
from pathlib import Path

import psycopg
from psycopg import sql

from counterclerk import manuals

DB = Path(os.environ.get("COUNTER_DB_DIR", Path(__file__).parents[2] / "db"))
LOCK = 4_213_077


def migrate(url: str, passwords: dict[str, str]) -> list[str]:
    applied = []
    with psycopg.connect(url) as conn:
        conn.execute("select pg_advisory_xact_lock(%s)", (LOCK,))
        conn.execute(
            "create table if not exists public.schema_migrations"
            " (name text primary key, sha256 text not null, applied_at timestamptz default now())"
        )
        rows = conn.execute("select name, sha256 from public.schema_migrations").fetchall()
        done = {str(name): str(digest) for name, digest in rows}
        for path in sorted((DB / "migrations").glob("*.sql")):
            body = path.read_bytes()
            digest = hashlib.sha256(body).hexdigest()
            if path.name in done:
                if done[path.name] != digest:
                    raise RuntimeError(f"{path.name} changed after it was applied")
                continue
            conn.execute(body)
            conn.execute(
                "insert into public.schema_migrations (name, sha256) values (%s, %s)",
                (path.name, digest),
            )
            applied.append(path.name)
        for role, password in passwords.items():
            conn.execute(
                sql.SQL("alter role {} password {}").format(
                    sql.Identifier(role), sql.Literal(password)
                )
            )
        conn.execute((DB / "seed.sql").read_bytes())
        manuals.load(conn, DB / "manuals")
    return applied


def main() -> None:
    applied = migrate(
        os.environ["ADMIN_DATABASE_URL"],
        {
            "counter_app": os.environ["COUNTER_APP_PASSWORD"],
            "counter_tools": os.environ["COUNTER_TOOLS_PASSWORD"],
        },
    )
    print(f"applied: {', '.join(applied) or 'nothing new'}; template shop seeded, manuals loaded")


if __name__ == "__main__":
    main()
