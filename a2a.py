"""
anchor_to_anchor_ping.py
=========================
Same AIORI ping-command flow as cidr.py, but instead of sweeping a CIDR
block, it pings anchor -> anchor using ONLY the public_ip already listed
for each anchor in up_anchors.xlsx (no CIDR expansion, no /24 sweep).

For every SOURCE anchor, it fires one ping command per minute at every
other anchor's public_ip (TARGET), collects RTT/jitter/packet-loss
metrics, and appends results incrementally to CSV/JSON so the run is
safe to interrupt and resume.

USAGE:
    python anchor_to_anchor_ping.py
    python anchor_to_anchor_ping.py --pairs 20          # quick test batch
    python anchor_to_anchor_ping.py --delay 90           # 90s between queries
    python anchor_to_anchor_ping.py --sources 55,57 --targets 66,67
    python anchor_to_anchor_ping.py -v                   # + step timing, HTTP status, progress/ETA
    python anchor_to_anchor_ping.py -vv                  # + full request/response JSON bodies

CONFIG:
    Set these as environment variables before running (do NOT hardcode
    secrets):

        AIORI_API_KEY   - your apikey
        AIORI_TOKEN     - your bearer token

    Falls back to the values already present in cidr.py if the env vars
    are not set, purely so this drops in without extra setup -- but you
    should rotate/move these to env vars, since they were committed in
    plaintext in cidr.py.

OUTPUT (all under ./output/ by default):
    - anchor_rtt_results.csv   : one row per (source anchor, target anchor) result
    - anchor_rtt_results.json  : same data, structured
    - anchor_rtt_results.txt   : raw response log

RESUME BEHAVIOR:
    On startup, the script reads anchor_rtt_results.csv (if it exists)
    and skips any (source_anchor_id, target_public_ip) pair that already
    has a row with a real status (not a *_ERROR / NO_* placeholder), so
    you can stop and restart without re-querying pairs you already have.
"""

import os
import sys
import csv
import json
import time
import argparse
import requests
import pandas as pd
from datetime import datetime

# =========================================================
# LOGGING
# =========================================================

VERBOSITY = 0  # set from args after parsing; 0=normal, 1=-v, 2=-vv


def _ts():
    return datetime.now().strftime("%H:%M:%S")


def log(msg, level=0):
    """level=0 always prints (normal); level=1 needs -v; level=2 needs -vv."""
    if VERBOSITY >= level:
        print(f"[{_ts()}] {msg}")


def log_json(label, payload, level=2, max_chars=2000):
    """Pretty-print a dict/response body, truncated, only at high verbosity."""
    if VERBOSITY < level:
        return
    try:
        text = json.dumps(payload, indent=2) if not isinstance(payload, str) else payload
    except Exception:
        text = str(payload)
    if len(text) > max_chars:
        text = text[:max_chars] + f"\n... [truncated, {len(text)} chars total]"
    print(f"[{_ts()}] {label}:\n{text}")


# =========================================================
# CONFIG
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

OUTPUT_DIR = "output"
CSV_OUTPUT = os.path.join(OUTPUT_DIR, "anchor_rtt_results.csv")
JSON_OUTPUT = os.path.join(OUTPUT_DIR, "anchor_rtt_results.json")
TEXT_OUTPUT = os.path.join(OUTPUT_DIR, "anchor_rtt_results.txt")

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

parser = argparse.ArgumentParser(description="Ping every anchor's public IP from every other anchor.")
parser.add_argument("--delay", type=float, default=60.0, help="Minimum seconds between successive query launches (default: 60).")
parser.add_argument("--pairs", type=int, default=None, help="Optional cap on total number of (source, target) pairs to run -- useful for a quick test batch.")
parser.add_argument("--sources", type=str, default=None, help="Comma-separated ANCHOR_IDs to use as sources (default: all anchors).")
parser.add_argument("--targets", type=str, default=None, help="Comma-separated ANCHOR_IDs to use as targets (default: all anchors with a public_ip).")
parser.add_argument("--excel", type=str, default=EXCEL_FILE, help="Path to the anchors Excel file.")
parser.add_argument(
    "-v", "--verbose", action="count", default=0,
    help="Increase output detail. -v adds per-step timing/HTTP status/progress+ETA. "
         "-vv also prints full request payloads and response bodies (truncated).",
)
args = parser.parse_args()

