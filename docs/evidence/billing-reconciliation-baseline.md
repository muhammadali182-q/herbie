# Billing Reconciliation Baseline

Measured at H.E.R.B.I.E. integrated candidate
[`715688e001e2f6bd1fed7bbf5538cef5a438444f`](https://github.com/muhammadali182-q/herbie/commit/715688e001e2f6bd1fed7bbf5538cef5a438444f)
in [Quality run `47707463515`](https://github.com/muhammadali182-q/herbie/actions/runs/47707463515).

The Billing system job passed a [single-session fixture](../../backend/tests/system/test_billing_reconciliation.py)
against Compose PostgreSQL 16.6 and DynamoDB Local. It used the in-process API
to start and stop the session, and called `TelemetryIngestionService.ingest`
with a trusted test device identity directly, without MQTT or AMQP.

- **Metering:** 500 Wh from increments of 300, 100, and 100 Wh. Neither the
  exact replay nor a stale sequence with a higher counter added energy; a new
  boot established a fresh meter baseline.
- **Charge:** 44 minor units of EUR (19 rounded energy, 25 session fee). The
  session retained tariff version 1 at 37 minor units per kWh despite a later
  GBP tariff version. Repeating finalization returned the identical charge.
- **Platform invoice:** One start and one completion in the half-open period,
  for 5 minor units of USD. Regenerating the same period returned the identical
  invoice, and the list contained only that invoice.

The run's `billing-dynamodb-transactions` artifact (`billing-dynamodb.json`)
counted client `TransactWriteItems` calls and the items submitted in them.
There were 7 attempted requests with 33 items, of which 6 requests with 29
items succeeded (HTTP 2xx). The four-item replay returned HTTP `400`; the
four-item stale original succeeded without advancing latest telemetry.

These are counts for this fixture, not billable write units or AWS costs. The
fixture did not exercise broker delivery, live AWS, or payment processing.
