import argparse
import asyncio
from collections import deque
from contextlib import AsyncExitStack
import csv
from datetime import datetime
import math
from pathlib import Path
import re
import shutil
import time
from aiobmsble import BMSError
from aiobmsble.utils import identify
from bleak import BleakScanner

DEVICES_FILE = Path(__file__).with_name("devices.txt")
CSV_LOG_PREFIX = "redodo_log"
INTERVAL_SECONDS = 1.0
HISTORY_LEN = 90
RESCAN_COOLDOWN_SECONDS = 15.0
SPARK_CHARS = "▁▂▃▄▅▆▇█"

CELL_LOW_WARN_V = 3.000
CELL_HIGH_WARN_V = 3.550
CHARGE_COLD_WARN_C = 2.0
MOS_HIGH_WARN_C = 55.0

SPARK_PREFIX_LEN = 7
RANGE_SUFFIX_LEN = 18
CURRENT_SUFFIX_LEN = 11
SPARK_SUFFIX_LEN = RANGE_SUFFIX_LEN + 5 + CURRENT_SUFFIX_LEN

RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
RED = "\033[31m"
CYAN = "\033[36m"
CLEAR_SCREEN = "\033[2J\033[H"
ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")

CSV_FIELDS = [
    "timestamp",
    "name",
    "mac",
    "voltage_v",
    "current_a",
    "power_w",
    "soc_pct",
    "cycle_charge_ah",
    "design_capacity_ah",
    "cycles",
    "heater",
    "balancer",
    "temps_c",
    "delta_mv",
    "cell_voltages_v",
]


def positive_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a number") from exc
    if not math.isfinite(parsed) or parsed <= 0:
        raise argparse.ArgumentTypeError("must be a finite number greater than zero")
    return parsed


def positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return parsed


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Redodo 12V Parallel-Monitor")
    parser.add_argument(
        "--devices-file",
        type=Path,
        default=DEVICES_FILE,
        help=f"battery names and MAC addresses file (default: {DEVICES_FILE.name})",
    )
    parser.add_argument(
        "--update-interval",
        "--interval",
        dest="interval_seconds",
        type=positive_float,
        default=INTERVAL_SECONDS,
        help=f"seconds between updates (default: {INTERVAL_SECONDS:g})",
    )
    parser.add_argument(
        "--history-length",
        type=positive_int,
        default=HISTORY_LEN,
        help=f"samples retained for each graph (default: {HISTORY_LEN})",
    )
    parser.add_argument(
        "--rescan-cooldown-sec",
        "--rescan-cooldown",
        dest="rescan_cooldown_seconds",
        type=positive_float,
        default=RESCAN_COOLDOWN_SECONDS,
        help=(
            "seconds between scans for missing batteries "
            f"(default: {RESCAN_COOLDOWN_SECONDS:g})"
        ),
    )
    parser.add_argument(
        "--view",
        choices=("standard", "compact"),
        default="standard",
        help="display layout (default: standard)",
    )
    parser.add_argument(
        "--no-log",
        action="store_true",
        help="disable daily CSV logging",
    )
    parser.add_argument(
        "--bell",
        action="store_true",
        help="ring terminal bell when a threshold warning triggers",
    )
    parser.add_argument(
        "--graph-height",
        choices=("single", "double"),
        default=None,
        help=(
            "sparkline height (default: double in standard view, "
            "single in compact view)"
        ),
    )
    return parser.parse_args()


def daily_csv_path(now: datetime | None = None) -> Path:
    stamp = (now or datetime.now()).strftime("%Y-%m-%d")
    return Path(__file__).with_name(f"{CSV_LOG_PREFIX}_{stamp}.csv")


def load_devices(path: Path) -> dict[str, str]:
    if not path.exists():
        raise FileNotFoundError(f"File not found: {path}")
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
    total = round(seconds * points)
    mins, secs = divmod(total, 60)
    if mins and secs:
        return f"{mins}m {secs}s"
    if mins:
        return f"{mins} min"
    return f"{secs}s"


