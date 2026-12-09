"""Read CPU, memory and writable-layer sizes for the XCRM Compose project."""
import json
import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode


PROJECT_LABEL = "com.docker.compose.project"
CONTAINERS = "/containers/json?" + urlencode({
    "all": 1, "filters": json.dumps({"label": [PROJECT_LABEL + "=x-crm-ai"]}),
})
STATES = {"created", "running", "paused", "restarting", "removing", "exited", "dead"}


def docker_get(path, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    try:
        raw = subprocess.check_output(
            ["curl", "-q", "--silent", "--fail", "--noproxy", "*", "--unix-socket", "/var/run/docker.sock",
             "--max-filesize", str(4 * 1024 * 1024), "http://localhost/v1.44" + path],
            timeout=remaining, stderr=subprocess.DEVNULL,
        )
        return json.loads(raw)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def counter(value):
    return value if type(value) is int and value >= 0 else None


def usage(stats):
    if not isinstance(stats, dict):
        return None, None
    # Docker supplies two samples with stream=false. Both system counters span all host CPUs.
    cpu_percent = None
    current, previous = stats.get("cpu_stats") or {}, stats.get("precpu_stats") or {}
    used = counter((current.get("cpu_usage") or {}).get("total_usage"))
    prior_used = counter((previous.get("cpu_usage") or {}).get("total_usage"))
    system = counter(current.get("system_cpu_usage"))
    prior_system = counter(previous.get("system_cpu_usage"))
    if None not in (used, prior_used, system, prior_system) and system > prior_system > 0 and used >= prior_used:
        cpu_percent = round(min(100, 100 * (used - prior_used) / (system - prior_system)), 1)

    memory = stats.get("memory_stats") or {}
    memory_used = counter(memory.get("usage"))
    cache = memory.get("stats") or {}
    inactive = counter(cache.get("total_inactive_file", cache.get("inactive_file")))
    if memory_used is not None and inactive is not None and inactive <= memory_used:
        memory_used -= inactive
    return cpu_percent, memory_used


def collect(deadline):
    inventory = docker_get(CONTAINERS, deadline)
    if not isinstance(inventory, list):
        return None
    rows = {}
    for item in inventory:
        if (item.get("Labels") or {}).get(PROJECT_LABEL) != "x-crm-ai":
            continue
        cid = item.get("Id", "")
        names = item.get("Names") or []
        if not re.fullmatch(r"[a-f0-9]{64}", cid) or not names:
            continue
        state = item.get("State")
        rows[cid] = {"name": names[0].removeprefix("/"), "state": state if state in STATES else "unknown",
                     "cpu_percent": None, "memory_used": None, "writable_bytes": None}
    if not rows:
        return []

    # Request sizes separately so a slow filesystem does not hide CPU and memory.
    with ThreadPoolExecutor(max_workers=16) as pool:
        sizes = pool.submit(docker_get, CONTAINERS + "&size=1", deadline)
        samples = {cid: pool.submit(docker_get, f"/containers/{cid}/stats?stream=false", deadline)
                   for cid, row in rows.items() if row["state"] in ("running", "paused")}
        for cid, sample in samples.items():
            rows[cid]["cpu_percent"], rows[cid]["memory_used"] = usage(sample.result())
        sized = sizes.result()
        if isinstance(sized, list):
            for item in sized:
                if item["Id"] in rows:
                    # The size-enabled list omits SizeRw when the layer is empty.
                    rows[item["Id"]]["writable_bytes"] = counter(item.get("SizeRw", 0))
    return sorted(rows.values(), key=lambda row: row["name"])


class ContainerStats:
    def __init__(self):
        self.lock = threading.Lock()
        self.rows = None
        self.expires = 0

    def snapshot(self):
        with self.lock:
            if time.monotonic() >= self.expires:
                # Stay within the workstation bridge's five-second request timeout.
                self.rows = collect(time.monotonic() + 3.5)
                self.expires = time.monotonic() + 5
            return self.rows
