# Redodo 12V Parallel-Monitor (`check_redodo.py`)

Terminal monitor for reading one or more Bluetooth Low Energy (BLE) Redodo LiFePO4 batteries on Ubuntu using `aiobmsble` and `bleak`.

## Screenshot

![Redodo battery monitor](pictures/screenshot_redodo_monitor_01.png)

## Features

- Reads battery names and MAC addresses from `redodo_macs.txt` in the same directory as `check_redodo.py` (supports `#` comments and blank lines).
- Auto-detects the BMS protocol via `aiobmsble.utils.identify`.
- Polls every `1.0` seconds (`INTERVAL_SECONDS`), keeping active connections open across loop iterations and rescanning for unavailable batteries every `15` seconds (`RESCAN_COOLDOWN_SECONDS`).
- Displays ANSI-colored pack voltage, current, temperatures labeled as `Cell` and `MOS`, SoC bar, per-cell voltages and delta (`Z1`–`Z4`), and voltage, current, power, and cell-voltage sparklines with current values and ranges (`HISTORY_LEN = 90`, 90 seconds). Graphs default to two rows high; current and power sparklines show absolute magnitudes while their numeric values and ranges remain signed.
- Shows per-battery power and each battery's share of the combined absolute current.
- Prints a parallel summary line (`Pack-Diff`, `Total Current`, and `Power`) plus two-row-high rolling graph histories for total pack difference, current, and power when two or more batteries respond, with charge/discharge ETA when enough capacity and current data are available.
- Warns about cell voltages below `3.000 V` or above `3.550 V`, cold charging below `2 °C`, MOS temperature above `55 °C`, and opposing battery currents (cross-current). Use `--bell` to ring the terminal bell when warnings appear.
- Appends each successful battery reading to a daily CSV file (`redodo_log_YYYY-MM-DD.csv`), including timestamp, battery measurements, temperatures, and cell voltages. Logging can be disabled with `--no-log`.
- Disconnects cleanly on `Ctrl+C`; after a connection error, it drops the failed connection and attempts to reconnect after the scan cooldown.

## Requirements

- Ubuntu with BlueZ (`bluez`) and Python 3 (`python3-venv`, `python3-pip`)
- `aiobmsble` (pulls in `bleak`)

## Setup

1. Install system packages and enable Bluetooth:

   ```bash
   sudo apt update && sudo apt install -y bluez python3-venv python3-pip
   sudo systemctl enable --now bluetooth
   ```

2. Scan for your batteries and note their MAC addresses (do not run `bluetoothctl pair`):

   ```bash
   bluetoothctl --timeout 10 scan on
   ```

3. Create a virtual environment and install `aiobmsble`:

   ```bash
   python3 -m venv ~/redodo-venv
   source ~/redodo-venv/bin/activate
   pip install --upgrade pip wheel
   pip install aiobmsble
   ```

4. Create `redodo_macs.txt` next to `check_redodo.py` using either `Name, MAC` or a bare MAC address per line:

   ```text
   # Redodo 12V Parallel Setup
   Battery 1, AA:BB:CC:DD:EE:01
   Battery 2, AA:BB:CC:DD:EE:02
   ```

## Usage

Activate the virtual environment and run the monitor:

```bash
source ~/redodo-venv/bin/activate
python3 check_redodo.py
```

Optional command-line flags:

```bash
python3 check_redodo.py --no-log  # disable daily CSV logging
python3 check_redodo.py --bell    # ring the terminal bell on warnings
python3 check_redodo.py --graph-height single  # use compact, one-row graphs
```

Graphs are two rows high by default. Choose `--graph-height single` for compact graphs or `--graph-height double` for extra vertical resolution.

Press `Ctrl+C` to stop the loop and close the Bluetooth connections cleanly.

## Configuration Constants

Edit the top of `check_redodo.py` to adjust behavior:

| Constant | Default | Description |
| :--- | :--- | :--- |
| `DEVICES_FILE` | `redodo_macs.txt` | Path to the MAC list next to `check_redodo.py` |
| `CSV_LOG_PREFIX` | `redodo_log` | Prefix for daily CSV logs saved next to `check_redodo.py` |
| `INTERVAL_SECONDS` | `1.0` | Polling interval in seconds |
| `HISTORY_LEN` | `90` | Number of samples kept per sparkline (90 seconds at the 1-second interval) |
| `RESCAN_COOLDOWN_SECONDS` | `15.0` | Delay before retrying discovery for an unavailable battery |

Color thresholds:

- Cell delta and `Pack-Diff`: green `<= 10 mV`, yellow `<= 25 mV`, red `> 25 mV`
- SoC bar: green `>= 40 %`, yellow `>= 20 %`, red `< 20 %`
- Cell voltage warnings: below `3.000 V` or above `3.550 V`
- Cold-charge warning: cell temperature below `2 °C` while charging
- MOS temperature warning: above `55 °C`

## Troubleshooting

- **No response from a battery:** Close the Redodo smartphone app first; many BLE BMS modules accept only one active GATT connection at a time.
- **Adapter stuck after repeated scans:** Restart BlueZ with `sudo systemctl restart bluetooth`.
- **`TypeError` with `keep_alive`:** Ensure `bms_cls(ble_device=device)` is called without `keep_alive=True`.
- **CSV log location:** The monitor creates or appends to a date-stamped `redodo_log_YYYY-MM-DD.csv` in the same directory as `check_redodo.py`; use `--no-log` to disable logging.