def format_duration_hours(hours: float) -> str:
    total_mins = max(1, round(hours * 60))
    days, rem_mins = divmod(total_mins, 24 * 60)
    hrs, mins = divmod(rem_mins, 60)
    if days > 0:
        return f"{days}d {hrs}h"
    if hrs > 0:
        return f"{hrs}h {mins:02d}m"
    return f"{mins}m"


def extract_temps(data: dict) -> list[float]:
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
    return vals


def format_temps(data: dict, current: float | None) -> tuple[str, list[str]]:
    vals = extract_temps(data)
    warnings: list[str] = []
    if not vals:
        return "Cell - / MOS - °C", warnings

    labels = ["Cell", "MOS"]
    parts: list[str] = []
    for i, v in enumerate(vals):
        label = labels[i] if i < len(labels) else f"T{i + 1}"
        text = f"{label} {v:.1f}"
        if i == 0 and isinstance(current, (int, float)) and current > 0.2 and v < CHARGE_COLD_WARN_C:
            text = f"{RED}{text}{RESET}"
            warnings.append(f"cold charge {v:.1f} °C")
        elif i == 1 and v > MOS_HIGH_WARN_C:
            text = f"{RED}{text}{RESET}"
            warnings.append(f"MOS high {v:.1f} °C")
        parts.append(text)
    return " / ".join(parts) + " °C", warnings


def append_csv_row(path: Path, timestamp: str, name: str, mac: str, data: dict) -> None:
    file_exists = path.exists() and path.stat().st_size > 0
    voltage = data.get("voltage")
    current = data.get("current")
    power = (
        round(float(voltage) * float(current), 3)
        if isinstance(voltage, (int, float)) and isinstance(current, (int, float))
        else ""
    )
    cells = data.get("cell_voltages") or []
    delta_mv = round((max(cells) - min(cells)) * 1000) if cells else ""
    temps = extract_temps(data)

    row = {
        "timestamp": timestamp,
        "name": name,
        "mac": mac,
        "voltage_v": voltage if voltage is not None else "",
        "current_a": current if current is not None else "",
        "power_w": power,
        "soc_pct": data.get("battery_level", ""),
        "cycle_charge_ah": data.get("cycle_charge", ""),
        "design_capacity_ah": data.get("design_capacity", ""),
        "cycles": data.get("cycles", ""),
        "heater": data.get("heater", ""),
        "balancer": data.get("balancer", ""),
        "temps_c": ";".join(f"{t:.1f}" for t in temps),
        "delta_mv": delta_mv,
        "cell_voltages_v": ";".join(f"{v:.3f}" for v in cells),
    }

    with path.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
        if not file_exists:
            writer.writeheader()
        writer.writerow(row)


def color_delta(delta_mv: int) -> str:
    if delta_mv <= 10:
        return f"{GREEN}{delta_mv:>3d} mV{RESET}"
    if delta_mv <= 25:
        return f"{YELLOW}{delta_mv:>3d} mV{RESET}"
    return f"{RED}{delta_mv:>3d} mV{RESET}"


def soc_color_code(soc_pct: float) -> str:
    red = (255, 0, 0)
    yellow = (255, 255, 0)
    green = (0, 255, 0)
    if soc_pct <= 50:
        start, end = red, yellow
        ratio = soc_pct / 50
    else:
        start, end = yellow, green
        ratio = (soc_pct - 50) / 50
    rgb = tuple(round(a + (b - a) * ratio) for a, b in zip(start, end))
    return f"\033[38;2;{rgb[0]};{rgb[1]};{rgb[2]}m"


def soc_bar(soc: int | float | None, width: int = 16) -> str:
    if soc is None:
        return f"{DIM}{'░' * width}   - %{RESET}"
    clamped = max(0.0, min(100.0, float(soc)))
    filled = round((clamped / 100.0) * width)
    color = soc_color_code(clamped)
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


