import asyncio
from collections import deque
from contextlib import AsyncExitStack
from datetime import datetime
from pathlib import Path
import time
from aiobmsble import BMSError
from aiobmsble.utils import identify
from bleak import BleakScanner

DEVICES_FILE = Path(__file__).with_name("redodo_macs.txt")
INTERVAL_SECONDS = 1.0
HISTORY_LEN = 90
SPARK_CHARS = "▁▂▃▄▅▆▇█"

RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
RED = "\033[31m"
CYAN = "\033[36m"
CLEAR_SCREEN = "\033[2J\033[H"


def load_devices(path: Path) -> dict[str, str]:
    if not path.exists():
        raise FileNotFoundError(f"Datei nicht gefunden: {path}")
    devices: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        if "," in line:
            name, mac = (part.strip() for part in line.split(",", 1))
        else:
            mac = line
            name = mac
        devices[mac.upper()] = name
    return devices


def format_interval(seconds: float) -> str:
    return f"{seconds:g}s"


def format_window(seconds: float, points: int) -> str:
    total = seconds * points
    if total >= 60 and total % 60 == 0:
        return f"{int(total // 60)} min"
    return f"{total:g}s"


def format_temps(data: dict) -> str:
    raw_temps = data.get("temperatures") or data.get("temp_values") or []
    vals: list[float] = []
    for entry in raw_temps:
        if isinstance(entry, (int, float)):
            vals.append(float(entry))
        else:
            for attr in ("temperature", "value", "temp"):
                attr_val = getattr(entry, attr, None)
                if isinstance(attr_val, (int, float)):
                    vals.append(float(attr_val))
                    break
            else:
                try:
                    vals.append(float(entry))
                except (TypeError, ValueError):
                    pass
    if not vals:
        return "      - °C"
    return " / ".join(f"{v:.1f}" for v in vals) + " °C"


def format_flag(label: str, state: bool | None, active_color: str = YELLOW) -> str:
    if state is None:
        return f"{DIM}{label}: -{RESET}"
    if state:
        return f"{label}: {active_color}AN{RESET}"
    return f"{label}: {DIM}AUS{RESET}"


def color_delta(delta_mv: int) -> str:
    if delta_mv <= 10:
        return f"{GREEN}{delta_mv:>3d} mV{RESET}"
    if delta_mv <= 25:
        return f"{YELLOW}{delta_mv:>3d} mV{RESET}"
    return f"{RED}{delta_mv:>3d} mV{RESET}"


def soc_bar(soc: int | float | None, width: int = 16) -> str:
    if soc is None:
        return f"{DIM}{'░' * width}   - %{RESET}"
    clamped = max(0.0, min(100.0, float(soc)))
    filled = round((clamped / 100.0) * width)
    color = GREEN if clamped >= 40 else (YELLOW if clamped >= 20 else RED)
    bar = f"{color}{'█' * filled}{DIM}{'░' * (width - filled)}{RESET}"
    return f"{bar} {color}{clamped:>3.0f} %{RESET}"


def sparkline(
    values: deque[float],
    width: int = HISTORY_LEN,
    low: float | None = None,
    high: float | None = None,
) -> str:
    if not values:
        return f"{DIM}{'·' * width}{RESET}"
    v_low = min(values) if low is None else low
    v_high = max(values) if high is None else high
    span = v_high - v_low
    chars: list[str] = []
    for val in values:
        if span < 1e-6:
            idx = len(SPARK_CHARS) // 2
        else:
            norm = max(0.0, min(1.0, (val - v_low) / span))
            idx = int(norm * (len(SPARK_CHARS) - 1))
        chars.append(SPARK_CHARS[idx])
    pad = " " * max(0, width - len(chars))
    return f"{pad}{''.join(chars)}"


async def discover_targets(
    target_macs: dict[str, str], timeout: float = 3.0
) -> dict[str, tuple[object, object]]:
    discovered = await BleakScanner.discover(timeout=timeout, return_adv=True)
    found: dict[str, tuple[object, object]] = {}
    for device, adv in discovered.values():
        mac = device.address.upper()
        if mac in target_macs:
            bms_classes = await identify(adv, device.address)
            if bms_classes:
                found[mac] = (device, bms_classes[0])
    return found