VERBOSITY = args.verbose
log(f"Verbosity level: {VERBOSITY} ({'normal' if VERBOSITY == 0 else '-v' if VERBOSITY == 1 else '-vv'})")

# =========================================================
# LOAD EXCEL
# =========================================================

try:
    df = pd.read_excel(args.excel)
    print(f"Anchor file loaded successfully. Total Anchors Found: {len(df)}")
    log(f"Excel columns: {list(df.columns)}", level=1)
except Exception as e:
    print("Error loading Excel file:", e)
    sys.exit(1)

required_cols = {"ANCHOR_ID", "ANCHOR_LOCATION", "LEASE_ID", "ANCHOR_ANCHOR_ID", "public_ip"}
missing_cols = required_cols - set(df.columns)
if missing_cols:
    print(f"ERROR: Excel file is missing required column(s): {missing_cols}")
    sys.exit(1)

df["ANCHOR_ID"] = df["ANCHOR_ID"].astype(int)

# Anchors usable as a SOURCE need LEASE_ID + ANCHOR_ANCHOR_ID (all rows here have them).
sources_df = df.copy()

# Anchors usable as a TARGET need a real public_ip.
targets_df = df[df["public_ip"].notna() & (df["public_ip"].astype(str).str.strip() != "")].copy()

skipped_targets = df[~df.index.isin(targets_df.index)]
if len(skipped_targets):
    names = ", ".join(f"{r.ANCHOR_LOCATION} (ID {r.ANCHOR_ID})" for r in skipped_targets.itertuples())
    print(f"NOTE: skipping as targets (no public_ip): {names}")

# Optional filters
if args.sources:
    wanted = {int(x) for x in args.sources.split(",")}
    sources_df = sources_df[sources_df["ANCHOR_ID"].isin(wanted)]
    log(f"Source filter applied: {sorted(wanted)} -> {len(sources_df)} matching anchor(s)", level=1)
if args.targets:
    wanted = {int(x) for x in args.targets.split(",")}
    targets_df = targets_df[targets_df["ANCHOR_ID"].isin(wanted)]
    log(f"Target filter applied: {sorted(wanted)} -> {len(targets_df)} matching anchor(s)", level=1)

log(f"Usable sources ({len(sources_df)}): "
    f"{[(int(r.ANCHOR_ID), r.ANCHOR_LOCATION) for r in sources_df.itertuples()]}", level=2)
log(f"Usable targets ({len(targets_df)}): "
    f"{[(int(r.ANCHOR_ID), r.ANCHOR_LOCATION, r.public_ip) for r in targets_df.itertuples()]}", level=2)

# =========================================================
# BUILD (source, target) PAIR LIST -- excluding self-pairs
# =========================================================

pairs = []
for src in sources_df.itertuples():
    for tgt in targets_df.itertuples():
        if src.ANCHOR_ID == tgt.ANCHOR_ID:
            continue
        pairs.append((src, tgt))

total_pairs_available = len(pairs)

if args.pairs:
    pairs = pairs[: args.pairs]

print(f"Total (source -> target) pairs available: {total_pairs_available}")
print(f"Will run: {len(pairs)} pair(s)" + (f" (limited from {total_pairs_available})" if args.pairs else ""))
est_seconds = len(pairs) * args.delay
print(f"Estimated minimum runtime at {args.delay:.0f}s/query: {est_seconds/3600:.1f} hours\n")

# =========================================================
# OUTPUT SETUP / RESUME
# =========================================================

os.makedirs(OUTPUT_DIR, exist_ok=True)

csv_headers = [
    "SOURCE_ANCHOR_ID", "SOURCE_ANCHOR_LOCATION", "SOURCE_LEASE_ID", "SOURCE_ANCHOR_ANCHOR_ID",
    "TARGET_ANCHOR_ID", "TARGET_ANCHOR_LOCATION", "TARGET_PUBLIC_IP",
    "COMMAND_ID", "QUERY_ID", "STATUS",
    "IS_ALIVE", "PACKET_LOSS", "PACKETS_SENT", "PACKETS_RECEIVED",
    "JITTER", "RTT_MIN", "RTT_AVG", "RTT_MAX", "PROTOCOL", "TIME",
]

FAILURE_STATUSES = {"NO_COMMAND_ID", "NO_QUERY_ID", "NO_RESULT_AFTER_RETRIES"}


def is_failure_status(status):
    if status is None:
        return True
    s = str(status)
    return s in FAILURE_STATUSES or s.startswith("STEP1_ERROR") or s.startswith("STEP2_ERROR")