def sparkline_rows(
    values: deque[float],
    low: float | None = None,
    high: float | None = None,
    history_len: int = HISTORY_LEN,
) -> tuple[str, str]:
    if not values:
        return " " * history_len, " " * history_len

    v_low = min(values) if low is None else low
    v_high = max(values) if high is None else high
    span = v_high - v_low
    top: list[str] = []
    bottom: list[str] = []
    for value in values:
        level = (
            len(SPARK_CHARS)
            if span < 1e-6
            else round(
                max(0.0, min(1.0, (value - v_low) / span))
                * (2 * len(SPARK_CHARS) - 1)
            )
        )
        if level < len(SPARK_CHARS):
            top.append(" ")
            bottom.append(SPARK_CHARS[level])
        else:
            top.append(SPARK_CHARS[level - len(SPARK_CHARS)])
            bottom.append(SPARK_CHARS[-1])

    padding = " " * max(0, history_len - len(values))
    return padding + "".join(top), padding + "".join(bottom)


def downsample(values: deque[float], width: int) -> deque[float]:
    if len(values) <= width:
        return values
    samples = list(values)
    sampled: list[float] = []
    for idx in range(width):
        start = idx * len(samples) // width
        end = (idx + 1) * len(samples) // width
        sampled.append(sum(samples[start:end]) / (end - start))
    return deque(sampled)


def format_graph_lines(
    label: str,
    values: deque[float],
    current_value: str,
    value_range: str,
    color: str,
    double_height: bool,
    graph_width: int,
    low: float | None = None,
    high: float | None = None,
    current_color: str | None = None,
) -> list[str]:
    graph_values = downsample(values, graph_width)
    low = min(values) if low is None else low
    high = max(values) if high is None else high
    if double_height:
        top, bottom = sparkline_rows(
            graph_values, low=low, high=high, history_len=graph_width
        )
    else:
        top = sparkline(graph_values, width=graph_width, low=low, high=high)
        bottom = ""

    label_width = 4 + len(label) + 1
    prefix = f"    {DIM}{label}{RESET} " + " " * max(
        0, SPARK_PREFIX_LEN - label_width
    )
    current = f"{current_color or color}{current_value:<{CURRENT_SUFFIX_LEN}}{RESET}"
    suffix = (
        f"  {current}{DIM}  │  "
        f"{value_range:<{RANGE_SUFFIX_LEN}}{RESET}"
    )
    first_line = f"{prefix}{color}{top}{RESET}"
    if not double_height:
        return [first_line + suffix]
    return [
        first_line,
        f"{' ' * SPARK_PREFIX_LEN}{color}{bottom}{RESET}{suffix}",
    ]


def compute_eta_label(
    target_macs: dict[str, str],
    latest: dict[str, dict],
    a_hist: dict[str, deque[float]],
) -> str | None:
    smoothed_total = 0.0
    has_current = False
    remaining_ah = 0.0
    missing_to_full_ah = 0.0

    for mac in target_macs:
        data = latest.get(mac)
        if not data:
            continue
        hist = a_hist.get(mac)
        if hist:
            smoothed_total += sum(hist) / len(hist)
            has_current = True
        elif isinstance(data.get("current"), (int, float)):
            smoothed_total += float(data["current"])
            has_current = True

        charge_ah = data.get("cycle_charge")
        design_ah = data.get("design_capacity")
        if isinstance(charge_ah, (int, float)):
            remaining_ah += float(charge_ah)
            if isinstance(design_ah, (int, float)):
                missing_to_full_ah += max(0.0, float(design_ah) - float(charge_ah))

    if not has_current or abs(smoothed_total) < 0.2:
        return None
    if smoothed_total < 0 and remaining_ah > 0:
        return f"ETA empty: {format_duration_hours(remaining_ah / abs(smoothed_total))}"
    if smoothed_total > 0 and missing_to_full_ah > 0:
        return f"ETA full: {format_duration_hours(missing_to_full_ah / smoothed_total)}"
    return None


