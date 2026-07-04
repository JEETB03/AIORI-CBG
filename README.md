# AIORI-CBG

A suite of networking and geolocation tools designed for **Constraint-Based Geolocation (CBG)**. It interacts with the AIORI API to coordinate ping commands from distributed anchor nodes, collect latency (RTT) metrics, and perform self-calibrated leave-one-out benchmark simulations.

## Project Structure

- **`anchor_status.py`**: Checks if the anchors listed in `anchor.xlsx` are active and responsive.
- **`a2a.py`**: Runs an anchor-to-anchor RTT mesh benchmark sweep, collecting ping latency between all coordinates.
- **`cidr.py`**: Coordinates sweeps of target CIDR ranges from each anchor.
- **`program1.py`**: Runs standard command-line pings against a specific target host (IP/domain) from all anchors.
- **`cbg_full_benchmark.py`**: Implements the Gueye et al. (2006) Constraint-Based Geolocation algorithm to calibrate landmarks and evaluate estimation errors.
- **`anchor.xlsx` / `up_anchors.xlsx`**: Input Excel sheets defining anchor properties (IDs, locations, IPs, lease IDs, coordinates).

---

## Setup & Credentials

This repository uses environment variables for secure access to the AIORI APIs. 

1. **Create a `.env` file** in the root directory:
   ```env
   AIORI_API_KEY="your_api_key_here"
   AIORI_TOKEN="your_token_here"
   ```
2. **Install Dependencies**:
   Ensure you have the required packages:
   ```bash
   pip install requests pandas openpyxl
   ```
