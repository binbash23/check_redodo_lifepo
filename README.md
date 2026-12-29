# Redodo 12V Parallel-Monitor (`check_redodo.py`)

Terminal monitor for reading one or more Bluetooth Low Energy (BLE) Redodo LiFePO4 batteries on Ubuntu using `aiobmsble` and `bleak`.

## Screenshot

![Redodo battery monitor](pictures/screenshot_redodo_monitor_01)

## Features

- Reads battery names and MAC addresses from `redodo_macs.txt` in the same directory as `check_redodo.py` (supports `#` comments and blank lines).
- Auto-detects the BMS protocol via `aiobmsble.utils.identify`.
- Polls every `1.0` seconds (`INTERVAL_SECONDS`), keeping active connections open across loop iterations and rescanning for unavailable batteries every `15` seconds (`RESCAN_COOLDOWN_SECONDS`).
- Displays ANSI-colored pack voltage, current, temperatures labeled as `Cell` and `MOS`, SoC bar, per-cell voltages and delta (`Z1`–`Z4`), and Unicode sparkline histories (`HISTORY_LEN = 90`, 90 seconds) sharing a common per-battery min/max scale across cells.
- Shows per-battery power and each battery's share of the combined absolute current.
- Prints a parallel summary line (`Pack-Diff`, `Total Current`, and `Power`) when two or more batteries respond.
- Appends each successful battery reading to `redodo_log.csv`, including timestamp, battery and pack measurements, status, temperatures, and cell voltages.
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

Press `Ctrl+C` to stop the loop and close the Bluetooth connections cleanly.

## Configuration Constants

Edit the top of `check_redodo.py` to adjust behavior:

| Constant | Default | Description |
| :--- | :--- | :--- |
| `DEVICES_FILE` | `redodo_macs.txt` | Path to the MAC list next to `check_redodo.py` |
| `CSV_LOG_FILE` | `redodo_log.csv` | CSV output path next to `check_redodo.py` |
| `INTERVAL_SECONDS` | `1.0` | Polling interval in seconds |
| `HISTORY_LEN` | `90` | Number of samples kept per sparkline (90 seconds at the 1-second interval) |
| `RESCAN_COOLDOWN_SECONDS` | `15.0` | Delay before retrying discovery for an unavailable battery |

Color thresholds:

- Cell delta and `Pack-Diff`: green `<= 10 mV`, yellow `<= 25 mV`, red `> 25 mV`
- SoC bar: green `>= 40 %`, yellow `>= 20 %`, red `< 20 %`

## Troubleshooting

- **No response from a battery:** Close the Redodo smartphone app first; many BLE BMS modules accept only one active GATT connection at a time.
- **Adapter stuck after repeated scans:** Restart BlueZ with `sudo systemctl restart bluetooth`.
- **`TypeError` with `keep_alive`:** Ensure `bms_cls(ble_device=device)` is called without `keep_alive=True`.
- **CSV log location:** The monitor creates or appends to `redodo_log.csv` in the same directory as `check_redodo.py`. Each successful update adds one row per battery.
