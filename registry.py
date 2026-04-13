#!/usr/bin/env python3
"""
VM Registry PoC
- SQLite backend with WAL mode
- Registration/heartbeat: pure DB writes
- Inventory generation: explicit /generate endpoint only
"""

from fastapi import FastAPI, HTTPException, Depends, Header
from fastapi.responses import PlainTextResponse, JSONResponse
from pydantic import BaseModel
from pathlib import Path
from datetime import datetime, timedelta
from contextlib import contextmanager
import sqlite3
import yaml
import json
import os
from dotenv import load_dotenv

load_dotenv(override=True)  # Load .env variables, allowing real env vars to override

app = FastAPI(title="VM Registry PoC")

DB_PATH       = Path(os.getenv("DB_PATH", "data/database.db"))
SECRET        = os.getenv("SECRET", "changeme")
STALE_MINUTES = os.getenv("STALE_MINUTES", "30")

DB_PATH.parent.mkdir(parents=True, exist_ok=True)

# ── Database ──────────────────────────────────────────────────────────────────

def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


@contextmanager
def db():
    conn = get_conn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db():
    with db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS hosts (
                hostname      TEXT PRIMARY KEY,
                ip            TEXT NOT NULL,
                groups        TEXT NOT NULL DEFAULT '["ungrouped"]',
                ansible_user  TEXT NOT NULL DEFAULT 'ansible',
                registered_at TEXT NOT NULL,
                last_seen     TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_last_seen
            ON hosts(last_seen)
        """)


@app.on_event("startup")
def startup():
    init_db()


# ── Auth ──────────────────────────────────────────────────────────────────────

def verify_secret(x_registry_secret: str = Header(...)):
    if x_registry_secret != SECRET:
        print(f"Unauthorized access attempt with secret: {x_registry_secret}")
        raise HTTPException(status_code=401, detail="Unauthorized")


# ── Models ────────────────────────────────────────────────────────────────────

class VMRegistration(BaseModel):
    hostname:     str
    ip:           str
    groups:       list[str] = ["ungrouped"]
    ansible_user: str       = "ansible"


# ── Routes ────────────────────────────────────────────────────────────────────

@app.post("/register", dependencies=[Depends(verify_secret)])
def register(vm: VMRegistration):
    """Heartbeat + initial registration. Pure DB upsert, no file I/O."""
    now = datetime.utcnow().isoformat()
    with db() as conn:
        conn.execute("""
            INSERT INTO hosts (hostname, ip, groups, ansible_user, registered_at, last_seen)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(hostname) DO UPDATE SET
                ip          = excluded.ip,
                groups      = excluded.groups,
                ansible_user = excluded.ansible_user,
                last_seen   = excluded.last_seen
        """, (
            vm.hostname,
            vm.ip,
            json.dumps(vm.groups),
            vm.ansible_user,
            now,  # only used on first insert — conflict clause skips it
            now,
        ))
    return {"status": "ok", "hostname": vm.hostname, "ip": vm.ip}

@app.get("/generate", dependencies=[Depends(verify_secret)])
def generate_inventory(format: str = "yaml"):
    with db() as conn:
        rows = conn.execute(
            "SELECT hostname, ip, groups, ansible_user FROM hosts"
        ).fetchall()

    if not rows:
        raise HTTPException(status_code=404, detail="No hosts registered")

    if format == "json":
        return _generate_json(rows)
    elif format == "ini":
        return _generate_ini(rows)
    elif format == "yaml":
        return _generate_yaml(rows)
    else:
        raise HTTPException(status_code=400, detail=f"Unsupported format: {format}. Use json, yaml, or ini")


def _generate_json(rows):
    inventory = {"all": {"children": {}}}

    for row in rows:
        groups = json.loads(row["groups"])
        for group in groups:
            inventory["all"]["children"].setdefault(group, {"hosts": {}})
            inventory["all"]["children"][group]["hosts"][row["hostname"]] = {
                "ansible_host": row["ip"],
                "ansible_user": row["ansible_user"],
            }

    return JSONResponse(content=inventory)


def _generate_yaml(rows):
    inventory = {"all": {"children": {}}}

    for row in rows:
        for group in json.loads(row["groups"]):
            inventory["all"]["children"].setdefault(group, {"hosts": {}})
            inventory["all"]["children"][group]["hosts"][row["hostname"]] = {
                "ansible_host": row["ip"],
                "ansible_user": row["ansible_user"],
            }

    return PlainTextResponse(
        content=yaml.dump(inventory, default_flow_style=False),
        media_type="application/yaml"
    )


def _generate_ini(rows):
    groups = {}

    for row in rows:
        for group in json.loads(row["groups"]):
            groups.setdefault(group, [])
            groups[group].append(
                f"{row['hostname']} ansible_host={row['ip']} ansible_user={row['ansible_user']}"
            )

    lines = []
    for group, hosts in groups.items():
        lines.append(f"[{group}]")
        lines.extend(hosts)
        lines.append("")  # blank line between groups

    return PlainTextResponse(
        content="\n".join(lines),
        media_type="text/plain"
    )

@app.get("/hosts")
def list_hosts():
    """Current DB state — does not touch hosts.yml."""
    with db() as conn:
        rows = conn.execute("SELECT * FROM hosts").fetchall()
    return [
        {**dict(row), "groups": json.loads(row["groups"])}
        for row in rows
    ]


@app.get("/stale", dependencies=[Depends(verify_secret)])
def list_stale():
    """Hosts that haven't heartbeated within STALE_MINUTES."""
    cutoff = (datetime.utcnow() - timedelta(minutes=STALE_MINUTES)).isoformat()
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM hosts WHERE last_seen < ?", (cutoff,)
        ).fetchall()
    return {
        "stale_count": len(rows),
        "hosts": [
            {**dict(row), "groups": json.loads(row["groups"])}
            for row in rows
        ]
    }


@app.get("/health")
def health():
    with db() as conn:
        count = conn.execute("SELECT COUNT(*) FROM hosts").fetchone()[0]
    return {"status": "ok", "registered_hosts": count}