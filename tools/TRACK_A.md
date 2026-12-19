# Elasticity and Batch Analytics: Autoscaler

Run from the repository root with Docker running.

```sh
uv run python tools/autoscaler/run.py fixed
uv run python tools/autoscaler/run.py reactive
uv run python tools/autoscaler/run.py predictive
```

Each run takes about 12 minutes: two compressed days of 6 minutes each, with load rising from 10 to 50 readings per second in the evening. Only the second day is measured.

- `fixed` always runs 4 workers.
- `reactive` chooses 1 to 4 workers from the current load and queue length.
- `predictive` also looks at the load 30 seconds ahead on the previous day.

Test conditions to state with the results: each worker is limited to 0.2 of a CPU core, the local database is kept in memory, billing metering and archiving are off, and CPU utilisation is not recorded.

## Batch Analytics: MapReduce

Reads the archived readings from MinIO and totals energy, samples, faults and utilisation per tenant and charger for each day.

```sh
docker compose up -d minio
uv run python tools/mapreduce/job.py fetch
uv run python tools/mapreduce/job.py run
```

`run` prints the tenant totals and saves the full result to `mapreduce-result.json`. The same file works as a Hadoop streaming mapper and reducer (`job.py map`, `job.py reduce`).

To check the results against a known set of readings, run:

```sh
uv run python tools/mapreduce/demo.py
```

It sends 600 readings from 30 chargers, including idle and faulty ones, waits for them to be archived, and compares the MapReduce totals with what was sent. It restarts the local database in memory.

## Analytics Dashboard

```sh
uv run python tools/dashboard/serve.py
```

Opens <http://127.0.0.1:8050>. It reads autoscaler run CSVs from `artifacts/autoscaler/` and `mapreduce-result.json` from the repository root. Start an autoscaler run in another window to watch it live. Historical worker-run CSVs are kept in `artifacts/workers/`.

## Run the whole app

```sh
uv run python tools/app/start.py
```

Starts the database, broker, API, workers, the Charging operations web app and the analytics dashboard, registers three sample operators and keeps their chargers reporting. It uses its own Docker project (`herbie-full`), whose data is erased at each start and stop. Do not run the autoscaler at the same time: it needs the same ports.
