"""
ping_cidr.py
============
Same flow as your original program1.py, but instead of pinging a single
IP/domain, it accepts a CIDR range (e.g. 203.129.222.147/24) and pings
every host IP in that range, from every anchor in your Excel sheet.

USAGE:
    python ping_cidr.py <CIDR>

    Example:
        python ping_cidr.py 203.129.222.147/24

    Optional: limit how many IPs from the range are actually tested
    (useful since a /24 = 254 hosts x N anchors gets very large, very fast):

        python ping_cidr.py 203.129.222.147/24 --limit 20

CONFIG:
    Set these as environment variables before running (do NOT hardcode
    secrets in the script):

        AIORI_API_KEY   - your apikey
        AIORI_TOKEN     - your bearer token

OUTPUT:
    - ping_results.csv  : one row per (anchor, target IP) ping result
    - ping_results.txt  : raw response log, same as your original script
"""

import os
import sys
import csv
import json
import time
import ipaddress
import argparse
import requests
import pandas as pd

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
EXCEL_FILE = "up_anchors.xlsx"
CSV_OUTPUT = "ping_results.csv"
JSON_OUTPUT = "ping_results.json"
TEXT_OUTPUT = "ping_results.txt"

RUN_COUNT = "3"
MAX_RETRIES = 4
WAIT_TIME = 5
POST_COMMAND_WAIT = 10

STEP1_URL = "https://v2.aiori.in/api/anchor/command-history/"
STEP4_URL = "https://v2.aiori.in/api/anchor/command-result/"


def step2_url(lease_id):
    return f"https://apird3v0.aior.in/apisrv/api/v1/ping/?lease_id={lease_id}"


# =========================================================
# PARSE ARGS
# =========================================================

parser = argparse.ArgumentParser(description="Ping every IP in a CIDR range from every anchor.")
parser.add_argument("cidr", help="CIDR range, e.g. 203.129.222.147/24")
parser.add_argument(
    "--limit",
    type=int,
    default=None,
    help="Optional cap on number of host IPs to test from the CIDR range (recommended for large ranges).",
)
args = parser.parse_args()

# =========================================================
# EXPAND CIDR INTO INDIVIDUAL IPs
# =========================================================

try:
    network = ipaddress.ip_network(args.cidr, strict=False)
except ValueError as e:
    print(f"ERROR: Invalid CIDR '{args.cidr}': {e}")
    sys.exit(1)

# .hosts() excludes network and broadcast addresses for IPv4
target_ips = [str(ip) for ip in network.hosts()]

if not target_ips:
    # e.g. a /32 single-host network — .hosts() returns nothing, so use it directly
    target_ips = [str(network.network_address)]

total_in_range = len(target_ips)

if args.limit:
    target_ips = target_ips[: args.limit]

print(f"CIDR {args.cidr} contains {total_in_range} usable host IP(s).")
print(f"Will test {len(target_ips)} IP(s)" + (f" (limited from {total_in_range})" if args.limit else "") + ".")

if total_in_range > 50 and not args.limit:
    print(
        f"\nWARNING: {total_in_range} IPs in range with no --limit set. "
        f"This will run {total_in_range} pings PER ANCHOR, which can take a long time "
        f"and generate a very large number of API calls.\n"
        f"Consider re-running with e.g. --limit 20 to test a sample first.\n"
    )
    time.sleep(3)

# =========================================================
# LOAD EXCEL
# =========================================================

try:
    df = pd.read_excel(EXCEL_FILE)
    print(f"\nAnchor file loaded successfully. Total Anchors Found: {len(df)}")
except Exception as e:
    print("Error loading Excel file:", e)
    sys.exit(1)

# =========================================================
# CREATE CSV FILE WITH HEADERS
# =========================================================

csv_headers = [
    "ANCHOR_ID",
    "ANCHOR_LOCATION",
    "LEASE_ID",
    "ANCHOR_ANCHOR_ID",
    "TARGET_IP",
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
    "TIME",
]

