import os
import requests
import json
import time
import pandas as pd
import sys
import csv
from datetime import datetime

# =========================================================
# FIXED CONFIG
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

# =========================================================
# FILE CONFIG
# =========================================================

EXCEL_FILE = "anchor.xlsx"

CSV_OUTPUT = "ping_results.csv"
TEXT_OUTPUT = "ping_results.txt"

# =========================================================
# USER INPUT
# =========================================================

if len(sys.argv) < 2:
    print("Usage: python program1.py <IP_OR_DOMAIN>")
    sys.exit(1)

DOMAIN = sys.argv[1].strip()

# =========================================================
# LOAD EXCEL
# =========================================================

try:
    df = pd.read_excel(EXCEL_FILE)

    print("\nAnchor file loaded successfully.")
    print(f"Total Anchors Found: {len(df)}")

except Exception as e:
    print("Error loading Excel file:", e)
    exit()

# =========================================================
# CREATE CSV FILE WITH HEADERS
# =========================================================

csv_headers = [
    "ANCHOR_ID",
    "ANCHOR_LOCATION",
    "LEASE_ID",
    "ANCHOR_ANCHOR_ID",
    "COMMAND_ID",
    "QUERY_ID",
    "STATUS",
    "IS_ALIVE",
    "PACKET_LOSS",
    "PACKETS_SENT",
    "PACKETS_RECEIVED",
    "JITTER",
    "RTT_MIN",
    "RTT_AVG",
    "RTT_MAX",
    "PROTOCOL",
    "TIME"
]

with open(CSV_OUTPUT, mode="w", newline="", encoding="utf-8") as csv_file:
    writer = csv.writer(csv_file)
    writer.writerow(csv_headers)

# =========================================================
# TEXT FILE START
# =========================================================

with open(TEXT_OUTPUT, "w", encoding="utf-8") as txt:
    txt.write("PING RESULTS LOG\n")
    txt.write("=" * 80 + "\n\n")

# =========================================================
# LOOP THROUGH ALL ANCHORS
# =========================================================

