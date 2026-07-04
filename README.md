# AIORI-CBG: Constraint-Based Geolocation Suite

A comprehensive toolset for performing and analyzing **Constraint-Based Geolocation (CBG)** on internet hosts. This suite coordinates latency measurements (RTT) from distributed anchor nodes using the AIORI API, builds inter-landmark latency matrices, and implements self-calibrating multilateration algorithms.

---

## 📌 Features

- **Anchor Health Checkups**: Scan and verify the active/responsive status of distributed anchors.
- **Mesh RTT Measurement**: Perform peer-to-peer latency measurements between all anchors to construct a symmetric RTT matrix.
- **CIDR & Single Target Sweeping**: Sweep single hosts or entire IP blocks (`/24`, `/16`, etc.) from distributed anchor perspectives.
- **Self-Calibrated CBG Geolocation**: Implement Gueye et al. (2006) algorithm fitting per-landmark "bestline" propagation models using linear programming.
- **Secure Configuration**: Dynamic configuration via local `.env` files protecting API keys and JWT access tokens.

---

## ⚙️ Installation & Setup

### Prerequisites
- Python 3.8 or higher
- Git

### Setup Steps
1. **Clone and Enter Workspace**:
   ```bash
   git clone https://github.com/JEETB03/AIORI-CBG.git
   cd AIORI-CBG
   ```

2. **Install Dependencies**:
   ```bash
   pip install requests pandas openpyxl
   ```

3. **Configure Environment Variables**:
   Create a `.env` file in the root of the project to store your credentials securely:
   ```env
   AIORI_API_KEY="your_aiori_api_key"
   AIORI_TOKEN="your_jwt_bearer_token"
   ```

---

## 🔌 The AIORI API Pipeline

The network sweeping scripts (`a2a.py`, `cidr.py`, `anchor_status.py`, `program1.py`) orchestrate a 4-step execution flow with the AIORI API:

```
┌──────────────┐      ┌──────────────┐      ┌──────────────┐      ┌──────────────┐
│    STEP 1    │      │    STEP 2    │      │    STEP 3    │      │    STEP 4    │
│  Post Command│─────>│ Register Query│─────>│ Mark Running │─────>│ Poll Results │
│ (Bearer Token│      │  (API Key)   │      │ (Bearer Token)│      │  (with retry)│
└──────────────┘      └──────────────┘      └──────────────┘      └──────────────┘
```

1. **Step 1 (POST)**: Commands are submitted to `/api/anchor/command-history/` using the JWT bearer token, yielding a `COMMAND_ID`.
2. **Step 2 (POST)**: Queries are registered with `/apisrv/api/v1/ping/` using the anchor lease ID and API key, yielding a `QUERY_ID`.
3. **Step 3 (PUT)**: The command status is updated to `running` back on `/api/anchor/command-history/`.
4. **Step 4 (POST)**: The script waits and polls `/api/anchor/command-result/` until latency measurements are available or max retries are hit.

---

## 🚀 Usage Guide

### 1. Verification of Anchors (`anchor_status.py`)
Checks if your anchor list contains active nodes capable of running measurements.

- **Command**:
  ```bash
  python anchor_status.py [optional_test_target]
  ```
  *(Default test target is `8.8.8.8`)*
- **Outputs**:
  - Console table detailing anchor status (`UP`, `DOWN`, `UNKNOWN`).
  - Saved summary at `anchor_status.csv` with timestamp.

---

### 2. Anchor-to-Anchor Sweep (`a2a.py`)
Initiates directional sweeps from every source anchor to every other anchor's public IP to map out the RTT mesh.

- **Command**:
  ```bash
  python a2a.py [options]
  ```
- **Key Arguments**:
  - `--delay <seconds>`: Minimum sleep duration between successive queries (default: `60.0`).
  - `--pairs <number>`: Limit to a subset of pairs (e.g. for quick checks).
  - `--sources <id,id>`: Filter to specific source anchors.
  - `--targets <id,id>`: Filter to specific target anchors.
  - `-v` or `-vv`: Enable verbose logging and full HTTP JSON payload representations.
- **Outputs**:
  - `output/anchor_rtt_results.csv`
  - `output/anchor_rtt_results.json`
  - `output/anchor_rtt_results.txt` *(logs of raw outputs)*
- **Resume System**: Safely supports interruption. It automatically detects existing records in the CSV and skips already-completed source-target pairs.

---

### 3. CIDR Blocks Geolocation Sweeping (`cidr.py`)
Sweep an entire network range from the perspective of all anchors in `up_anchors.xlsx`.

- **Command**:
  ```bash
  python cidr.py <CIDR_RANGE> [options]
  ```
  *Example*: `python cidr.py 203.129.222.147/24 --limit 20`
- **Key Arguments**:
  - `--limit <number>`: Cap the number of host IPs tested from the range to prevent excessive API load.
- **Outputs**:
  - `ping_results.csv`
  - `ping_results.json`
  - `ping_results.txt`

---

### 4. Single Target Geolocation Sweeping (`program1.py`)
Sweeps a single target domain or IP from all anchors listed in `anchor.xlsx`.

- **Command**:
  ```bash
  python program1.py <IP_OR_DOMAIN>
  ```
  *Example*: `python program1.py google.com`
- **Outputs**:
  - `ping_results.csv`
  - `ping_results.txt`

---

### 5. Multilateration & Benchmark Analysis (`cbg_full_benchmark.py`)
Fits bestline formulas ($RTT = m \cdot Distance + b$) for landmarks and applies multilateration using Menon's inflation-factor fallback algorithm to estimate target positions.

- **Command**:
  ```bash
  python cbg_full_benchmark.py --xlsx up_anchors.xlsx --rtt-results output/anchor_rtt_results.csv --out-prefix cbg_full_results
  ```
- **Outputs**:
  - `cbg_full_results.csv`: Row-by-row estimation logs, actual error distance in km, landmark counts, and polygon areas.
  - `cbg_full_results.json`: Full benchmark logs containing detailed calibration parameters ($m$ and $b$) for each landmark.

---

## 📊 Data Schemas

### Excel Anchor Format (`anchor.xlsx` / `up_anchors.xlsx`)
Your Excel spreadsheet configuration must contain these columns:

| Column Header | Description |
| :--- | :--- |
| `ANCHOR_ID` | Numeric integer ID of the anchor |
| `ANCHOR_LOCATION` | Region/city name of the anchor |
| `LEASE_ID` | Lease ID identifier for Step 2 requests |
| `ANCHOR_ANCHOR_ID` | Reference ID representing the target anchor |
| `public_ip` | The public IP address of the node |
| `latitude` | Latitude coordinates of the node |
| `longitude` | Longitude coordinates of the node |
| `anchor_names` | String name label representing the anchor |

---

## 🔒 Security Notes

- Do **not** commit `.env` files to source control.
- Generated result files (`*.csv`, `*.json`, `*.txt`) are excluded from tracking to keep the repository history lean.
