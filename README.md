# VM Registry Service

A lightweight FastAPI service that maintains a SQLite database of registered VMs and generates Ansible-compatible inventory files on demand. Designed for dynamic infrastructure environments where VMs self-register via cloud-init and send periodic heartbeats to keep the registry current.

---

## Table of Contents

- [Overview](#overview)
- [Architecture](#architecture)
- [Project Structure](#project-structure)
- [Requirements](#requirements)
- [Installation](#installation)
  - [Server Setup](#server-setup)
  - [Client Setup](#client-setup)
- [Configuration](#configuration)
  - [Server Environment Variables](#server-environment-variables)
  - [Client Environment Variables](#client-environment-variables)
- [API Reference](#api-reference)
- [Inventory Generation](#inventory-generation)
- [Systemd Services](#systemd-services)
  - [Server Service](#server-service)
  - [Client Heartbeat Service](#client-heartbeat-service)
- [Cloud-Init Integration](#cloud-init-integration)
- [Usage Examples](#usage-examples)
- [Security Considerations](#security-considerations)
- [Troubleshooting](#troubleshooting)

---

## Overview

Traditional static Ansible inventories break down in dynamic environments where VMs are provisioned via Terraform, get DHCP addresses, and may not be domain-joined. This service solves that by:

- Accepting self-registration from VMs on first boot via cloud-init
- Maintaining liveness via periodic heartbeats from each VM
- Exposing an explicit `/generate` endpoint that produces a fresh inventory on demand
- Supporting JSON, YAML, and INI output formats

The key design decision is that **inventory generation is decoupled from registration**. Heartbeats are pure database writes — fast and non-blocking. The inventory file is only built when explicitly requested, preventing unnecessary I/O during high-concurrency registration bursts (e.g., mass reboots after a patching window).

---

## Architecture

```
┌─────────────────────────────────────────────────────────┐
│                    Provisioning Flow                    │
│                                                         │
│  Terraform ──► VM boots ──► cloud-init runs             │
│                                  │                      │
│                                  ▼                      │
│                          POST /register                  │
│                          (first registration)           │
└─────────────────────────────┬───────────────────────────┘
                              │
┌─────────────────────────────▼───────────────────────────┐
│                    Registry Service                     │
│                                                         │
│   POST /register ──► SQLite upsert (WAL mode)           │
│   GET  /generate ──► Build inventory from DB ──► Return │
│   GET  /hosts    ──► Raw DB state (inspection)          │
│   GET  /stale    ──► Hosts past heartbeat threshold     │
│   GET  /health   ──► Service status + host count        │
└─────────────────────────────────────────────────────────┘
                              │
┌─────────────────────────────▼───────────────────────────┐
│                    Heartbeat Flow                       │
│                                                         │
│  vm-heartbeat.timer (every 900s)                        │
│       │                                                 │
│       ▼                                                 │
│  registry-heartbeat.sh                                  │
│       │                                                 │
│       ▼                                                 │
│  POST /register ──► updates last_seen in DB             │
└─────────────────────────────────────────────────────────┘
                              │
┌─────────────────────────────▼───────────────────────────┐
│                    Ansible Consumption                  │
│                                                         │
│  Before playbook run:                                   │
│  curl GET /generate?format=yaml -o inventory.yml        │
│  ansible-playbook -i inventory.yml site.yml             │
└─────────────────────────────────────────────────────────┘
```

---

## Project Structure

```
registry/
├── registry.py                  # FastAPI application
├── requirements.txt             # Python dependencies
├── registry-heartbeat.sh        # Client heartbeat script
├── .env                         # Server environment variables (chmod 600)
├── data/
│   ├── registry.db              # SQLite database (auto-created)
│   └── inventory/               # Generated inventory files land here
└── systemd/
    ├── vm-registry.service      # Server systemd unit
    ├── vm-heartbeat.service     # Client oneshot unit
    └── vm-heartbeat.timer       # Client timer unit
```

---

## Requirements

**Server:**
- Python 3.10+
- pip packages: `fastapi`, `uvicorn[standard]`, `pyyaml`, `pydantic`, `python-dotenv`

**Client (each VM):**
- `curl`
- `bash`
- `systemd`

---

## Installation

### Server Setup

**1. Create a dedicated service user and directories:**

```bash
useradd -r -s /bin/false -d /opt/registry registry
mkdir -p /opt/registry/data/inventory
mkdir -p /etc/vm-registry
chown -R registry:registry /opt/registry
```

**2. Copy application files:**

```bash
cp registry.py /opt/registry/
cp requirements.txt /opt/registry/
```

**3. Create a virtual environment and install dependencies:**

```bash
python3 -m venv /opt/registry/venv
/opt/registry/venv/bin/pip install -r /opt/registry/requirements.txt
chown -R registry:registry /opt/registry
```

**4. Configure environment variables:**

```bash
cp .env /etc/vm-registry/env
chmod 640 /etc/vm-registry/env
chown root:registry /etc/vm-registry/env
```

**5. Install and start the systemd service:**

```bash
cp systemd/vm-registry.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now vm-registry
systemctl status vm-registry
```

---

### Client Setup

Run the following on each VM that should register with the registry, or bake it into your cloud-init config.

**1. Install the heartbeat script:**

```bash
cp registry-heartbeat.sh /usr/local/bin/
chmod +x /usr/local/bin/registry-heartbeat.sh
```

**2. Configure environment variables:**

```bash
mkdir -p /etc/vm-heartbeat
cp env /etc/vm-heartbeat/env
chmod 600 /etc/vm-heartbeat/env
```

**3. Install and start the systemd timer:**

```bash
cp systemd/vm-heartbeat.service /etc/systemd/system/
cp systemd/vm-heartbeat.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now vm-heartbeat.timer
```

**4. Verify the timer is active:**

```bash
systemctl list-timers vm-heartbeat.timer
```

**5. Trigger a manual heartbeat to test:**

```bash
systemctl start vm-heartbeat.service
journalctl -u vm-heartbeat -f
```

---

## Configuration

### Server Environment Variables

Stored in `/etc/vm-registry/env` (chmod 640):

| Variable | Default | Description |
|---|---|---|
| `REGISTRY_DB` | `data/registry.db` | Path to the SQLite database file |
| `INVENTORY_DIR` | `data/inventory` | Directory where generated inventory files are written |
| `REGISTRY_SECRET` | `changeme` | Shared secret for authenticating API requests |
| `STALE_MINUTES` | `30` | Minutes before a host is considered stale |

Example `/etc/vm-registry/env`:

```bash
REGISTRY_DB=/opt/registry/data/registry.db
INVENTORY_DIR=/opt/registry/data/inventory
REGISTRY_SECRET=your-strong-secret-here
STALE_MINUTES=30
```

### Client Environment Variables

Stored in `/etc/vm-heartbeat/env` (chmod 600):

| Variable | Default | Description |
|---|---|---|
| `REGISTRY_URL` | `http://192.168.10.50:8080` | Base URL of the registry service |
| `REGISTRY_SECRET` | `changeme` | Must match the server's `REGISTRY_SECRET` |
| `ANSIBLE_USER` | `ansible` | The Ansible user created on this VM |
| `VM_GROUPS` | `["ungrouped"]` | JSON array of Ansible groups this VM belongs to |

Example `/etc/vm-heartbeat/env`:

```bash
REGISTRY_URL=http://192.168.10.50:8080
REGISTRY_SECRET=your-strong-secret-here
ANSIBLE_USER=ansible
VM_GROUPS=["terraform_vms","webservers"]
```

---

## API Reference

All endpoints except `/health` require the `X-Registry-Secret` header.

### `POST /register`

Register a VM or update an existing registration. This is the heartbeat endpoint — safe to call repeatedly.

**Headers:**
```
X-Registry-Secret: <secret>
Content-Type: application/json
```

**Body:**
```json
{
  "hostname": "web-01",
  "ip": "192.168.10.101",
  "groups": ["webservers", "terraform_vms"],
  "ansible_user": "ansible"
}
```

**Response:**
```json
{
  "status": "ok",
  "hostname": "web-01",
  "ip": "192.168.10.101"
}
```

---

### `GET /generate?format=<format>`

Generate an Ansible inventory from current DB state. Does not write any files server-side — the inventory is returned directly in the response.

**Query Parameters:**

| Parameter | Values | Default |
|---|---|---|
| `format` | `yaml`, `json`, `ini` | `yaml` |

**Headers:**
```
X-Registry-Secret: <secret>
```

**Example — YAML output:**
```yaml
all:
  children:
    webservers:
      hosts:
        web-01:
          ansible_host: 192.168.10.101
          ansible_user: ansible
```

**Example — JSON output:**
```json
{
  "all": {
    "children": {
      "webservers": {
        "hosts": {
          "web-01": {
            "ansible_host": "192.168.10.101",
            "ansible_user": "ansible"
          }
        }
      }
    }
  }
}
```

**Example — INI output:**
```ini
[webservers]
web-01 ansible_host=192.168.10.101 ansible_user=ansible
```

---

### `GET /hosts`

Return raw DB state for all registered hosts. Used for inspection — not an Ansible inventory format.

**Response:**
```json
[
  {
    "hostname": "web-01",
    "ip": "192.168.10.101",
    "groups": ["webservers"],
    "ansible_user": "ansible",
    "registered_at": "2026-04-12T21:46:53.060477",
    "last_seen": "2026-04-12T21:46:53.060477"
  }
]
```

---

### `GET /stale`

Return hosts that have not sent a heartbeat within `STALE_MINUTES`.

**Response:**
```json
{
  "stale_count": 1,
  "hosts": [
    {
      "hostname": "web-02",
      "ip": "192.168.10.102",
      "last_seen": "2026-04-11T10:00:00.000000"
    }
  ]
}
```

---

### `DELETE /deregister/{hostname}`

Remove a host from the registry.

```bash
curl -s -X DELETE http://localhost:8080/deregister/web-01 \
  -H "X-Registry-Secret: $SECRET"
```

---

### `GET /health`

Health check endpoint. Does not require authentication.

**Response:**
```json
{
  "status": "ok",
  "registered_hosts": 12
}
```

---

## Inventory Generation

Inventory generation is intentionally **decoupled from registration**. The registry never writes a file on its own — you pull a fresh inventory exactly when you need it.

**Pull and save locally:**
```bash
curl -s "$REGISTRY_URL/generate?format=yaml" \
  -H "X-Registry-Secret: $SECRET" \
  -o inventory.yml
```

**Use directly in an Ansible run:**
```bash
curl -s "$REGISTRY_URL/generate?format=yaml" \
  -H "X-Registry-Secret: $SECRET" \
  -o /tmp/inventory.yml \
  && ansible-playbook -i /tmp/inventory.yml site.yml
```

**Verify Ansible can parse it:**
```bash
ansible-inventory -i inventory.yml --list
ansible -i inventory.yml webservers -m ping
```

---

## Systemd Services

### Server Service

`/etc/systemd/system/vm-registry.service`

```ini
[Unit]
Description=VM Registry Service
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=registry
Group=registry
WorkingDirectory=/opt/registry
EnvironmentFile=/etc/vm-registry/env
ExecStart=/opt/registry/venv/bin/uvicorn registry:app \
    --host 0.0.0.0 \
    --port 8080 \
    --log-level info
Restart=on-failure
RestartSec=10
StandardOutput=journal
StandardError=journal
SyslogIdentifier=vm-registry
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ReadWritePaths=/opt/registry

[Install]
WantedBy=multi-user.target
```

**Useful commands:**
```bash
systemctl status vm-registry
journalctl -u vm-registry -f
systemctl restart vm-registry
```

---

### Client Heartbeat Service

`/etc/systemd/system/vm-heartbeat.service`

```ini
[Unit]
Description=VM Registry Heartbeat
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
EnvironmentFile=/etc/vm-heartbeat/env
ExecStart=/usr/local/bin/registry-heartbeat.sh
StandardOutput=journal
StandardError=journal
SyslogIdentifier=vm-heartbeat
SuccessExitStatus=0 1
```

`/etc/systemd/system/vm-heartbeat.timer`

```ini
[Unit]
Description=VM Registry Heartbeat Timer
After=network-online.target

[Timer]
OnBootSec=60
OnUnitActiveSec=900
AccuracySec=30
RandomizedDelaySec=60

[Install]
WantedBy=timers.target
```

**Timer notes:**
- `OnBootSec=60` — waits 60 seconds after boot before the first heartbeat, giving DHCP time to assign an address
- `OnUnitActiveSec=900` — fires every 15 minutes after the last run
- `RandomizedDelaySec=60` — staggers VMs that were provisioned from the same template to avoid thundering herd against the registry

---

## Cloud-Init Integration

Bake the initial registration and heartbeat setup into your Terraform cloud-init template so every VM self-configures on first boot.

```yaml
#cloud-config

users:
  - default
  - name: ansible
    gecos: Ansible Service Account
    groups: [sudo]
    shell: /bin/bash
    sudo: "ALL=(ALL) NOPASSWD:ALL"
    ssh_authorized_keys:
      - ssh-ed25519 AAAAC3Nza... your-ansible-public-key

package_update: true
packages:
  - curl

write_files:
  - path: /usr/local/bin/registry-heartbeat.sh
    permissions: '0755'
    content: |
      #!/bin/bash
      # (contents of registry-heartbeat.sh)

  - path: /etc/vm-heartbeat/env
    permissions: '0600'
    content: |
      REGISTRY_URL=http://192.168.10.50:8080
      REGISTRY_SECRET=your-secret-here
      ANSIBLE_USER=ansible
      VM_GROUPS=["terraform_vms"]

  - path: /etc/systemd/system/vm-heartbeat.service
    content: |
      # (contents of vm-heartbeat.service)

  - path: /etc/systemd/system/vm-heartbeat.timer
    content: |
      # (contents of vm-heartbeat.timer)

runcmd:
  - systemctl daemon-reload
  - systemctl enable --now vm-heartbeat.timer
  - systemctl start vm-heartbeat.service   # fire immediately on first boot
```

---

## Security Considerations

**Shared secret:**
- The `REGISTRY_SECRET` is transmitted as a plain HTTP header. In production, front the registry with HTTPS using nginx or Caddy.
- The secret is stored in cloud-init user data which is baked into the VM disk. Treat it as a low-privilege credential and rotate it periodically.
- Use a secrets manager (Vault, AWS Secrets Manager) rather than hardcoding in Terraform variables for production environments.

**Network access:**
- Restrict access to port 8080 to your management VLAN only via firewall rules.
- The `/health` endpoint intentionally requires no auth — scope it behind a firewall rather than exposing it publicly.

**File permissions:**
```bash
# Server env file — readable by registry service user only
chmod 640 /etc/vm-registry/env
chown root:registry /etc/vm-registry/env

# Client env file — readable by root only (systemd reads as root)
chmod 600 /etc/vm-heartbeat/env
chown root:root /etc/vm-heartbeat/env

# Database — owned by registry service user
chown registry:registry /opt/registry/data/registry.db
```

---

## Troubleshooting

**Registry returns 401 Unauthorized:**
- Confirm `REGISTRY_SECRET` matches on both server and client
- Check for trailing whitespace or newlines in your `.env` file
- The secret value should not be wrapped in quotes in the env file
- Restart the service after any env file changes: `systemctl restart vm-registry`

**VM registers with a `169.254.x.x` address:**
- The heartbeat script detects link-local addresses and exits early
- `OnBootSec=60` in the timer gives DHCP time to assign — increase this value if your DHCP server is slow

**Inventory shows stale hosts:**
- Call `GET /stale` to see which hosts haven't heartbeated recently
- Verify the timer is running on the affected VM: `systemctl list-timers vm-heartbeat.timer`
- Check heartbeat logs: `journalctl -u vm-heartbeat -n 50`

**Database not loading after changing `REGISTRY_DB` in `.env`:**
- Ensure `load_dotenv(override=True)` is set in `registry.py`
- Verify no quotes around the value in the `.env` file
- Restart the service: `systemctl restart vm-registry`

**Service fails to start:**
```bash
# Check logs
journalctl -u vm-registry -n 50

# Verify the venv and dependencies
/opt/registry/venv/bin/python -c "import fastapi, uvicorn, yaml, pydantic"

# Test manually as the registry user
sudo -u registry /opt/registry/venv/bin/uvicorn registry:app --host 0.0.0.0 --port 8080
```
