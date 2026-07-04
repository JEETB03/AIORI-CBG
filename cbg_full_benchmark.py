#!/usr/bin/env python3
"""
cbg_full_benchmark.py
======================
Full, self-calibrated CBG (Constraint-Based Geolocation) leave-one-out
benchmark, using REAL anchor-to-anchor RTT mesh measurements
(anchor_rtt_results.csv / .json).

This is the complete algorithm from Gueye et al. (2006) / replicated by
Menon (2018) -- unlike the earlier baseline-only run (which had no
inter-anchor data to calibrate against), this version fits a genuine
per-landmark "bestline" from real measured RTTs to every other anchor,
then leave-one-out geolocates every anchor as if it were an unknown
target, using the remaining anchors as landmarks.

Pipeline
--------
1. Load anchors (id, location, lat/lon) from up_anchors.xlsx.
2. Load the anchor-to-anchor RTT mesh from anchor_rtt_results.csv/json,
   collapsing (possibly duplicated, multi-sample) rows to one
   minimum-RTT measurement per source->target pair (the paper's
   recommended way to filter out queueing-delay noise).
3. For each anchor used as a held-out target:
     a. Every OTHER anchor with known coordinates is a landmark.
     b. Each landmark's bestline (y = m*x + b) is fit via linear
        programming against its REAL measured RTTs to all other
        landmarks (Gueye et al. eq. 1-2) -- this is the actual
        self-calibration step that was missing before.
     c. The landmark's measured RTT to the held-out target is converted
        to a distance constraint via the fitted bestline (eq. 3).
     d. All landmark discs are intersected (with Menon's radius-
        inflation fallback ladder for empty intersections) to get a
        confidence-region polygon; its centroid is the location
        estimate (eq. 4-7).
4. Compare estimated vs. true coordinates and report error statistics.

Usage
-----
    python3 cbg_full_benchmark.py \
        --xlsx up_anchors.xlsx \
        --rtt-results anchor_rtt_results.csv \
        --out-prefix cbg_full_results
"""

import argparse
import csv
import json
import statistics
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone

import openpyxl

from cbg_core import (
    BASELINE_SLOPE_MS_PER_KM,
    INFLATION_FACTORS,
    bestline_distance_constraint,
    compute_bestline,
    haversine_km,
    make_local_projection,
    multilaterate,
)

REQUIRED_COLUMNS = [
    "ANCHOR_ID", "ANCHOR_LOCATION", "anchor_names",
    "public_ip", "latitude", "longitude",
]


# --------------------------------------------------------------------------
# Loading
# --------------------------------------------------------------------------

def load_anchors(xlsx_path):
    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    header = rows[0]
    idx = {name: i for i, name in enumerate(header)}

    missing_cols = [c for c in REQUIRED_COLUMNS if c not in idx]
    if missing_cols:
        raise ValueError(f"xlsx is missing required column(s): {missing_cols}")

    usable, dropped = [], []
    for r in rows[1:]:
        if r is None or all(v is None for v in r):
            continue
        lat = r[idx["latitude"]]
        lon = r[idx["longitude"]]
        rec = {
            "anchor_id": int(r[idx["ANCHOR_ID"]]),
            "location": r[idx["ANCHOR_LOCATION"]],
            "anchor_name": r[idx["anchor_names"]],
            "public_ip": r[idx["public_ip"]],
            "lat": float(lat) if lat is not None else None,
            "lon": float(lon) if lon is not None else None,
        }
        if rec["lat"] is None or rec["lon"] is None:
            dropped.append(rec)
        else:
            usable.append(rec)
    return usable, dropped


def load_rtt_mesh(path):
    """
    Load anchor-to-anchor RTT measurements from either the CSV or JSON
    export format. Returns a dict {(src_id, tgt_id): min_rtt_ms} using
    only live (is_alive) samples, taking the minimum RTT across all
    duplicate/repeated samples for that source->target pair (per the
    paper's recommendation to use minimum RTT as the best proxy for
    propagation delay).
    """
    best = {}

    def consider(src, tgt, is_alive, rtt_min):
        if not is_alive or rtt_min is None or rtt_min <= 0:
            return
        key = (src, tgt)
        if key not in best or rtt_min < best[key]:
            best[key] = rtt_min

    if path.lower().endswith(".json"):
        with open(path) as f:
            data = json.load(f)
        for entry in data:
            src = int(entry["source_anchor_id"])
            tgt = int(entry["target_anchor_id"])
            for res in entry.get("results", []):
                consider(src, tgt, bool(res.get("is_alive")), res.get("rtt_min"))
    else:
        with open(path, newline="") as f:
            reader = csv.DictReader(f)
            for r in reader:
                src = int(r["SOURCE_ANCHOR_ID"])
                tgt = int(r["TARGET_ANCHOR_ID"])
                alive = str(r.get("IS_ALIVE")).strip().lower() == "true"
                rtt_min = float(r["RTT_MIN"]) if r.get("RTT_MIN") not in (None, "") else None
                consider(src, tgt, alive, rtt_min)

    return best