with open(CSV_OUTPUT, mode="w", newline="", encoding="utf-8") as csv_file:
    writer = csv.writer(csv_file)
    writer.writerow(csv_headers)

with open(TEXT_OUTPUT, "w", encoding="utf-8") as txt:
    txt.write("PING RESULTS LOG (CIDR MODE)\n")
    txt.write(f"CIDR: {args.cidr} | IPs tested: {len(target_ips)} of {total_in_range}\n")
    txt.write("=" * 80 + "\n\n")

# =========================================================
# LOOP THROUGH ALL ANCHORS x ALL TARGET IPs
# =========================================================

total_jobs = len(df) * len(target_ips)
job_num = 0
json_results = []  # collects one dict per (anchor, target IP) result, for JSON output

for _, row in df.iterrows():

    ANCHOR_ID = int(row["ANCHOR_ID"])
    ANCHOR_LOCATION = str(row["ANCHOR_LOCATION"])
    LEASE_ID = str(row["LEASE_ID"])
    ANCHOR_ANCHOR_ID = str(row["ANCHOR_ANCHOR_ID"])

    for TARGET_IP in target_ips:

        job_num += 1

        print("\n" + "=" * 80)
        print(f"[{job_num}/{total_jobs}] ANCHOR: {ANCHOR_LOCATION} (ID {ANCHOR_ID})  ->  TARGET: {TARGET_IP}")
        print("=" * 80)

        # ---------------- STEP 1 ----------------
        try:
            response1 = requests.post(
                STEP1_URL,
                headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
                json={
                    "cmd_value": "ping",
                    "cmd_type": QUERY_TYPE,
                    "hosts": TARGET_IP,
                    "anchor_ids": ANCHOR_ID,
                    "region": ANCHOR_LOCATION,
                    "run_time": "1",
                    "run_count": RUN_COUNT,
                },
                timeout=20,
            )
            step1_data = response1.json()
            COMMAND_ID = step1_data.get("obj_id")

            if not COMMAND_ID:
                print("Failed to get COMMAND_ID")
                with open(CSV_OUTPUT, mode="a", newline="", encoding="utf-8") as csv_file:
                    csv.writer(csv_file).writerow(
                        [ANCHOR_ID, ANCHOR_LOCATION, LEASE_ID, ANCHOR_ANCHOR_ID, TARGET_IP,
                         "", "", "NO_COMMAND_ID", "", "", "", "", "", "", "", "", "", ""]
                    )
                json_results.append({
                    "anchor_id": ANCHOR_ID, "anchor_location": ANCHOR_LOCATION,
                    "lease_id": LEASE_ID, "anchor_anchor_id": ANCHOR_ANCHOR_ID,
                    "target_ip": TARGET_IP, "command_id": None, "query_id": None,
                    "status": "NO_COMMAND_ID", "results": [],
                })
                continue

        except Exception as e:
            print("STEP 1 ERROR:", e)
            with open(CSV_OUTPUT, mode="a", newline="", encoding="utf-8") as csv_file:
                csv.writer(csv_file).writerow(
                    [ANCHOR_ID, ANCHOR_LOCATION, LEASE_ID, ANCHOR_ANCHOR_ID, TARGET_IP,
                     "", "", f"STEP1_ERROR: {e}", "", "", "", "", "", "", "", "", "", ""]
                )
            json_results.append({
                "anchor_id": ANCHOR_ID, "anchor_location": ANCHOR_LOCATION,
                "lease_id": LEASE_ID, "anchor_anchor_id": ANCHOR_ANCHOR_ID,
                "target_ip": TARGET_IP, "command_id": None, "query_id": None,
                "status": f"STEP1_ERROR: {e}", "results": [],
            })
            continue

        # ---------------- STEP 2 ----------------
        try:
            response2 = requests.post(
                step2_url(LEASE_ID),
                headers={"Apikey": API_KEY},
                json={
                    "cmd_value": "ping",
                    "cmd_type": QUERY_TYPE,
                    "hosts": [TARGET_IP],
                    "anchors": [ANCHOR_ANCHOR_ID],
                    "region": ANCHOR_LOCATION,
                    "run_count": RUN_COUNT,
                },
                timeout=20,
            )
            step2_data = response2.json()
            QUERY_ID = step2_data.get("id")

            if not QUERY_ID:
                print("Failed to get QUERY_ID")
                with open(CSV_OUTPUT, mode="a", newline="", encoding="utf-8") as csv_file:
                    csv.writer(csv_file).writerow(
                        [ANCHOR_ID, ANCHOR_LOCATION, LEASE_ID, ANCHOR_ANCHOR_ID, TARGET_IP,
                         COMMAND_ID, "", "NO_QUERY_ID", "", "", "", "", "", "", "", "", "", ""]
                    )
                json_results.append({
                    "anchor_id": ANCHOR_ID, "anchor_location": ANCHOR_LOCATION,
                    "lease_id": LEASE_ID, "anchor_anchor_id": ANCHOR_ANCHOR_ID,
                    "target_ip": TARGET_IP, "command_id": COMMAND_ID, "query_id": None,
                    "status": "NO_QUERY_ID", "results": [],
                })
                continue

        except Exception as e:
            print("STEP 2 ERROR:", e)
            with open(CSV_OUTPUT, mode="a", newline="", encoding="utf-8") as csv_file:
                csv.writer(csv_file).writerow(
                    [ANCHOR_ID, ANCHOR_LOCATION, LEASE_ID, ANCHOR_ANCHOR_ID, TARGET_IP,
                     COMMAND_ID, "", f"STEP2_ERROR: {e}", "", "", "", "", "", "", "", "", "", ""]
                )
            json_results.append({
                "anchor_id": ANCHOR_ID, "anchor_location": ANCHOR_LOCATION,
                "lease_id": LEASE_ID, "anchor_anchor_id": ANCHOR_ANCHOR_ID,
                "target_ip": TARGET_IP, "command_id": COMMAND_ID, "query_id": None,
                "status": f"STEP2_ERROR: {e}", "results": [],
            })
            continue

        # ---------------- STEP 3 ----------------
        try:
            requests.put(
                STEP1_URL,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {TOKEN}"},
                json={"id": COMMAND_ID, "query_id": QUERY_ID, "status": "running"},
                timeout=20,
            )
        except Exception as e:
            print("STEP 3 ERROR (non-fatal):", e)

        # ---------------- STEP 4 ----------------
        print(f"Waiting {POST_COMMAND_WAIT}s for result...")
        time.sleep(POST_COMMAND_WAIT)

        final_data = None
        step4_data = {}

        for attempt in range(1, MAX_RETRIES + 1):

            print(f"Attempt {attempt} to fetch result...")

            try:
                response4 = requests.post(
                    STEP4_URL,
                    headers={"Content-Type": "application/json", "Authorization": f"Bearer {TOKEN}"},
                    json={"id": COMMAND_ID},
                    timeout=30,
                )

                if response4.status_code != 200 or not response4.text.strip():
                    print(f"Server returned {response4.status_code} or empty body")
                    time.sleep(WAIT_TIME)
                    continue

                try:
                    step4_data = response4.json()
                except Exception as json_error:
                    print("JSON Parse Error:", json_error)
                    time.sleep(WAIT_TIME)
                    continue

                with open(TEXT_OUTPUT, "a", encoding="utf-8") as txt:
                    txt.write("\n" + "=" * 80 + "\n")
                    txt.write(f"ANCHOR LOCATION : {ANCHOR_LOCATION}\n")
                    txt.write(f"ANCHOR ID       : {ANCHOR_ID}\n")
                    txt.write(f"TARGET IP       : {TARGET_IP}\n")
                    txt.write(f"COMMAND ID      : {COMMAND_ID}\n")
                    txt.write(f"QUERY ID        : {QUERY_ID}\n")
                    txt.write(f"ATTEMPT         : {attempt}\n")
                    txt.write(f"STATUS CODE     : {response4.status_code}\n\n")
                    txt.write(response4.text)
                    txt.write("\n")

                if step4_data.get("status") == 1 and step4_data.get("data"):
                    final_data = step4_data["data"]
                    print("Result fetched successfully.")
                    break

                print(f"Result not ready yet ({step4_data.get('message', 'no message')}). Waiting {WAIT_TIME}s...")
                time.sleep(WAIT_TIME)

            except requests.exceptions.Timeout:
                print("Request timed out.")
                time.sleep(WAIT_TIME)

            except requests.exceptions.ConnectionError:
                print("Connection error occurred.")
                time.sleep(WAIT_TIME)

            except Exception as e:
                print("STEP 4 ERROR:", e)
                time.sleep(WAIT_TIME)

        # ---------------- SAVE RESULT ----------------
        with open(CSV_OUTPUT, mode="a", newline="", encoding="utf-8") as csv_file:
            writer = csv.writer(csv_file)

            if final_data:
                for item in final_data:
                    writer.writerow([
                        ANCHOR_ID,
                        ANCHOR_LOCATION,
                        LEASE_ID,
                        ANCHOR_ANCHOR_ID,
                        TARGET_IP,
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
                        item.get("time"),
                    ])

                json_results.append({
                    "anchor_id": ANCHOR_ID,
                    "anchor_location": ANCHOR_LOCATION,
                    "lease_id": LEASE_ID,
                    "anchor_anchor_id": ANCHOR_ANCHOR_ID,
                    "target_ip": TARGET_IP,
                    "command_id": COMMAND_ID,
                    "query_id": QUERY_ID,
                    "status": step4_data.get("message"),
                    "results": [
                        {
                            "is_alive": item.get("is_alive"),
                            "packet_loss": item.get("packet_loss"),
                            "packets_sent": item.get("packets_sent"),
                            "packets_received": item.get("packets_received"),
                            "jitter": item.get("jitter"),
                            "rtt_min": item.get("rtt_min"),
                            "rtt_avg": item.get("rtt_avg"),
                            "rtt_max": item.get("rtt_max"),
                            "protocol": item.get("protocol"),
                            "time": item.get("time"),
                        }
                        for item in final_data
                    ],
                })
            else:
                # No result after all retries — still log a row so the CIDR sweep is complete
                writer.writerow([
                    ANCHOR_ID, ANCHOR_LOCATION, LEASE_ID, ANCHOR_ANCHOR_ID, TARGET_IP,
                    COMMAND_ID, QUERY_ID, "NO_RESULT_AFTER_RETRIES",
                    "", "", "", "", "", "", "", "", "", "",
                ])

                json_results.append({
                    "anchor_id": ANCHOR_ID,
                    "anchor_location": ANCHOR_LOCATION,
                    "lease_id": LEASE_ID,
                    "anchor_anchor_id": ANCHOR_ANCHOR_ID,
                    "target_ip": TARGET_IP,
                    "command_id": COMMAND_ID,
                    "query_id": QUERY_ID,
                    "status": "NO_RESULT_AFTER_RETRIES",
                    "results": [],
                })

# =========================================================
# COMPLETED
# =========================================================

with open(JSON_OUTPUT, "w", encoding="utf-8") as json_file:
    json.dump(json_results, json_file, indent=2)

print("\n" + "=" * 80)
print("ALL ANCHOR x IP TESTS COMPLETED")
print("=" * 80)
print(f"\nCSV Output Saved  : {CSV_OUTPUT}")
print(f"JSON Output Saved : {JSON_OUTPUT}")
print(f"Text Log Saved    : {TEXT_OUTPUT}")