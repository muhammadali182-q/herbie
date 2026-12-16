# MQTT Mutual TLS Baseline

Status: **Measured.**

## Hosted Result

[MQTT durability run 47707463551](https://github.com/muhammadali182-q/herbie/actions/runs/47707463551)
passed the [mutual TLS job](https://github.com/muhammadali182-q/herbie/actions/runs/47707463551/job/146265190402)
at commit `715688e001e2f6bd1fed7bbf5538cef5a438444f`. The environment was
GitHub-hosted `ubuntu-26.04` (image `20261129.15.1`) with RabbitMQ 4.1.4 in
Compose on loopback. The
[`mqtt-tls-result`](https://github.com/muhammadali182-q/herbie/actions/runs/47707463551/artifacts/16012115687)
artifact contains `herbie-mqtt-tls.json`.

The MQTT QoS 1 telemetry-to-command round trip succeeded over `TLSv1.3`
(message ID `6f459244-8bdc-5d05-be79-d513853b8677`). The broker rejected the
wrong device password, two unauthorized publishes and two unauthorized
subscriptions. With no client certificate, the connection was denied with
`TLSV13_ALERT_CERTIFICATE_REQUIRED`.

## Reproduction

The [MQTT durability evidence workflow](../../.github/workflows/mqtt-durability-evidence.yml)
starts the pinned RabbitMQ container in an isolated Compose project. Its MQTT
listener is TLS-only and mapped to a runner-local ephemeral port. OpenSSL
generates a one-day CA, a server certificate with a loopback IP SAN, and a
client certificate on the runner. The broker requires a verified client
certificate and still checks the MQTT device username and password.

The drill requires a successful QoS 1 publish on the device's exact telemetry
topic, one matching delivery in a broker probe queue, and the same payload
returned over TLS on that device's exact command topic. It checks that a wrong
password, off-topic publishes and subscriptions, and a TLS handshake without a
client certificate are rejected. Cleanup removes the Compose resources and
generated TLS files. Only the short `mqtt-tls-result` JSON is uploaded, not the
certificates or keys.

This is one-node local broker evidence, not production PKI, HA, or cloud
deployment evidence.
