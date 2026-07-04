"""
check_anchors.py
=================
Checks whether each anchor listed in your Excel sheet is alive/working,
by running a quick ping command through the AIORI API and inspecting
the result (is_alive, packet_loss, etc.).

USAGE:
    python check_anchors.py [target_host]

    target_host defaults to 8.8.8.8 (a stable, always-up target) unless
    you pass your own, e.g.:
        python check_anchors.py google.com

CONFIG:
    Set these as environment variables before running (do NOT hardcode
    secrets in the script):

        AIORI_API_KEY   - your apikey
        AIORI_TOKEN     - your bearer token

    On Linux/macOS:
        export AIORI_API_KEY="..."
        export AIORI_TOKEN="..."

    On Windows (PowerShell):
        $env:AIORI_API_KEY="..."
        $env:AIORI_TOKEN="..."

OUTPUT:
    - Prints a live status table to the console (UP / DOWN / UNKNOWN)
    - Saves a summary CSV: anchor_status.csv
"""

import os
import sys
import csv
import json
import time
import requests
import pandas as pd
from datetime import datetime

# =========================================================
# CONFIG (pulled from environment, not hardcoded)
# =========================================================

def _load_env():
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if os.path.exists(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split("=", 1)
                if len(parts) == 2:
                    k = parts[0].strip()
                    v = parts[1].strip()
                    if v.startswith('"') and v.endswith('"'):
                        v = v[1:-1]
                    elif v.startswith("'") and v.endswith("'"):
                        v = v[1:-1]
                    os.environ[k] = v

_load_env()

API_KEY = os.environ.get("AIORI_API_KEY")
TOKEN = os.environ.get("AIORI_TOKEN")

if not API_KEY or not TOKEN:
    print("ERROR: Please set AIORI_API_KEY and AIORI_TOKEN environment variables.")
    sys.exit(1)

QUERY_TYPE = "regular"
EXCEL_FILE = "anchor.xlsx"
STATUS_CSV = "anchor_status.csv"

# Target to ping FROM each anchor, to test if the anchor itself works.
# A stable, always-reachable host is best (so failures mean the anchor
# is broken, not that the target is down).
TARGET_HOST = sys.argv[1].strip() if len(sys.argv) > 1 else "8.8.8.8"

RUN_COUNT = "3"      # number of pings per check
POLL_RETRIES = 4     # how many times to poll for a result
POLL_WAIT = 5         # seconds between polls
POST_COMMAND_WAIT = 8  # initial wait before first poll

STEP1_URL = "https://v2.aiori.in/api/anchor/command-history/"
STEP4_URL = "https://v2.aiori.in/api/anchor/command-result/"


def step2_url(lease_id):
    return f"https://apird3v0.aior.in/apisrv/api/v1/ping/?lease_id={lease_id}"


# =========================================================
# LOAD ANCHOR LIST
# =========================================================

try:
    df = pd.read_excel(EXCEL_FILE)
    print(f"Loaded {len(df)} anchors from {EXCEL_FILE}")
except Exception as e:
    print("Error loading Excel file:", e)
    sys.exit(1)

results = []

# =========================================================
# CHECK EACH ANCHOR
# =========================================================

for _, row in df.iterrows():
    anchor_id = int(row["ANCHOR_ID"])
    anchor_location = str(row["ANCHOR_LOCATION"])
    lease_id = str(row["LEASE_ID"])
    anchor_anchor_id = str(row["ANCHOR_ANCHOR_ID"])

    # Extra metadata columns present in this anchor sheet (kept for reporting)
    anchor_name = str(row.get("anchor_names", ""))
    public_ip = str(row.get("public_ip", ""))
    latitude = row.get("latitude", "")
    longitude = row.get("longitude", "")
    serial_id = row.get("serial_id", "")

    print("\n" + "=" * 70)
    print(f"CHECKING ANCHOR: {anchor_name} / {anchor_location} (ID: {anchor_id})")
    print("=" * 70)

    status = "UNKNOWN"
    detail = ""

    # ---------------- STEP 1: issue ping command ----------------
    try:
        r1 = requests.post(
            STEP1_URL,
            headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
            json={
                "cmd_value": "ping",
                "cmd_type": QUERY_TYPE,
                "hosts": TARGET_HOST,
                "anchor_ids": anchor_id,
                "region": anchor_location,
                "run_time": "1",
                "run_count": RUN_COUNT,
            },
            timeout=20,
        )
        data1 = r1.json()
        command_id = data1.get("obj_id")
        if not command_id:
            results.append((anchor_id, anchor_name, anchor_location, public_ip, latitude, longitude, serial_id, "DOWN", "No command_id (anchor may be offline)"))
            print("DOWN - could not create command")
            continue
    except Exception as e:
        results.append((anchor_id, anchor_name, anchor_location, public_ip, latitude, longitude, serial_id, "DOWN", f"Step1 error: {e}"))
        print(f"DOWN - step1 error: {e}")
        continue

    # ---------------- STEP 2: register query ----------------
    try:
        r2 = requests.post(
            step2_url(lease_id),
            headers={"Apikey": API_KEY},
            json={
                "cmd_value": "ping",
                "cmd_type": QUERY_TYPE,
                "hosts": [TARGET_HOST],
                "anchors": [anchor_anchor_id],
                "region": anchor_location,
                "run_count": RUN_COUNT,
            },
            timeout=20,
        )
        data2 = r2.json()
        query_id = data2.get("id")
        if not query_id:
            results.append((anchor_id, anchor_name, anchor_location, public_ip, latitude, longitude, serial_id, "DOWN", "No query_id"))
            print("DOWN - could not register query")
            continue
    except Exception as e:
        results.append((anchor_id, anchor_name, anchor_location, public_ip, latitude, longitude, serial_id, "DOWN", f"Step2 error: {e}"))
        print(f"DOWN - step2 error: {e}")
        continue

    # ---------------- STEP 3: mark running ----------------
    try:
        requests.put(
            STEP1_URL,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {TOKEN}"},
            json={"id": command_id, "query_id": query_id, "status": "running"},
            timeout=20,
        )
    except Exception as e:
        # Not fatal on its own, but worth noting
        detail = f"Step3 warning: {e}; "

    # ---------------- STEP 4: poll for result ----------------
    print(f"Waiting {POST_COMMAND_WAIT}s for result...")
    time.sleep(POST_COMMAND_WAIT)

    final_data = None
    last_error = None

    for attempt in range(1, POLL_RETRIES + 1):
        try:
            r4 = requests.post(
                STEP4_URL,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {TOKEN}"},
                json={"id": command_id},
                timeout=30,
            )

            if r4.status_code != 200 or not r4.text.strip():
                last_error = f"HTTP {r4.status_code} or empty body"
                time.sleep(POLL_WAIT)
                continue

            data4 = r4.json()

            if data4.get("status") == 1 and data4.get("data"):
                final_data = data4["data"]
                break

            last_error = data4.get("message", "result not ready")
            time.sleep(POLL_WAIT)

        except Exception as e:
            last_error = str(e)
            time.sleep(POLL_WAIT)

    # ---------------- EVALUATE STATUS ----------------
    if not final_data:
        status = "DOWN"
        detail += f"No result after {POLL_RETRIES} attempts ({last_error})"
        print(f"DOWN - {detail}")
    else:
        # final_data is typically a list of ping results from the anchor
        any_alive = any(item.get("is_alive") for item in final_data)
        avg_loss = None
        try:
            losses = [float(item.get("packet_loss", 100)) for item in final_data]
            avg_loss = sum(losses) / len(losses)
        except Exception:
            pass

        if any_alive:
            status = "UP"
            detail += f"is_alive=True, avg_packet_loss={avg_loss}"
            print(f"UP - {detail}")
        else:
            status = "DOWN"
            detail += f"is_alive=False for all results, avg_packet_loss={avg_loss}"
            print(f"DOWN - {detail}")

    results.append((anchor_id, anchor_name, anchor_location, public_ip, latitude, longitude, serial_id, status, detail))

# =========================================================
# SAVE SUMMARY CSV + PRINT TABLE
# =========================================================

with open(STATUS_CSV, mode="w", newline="", encoding="utf-8") as f:
    writer = csv.writer(f)
    writer.writerow(["ANCHOR_ID", "ANCHOR_NAME", "ANCHOR_LOCATION", "PUBLIC_IP", "LATITUDE", "LONGITUDE", "SERIAL_ID", "STATUS", "DETAIL", "CHECKED_AT"])
    now = datetime.now().isoformat()
    for anchor_id, anchor_name, anchor_location, public_ip, latitude, longitude, serial_id, status, detail in results:
        writer.writerow([anchor_id, anchor_name, anchor_location, public_ip, latitude, longitude, serial_id, status, detail, now])

print("\n" + "=" * 70)
print("SUMMARY")
print("=" * 70)
up_count = sum(1 for r in results if r[7] == "UP")
down_count = sum(1 for r in results if r[7] == "DOWN")
print(f"Total anchors checked : {len(results)}")
print(f"UP                    : {up_count}")
print(f"DOWN                  : {down_count}")
print(f"\nFull details saved to: {STATUS_CSV}")

for anchor_id, anchor_name, anchor_location, public_ip, latitude, longitude, serial_id, status, detail in results:
    marker = "✓" if status == "UP" else "✗"
    print(f"  [{marker}] {anchor_name:<8} {anchor_location:<25} (ID {anchor_id}, IP {public_ip}): {status}")