def build_rtt_matrix(anchors, mesh):
    """
    Build a symmetric N x N RTT matrix from the directional mesh dict.
    Where only one direction (src->tgt or tgt->src) was measured, use
    that value for both; where both exist, average them; where neither
    exists, leave as None.
    """
    n = len(anchors)
    id_to_idx = {a["anchor_id"]: i for i, a in enumerate(anchors)}
    D = [[None] * n for _ in range(n)]
    for i in range(n):
        D[i][i] = 0.0

    for (src, tgt), rtt in mesh.items():
        i, j = id_to_idx.get(src), id_to_idx.get(tgt)
        if i is None or j is None:
            continue
        rev = mesh.get((tgt, src))
        val = (rtt + rev) / 2.0 if rev is not None else rtt
        D[i][j] = val
        D[j][i] = val

    return D


# --------------------------------------------------------------------------
# CBG leave-one-out benchmark
# --------------------------------------------------------------------------

def estimate_target_location(target_idx, anchors, D, G, project, unproject):
    n = len(anchors)
    landmark_idxs = [i for i in range(n) if i != target_idx]

    circles = []
    bestline_details = []
    for i in landmark_idxs:
        others = [j for j in landmark_idxs if j != i]
        pairs = [(G[i][j], D[i][j]) for j in others if D[i][j] is not None]
        if len(pairs) < 3:
            continue
        xs = [p[0] for p in pairs]
        ys = [p[1] for p in pairs]
        m, b = compute_bestline(xs, ys)

        rtt_target = D[i][target_idx]
        if rtt_target is None:
            continue
        g_hat = bestline_distance_constraint(rtt_target, m, b)
        if g_hat is None:
            continue

        circles.append((anchors[i]["x"], anchors[i]["y"], g_hat))
        bestline_details.append({
            "landmark_anchor_id": anchors[i]["anchor_id"],
            "m": m, "b": b,
            "n_calibration_pairs": len(pairs),
            "rtt_to_target_ms": rtt_target,
            "distance_constraint_km": g_hat,
        })

    status, factor, area, center = multilaterate(circles)

    est_lat = est_lon = None
    if center is not None:
        est_lat, est_lon = unproject(*center)

    return {
        "status": status,
        "inflation_factor": factor,
        "confidence_area_km2": area,
        "num_landmarks_used": len(circles),
        "est_lat": est_lat,
        "est_lon": est_lon,
        "bestline_details": bestline_details,
    }


def run_benchmark(anchors, D):
    project, unproject = make_local_projection([(a["lat"], a["lon"]) for a in anchors])
    for a in anchors:
        a["x"], a["y"] = project(a["lat"], a["lon"])

    n = len(anchors)
    G = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(n):
            if i != j:
                G[i][j] = haversine_km(anchors[i]["lat"], anchors[i]["lon"],
                                        anchors[j]["lat"], anchors[j]["lon"])

    results = []
    for t in range(n):
        est = estimate_target_location(t, anchors, D, G, project, unproject)
        row = {
            "anchor_id": anchors[t]["anchor_id"],
            "location": anchors[t]["location"],
            "true_lat": anchors[t]["lat"],
            "true_lon": anchors[t]["lon"],
            **est,
        }
        if est["est_lat"] is not None:
            row["error_km"] = haversine_km(row["true_lat"], row["true_lon"],
                                            est["est_lat"], est["est_lon"])
        else:
            row["error_km"] = None
        results.append(row)
    return results


def pctile(sorted_vals, p):
    if not sorted_vals:
        return None
    k = (len(sorted_vals) - 1) * (p / 100.0)
    f, c = int(k // 1), -(-int(k) // 1)
    f, c = int(k), min(int(k) + 1, len(sorted_vals) - 1)
    if f == c:
        return sorted_vals[f]
    return sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)