def render(
    target_macs: dict[str, str],
    latest: dict[str, dict],
    errors: dict[str, str],
    v_hist: dict[str, deque[float]],
    a_hist: dict[str, deque[float]],
    c_hist: dict[str, list[deque[float]]],
    cycle: int,
) -> None:
    width = 82
    sep = "─" * width
    now = datetime.now().strftime("%H:%M:%S")
    interval_label = format_interval(INTERVAL_SECONDS)
    window_label = format_window(INTERVAL_SECONDS, HISTORY_LEN)

    out: list[str] = [
        f"{BOLD}{CYAN}Redodo 12V Parallel-Monitor{RESET}"
        f"{' ' * 10}{DIM}{now}  |  Lauf #{cycle}  |  Takt {interval_label} ({window_label}){RESET}",
        "═" * width,
    ]

    voltages: list[float] = []
    currents: list[float] = []

    for mac, name in target_macs.items():
        data = latest.get(mac)
        if not data:
            reason = errors.get(mac, "warte auf erste Messung...")
            out.append(f"{BOLD}{name:<13}{RESET} {RED}! {reason}{RESET}")
            out.append(sep)
            continue

        voltage = data.get("voltage")
        current = data.get("current")
        soc = data.get("battery_level")
        cells = data.get("cell_voltages", [])
        cycles = data.get("cycles")
        charge_ah = data.get("cycle_charge")
        design_ah = data.get("design_capacity")
        heater = data.get("heater")
        balancer = data.get("balancer")

        if isinstance(voltage, (int, float)):
            voltages.append(float(voltage))
        if isinstance(current, (int, float)):
            currents.append(float(current))

        v_str = f"{voltage:>6.3f} V" if isinstance(voltage, (int, float)) else "     - V"
        a_str = f"{current:>+6.2f} A" if isinstance(current, (int, float)) else "     - A"
        t_str = format_temps(data)

        out.append(
            f"{BOLD}{name:<13}{RESET} {v_str}  │  {a_str}  │  {t_str}  │  {soc_bar(soc)}"
        )

        if isinstance(charge_ah, (int, float)) and isinstance(design_ah, (int, float)):
            ah_str = f"{charge_ah:.2f} / {design_ah:g} Ah"
        elif isinstance(charge_ah, (int, float)):
            ah_str = f"{charge_ah:.2f} Ah"
        else:
            ah_str = "- Ah"

        cyc_str = f"{cycles}" if isinstance(cycles, int) else "-"
        out.append(
            f"  {DIM}Status     {RESET} {ah_str}  │  Zyklen: {cyc_str}"
            f"  │  {format_flag('Heater', heater, YELLOW)}"
            f"  │  {format_flag('Balancer', balancer, CYAN)}"
        )

        vh = v_hist[mac]
        if vh:
            out.append(
                f"  {DIM}U-Verlauf  {RESET} {CYAN}{sparkline(vh)}{RESET}"
                f"  {DIM}{min(vh):.3f}–{max(vh):.3f} V{RESET}"
            )

        ah = a_hist[mac]
        if ah:
            out.append(
                f"  {DIM}I-Verlauf  {RESET} {YELLOW}{sparkline(ah)}{RESET}"
                f"  {DIM}{min(ah):+.2f}–{max(ah):+.2f} A{RESET}"
            )

        cell_histories = c_hist[mac]
        if cells and cell_histories:
            delta_mv = round((max(cells) - min(cells)) * 1000)
            all_cell_vals = [val for ch in cell_histories for val in ch]
            c_low = min(all_cell_vals)
            c_high = max(all_cell_vals)
            out.append(f"  {DIM}Zellen     {RESET} Delta aktuell: {color_delta(delta_mv)}")
            for idx, ch in enumerate(cell_histories, start=1):
                cur_v = cells[idx - 1] if idx - 1 < len(cells) else ch[-1]
                out.append(
                    f"    {DIM}Z{idx}{RESET} {cur_v:.3f}V "
                    f"{GREEN}{sparkline(ch, low=c_low, high=c_high)}{RESET}"
                    f"  {DIM}{min(ch):.3f}–{max(ch):.3f} V{RESET}"
                )

        if mac in errors:
            out.append(f"  {YELLOW}! Verbindung unterbrochen: {errors[mac]}{RESET}")
        out.append(sep)

    if len(voltages) >= 2:
        pack_diff_mv = round((max(voltages) - min(voltages)) * 1000)
        total_current = sum(currents) if currents else 0.0
        out.append(
            f"{BOLD}{'Gesamt':<13}{RESET} Pack-Diff: {color_delta(pack_diff_mv)}"
            f"  │  Summenstrom: {total_current:>+6.2f} A"
            f"  │  Leistung: {total_current * (sum(voltages) / len(voltages)):>+7.1f} W"
        )

    out.append(f"{DIM}Beenden mit Strg+C (trennt BLE sauber){RESET}")
    print(CLEAR_SCREEN + "\n".join(out), flush=True)