def compute_total_soc(
    target_macs: dict[str, str],
    latest: dict[str, dict],
) -> float | None:
    readings: list[tuple[float, float | None]] = []
    for mac in target_macs:
        data = latest.get(mac)
        if not data or not isinstance(data.get("battery_level"), (int, float)):
            return None
        capacity = data.get("design_capacity")
        weight = (
            float(capacity)
            if isinstance(capacity, (int, float)) and capacity > 0
            else None
        )
        readings.append((float(data["battery_level"]), weight))

    if not readings:
        return None
    if all(weight is not None for _, weight in readings):
        total_capacity = sum(weight for _, weight in readings if weight is not None)
        weighted_soc = sum(
            soc * weight for soc, weight in readings if weight is not None
        )
        return weighted_soc / total_capacity
    return sum(soc for soc, _ in readings) / len(readings)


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
    p_hist: dict[str, deque[float]],
    c_hist: dict[str, list[deque[float]]],
    total_pack_diff_hist: deque[float],
    total_current_hist: deque[float],
    total_power_hist: deque[float],
    cycle: int,
    log_path: Path | None,
    bell: bool,
    double_height_graphs: bool,
    interval_seconds: float,
    history_len: int,
    compact_view: bool,
) -> None:
    terminal_size = shutil.get_terminal_size(fallback=(80, 24))
    height_constrained = compact_view and terminal_size.lines <= 22
    if height_constrained:
        double_height_graphs = False
    name_width = (
        13
        if compact_view
        else max(13, max(map(len, target_macs.values())))
    )
    graph_width = (
        min(
            history_len,
            30,
            max(8, terminal_size.columns - SPARK_PREFIX_LEN - SPARK_SUFFIX_LEN),
        )
        if compact_view
        else history_len
    )
    now = datetime.now().strftime("%H:%M:%S")
    interval_label = format_interval(interval_seconds)
    window_label = format_window(interval_seconds, history_len)

    title = "Redodo 12V Parallel-Monitor"
    meta = (
        f"{now} | #{cycle} | {interval_label}"
        if height_constrained
        else f"{now}  |  Run #{cycle}  |  Interval {interval_label} ({window_label})"
    )
    out: list[str] = [] if height_constrained else ["", "\0header-rule\0"]

    voltages: list[float] = []
    currents: list[float] = []
    active_warnings: list[str] = []
    total_abs_current = sum(
        abs(float(latest[m]["current"]))
        for m in target_macs
        if m in latest and isinstance(latest[m].get("current"), (int, float))
    )

    for mac, name in target_macs.items():
        data = latest.get(mac)
        if not data:
            reason = errors.get(mac, "waiting for first reading...")
            display_name = name
            if compact_view and len(name) > name_width:
                display_name = f"{name[:name_width - 1]}…"
            if height_constrained:
                max_reason_length = max(
                    0, terminal_size.columns - name_width - len(" ! ")
                )
                if len(reason) > max_reason_length:
                    reason = f"{reason[:max(0, max_reason_length - 1)]}…"
            out.append(
                f"{BOLD}{display_name:<{name_width}}{RESET} {RED}! {reason}{RESET}"
            )
            out.append("\0section-rule\0")
            continue

        voltage = data.get("voltage")
        current = data.get("current")
        soc = data.get("battery_level")
        cells = data.get("cell_voltages", [])
        cycles = data.get("cycles")
        charge_ah = data.get("cycle_charge")
        design_ah = data.get("design_capacity")

        if isinstance(voltage, (int, float)):
            voltages.append(float(voltage))
        if isinstance(current, (int, float)):
            currents.append(float(current))

        v_str = f"{voltage:>6.3f} V" if isinstance(voltage, (int, float)) else "     - V"
        a_str = f"{current:>+6.2f} A" if isinstance(current, (int, float)) else "     - A"
        t_str, t_warns = format_temps(data, float(current) if isinstance(current, (int, float)) else None)
        for warn in t_warns:
            active_warnings.append(f"{name}: {warn}")

        display_name = name
        if compact_view and len(name) > name_width:
            display_name = f"{name[:name_width - 1]}…"
        if compact_view:
            battery_line = (
                f"{BOLD}{display_name:<{name_width}}{RESET} {v_str} │ {a_str} │ "
                f"{soc_bar(soc, width=8)}"
            )
            if height_constrained:
                out.append(f"{battery_line} │ {t_str}")
            else:
                out.append(battery_line)
                out.append(f"  {DIM}Temps{RESET} {t_str}")
        else:
            out.append(
                f"{BOLD}{display_name:<{name_width}}{RESET} {v_str}  │  {a_str}"
                f"  │  {t_str}  │  {soc_bar(soc)}"
            )

        if isinstance(charge_ah, (int, float)) and isinstance(design_ah, (int, float)):
            ah_str = f"{charge_ah:.2f} / {design_ah:g} Ah"
        elif isinstance(charge_ah, (int, float)):
            ah_str = f"{charge_ah:.2f} Ah"
        else:
            ah_str = "- Ah"

        cyc_str = f"{cycles}" if isinstance(cycles, int) else "-"
        if isinstance(voltage, (int, float)) and isinstance(current, (int, float)):
            power_str = f"{float(voltage) * float(current):>+7.1f} W"
        else:
            power_str = "      - W"

        if isinstance(current, (int, float)) and total_abs_current > 0.01:
            share_pct = abs(float(current)) / total_abs_current * 100.0
            share_str = f"{share_pct:>3.0f} %"
        else:
            share_str = "  - %"

        if compact_view:
            out.append(
                f"  {DIM}Status{RESET} {ah_str} │ Cycles: {cyc_str}"
                f" │ Power: {power_str} │ Share: {share_str}"
            )
        else:
            out.append(
                f"  {DIM}Status     {RESET} {ah_str}  │  Cycles: {cyc_str}"
                f"  │  Power: {power_str}  │  Share: {share_str}"
            )

        vh = v_hist[mac]
        if vh:
            out.extend(
                format_graph_lines(
                    "V",
                    vh,
                    f"{vh[-1]:.3f} V",
                    f"{min(vh):.3f}–{max(vh):.3f} V",
                    CYAN,
                    double_height_graphs,
                    graph_width,
                )
            )

        ah = a_hist[mac]
        if ah:
            abs_ah = deque(abs(value) for value in ah)
            out.extend(
                format_graph_lines(
                    "I",
                    abs_ah,
                    f"{ah[-1]:+.2f} A",
                    f"{min(ah):+.2f}–{max(ah):+.2f} A",
                    YELLOW,
                    double_height_graphs,
                    graph_width,
                )
            )

        ph = p_hist[mac]
        if ph:
            abs_ph = deque(abs(value) for value in ph)
            out.extend(
                format_graph_lines(
                    "P",
                    abs_ph,
                    f"{ph[-1]:+.1f} W",
                    f"{min(ph):+.1f}–{max(ph):+.1f} W",
                    CYAN,
                    double_height_graphs,
                    graph_width,
                )
            )

        cell_histories = c_hist[mac]
        if cells and cell_histories:
            delta_mv = round((max(cells) - min(cells)) * 1000)
            current_cells: list[float] = []
            if not height_constrained:
                all_cell_vals = [val for ch in cell_histories for val in ch]
                c_low = min(all_cell_vals)
                c_high = max(all_cell_vals)
                out.append(
                    f"  {DIM}Cells      {RESET} "
                    f"Current delta: {color_delta(delta_mv)}"
                )
            for idx, ch in enumerate(cell_histories, start=1):
                cur_v = cells[idx - 1] if idx - 1 < len(cells) else ch[-1]
                current_cells.append(cur_v)
                cell_warn = cur_v < CELL_LOW_WARN_V or cur_v > CELL_HIGH_WARN_V
                if cell_warn:
                    tag = "low" if cur_v < CELL_LOW_WARN_V else "high"
                    active_warnings.append(f"{name} Z{idx}: {cur_v:.3f}V ({tag})")
                if not height_constrained:
                    out.extend(
                        format_graph_lines(
                            f"Z{idx}",
                            ch,
                            f"{cur_v:.3f} V",
                            f"{min(ch):.3f}–{max(ch):.3f} V",
                            GREEN,
                            double_height_graphs,
                            graph_width,
                            low=c_low,
                            high=c_high,
                            current_color=RED if cell_warn else GREEN,
                        )
                    )
            if height_constrained:
                cell_values = " ".join(
                    f"Z{idx} {value:.3f}"
                    for idx, value in enumerate(current_cells, start=1)
                )
                out.append(
                    f"  Cells Δ: {color_delta(delta_mv)} │ {cell_values}"
                )

        if mac in errors:
            error_text = errors[mac]
            if height_constrained:
                max_error_length = max(
                    0, terminal_size.columns - name_width - len(" ! ")
                )
                if len(error_text) > max_error_length:
                    error_text = f"{error_text[:max(0, max_error_length - 1)]}…"
                out.append(
                    f"{BOLD}{display_name:<{name_width}}{RESET} "
                    f"{YELLOW}! {error_text}{RESET}"
                )
            else:
                out.append(
                    f"  {YELLOW}! Connection interrupted: {error_text}{RESET}"
                )
        if not height_constrained:
            out.append("\0section-rule\0")

    if len(voltages) >= 2:
        pack_diff_mv = round((max(voltages) - min(voltages)) * 1000)
        total_current = sum(currents) if currents else 0.0
        total_power = total_current * (sum(voltages) / len(voltages))
        total_soc = compute_total_soc(target_macs, latest)
        eta_label = compute_eta_label(target_macs, latest, a_hist)
        has_cross_current = any(c > 0.2 for c in currents) and any(
            c < -0.2 for c in currents
        )
        if has_cross_current:
            active_warnings.append("cross-current between packs")
        if compact_view:
            out.append(
                f"{BOLD}{'Total':<{name_width}}{RESET} "
                f"Pack-Diff: {color_delta(pack_diff_mv)}"
            )
            out.append(
                f"  Current: {total_current:>+6.2f} A │ Power: {total_power:>+7.1f} W"
                + (
                    f" │ SoC: {soc_bar(total_soc, width=8)}"
                    if height_constrained and total_soc is not None
                    else ""
                )
            )
            if total_soc is not None and not height_constrained:
                out.append(f"  Total SoC: {soc_bar(total_soc, width=8)}")
            if eta_label:
                out.append(f"  {eta_label}")
            if has_cross_current and not height_constrained:
                out.append(f"  {YELLOW}Cross-current{RESET}")
        else:
            total_parts = [
                f"{BOLD}{'Total':<{name_width}}{RESET} Pack-Diff: {color_delta(pack_diff_mv)}",
                f"Total Current: {total_current:>+6.2f} A",
                f"Power: {total_power:>+7.1f} W",
            ]
            if total_soc is not None:
                total_parts.append(f"Total SoC: {soc_bar(total_soc)}")
            if eta_label:
                total_parts.append(eta_label)
            if has_cross_current:
                total_parts.append(f"{YELLOW}Cross-current{RESET}")
            out.append("  │  ".join(total_parts))

    if total_pack_diff_hist:
        out.extend(
            format_graph_lines(
                "ΔV",
                total_pack_diff_hist,
                f"{total_pack_diff_hist[-1]:.0f} mV",
                f"{min(total_pack_diff_hist):.0f}–{max(total_pack_diff_hist):.0f} mV",
                CYAN,
                double_height_graphs,
                graph_width,
            )
        )
    if total_current_hist:
        abs_total_current = deque(abs(value) for value in total_current_hist)
        out.extend(
            format_graph_lines(
                "ΣI",
                abs_total_current,
                f"{total_current_hist[-1]:+.2f} A",
                f"{min(total_current_hist):+.2f}–{max(total_current_hist):+.2f} A",
                YELLOW,
                double_height_graphs,
                graph_width,
            )
        )
    if total_power_hist:
        abs_total_power = deque(abs(value) for value in total_power_hist)
        out.extend(
            format_graph_lines(
                "ΣP",
                abs_total_power,
                f"{total_power_hist[-1]:+.1f} W",
                f"{min(total_power_hist):+.1f}–{max(total_power_hist):+.1f} W",
                CYAN,
                double_height_graphs,
                graph_width,
            )
        )

    if active_warnings:
        bell_char = "\a" if bell else ""
        warning_text = (
            f"Warning: {len(active_warnings)} condition(s); see battery readings"
            if height_constrained
            else f"Warning: {' | '.join(active_warnings)}"
        )
        out.append(f"{bell_char}{RED}! {warning_text}{RESET}")

    log_label = f"Log: {log_path.name}" if log_path is not None else "Log: disabled (--no-log)"
    out.append(f"{DIM}{log_label}  |  Exit with Ctrl+C (cleanly disconnects BLE){RESET}")
    visible_widths = [
        len(ANSI_ESCAPE_RE.sub("", line))
        for line in out
        if line not in {"\0header-rule\0", "\0section-rule\0"}
    ]
    width = max(len(title) + len(meta) + 2, *visible_widths)
    if height_constrained:
        out.insert(0, f"{BOLD}{CYAN}{title}{RESET}  {DIM}{meta}{RESET}")
    else:
        header_gap = " " * (width - len(title) - len(meta))
        out[0] = f"{BOLD}{CYAN}{title}{RESET}{header_gap}{DIM}{meta}{RESET}"
        out = [
            "═" * width if line == "\0header-rule\0"
            else "─" * width if line == "\0section-rule\0"
            else line
            for line in out
        ]
    print(CLEAR_SCREEN + "\n".join(out), flush=True)