done_pairs = set()  # {(source_anchor_id, target_anchor_id)} already completed successfully

if os.path.exists(CSV_OUTPUT):
    try:
        existing = pd.read_csv(CSV_OUTPUT)
        for row in existing.itertuples():
            if not is_failure_status(row.STATUS):
                done_pairs.add((int(row.SOURCE_ANCHOR_ID), int(row.TARGET_ANCHOR_ID)))
        print(f"Resuming: found {len(done_pairs)} already-completed pair(s) in {CSV_OUTPUT}, will skip those.\n")
    except Exception as e:
        print(f"Could not read existing {CSV_OUTPUT} for resume ({e}); starting fresh.\n")
else:
    with open(CSV_OUTPUT, mode="w", newline="", encoding="utf-8") as csv_file:
        csv.writer(csv_file).writerow(csv_headers)

if not os.path.exists(TEXT_OUTPUT):
    with open(TEXT_OUTPUT, "w", encoding="utf-8") as txt:
        txt.write("ANCHOR-TO-ANCHOR PING RESULTS LOG\n")
        txt.write(f"Pairs planned this run: {len(pairs)}\n")
        txt.write("=" * 80 + "\n\n")

json_results = []
if os.path.exists(JSON_OUTPUT):
    try:
        with open(JSON_OUTPUT, "r", encoding="utf-8") as jf:
            json_results = json.load(jf)
    except Exception:
        json_results = []


def append_csv_row(row):
    with open(CSV_OUTPUT, mode="a", newline="", encoding="utf-8") as csv_file:
        csv.writer(csv_file).writerow(row)


def save_json():
    with open(JSON_OUTPUT, "w", encoding="utf-8") as jf:
        json.dump(json_results, jf, indent=2)


# =========================================================
# MAIN LOOP
# =========================================================

total_jobs = len(pairs)
job_num = 0
run_count = 0  # how many jobs actually executed this run (excludes skipped/resumed)
success_count = 0
failure_count = 0
run_start_time = time.time()

