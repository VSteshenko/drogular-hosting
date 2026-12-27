"""Read-only terminal view of a local or server multi-site stack."""
from datetime import datetime
import os
from pathlib import Path
import platform
import shutil
import sys
import time

from layout import server_layout
from operations import number, sample
from sites import ROOT

COLORS = {"ok": "32", "warning": "33", "critical": "31", "heading": "1;36", "muted": "2"}


def size(value):
    if value is None:
        return "--"
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if value < 1024 or unit == "PiB":
            return f"{value:.1f} {unit}"
        value /= 1024


def age(seconds):
    if seconds is None:
        return "--"
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m {seconds}s"


def percent(value):
    return "--" if value is None else f"{value:.1f}%"


def render(record, mode, interval, width, height, color):
    host = record["host"]
    ingress = record.get("ingress", {})
    warnings = host["warnings"] + ingress.get("warnings", [])
    critical = record["critical"]
    lines = []
    width = max(1, min(width - 1, 108))

    def line(text, style=None):
        text = "".join(c if c.isprintable() else " " for c in text)
        if len(text) > width:
            text = text[:width - 1] + "~"
        lines.append(f"\033[{COLORS[style]}m{text}\033[0m" if color and style else text)

    def gauge(label, value, issue, detail=""):
        style = "critical" if issue in critical else "warning" if issue in warnings else "ok"
        bar = ""
        if width >= 55 and value is not None:
            length = min(28, width - 49)
            used = min(length, max(0, round(length * value / 100)))
            bar = "  [" + "#" * used + "-" * (length - used) + "]"
        line(f"{label:<9}{percent(value):>7}{bar}  {detail}".rstrip(), style if value is not None else "muted")

    system = "macOS" if sys.platform == "darwin" else platform.system()
    stamp = datetime.fromisoformat(record["timestamp"]).astimezone().strftime("%H:%M:%S")
    line(f"{record['status'].upper()}  |  Drogular Hosting  /  {mode}  |  {stamp}", record["status"])
    line(f"{system} {platform.machine()}  |  Uptime {age(host['uptime_seconds'])}  |  Refresh {interval}s", "muted")
    line("HOST RESOURCES", "heading")
    gauge("CPU", host["cpu_percent"], "cpu.high")
    ram = host["memory"] or {}
    detail = ""
    if ram:
        detail = f"{size(ram['total_bytes'] - ram['available_bytes'])} / {size(ram['total_bytes'])}"
    gauge("RAM", ram.get("used_percent"), "memory.high", detail)
    for name, usage in host["disks"].items():
        if name == "docker" and not usage:
            continue
        gauge(name.title(), 100 - usage["free_percent"] if usage else None,
              f"disk.{name}.low", size(usage["free_bytes"]) + " free" if usage else "")
    line("CONTAINERS", "heading")
    if width >= 63:
        line(f"{'Service':<17}{'State':<15}{'CPU':>7}{'RAM':>8}{'PIDs':>6}{'Restarts':>10}", "muted")
    for name, service in record["services"].items():
        stats = service.get("resources") or {}
        state = service.get("status", "unavailable")
        if service.get("https") is False:
            state = "HTTPS failed"
        cpu, ram = percent(stats.get("cpu_percent")), percent(stats.get("memory_percent"))
        if width >= 63:
            text = (f"{name[:16]:<17}{state:<15}{cpu:>7}{ram:>8}"
                    f"{stats.get('pids', '--'):>6}{service.get('restarts', '--'):>10}")
        else:
            text = f"{name}  {state}  {cpu} CPU  {ram} RAM"
        line(text, "ok" if service["healthy"] else "critical")
    if ingress:
        line("INGRESS  /  " + ingress["mode"], "heading")
        for item in ingress["sites"].values():
            tls = item.get("tls", "--")
            if "days_left" in item:
                tls += f" {item['days_left']}d"
            event = item.get("last_acme")
            acme = f"  ACME {event['outcome']}" if event else ""
            line(f"{item['host']}  DNS {item['dns']['status']}  HTTP {item.get('http') or '--'}"
                 f"  TLS {tls}{acme}", item["status"])
    line("DOCKER STORAGE", "heading")
    docker = host["docker"] or {}
    for pair in (("images", "containers"), ("local_volumes", "build_cache")):
        line("   ".join(f"{key.replace('_', ' ').title()} {size(docker.get(key, {}).get('size_bytes'))}"
                        for key in pair))
    backup = host["backups"]
    if backup is not None:
        last = age(backup["age_seconds"]) + " ago" if backup["age_seconds"] is not None else "none"
        line(f"BACKUPS  {backup['snapshot_count']} snapshots  |  {size(backup['size_bytes'])}  |  Last verified {last}")
    else:
        line("BACKUPS  unavailable", "warning")
    for service in record["services"].values():
        if "host" in service:
            https = {True: "OK", False: "FAIL", None: "--"}[service["https"]]
            line(f"HTTPS {https:<5}  https://{service['host']}", {True: "ok", False: "critical", None: "muted"}[service["https"]])
    if critical:
        line("CRITICAL  " + ", ".join(critical), "critical")
    if warnings:
        line("WARNING   " + ", ".join(warnings), "warning")
    if height and len(lines) > height:
        lines = lines[:max(0, height - 1)]
        line("More rows hidden. Enlarge the terminal.", "warning")
    return "\n".join(lines)


def display(read, mode, stream):
    interval = number("INTERVAL", 5, 1, 86400)
    count = number("COUNT", 0 if stream.isatty() else 1, 0, 1000000)
    ansi = stream.isatty() and os.getenv("TERM") != "dumb"
    color = ansi and "NO_COLOR" not in os.environ
    redraw = ansi and count != 1
    try:
        if redraw:
            stream.write("\033[?1049h\033[?25lCollecting metrics...")
            stream.flush()
        index = 0
        while not count or index < count:
            record = read()
            width, height = shutil.get_terminal_size((90, 24))
            frame = render(record, mode, interval, width, height if redraw else None, color)
            stream.write(("\033[H\033[2J" + frame) if redraw else frame + "\n")
            stream.flush()
            index += 1
            if count and index >= count:
                break
            time.sleep(interval)
    finally:
        if redraw:
            stream.write("\033[?25h\033[?1049l")
            stream.flush()


def main(compose):
    layout = server_layout()
    output = Path(os.environ["MULTI_DIR"])
    sites = Path(os.getenv("SITES_DIR", ROOT / "sites"))
    display(lambda: sample(compose, output, sites, layout, dashboard=True),
            "server" if layout else "local", sys.stdout)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, KeyError) as error:
        sys.exit(str(error))