async def main() -> None:
    args = parse_args()
    try:
        target_macs = load_devices(args.devices_file)
    except FileNotFoundError as exc:
        print(f"{RED}{exc}{RESET}")
        return

    if not target_macs:
        print(f"{YELLOW}No MAC addresses found in {args.devices_file.name}.{RESET}")
        return

    active_bms: dict[str, object] = {}
    last_scan_attempt: dict[str, float] = {}
    latest: dict[str, dict] = {}
    v_hist = {mac: deque(maxlen=args.history_length) for mac in target_macs}
    a_hist = {mac: deque(maxlen=args.history_length) for mac in target_macs}
    p_hist = {mac: deque(maxlen=args.history_length) for mac in target_macs}
    c_hist: dict[str, list[deque[float]]] = {mac: [] for mac in target_macs}
    total_pack_diff_hist: deque[float] = deque(maxlen=args.history_length)
    total_current_hist: deque[float] = deque(maxlen=args.history_length)
    total_power_hist: deque[float] = deque(maxlen=args.history_length)
    cycle = 0

    try:
        async with AsyncExitStack() as stack:
            while True:
                cycle += 1
                started = time.monotonic()
                now_dt = datetime.now()
                sample_ts = now_dt.isoformat(timespec="seconds")
                log_path = None if args.no_log else daily_csv_path(now_dt)
                errors: dict[str, str] = {}

                due_missing = {
                    m: n
                    for m, n in target_macs.items()
                    if m not in active_bms
                    and (
                        m not in last_scan_attempt
                        or started - last_scan_attempt[m]
                        >= args.rescan_cooldown_seconds
                    )
                }
                if due_missing:
                    for m in due_missing:
                        last_scan_attempt[m] = started
                    found = await discover_targets(due_missing, timeout=3.0)
                    for mac, (device, bms_cls) in found.items():
                        try:
                            bms = await stack.enter_async_context(
                                bms_cls(ble_device=device)
                            )
                            active_bms[mac] = bms
                            last_scan_attempt.pop(mac, None)
                        except (BMSError, OSError) as exc:
                            errors[mac] = f"connection setup failed ({exc})"

                for mac, name in target_macs.items():
                    bms = active_bms.get(mac)
                    if bms is None:
                        if mac not in errors:
                            remaining = max(
                                0,
                                round(
                                    args.rescan_cooldown_seconds
                                    - (started - last_scan_attempt.get(mac, started))
                                ),
                            )
                            if remaining > 0:
                                errors[mac] = (
                                    f"unreachable ({mac}) – next scan in {remaining}s"
                                )
                            else:
                                errors[mac] = f"unreachable ({mac})"
                        continue

                    try:
                        data = await bms.update()
                        latest[mac] = data
                        if log_path is not None:
                            append_csv_row(log_path, sample_ts, name, mac, data)
                        if isinstance(data.get("voltage"), (int, float)):
                            v_hist[mac].append(float(data["voltage"]))
                        if isinstance(data.get("current"), (int, float)):
                            a_hist[mac].append(float(data["current"]))
                        if (
                            isinstance(data.get("voltage"), (int, float))
                            and isinstance(data.get("current"), (int, float))
                        ):
                            p_hist[mac].append(
                                float(data["voltage"]) * float(data["current"])
                            )

                        cells = data.get("cell_voltages", [])
                        if cells:
                            while len(c_hist[mac]) < len(cells):
                                c_hist[mac].append(
                                    deque(maxlen=args.history_length)
                                )
                            for idx, cell_v in enumerate(cells):
                                if isinstance(cell_v, (int, float)):
                                    c_hist[mac][idx].append(float(cell_v))
                    except (BMSError, OSError) as exc:
                        errors[mac] = str(exc)
                        active_bms.pop(mac, None)
                        last_scan_attempt[mac] = time.monotonic()
                        try:
                            await bms.disconnect()
                        except Exception:
                            pass

                total_voltages = [
                    float(latest[mac]["voltage"])
                    for mac in target_macs
                    if mac in latest
                    and isinstance(latest[mac].get("voltage"), (int, float))
                ]
                total_currents = [
                    float(latest[mac]["current"])
                    for mac in target_macs
                    if mac in latest
                    and isinstance(latest[mac].get("current"), (int, float))
                ]
                if len(total_voltages) >= 2:
                    total_pack_diff_hist.append(
                        round((max(total_voltages) - min(total_voltages)) * 1000)
                    )
                    total_current = sum(total_currents)
                    total_current_hist.append(total_current)
                    total_power_hist.append(
                        total_current * (sum(total_voltages) / len(total_voltages))
                    )

                render(
                    target_macs,
                    latest,
                    errors,
                    v_hist,
                    a_hist,
                    p_hist,
                    c_hist,
                    total_pack_diff_hist,
                    total_current_hist,
                    total_power_hist,
                    cycle,
                    log_path,
                    args.bell,
                    (
                        args.graph_height
                        or ("single" if args.view == "compact" else "double")
                    )
                    == "double",
                    args.interval_seconds,
                    args.history_length,
                    args.view == "compact",
                )

                elapsed = time.monotonic() - started
                await asyncio.sleep(max(0.05, args.interval_seconds - elapsed))
    except KeyboardInterrupt:
        print(f"\n{DIM}Monitor stopped; Bluetooth connections disconnected.{RESET}")


asyncio.run(main())