for index, row in df.iterrows():

    ANCHOR_ID = int(row["ANCHOR_ID"])
    ANCHOR_LOCATION = str(row["ANCHOR_LOCATION"])
    LEASE_ID = str(row["LEASE_ID"])
    ANCHOR_ANCHOR_ID = str(row["ANCHOR_ANCHOR_ID"])

    print("\n" + "=" * 80)
    print(f"RUNNING FOR ANCHOR: {ANCHOR_LOCATION} | ID: {ANCHOR_ID}")
    print("=" * 80)

    # =====================================================
    # STEP 1
    # =====================================================

    STEP1_URL = "https://v2.aiori.in/api/anchor/command-history/"

    step1_headers = {
        "Authorization": f"Bearer {TOKEN}",
        "Content-Type": "application/json"
    }

    step1_payload = {
        "cmd_value": "ping",
        "cmd_type": QUERY_TYPE,
        "hosts": DOMAIN,
        "anchor_ids": ANCHOR_ID,
        "region": ANCHOR_LOCATION,
        "run_time": "1",
        "run_count": "3"
    }

    print("\n================ STEP 1 =================")

    try:
        response1 = requests.post(
            STEP1_URL,
            headers=step1_headers,
            json=step1_payload
        )

        print("Status Code:", response1.status_code)

        step1_data = response1.json()

        print(json.dumps(step1_data, indent=4))

        COMMAND_ID = step1_data.get("obj_id")

        if not COMMAND_ID:
            print("Failed to get COMMAND_ID")
            continue

    except Exception as e:
        print("STEP 1 ERROR:", e)
        continue

    # =====================================================
    # STEP 2
    # =====================================================

    STEP2_URL = (
        f"https://apird3v0.aior.in/apisrv/api/v1/ping/?lease_id={LEASE_ID}"
    )

    step2_headers = {
        "Apikey": API_KEY
    }

    step2_payload = {
        "cmd_value": "ping",
        "cmd_type": QUERY_TYPE,
        "hosts": [DOMAIN],
        "anchors": [ANCHOR_ANCHOR_ID],
        "region": ANCHOR_LOCATION,
        "run_count": "3"
    }

    print("\n================ STEP 2 =================")

    try:
        response2 = requests.post(
            STEP2_URL,
            headers=step2_headers,
            json=step2_payload
        )

        print("Status Code:", response2.status_code)

        step2_data = response2.json()

        print(json.dumps(step2_data, indent=4))

        QUERY_ID = step2_data.get("id")

        if not QUERY_ID:
            print("Failed to get QUERY_ID")
            continue

    except Exception as e:
        print("STEP 2 ERROR:", e)
        continue

    # =====================================================
    # STEP 3
    # =====================================================

    STEP3_URL = "https://v2.aiori.in/api/anchor/command-history/"

    step3_headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {TOKEN}"
    }

    step3_payload = {
        "id": COMMAND_ID,
        "query_id": QUERY_ID,
        "status": "running"
    }

    print("\n================ STEP 3 =================")

    try:
        response3 = requests.put(
            STEP3_URL,
            headers=step3_headers,
            json=step3_payload
        )

        print("Status Code:", response3.status_code)

        step3_data = response3.json()

        print(json.dumps(step3_data, indent=4))

    except Exception as e:
        print("STEP 3 ERROR:", e)
        continue

    # =====================================================
    # STEP 4 - FETCH RESULTS WITH RETRY
    # =====================================================

    print("\nWaiting for results...")

    time.sleep(10)

    STEP4_URL = "https://v2.aiori.in/api/anchor/command-result/"

    step4_headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {TOKEN}"
    }

    step4_payload = {
        "id": COMMAND_ID
    }

    print("\n================ STEP 4 =================")

    MAX_RETRIES = 4
    WAIT_TIME = 5

    final_data = None

    for attempt in range(1, MAX_RETRIES + 1):

        print(f"\nAttempt {attempt} to fetch result...")

        try:

            response4 = requests.post(
                STEP4_URL,
                headers=step4_headers,
                json=step4_payload,
                timeout=30
            )

            print("Status Code:", response4.status_code)

            # ============================================
            # PRINT RAW RESPONSE
            # ============================================

            print("\nRaw Response:")
            print(response4.text)

            # ============================================
            # HANDLE SERVER ERRORS
            # ============================================

            if response4.status_code != 200:

                print(f"\nServer returned {response4.status_code}")

                time.sleep(WAIT_TIME)
                continue

            # ============================================
            # HANDLE EMPTY RESPONSE
            # ============================================

            if not response4.text.strip():

                print("\nEmpty response received.")

                time.sleep(WAIT_TIME)
                continue

            # ============================================
            # SAFE JSON PARSING
            # ============================================

            try:
                step4_data = response4.json()

            except Exception as json_error:

                print("\nJSON Parse Error:", json_error)

                time.sleep(WAIT_TIME)
                continue

            # ============================================
            # PRETTY PRINT JSON
            # ============================================

            print(json.dumps(step4_data, indent=4))

            # ============================================
            # SAVE RAW LOG
            # ============================================

            with open(TEXT_OUTPUT, "a", encoding="utf-8") as txt:

                txt.write("\n" + "=" * 80 + "\n")
                txt.write(f"ANCHOR LOCATION : {ANCHOR_LOCATION}\n")
                txt.write(f"ANCHOR ID       : {ANCHOR_ID}\n")
                txt.write(f"COMMAND ID      : {COMMAND_ID}\n")
                txt.write(f"QUERY ID        : {QUERY_ID}\n")
                txt.write(f"ATTEMPT         : {attempt}\n")
                txt.write(f"STATUS CODE     : {response4.status_code}\n\n")

                txt.write(response4.text)
                txt.write("\n")

            # ============================================
            # CHECK IF DATA READY
            # ============================================

            if (
                step4_data.get("status") == 1
                and step4_data.get("data")
            ):

                final_data = step4_data["data"]

                print("\nResult fetched successfully.")
                break

            print(f"\nResult not ready yet. Waiting {WAIT_TIME} seconds...")

            time.sleep(WAIT_TIME)

        except requests.exceptions.Timeout:

            print("\nRequest timed out.")

            time.sleep(WAIT_TIME)

        except requests.exceptions.ConnectionError:

            print("\nConnection error occurred.")

            time.sleep(WAIT_TIME)

        except Exception as e:

            print("\nSTEP 4 ERROR:", e)

            time.sleep(WAIT_TIME)

    # =====================================================
    # SAVE FINAL RESULTS TO CSV
    # =====================================================

    if final_data:

        with open(CSV_OUTPUT, mode="a", newline="", encoding="utf-8") as csv_file:

            writer = csv.writer(csv_file)

            for item in final_data:

                writer.writerow([
                    ANCHOR_ID,
                    ANCHOR_LOCATION,
                    LEASE_ID,
                    ANCHOR_ANCHOR_ID,
                    COMMAND_ID,
                    QUERY_ID,
                    step4_data.get("message"),
                    item.get("is_alive"),
                    item.get("packet_loss"),
                    item.get("packets_sent"),
                    item.get("packets_received"),
                    item.get("jitter"),
                    item.get("rtt_min"),
                    item.get("rtt_avg"),
                    item.get("rtt_max"),
                    item.get("protocol"),
                    item.get("time")
                ])

# =========================================================
# COMPLETED
# =========================================================

print("\n" + "=" * 80)
print("ALL ANCHOR TESTS COMPLETED")
print("=" * 80)

print(f"\nCSV Output Saved  : {CSV_OUTPUT}")
print(f"Text Log Saved    : {TEXT_OUTPUT}")
