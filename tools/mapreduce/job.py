import argparse
import gzip
import json
import sys
from collections import defaultdict
from datetime import datetime
from itertools import groupby
from multiprocessing import Pool
from pathlib import Path


def mapper(line):
    e = json.loads(line)["event"]
    key = f"{e['tenant_id']}|{e['charger_id']}|{e['connector_id']}"
    value = [
        e["boot_started_at"], e["boot_id"], e["sequence"], e["occurred_at"],
        e["payload"]["cumulative_energy_wh"], e["payload"]["status"],
    ]
    return key, json.dumps(value)


def reducer(key, values):
    tenant, charger, connector = key.split("|")
    unique = {(v[1], v[2]): v for v in map(json.loads, values)}
    days = defaultdict(lambda: {"energy_wh": 0, "samples": 0, "charging": 0, "faults": 0})
    previous = status = None
    for started, boot, sequence, at, energy, state in sorted(
        unique.values(), key=lambda v: (datetime.fromisoformat(v[0]), v[2])
    ):
        day = days[at[:10]]
        day["samples"] += 1
        day["charging"] += state == "charging"
        day["faults"] += state == "faulted" and status != "faulted"
        status = state
        if previous and previous[0] == boot:
            day["energy_wh"] += max(0, energy - previous[1])
            energy = max(energy, previous[1])
        previous = boot, energy
    return [
        dict(tenant=tenant, charger=charger, connector=int(connector), day=d, **totals)
        for d, totals in sorted(days.items())
    ]


def map_file(path):
    with gzip.open(path, "rt") as f:
        return [mapper(line) for line in f]


def reduce_group(item):
    return reducer(*item)


def run(folder, processes):
    files = sorted(Path(folder).rglob("*.jsonl.gz"))
    groups = defaultdict(list)
    with Pool(processes) as pool:
        for pairs in pool.imap_unordered(map_file, files):
            for key, value in pairs:
                groups[key].append(value)
        rows = [r for part in pool.map(reduce_group, sorted(groups.items())) for r in part]
    tenants = defaultdict(lambda: defaultdict(int))
    for r in rows:
        t = tenants[f"{r['tenant']} {r['day']}"]
        for field in ("energy_wh", "samples", "charging", "faults"):
            t[field] += r[field]
    for t in tenants.values():
        t["utilisation"] = round(t["charging"] / t["samples"], 3)
    return {"files": len(files), "chargers": rows, "tenants": tenants}


def fetch(folder, a):
    import boto3

    s3 = boto3.client(
        "s3", endpoint_url=a.endpoint, region_name="us-east-1",
        aws_access_key_id=a.user, aws_secret_access_key=a.password,
    )
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=a.bucket, Prefix="raw/"):
        for item in page.get("Contents", []):
            target = Path(folder, item["Key"])
            target.parent.mkdir(parents=True, exist_ok=True)
            s3.download_file(a.bucket, item["Key"], str(target))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("step", choices=["fetch", "run", "map", "reduce"])
    p.add_argument("folder", nargs="?", default="archive")
    p.add_argument("--processes", type=int, default=4)
    p.add_argument("--endpoint", default="http://127.0.0.1:9000")
    p.add_argument("--bucket", default="herbie-raw-local")
    p.add_argument("--user", default="herbie")
    p.add_argument("--password", default="local_only_change_me")
    a = p.parse_args()
    if a.step == "fetch":
        fetch(a.folder, a)
    elif a.step == "run":
        result = run(a.folder, a.processes)
        Path("mapreduce-result.json").write_text(json.dumps(result, indent=2))
        print(json.dumps({"files": result["files"], "tenants": result["tenants"]}, indent=2))
    elif a.step == "map":
        for line in sys.stdin:
            print(*mapper(line), sep="\t")
    else:
        pairs = (line.rstrip("\n").split("\t", 1) for line in sys.stdin)
        for key, group in groupby(pairs, key=lambda pair: pair[0]):
            for row in reducer(key, [value for _, value in group]):
                print(json.dumps(row))


if __name__ == "__main__":
    main()
