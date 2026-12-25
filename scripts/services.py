"""Manage the systemd units for one persistent Drogular server."""
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
import tempfile

from layout import ServerLayout
from registry import TARGETS, require
from sites import LABEL, ROOT, load

MONITOR = "drogular-monitor.service"
UPDATE = "drogular-update.timer"
SCHEDULE = {"backup": "*-*-* 02:00:00", "tls": "*-*-* 03,15:00:00", "update": "*-*-* *:05/15:00"}
NAMES = [MONITOR] + [f"drogular-{job}.{kind}" for job in SCHEDULE for kind in ("service", "timer")]
HEADER = "# Managed by drogular-hosting "


def managed(body):
    return HEADER + hashlib.sha256(body.encode()).hexdigest() + "\n" + body


def generate(user, sites, checkout=ROOT):
    require(re.fullmatch(r"[a-z_][a-z0-9_-]*", user) and user != "root",
            "Set SERVICE_USER to a non-root server operator")
    require(checkout.is_absolute() and not re.search(r'[\x00-\x1f"\\%$]', str(checkout)),
            "Unsupported tooling checkout path")
    require(all(re.fullmatch(LABEL, name) for name in sites) and len(set(sites)) == len(sites),
            "Expected distinct comma-separated UPDATE_SITES")
    units = {}
    tasks = {"monitor": "monitor-watch", "backup": "backup-watch COUNT=1 KEEP=7",
             "tls": "server-tls", "update": "server-update UPDATE_SITES=" + ",".join(sites)}
    for job, command in tasks.items():
        name = f"drogular-{job}"
        continuous = job == "monitor"
        ordering = "After=docker.service\n" if job != "backup" else ""
        if continuous:
            ordering += "Wants=docker.service\nStartLimitIntervalSec=0\n"
        if job == "update":
            ordering += "Wants=network-online.target\nAfter=network-online.target\n"
        body = f"""[Unit]
Description=Drogular Hosting {job}
{ordering}
[Service]
Type={'simple' if continuous else 'oneshot'}
User={user}
WorkingDirectory={checkout}
UMask=0077
NoNewPrivileges=yes
ExecStart=/usr/bin/make --no-print-directory -s LAYOUT=server SERVER_ROOT=/ {command}
"""
        if continuous:
            body += """Restart=always
RestartSec=15s

[Install]
WantedBy=multi-user.target
"""
        else:
            body += "TimeoutStartSec=1h\n"
            units[name + ".timer"] = managed(f"""[Unit]
Description=Schedule Drogular Hosting {job}

[Timer]
OnCalendar={SCHEDULE[job]}
Persistent=true
Unit={name}.service

[Install]
WantedBy=timers.target
""")
        units[name + ".service"] = managed(body)
    return units


def directory(layout):
    path = layout.base / "etc/systemd/system"
    for parent in (layout.base, layout.base / "etc", path.parent, path):
        require(not parent.is_symlink(), f"Unexpected symlink: {parent}")
    return path


def existing(folder):
    result = {}
    for name in NAMES:
        path = folder / name
        require(not path.is_symlink(), f"Refusing symbolic link: {path}")
        if path.exists():
            require(path.is_file(), f"Unexpected file type: {path}")
            text = path.read_text()
            require(text == managed(text.partition("\n")[2]), f"Unmanaged or edited unit: {path}")
            result[name] = text
    return result


def write_units(folder, files):
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        path = folder / name
        with tempfile.NamedTemporaryFile(mode="w", dir=folder, delete=False) as out:
            temp = Path(out.name)
            out.write(text)
        try:
            temp.chmod(0o644)
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def ctl(*args):
    return subprocess.check_output(["systemctl", "--system", *args], text=True, timeout=120).strip()


def inspect(name):
    fields = "LoadState,ActiveState,SubState,UnitFileState,Result,NextElapseUSecRealtime"
    output = ctl("show", "--property=" + fields, name)
    return dict(line.split("=", 1) for line in output.splitlines() if "=" in line)


def manage(action, layout):
    live = layout.base.resolve() == Path("/")
    if live and sys.platform != "linux":
        require(action == "plan", "Use a private SERVER_ROOT to stage units outside Linux")
        folder, present = Path("/etc/systemd/system"), {}
    else:
        folder = directory(layout)
        present = existing(folder)
    report = {"directory": str(folder), "staged": not live}
    if action == "status":
        report["units"] = {name: {"installed": name in present, **(
            inspect(name) if live and name in present else {})} for name in NAMES}
        return report

    if live and action != "plan":
        require(sys.platform == "linux" and os.geteuid() == 0 and Path("/run/systemd/system").is_dir(),
                "System installation/removal requires root and a running Linux systemd manager")
    if action == "uninstall":
        if live and present:
            for name in present:
                if name.endswith(".timer") or name == MONITOR:
                    ctl("disable", "--now", name)
            for name in present:
                if name.endswith(".service") and name != MONITOR:
                    require(inspect(name)["ActiveState"] in ("inactive", "failed"),
                            f"{name} still running. Retry after it completes")
        for name in present:
            (folder / name).unlink()
        if live and present:
            ctl("daemon-reload")
        return {**report, "removed": sorted(present)}

    user = os.getenv("SERVICE_USER")
    if not user:
        uid = layout.state.stat().st_uid if layout.state.exists() else os.getuid()
        user = pwd.getpwuid(uid).pw_name
    selected = os.getenv("UPDATE_SITES", "")
    sites = selected.split(",") if selected else []
    units = generate(user, sites)
    enabled = [MONITOR, "drogular-backup.timer", "drogular-tls.timer"]
    if sites:
        enabled.append(UPDATE)
    changed = {k: v for k, v in units.items() if v != present.get(k)}
    report.update(user=user, checkout=str(ROOT), enable=enabled, update_sites=sites,
                  schedule=SCHEDULE, changed=sorted(changed))
    if action == "plan":
        return {**report, "units": units}
    layout.validate()
    catalog = load(layout.sites)
    require(all(catalog.get(s, {}).get("target") in TARGETS for s in sites),
            "UPDATE_SITES must name configured bundled sites")
    if live:
        account = pwd.getpwnam(user)
        require(account.pw_uid != 0 and all(p.stat().st_uid == account.pw_uid
                for p in (layout.config, layout.state)), "SERVICE_USER must own server configuration and state")
        require((layout.state / "compose.json").is_file(), "Start the server before installing services")
        with tempfile.TemporaryDirectory() as work:
            write_units(Path(work), units)
            subprocess.run(["systemd-analyze", "verify", *(str(Path(work) / n) for n in NAMES)],
                           check=True, timeout=60)
        if UPDATE in present and not sites:
            ctl("disable", "--now", UPDATE)
    write_units(folder, changed)
    if live:
        ctl("daemon-reload")
        for name in enabled:
            ctl("enable", name)
            ctl("restart" if name in changed and name in present else "start", name)
    return report


if __name__ == "__main__":
    try:
        action = sys.argv[1].removeprefix("server-services-")
        require(action in ("plan", "install", "status", "uninstall"), "Unknown service operation")
        print(json.dumps(manage(action, ServerLayout(os.environ["SERVER_ROOT"])), indent=2))
    except (OSError, KeyError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
