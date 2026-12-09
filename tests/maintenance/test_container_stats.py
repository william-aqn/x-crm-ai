import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from container_stats import CONTAINERS, PROJECT_LABEL, ContainerStats, collect, usage


def cpu(total, system):
    return {"cpu_usage": {"total_usage": total}, "system_cpu_usage": system, "online_cpus": 4}


def listed(digit, name, state, project="x-crm-ai"):
    return {"Id": digit * 64, "Names": ["/" + name], "State": state,
            "Labels": {PROJECT_LABEL: project}, "Command": "private"}


class ContainerTests(unittest.TestCase):
    def test_share_of_host_cpu_and_working_memory(self):
        stats = {"cpu_stats": cpu(1100, 9000), "precpu_stats": cpu(100, 5000)}
        for field in ("inactive_file", "total_inactive_file"):
            stats["memory_stats"] = {"usage": 2048, "stats": {field: 768}}
            self.assertEqual(usage(stats), (25.0, 1280))
        stats["precpu_stats"] = cpu(1100, 5000)
        self.assertEqual(usage(stats), (0.0, 1280))
        for previous in (None, cpu(1200, 5000), cpu(100, 0), cpu(100, 9000)):
            self.assertEqual(usage({**stats, "precpu_stats": previous}), (None, 1280))
        self.assertEqual(usage({"cpu_stats": stats["cpu_stats"], "precpu_stats": cpu(100, 5000)}), (25.0, None))
        self.assertEqual(usage(None), (None, None))

    def test_project_inventory_includes_stopped_and_survives_partial_readings(self):
        running = listed("1", "x-crm-ai-api-1", "running")
        stopped = listed("2", "x-crm-ai-db-1", "exited")
        gone = listed("3", "x-crm-ai-worker-1", "running")
        foreign = listed("4", "other-service", "running", project="other")
        inventory = [stopped, foreign, running, gone]
        paths = {
            CONTAINERS: inventory,
            CONTAINERS + "&size=1": [running, {**stopped, "SizeRw": 120}],
            f"/containers/{running['Id']}/stats?stream=false": {"memory_stats": {"usage": 42}},
            f"/containers/{gone['Id']}/stats?stream=false": None,
        }
        query = parse_qs(urlsplit(CONTAINERS).query)
        self.assertEqual(query["all"], ["1"])
        self.assertEqual(json.loads(query["filters"][0]), {"label": [PROJECT_LABEL + "=x-crm-ai"]})
        with patch("container_stats.docker_get", side_effect=lambda path, deadline: paths[path]) as reads:
            self.assertEqual(collect(10), [
                {"name": running["Names"][0][1:], "state": "running", "cpu_percent": None, "memory_used": 42, "writable_bytes": 0},
                {"name": stopped["Names"][0][1:], "state": "exited", "cpu_percent": None, "memory_used": None, "writable_bytes": 120},
                {"name": gone["Names"][0][1:], "state": "running", "cpu_percent": None, "memory_used": None, "writable_bytes": None},
            ])
            self.assertCountEqual([c.args[0] for c in reads.call_args_list], paths)
            paths[CONTAINERS + "&size=1"] = None
            row = collect(20)[0]
            self.assertEqual((row["memory_used"], row["writable_bytes"]), (42, None))

    def test_unavailable_inventory_is_distinct_from_empty_and_retries_after_cache_expiry(self):
        stats = ContainerStats()
        with patch("container_stats.docker_get", side_effect=[None, []]) as reads:
            with patch("container_stats.time.monotonic", return_value=10):
                self.assertIsNone(stats.snapshot())
                self.assertIsNone(stats.snapshot())
            with patch("container_stats.time.monotonic", return_value=16):
                self.assertEqual(stats.snapshot(), [])
            self.assertEqual(reads.call_count, 2)
