"""Unit tests for the local autoscaler policy and MapReduce archive reducer."""

import json
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType, SimpleNamespace

_ROOT = Path(__file__).resolve().parents[2]


def _load_tool(relative_path: str, name: str) -> ModuleType:
    path = _ROOT / relative_path
    spec = spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_autoscaler_profile_and_estimate() -> None:
    autoscaler = _load_tool("tools/autoscaler/run.py", "herbie_autoscaler_run")
    args = SimpleNamespace(flat=0, day=360, base=10, peak=50)

    assert autoscaler.profile(0, args) == 10
    assert autoscaler.profile(270, args) == 50  # hour 18 inside evening peak
    assert autoscaler.profile(10, SimpleNamespace(flat=25, day=360, base=10, peak=50)) == 25

    assert autoscaler.estimate([(10.0, 100, 0), (10.0, 100, 0)]) == (0, 0)
    assert autoscaler.estimate([(0.0, 100, 5), (10.0, 300, 25)]) == (22.0, 20.0)


def test_autoscaler_decide_policies() -> None:
    autoscaler = _load_tool("tools/autoscaler/run.py", "herbie_autoscaler_run")
    base_args = {
        "day": 360,
        "horizon": 30,
        "interval": 5,
        "drain": 10,
        "capacity": 15,
        "min": 1,
        "max": 4,
        "workers": 4,
    }

    fixed = SimpleNamespace(policy="fixed", **base_args)
    assert autoscaler.decide(fixed, arrival=5, backlog=0, history=[], t=0) == 4

    reactive = SimpleNamespace(policy="reactive", **base_args)
    assert autoscaler.decide(reactive, arrival=10, backlog=0, history=[], t=100) == 1
    assert autoscaler.decide(reactive, arrival=10, backlog=300, history=[], t=100) == 3
    assert autoscaler.decide(reactive, arrival=100, backlog=500, history=[], t=100) == 4

    predictive = SimpleNamespace(policy="predictive", **base_args)
    history = [(240, 48.0)]
    # At t=210, lookahead is 240 which sees 48 msg/s from the prior cycle.
    assert autoscaler.decide(predictive, arrival=10, backlog=0, history=history, t=210) == 4


def test_mapreduce_mapper_and_reducer_deduplicate_and_count_energy_and_faults() -> None:
    mapreduce = _load_tool("tools/mapreduce/job.py", "herbie_mapreduce_job")
    tenant = "11111111-1111-4111-8111-111111111111"
    charger = "22222222-2222-4222-8222-222222222222"
    boot_a = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    boot_b = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"

    def make_line(boot: str, started: str, seq: int, at: str, wh: int, status: str) -> str:
        return json.dumps(
            {
                "event": {
                    "tenant_id": tenant,
                    "charger_id": charger,
                    "connector_id": 1,
                    "boot_id": boot,
                    "boot_started_at": started,
                    "sequence": seq,
                    "occurred_at": at,
                    "payload": {"cumulative_energy_wh": wh, "status": status},
                }
            }
        )

    lines = [
        make_line(boot_a, "2026-12-13T10:00:00Z", 1, "2026-12-13T10:00:10Z", 1000, "charging"),
        make_line(boot_a, "2026-12-13T10:00:00Z", 1, "2026-12-13T10:00:10Z", 1000, "charging"),
        make_line(boot_a, "2026-12-13T10:00:00Z", 2, "2026-12-13T10:00:20Z", 1250, "charging"),
        make_line(boot_a, "2026-12-13T10:00:00Z", 3, "2026-12-13T10:00:30Z", 1250, "faulted"),
        make_line(boot_a, "2026-12-13T10:00:00Z", 4, "2026-12-13T10:00:40Z", 1250, "faulted"),
        make_line(boot_b, "2026-12-13T10:05:00Z", 1, "2026-12-13T10:05:10Z", 100, "charging"),
        make_line(boot_b, "2026-12-13T10:05:00Z", 2, "2026-12-13T10:05:20Z", 200, "charging"),
    ]

    mapped = [mapreduce.mapper(line) for line in lines]
    key = mapped[0][0]
    assert key == f"{tenant}|{charger}|1"

    rows = mapreduce.reducer(key, [val for _, val in mapped])
    assert len(rows) == 1
    row = rows[0]
    assert row["day"] == "2026-12-13"
    assert row["samples"] == 6  # duplicate (boot_a, seq=1) collapsed
    assert row["charging"] == 4
    assert row["faults"] == 1  # consecutive faulted frames count as one fault transition
    assert row["energy_wh"] == 350  # 250 Wh from boot_a + 100 Wh from boot_b
