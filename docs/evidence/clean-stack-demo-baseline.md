# Clean Stack Demo Baseline

Verified at candidate commit
[`9909134869d06f3560c38c4cc2927fafd84c04e0`](https://github.com/muhammadali182-q/herbie/commit/9909134869d06f3560c38c4cc2927fafd84c04e0)
in hosted [Clean Stack Demo run `47709839519`](https://github.com/muhammadali182-q/herbie/actions/runs/47709839519).
Raw evidence: `herbie-clean-stack-demo`, containing `herbie-clean-stack-demo.json`.
The hosted Linux runner built and started the isolated local Compose profile.

| Check | Observation |
|---|---|
| Telemetry | One simulator event received an MQTT 5 QoS 1 PUBACK, matched its immutable DynamoDB Local event, and matched one canonical MinIO gzip archive record |
| Dashboard proxy | HTML and JavaScript returned 200; the protected API returned 401 without a token and 200 with the fixture token and matching reading |
| Command and release | One connector acknowledged 7,200 W at version 1 and 0 W at version 2 after the session stopped |
| Meter and charge | Readings of 1,000 and 1,500 Wh yielded 500 billable Wh and a charge of EUR 0.44 at the frozen tariff |
| Platform invoice | One completed session yielded USD 0.05; reissuing the period returned the identical invoice |
| Cleanup | The disposable project was removed; total demo duration including setup and cleanup was 66.963 seconds |

The dashboard check verifies HTTP and the real proxy, not rendered React in a
browser. One synthetic session does not establish production capacity or an
AWS, payment, live identity-provider, or real charger result.
