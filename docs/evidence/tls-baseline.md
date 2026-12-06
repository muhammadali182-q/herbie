# MQTT Mutual TLS Baseline

Status: **Planned.** No hosted result has been recorded.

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

Record the implementation commit, hosted run and job links, and observed result
once verified. This is one-node local emulator evidence, not production PKI,
HA, or cloud deployment evidence.
