# Economic Model Inputs

Model version: 1 (2026-12-07). Pricing region for a future example is
`us-east-1`; record the price date, SKU, unit and currency from the provider
pricing pages before evaluating any total. No AWS bill or price snapshot was
collected on this workstation.

## Provider Direct Cost

| Component | Quantity to price |
|---|---|
| DynamoDB on-demand writes | Transactional write requests by item size and outcome; application retry and GSI writes tracked separately |
| DynamoDB reads and storage | Reads by size and consistency, indexed item bytes and retained hot/replay bytes; use the exact configured TTLs |
| S3 archive | Object `PUT`s per sealed batch, compressed byte-months by retention, plus reads, versions, and transfer |
| RDS and ECS | Instance-hours, storage, backup, and per-role task CPU and memory hours |
| Broker and network | Private broker instance and disk hours, ALB hours and capacity, VPC endpoint or NAT costs, and bytes transferred |
| Logs | Ingested and retained bytes at the configured retention |

Calculate monthly direct cost as the sum of SKU quantity times regional unit
price.

## Measured DynamoDB Input

The `billing-dynamodb-transactions` artifact (`billing-dynamodb.json`) from
[Quality run `47707463515`](https://github.com/muhammadali182-q/herbie/actions/runs/47707463515)
at candidate
[`715688e001e2f6bd1fed7bbf5538cef5a438444f`](https://github.com/muhammadali182-q/herbie/commit/715688e001e2f6bd1fed7bbf5538cef5a438444f)
recorded these counts for one [billing fixture](../evidence/billing-reconciliation-baseline.md):
a single session through the ingestion service on DynamoDB Local, without MQTT.

| `TransactWriteItems` outcome | Requests per fixture | Items per fixture |
|---|---:|---:|
| Attempted | 7 | 33 |
| Successful (HTTP 2xx, included in attempted) | 6 | 29 |

Use these as workload inputs only, not as billable write units (WCUs), dollar
amounts, or a production rate. Before pricing a projection, account for item
size rounding, transactional write multipliers, indexes, conditions, and the
actual behavior of failed and retried requests separately. No AWS price or
charge was measured.

## Revenue And Value

- Provider contribution = subscription and usage revenue minus direct cost
  and recurring support. Break-even tenant count = monthly fixed costs divided
  by positive contribution per tenant, rounded up; report no finite break-even
  if contribution is zero or negative. Separate development recovery from
  recurring support and report adoption and workload sensitivity.
- Operator gross charging sales come from session charges. Subtract energy,
  sites, hardware, maintenance, support, and platform fees before comparing
  profit to an in-house alternative. Use equivalent telemetry, retention, and
  support scope; gross sales are not customer savings.
- Elasticity comparison uses normal task-hours, fixed peak task-hours, and
  actual task-hours from a scaling timeline. Keep declared workloads separate
  from observed elasticity. No scale-out or scale-in has been observed.

Price sources: [DynamoDB](https://aws.amazon.com/dynamodb/pricing/),
[S3](https://aws.amazon.com/s3/pricing/), [RDS](https://aws.amazon.com/rds/pricing/),
and [Fargate](https://aws.amazon.com/fargate/pricing/).