def summarize(results):
    errors = sorted(r["error_km"] for r in results if r["error_km"] is not None)
    areas = sorted(r["confidence_area_km2"] for r in results if r["confidence_area_km2"] is not None)
    status_counts = defaultdict(int)
    for r in results:
        status_counts[r["status"]] += 1

    return {
        "num_targets_total": len(results),
        "num_targets_located": len(errors),
        "status_breakdown": dict(status_counts),
        "error_km_mean": statistics.mean(errors) if errors else None,
        "error_km_median": pctile(errors, 50),
        "error_km_p25": pctile(errors, 25),
        "error_km_p80": pctile(errors, 80),
        "error_km_p90": pctile(errors, 90),
        "error_km_min": errors[0] if errors else None,
        "error_km_max": errors[-1] if errors else None,
        "confidence_area_km2_mean": statistics.mean(areas) if areas else None,
        "confidence_area_km2_median": pctile(areas, 50) if areas else None,
    }


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def write_csv(results, path):
    fieldnames = [
        "anchor_id", "location", "true_lat", "true_lon", "est_lat", "est_lon",
        "error_km", "confidence_area_km2", "num_landmarks_used",
        "inflation_factor", "status",
    ]
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in results:
            writer.writerow({k: r.get(k) for k in fieldnames})


def write_json(results, summary, meta, path):
    with open(path, "w") as f:
        json.dump({"metadata": meta, "summary": summary, "results": results}, f, indent=2, default=str)


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description="Full bestline-calibrated CBG benchmark from real anchor mesh RTTs")
    ap.add_argument("--xlsx", required=True, help="Anchors xlsx (landmark locations)")
    ap.add_argument("--rtt-results", required=True, help="anchor_rtt_results.csv or .json (anchor-to-anchor mesh)")
    ap.add_argument("--out-prefix", default="cbg_full_results", help="Output file prefix")
    args = ap.parse_args()

    print(f"[1/4] Loading anchors from {args.xlsx} ...")
    anchors, dropped = load_anchors(args.xlsx)
    print(f"      {len(anchors)} anchors with coordinates, {len(dropped)} dropped (missing lat/lon)")
    if dropped:
        print(f"      dropped: {[d['anchor_id'] for d in dropped]}")

    print(f"[2/4] Loading anchor-to-anchor RTT mesh from {args.rtt_results} ...")
    mesh = load_rtt_mesh(args.rtt_results)
    print(f"      {len(mesh)} directional (source->target) live pairs found")
    D = build_rtt_matrix(anchors, mesh)
    n = len(anchors)
    measured_pairs = sum(1 for i in range(n) for j in range(n) if i != j and D[i][j] is not None)
    possible_pairs = n * (n - 1)
    print(f"      matrix coverage: {measured_pairs}/{possible_pairs} "
          f"({100 * measured_pairs / possible_pairs:.1f}%) anchor pairs have RTT")

    print("[3/4] Running full bestline-calibrated CBG leave-one-out benchmark ...")
    t0 = time.time()
    results = run_benchmark(anchors, D)
    print(f"      done in {time.time() - t0:.2f}s")

    summary = summarize(results)
    print("      summary:")
    for k, v in summary.items():
        print(f"        {k}: {v}")

    print("[4/4] Writing output files ...")
    meta = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_xlsx": args.xlsx,
        "rtt_results_file": args.rtt_results,
        "num_anchors_used": len(anchors),
        "num_anchors_dropped_missing_coords": len(dropped),
        "dropped_anchor_ids": [d["anchor_id"] for d in dropped],
        "rtt_matrix_coverage_pct": 100 * measured_pairs / possible_pairs,
        "baseline_slope_ms_per_km": BASELINE_SLOPE_MS_PER_KM,
        "inflation_factors": INFLATION_FACTORS,
        "projection": "local equirectangular, centered on dataset mean latitude",
        "algorithm_reference": [
            "Gueye et al., 'Constraint-Based Geolocation of Internet Hosts', "
            "IEEE/ACM ToN 14(6), 2006.",
            "Menon, 'Triangulation Using RTT: A Constraint-Based Geolocation Redux', "
            "SIGCOMM'18 replication (https://github.com/menonsamir/CBG-replication).",
        ],
    }

    csv_path = f"{args.out_prefix}.csv"
    json_path = f"{args.out_prefix}.json"
    write_csv(results, csv_path)
    write_json(results, summary, meta, json_path)
    print(f"      wrote {csv_path}")
    print(f"      wrote {json_path}")


if __name__ == "__main__":
    main()