for src, tgt in pairs:
    job_num += 1

    SOURCE_ANCHOR_ID = int(src.ANCHOR_ID)
    SOURCE_ANCHOR_LOCATION = str(src.ANCHOR_LOCATION)
    SOURCE_LEASE_ID = str(src.LEASE_ID)
    SOURCE_ANCHOR_ANCHOR_ID = str(src.ANCHOR_ANCHOR_ID)

    TARGET_ANCHOR_ID = int(tgt.ANCHOR_ID)
    TARGET_ANCHOR_LOCATION = str(tgt.ANCHOR_LOCATION)
    TARGET_IP = str(tgt.public_ip)

    if (SOURCE_ANCHOR_ID, TARGET_ANCHOR_ID) in done_pairs:
        print(f"[{job_num}/{total_jobs}] SKIP (already done): {SOURCE_ANCHOR_LOCATION} -> {TARGET_ANCHOR_LOCATION}")
        continue

    job_start = time.time()

    # Progress + ETA based on actual elapsed time of completed jobs this run
    pct = (job_num - 1) / total_jobs * 100 if total_jobs else 0
    if run_count > 0:
        avg_job_time = (time.time() - run_start_time) / run_count
        remaining_jobs = total_jobs - (job_num - 1)
        eta_seconds = avg_job_time * remaining_jobs
        eta_str = f"{eta_seconds/3600:.1f}h" if eta_seconds >= 3600 else f"{eta_seconds/60:.1f}m"
    else:
        eta_str = "calculating..."

    print("\n" + "=" * 80)
    print(f"[{job_num}/{total_jobs}] ({pct:.1f}% done | ETA {eta_str}) "
          f"SOURCE: {SOURCE_ANCHOR_LOCATION} (ID {SOURCE_ANCHOR_ID})  ->  "
          f"TARGET: {TARGET_ANCHOR_LOCATION} (ID {TARGET_ANCHOR_ID}, {TARGET_IP})")
    print("=" * 80)
    log(f"Run tally so far -> success: {success_count}, failed: {failure_count}", level=1)

    COMMAND_ID = None
    QUERY_ID = None
    final_data = None
    step4_data = {}

    # ---------------- STEP 1 ----------------
    step1_payload = {
        "cmd_value": "ping",
        "cmd_type": QUERY_TYPE,
        "hosts": TARGET_IP,
        "anchor_ids": SOURCE_ANCHOR_ID,
        "region": SOURCE_ANCHOR_LOCATION,
        "run_time": "1",
        "run_count": RUN_COUNT,
    }
    log(f"STEP 1: POST {STEP1_URL}", level=1)
    log_json("STEP 1 request payload", step1_payload, level=2)
    try:
        step1_start = time.time()
        response1 = requests.post(
            STEP1_URL,
            headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
            json=step1_payload,
            timeout=20,
        )
        log(f"STEP 1: HTTP {response1.status_code} in {time.time() - step1_start:.2f}s", level=1)
        step1_data = response1.json()
        log_json("STEP 1 response body", step1_data, level=2)
        COMMAND_ID = step1_data.get("obj_id")

        if not COMMAND_ID:
            print("Failed to get COMMAND_ID")
            status = "NO_COMMAND_ID"
        else:
            log(f"STEP 1: got COMMAND_ID={COMMAND_ID}", level=1)
    except Exception as e:
        print("STEP 1 ERROR:", e)
        status = f"STEP1_ERROR: {e}"
        COMMAND_ID = None

    # ---------------- STEP 2 ----------------
    if COMMAND_ID:
        step2_payload = {
            "cmd_value": "ping",
            "cmd_type": QUERY_TYPE,
            "hosts": [TARGET_IP],
            "anchors": [SOURCE_ANCHOR_ANCHOR_ID],
            "region": SOURCE_ANCHOR_LOCATION,
            "run_count": RUN_COUNT,
        }
        log(f"STEP 2: POST {step2_url(SOURCE_LEASE_ID)}", level=1)
        log_json("STEP 2 request payload", step2_payload, level=2)
        try:
            step2_start = time.time()
            response2 = requests.post(
                step2_url(SOURCE_LEASE_ID),
                headers={"Apikey": API_KEY},
                json=step2_payload,
                timeout=20,
            )
            log(f"STEP 2: HTTP {response2.status_code} in {time.time() - step2_start:.2f}s", level=1)
            step2_data = response2.json()
            log_json("STEP 2 response body", step2_data, level=2)
            QUERY_ID = step2_data.get("id")

            if not QUERY_ID:
                print("Failed to get QUERY_ID")
                status = "NO_QUERY_ID"
            else:
                log(f"STEP 2: got QUERY_ID={QUERY_ID}", level=1)
        except Exception as e:
            print("STEP 2 ERROR:", e)
            status = f"STEP2_ERROR: {e}"
            QUERY_ID = None

    # ---------------- STEP 3 ----------------
    if COMMAND_ID and QUERY_ID:
        log(f"STEP 3: PUT {STEP1_URL} (mark command_id={COMMAND_ID} as running)", level=1)
        try:
            step3_start = time.time()
            response3 = requests.put(
                STEP1_URL,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {TOKEN}"},
                json={"id": COMMAND_ID, "query_id": QUERY_ID, "status": "running"},
                timeout=20,
            )
            log(f"STEP 3: HTTP {response3.status_code} in {time.time() - step3_start:.2f}s", level=1)
        except Exception as e:
            print("STEP 3 ERROR (non-fatal):", e)

        # ---------------- STEP 4 ----------------
        print(f"Waiting {POST_COMMAND_WAIT}s for result...")
        time.sleep(POST_COMMAND_WAIT)

        for attempt in range(1, MAX_RETRIES + 1):
            print(f"Attempt {attempt}/{MAX_RETRIES} to fetch result (command_id={COMMAND_ID})...")
            try:
                step4_start = time.time()
                response4 = requests.post(
                    STEP4_URL,
                    headers={"Content-Type": "application/json", "Authorization": f"Bearer {TOKEN}"},
                    json={"id": COMMAND_ID},
                    timeout=30,
                )
                log(f"STEP 4 attempt {attempt}: HTTP {response4.status_code} in {time.time() - step4_start:.2f}s", level=1)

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

                log_json(f"STEP 4 attempt {attempt} response body", step4_data, level=2)

                with open(TEXT_OUTPUT, "a", encoding="utf-8") as txt:
                    txt.write("\n" + "=" * 80 + "\n")
                    txt.write(f"SOURCE: {SOURCE_ANCHOR_LOCATION} (ID {SOURCE_ANCHOR_ID})\n")
                    txt.write(f"TARGET: {TARGET_ANCHOR_LOCATION} (ID {TARGET_ANCHOR_ID}, {TARGET_IP})\n")
                    txt.write(f"COMMAND ID: {COMMAND_ID}  QUERY ID: {QUERY_ID}  ATTEMPT: {attempt}\n")
                    txt.write(f"STATUS CODE: {response4.status_code}\n\n")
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

        status = step4_data.get("message") if final_data else "NO_RESULT_AFTER_RETRIES"

    # ---------------- SAVE RESULT ----------------
    base_row = [
        SOURCE_ANCHOR_ID, SOURCE_ANCHOR_LOCATION, SOURCE_LEASE_ID, SOURCE_ANCHOR_ANCHOR_ID,
        TARGET_ANCHOR_ID, TARGET_ANCHOR_LOCATION, TARGET_IP,
        COMMAND_ID, QUERY_ID, status,
    ]

    if final_data:
        success_count += 1
        for item in final_data:
            append_csv_row(base_row + [
                item.get("is_alive"), item.get("packet_loss"), item.get("packets_sent"),
                item.get("packets_received"), item.get("jitter"), item.get("rtt_min"),
                item.get("rtt_avg"), item.get("rtt_max"), item.get("protocol"), item.get("time"),
            ])
            print(f"  -> alive={item.get('is_alive')}  loss={item.get('packet_loss')}%  "
                  f"rtt(min/avg/max)={item.get('rtt_min')}/{item.get('rtt_avg')}/{item.get('rtt_max')} ms  "
                  f"jitter={item.get('jitter')}")
        json_results.append({
            "source_anchor_id": SOURCE_ANCHOR_ID, "source_anchor_location": SOURCE_ANCHOR_LOCATION,
            "target_anchor_id": TARGET_ANCHOR_ID, "target_anchor_location": TARGET_ANCHOR_LOCATION,
            "target_ip": TARGET_IP, "command_id": COMMAND_ID, "query_id": QUERY_ID,
            "status": status,
            "results": [
                {
                    "is_alive": i.get("is_alive"), "packet_loss": i.get("packet_loss"),
                    "packets_sent": i.get("packets_sent"), "packets_received": i.get("packets_received"),
                    "jitter": i.get("jitter"), "rtt_min": i.get("rtt_min"), "rtt_avg": i.get("rtt_avg"),
                    "rtt_max": i.get("rtt_max"), "protocol": i.get("protocol"), "time": i.get("time"),
                }
                for i in final_data
            ],
        })
    else:
        failure_count += 1
        print(f"  -> no result (status={status})")
        append_csv_row(base_row + ["", "", "", "", "", "", "", "", ""])
        json_results.append({
            "source_anchor_id": SOURCE_ANCHOR_ID, "source_anchor_location": SOURCE_ANCHOR_LOCATION,
            "target_anchor_id": TARGET_ANCHOR_ID, "target_anchor_location": TARGET_ANCHOR_LOCATION,
            "target_ip": TARGET_IP, "command_id": COMMAND_ID, "query_id": QUERY_ID,
            "status": status, "results": [],
        })

    save_json()
    log(f"Saved row(s) to {CSV_OUTPUT} and updated {JSON_OUTPUT}", level=1)
    run_count += 1

    # ---------------- RATE LIMIT: 1 query launch per `--delay` seconds ----------------
    elapsed = time.time() - job_start
    remaining = args.delay - elapsed
    if remaining > 0 and job_num < total_jobs:
        print(f"Job took {elapsed:.1f}s; sleeping {remaining:.1f}s to respect {args.delay:.0f}s/query pacing...")
        time.sleep(remaining)
    elif job_num < total_jobs:
        print(f"Job took {elapsed:.1f}s, already >= {args.delay:.0f}s -- moving on immediately.")

# =========================================================
# COMPLETED
# =========================================================

total_wall_seconds = time.time() - run_start_time

print("\n" + "=" * 80)
print("ANCHOR-TO-ANCHOR SWEEP FINISHED (this run)")
print("=" * 80)
print(f"Jobs executed this run : {run_count}  (success: {success_count}, failed/no-result: {failure_count})")
print(f"Jobs skipped (resumed) : {total_jobs - run_count}")
print(f"Wall-clock time        : {total_wall_seconds/60:.1f} min")
if run_count:
    print(f"Avg time per job        : {total_wall_seconds/run_count:.1f}s")
print(f"CSV Output  : {CSV_OUTPUT}")
print(f"JSON Output : {JSON_OUTPUT}")
print(f"Text Log    : {TEXT_OUTPUT}")
