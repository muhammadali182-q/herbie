# Sessions and Allocation Baseline

Measured at H.E.R.B.I.E. integrated candidate
[`715688e001e2f6bd1fed7bbf5538cef5a438444f`](https://github.com/muhammadali182-q/herbie/commit/715688e001e2f6bd1fed7bbf5538cef5a438444f)
in [Quality run `47707463515`](https://github.com/muhammadali182-q/herbie/actions/runs/47707463515).

The Backend job reported 319 passed, 14 intentional system-test skips, and
95.72% branch-aware coverage on Linux with Python 3.12.16. Seeded
[allocation property checks](../../backend/tests/test_power.py) exercised
deterministic, work-conserving targets and verified connector, charger, and
site caps while reserving the greater of target and applied watts until ACK.
Session start/stop replay and stale or expired ACK cases were checked with a
PostgreSQL test double.

The Control system job passed a
[single-device round trip](https://github.com/muhammadali182-q/herbie/blob/715688e001e2f6bd1fed7bbf5538cef5a438444f/backend/tests/system/test_mqtt_control.py)
on Compose PostgreSQL 16.6 and RabbitMQ. An in-process API start produced a
confirmed outbox command delivered over MQTT QoS 1 to one simulated connector.
The exact device ACL denied a foreign command subscription, a foreign ACK
publish, and a publish to a suffixed own ACK topic. An ACK with a mismatched
version (`command.version + 1`) left the allocation unchanged.

The valid device ACK committed the acknowledgement and applied watts and
version. The worker was forced to exit after commit and before the AMQP ACK.
RabbitMQ recorded one redelivery and one broker ACK from a normal worker;
the committed database state was unchanged by replay.

At [`9909134869d06f3560c38c4cc2927fafd84c04e0`](https://github.com/muhammadali182-q/herbie/commit/9909134869d06f3560c38c4cc2927fafd84c04e0),
[Quality run `47709839628`](https://github.com/muhammadali182-q/herbie/actions/runs/47709839628)
also passed two concurrent same-key starts returning one session result, with
a different key rejected on the occupied connector. The separate
[clean-stack baseline](clean-stack-demo-baseline.md) verifies a stopped session's
next-version zero-watt release after acknowledging a positive limit.

The property checks and single-connector round trip support the scoped demo.
Concurrent multi-connector starts, stops, and reallocations, and command expiry
across real PostgreSQL transactions and time boundaries, remain unverified.
