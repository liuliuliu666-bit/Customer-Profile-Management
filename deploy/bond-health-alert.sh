#!/usr/bin/env bash
set -euo pipefail
exec /srv/bond/current/.venv/bin/python /srv/bond/current/deploy/bond_health_alert.py