async def main() -> None:
    try:
        target_macs = load_devices(DEVICES_FILE)
    except FileNotFoundError as exc:
        print(f"{RED}{exc}{RESET}")
        return

    if not target_macs:
        print(f"{YELLOW}Keine MAC-Adressen in {DEVICES_FILE.name} gefunden.{RESET}")
        return

    active_bms: dict[str, object] = {}
    latest: dict[str, dict] = {}
    v_hist = {mac: deque(maxlen=HISTORY_LEN) for mac in target_macs}
    a_hist = {mac: deque(maxlen=HISTORY_LEN) for mac in target_macs}
    c_hist: dict[str, list[deque[float]]] = {mac: [] for mac in target_macs}
    cycle = 0

    try:
        async with AsyncExitStack() as stack:
            while True:
                cycle += 1
                started = time.monotonic()
                errors: dict[str, str] = {}

                missing = {m: n for m, n in target_macs.items() if m not in active_bms}
                if missing:
                    found = await discover_targets(missing, timeout=3.0)
                    for mac, (device, bms_cls) in found.items():
                        try:
                            bms = await stack.enter_async_context(
                                bms_cls(ble_device=device)
                            )
                            active_bms[mac] = bms
                        except (BMSError, OSError) as exc:
                            errors[mac] = f"Verbindungsaufbau fehlgeschlagen ({exc})"

                for mac in target_macs:
                    bms = active_bms.get(mac)
                    if bms is None:
                        errors.setdefault(mac, f"nicht erreichbar ({mac})")
                        continue

                    try:
                        data = await bms.update()
                        latest[mac] = data
                        if isinstance(data.get("voltage"), (int, float)):
                            v_hist[mac].append(float(data["voltage"]))
                        if isinstance(data.get("current"), (int, float)):
                            a_hist[mac].append(float(data["current"]))

                        cells = data.get("cell_voltages", [])
                        if cells:
                            while len(c_hist[mac]) < len(cells):
                                c_hist[mac].append(deque(maxlen=HISTORY_LEN))
                            for idx, cell_v in enumerate(cells):
                                if isinstance(cell_v, (int, float)):
                                    c_hist[mac][idx].append(float(cell_v))
                    except (BMSError, OSError) as exc:
                        errors[mac] = str(exc)
                        active_bms.pop(mac, None)
                        try:
                            await bms.disconnect()
                        except Exception:
                            pass

                render(target_macs, latest, errors, v_hist, a_hist, c_hist, cycle)

                elapsed = time.monotonic() - started
                await asyncio.sleep(max(0.05, INTERVAL_SECONDS - elapsed))
    except KeyboardInterrupt:
        print(f"\n{DIM}Monitor beendet, Bluetooth-Verbindungen getrennt.{RESET}")


asyncio.run(main())
