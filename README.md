# Redodo 12V Parallel-Monitor (`check_redodo.py`)

Terminal monitor for reading one or more Bluetooth Low Energy (BLE) Redodo LiFePO4 batteries on Ubuntu using `aiobmsble` and `bleak`.

## Screenshot

![Redodo battery monitor](pictures/screenshot_redodo_monitor_01)

## Features

- Reads battery names and MAC addresses from `redodo_macs.txt` in the same directory as `check_redodo.py` (supports `#` comments and blank lines).
- Auto-detects the BMS protocol via `aiobmsble.utils.identify`.
- Polls every `1.0` seconds (`INTERVAL_SECONDS`) and keeps connections open across loop iterations using `AsyncExitStack`, reconnecting only when an error occurs.
- Displays ANSI-colored pack voltage, current, temperature, SoC bar, per-cell voltages and delta (`Z1`–`Z4`), and Unicode sparkline histories (`HISTORY_LEN = 90`, 90 seconds) sharing a common per-battery min/max scale across cells.
- Prints a parallel summary line (`Pack-Diff`, `Summenstrom`, and `Leistung`) when two or more batteries respond.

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
   # Redodo 12V Parallel-Setup
   Batterie 1, AA:BB:CC:DD:EE:01
   Batterie 2, AA:BB:CC:DD:EE:02
   ```

## Usage

Activate the virtual environment and run the monitor:

```bash
source ~/redodo-venv/bin/activate
python3 check_redodo.py
```

Press `Strg+C` (`Ctrl+C`) to stop the loop and close the Bluetooth connections cleanly.

## Configuration Constants

Edit the top of `check_redodo.py` to adjust behavior:

| Constant | Default | Description |
| :--- | :--- | :--- |
| `DEVICES_FILE` | `redodo_macs.txt` | Path to the MAC list next to `check_redodo.py` |
| `INTERVAL_SECONDS` | `1.0` | Polling interval in seconds |
| `HISTORY_LEN` | `90` | Number of samples kept per sparkline (90 seconds at the 1-second interval) |

Color thresholds:

- Cell delta and `Pack-Diff`: green `<= 10 mV`, yellow `<= 25 mV`, red `> 25 mV`
- SoC bar: green `>= 40 %`, yellow `>= 20 %`, red `< 20 %`

## Troubleshooting

- **No response from a battery:** Close the Redodo smartphone app first; many BLE BMS modules accept only one active GATT connection at a time.
- **Adapter stuck after repeated scans:** Restart BlueZ with `sudo systemctl restart bluetooth`.
- **`TypeError` with `keep_alive`:** Ensure `bms_cls(ble_device=device)` is called without `keep_alive=True`.
