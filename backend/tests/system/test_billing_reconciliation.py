"""Backend billing smoke against Compose PostgreSQL and DynamoDB Local, without MQTT."""

import asyncio
import json
import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from botocore.awsrequest import AWSResponse
from mypy_boto3_dynamodb import DynamoDBClient
from test_tenant_isolation import Database, _bearer, _client, _expect
from test_tenant_isolation import database as database
from test_tenant_isolation import dynamodb_table as dynamodb_table
from test_tenant_isolation import tenant_settings as tenant_settings

from auth_tokens import SignedTokens
from herbie.config import Settings
from herbie.telemetry.contracts import ChargerStatus, MessageType, TelemetryEvent, TelemetryPayload
from herbie.telemetry.dynamodb import DynamoTelemetryRepository
from herbie.telemetry.runtime import build_metering_sink
from herbie.telemetry.service import TelemetryIngestionService
from herbie.telemetry.topic import DeviceIdentity, TelemetryTopic

pytestmark = [
    pytest.mark.system,
    pytest.mark.skipif(
        os.environ.get("HERBIE_RUN_BILLING_SYSTEM_TESTS") != "1",
        reason="set HERBIE_RUN_BILLING_SYSTEM_TESTS=1 with disposable Compose services",
    ),
]


@dataclass(slots=True)
class _WriteAttempt:
    items: int
    http_status: int | None = None


def _record_write_attempts(dynamodb: DynamoDBClient) -> list[_WriteAttempt]:
    attempts: list[_WriteAttempt] = []

    def before_write(params: Mapping[str, object], context: dict[str, object], **_: object) -> None:
        body = params["body"]
        assert isinstance(body, (bytes, str))
        attempt = _WriteAttempt(items=len(json.loads(body)["TransactItems"]))
        context["billing_fixture_write"] = attempt
        attempts.append(attempt)

    def after_write(http_response: AWSResponse, context: dict[str, object], **_: object) -> None:
        attempt = context["billing_fixture_write"]
        assert isinstance(attempt, _WriteAttempt)
        attempt.http_status = http_response.status_code

    dynamodb.meta.events.register("before-call.dynamodb.TransactWriteItems", before_write)
    dynamodb.meta.events.register("after-call.dynamodb.TransactWriteItems", after_write)
    return attempts


def _report_write_counts(attempts: list[_WriteAttempt]) -> None:
    attempted_items = [attempt.items for attempt in attempts]
    succeeded_items = [
        attempt.items
        for attempt in attempts
        if attempt.http_status is not None and 200 <= attempt.http_status < 300
    ]
    # These are client API calls and transaction actions, not WCUs or AWS charges.
    report = json.dumps(
        {
            "fixture": "single billing session through ingestion service, no MQTT",
            "store": "DynamoDB Local",
            "operation": "TransactWriteItems",
            "attempted_transactions": len(attempted_items),
            "succeeded_transactions": len(succeeded_items),
            "attempted_transaction_items": sum(attempted_items),
            "succeeded_transaction_items": sum(succeeded_items),
            "attempts": [asdict(attempt) for attempt in attempts],
        },
        indent=2,
    )
    print(report)
    if output := os.environ.get("HERBIE_BILLING_EVIDENCE_PATH"):
        Path(output).write_text(f"{report}\n", encoding="utf-8")

    # The replay attempts four items but commits none; the stale original commits four.
    assert attempted_items == [5, 5, 4, 4, 5, 5, 5]
    assert succeeded_items == [5, 5, 4, 5, 5, 5]


async def _ingest_session_readings(
    service: TelemetryIngestionService, identity: DeviceIdentity, started_at: datetime
) -> None:
    topic = TelemetryTopic.for_device(identity.tenant_id, identity.charger_id)
    first_boot, next_boot = uuid4(), uuid4()
    restarted_at = started_at + timedelta(microseconds=5)

    def reading(sequence: int, offset: int, wh: int, *, restarted: bool = False) -> TelemetryEvent:
        occurred_at = started_at + timedelta(microseconds=offset)
        return TelemetryEvent(
            schema_version="1.0",
            message_id=uuid4(),
            message_type=MessageType.TELEMETRY_REPORTED,
            occurred_at=occurred_at,
            sent_at=occurred_at,
            boot_id=next_boot if restarted else first_boot,
            boot_started_at=restarted_at if restarted else started_at,
            sequence=sequence,
            tenant_id=identity.tenant_id,
            charger_id=identity.charger_id,
            connector_id=1,
            payload=TelemetryPayload(
                cumulative_energy_wh=wh, power_w=7_200, status=ChargerStatus.CHARGING
            ),
        )

    advance = reading(3, 3, 1_300)
    for label, event, accepted, latest_updated in (
        ("baseline", reading(1, 1, 1_000), True, True),
        ("advance by 300 Wh", advance, True, True),
        ("replay", advance, False, False),
        ("stale sequence with higher counter", reading(2, 2, 9_000), True, False),
        ("advance by 100 Wh", reading(4, 4, 1_400), True, True),
        ("meter reset on new boot", reading(0, 5, 30, restarted=True), True, True),
        ("advance by 100 Wh after reset", reading(1, 6, 130, restarted=True), True, True),
    ):
        result = await service.ingest(identity, topic, event.canonical_json())
        assert (result.accepted, result.duplicate, result.latest_updated) == (
            accepted,
            not accepted,
            latest_updated,
        ), label


def test_billing_reconciles_one_session(
    database: Database,
    tenant_settings: Settings,
    dynamodb_table: tuple[DynamoDBClient, str],
    signed_tokens: SignedTokens,
) -> None:
    tenant_id, principal_id, charger_id = uuid4(), uuid4(), uuid4()
    tenant_path = f"/api/v1/tenants/{tenant_id}"
    with psycopg.connect(database.bootstrap) as root:
        root.execute(
            "INSERT INTO control.tenants (tenant_id, name) VALUES (%s, %s)",
            (tenant_id, "Billing operator"),
        )
        root.execute(
            "INSERT INTO control.principals (principal_id, issuer, subject) VALUES (%s, %s, %s)",
            (principal_id, signed_tokens.issuer, signed_tokens.subject),
        )
        root.execute(
            "INSERT INTO control.memberships (tenant_id, principal_id, access_role, active) "
            "VALUES (%s, %s, 'admin', true)",
            (tenant_id, principal_id),
        )

    dynamodb, table = dynamodb_table
    repository = DynamoTelemetryRepository(dynamodb, table)
    sink = build_metering_sink(tenant_settings)
    assert sink is not None
    service = TelemetryIngestionService(repository, metering_sink=sink)
    attempts = _record_write_attempts(dynamodb)
    headers = _bearer(signed_tokens, signed_tokens.subject)
    outsider = _bearer(signed_tokens, "billing-outsider")

    site = {"id": str(uuid4()), "name": "Billing site", "power_limit_w": 20_000}
    charger = {
        "id": str(charger_id),
        "site_id": site["id"],
        "name": "Billing charger",
        "power_limit_w": 7_200,
        "connectors": [{"id": 1, "power_limit_w": 7_200}],
    }
    energy_minor_per_kwh, fee = 37, 25
    tariff = {
        "id": str(uuid4()),
        "name": "Billing tariff",
        "currency": "EUR",
        "energy_minor_per_kwh": energy_minor_per_kwh,
        "session_fee_minor": fee,
    }
    with _client(tenant_settings, repository) as api:
        _expect(api.post(f"{tenant_path}/sites", json=site, headers=headers))
        _expect(api.post(f"{tenant_path}/chargers", json=charger, headers=headers))
        tariffs = f"{tenant_path}/tariffs"
        assert _expect(api.post(tariffs, json=tariff, headers=headers), 201).json() == (
            tariff | {"version": 1}
        )
        session = _expect(
            api.post(
                f"{tenant_path}/sessions",
                json={
                    "charger_id": str(charger_id),
                    "connector_id": 1,
                    "weight": 1,
                    "tariff_id": tariff["id"],
                },
                headers=headers | {"Idempotency-Key": "billing-start"},
            ),
            201,
        ).json()
        assert session["state"] == "active"
        started_at = datetime.fromisoformat(session["started_at"])
        session_id = session["id"]

        revised = tariff | {"currency": "GBP", "energy_minor_per_kwh": 99, "session_fee_minor": 50}
        assert _expect(api.post(tariffs, json=revised, headers=headers), 201).json() == (
            revised | {"version": 2}
        )
        # MQTT/AMQP are not part of this fixture; supply the trusted identity directly.
        asyncio.run(
            _ingest_session_readings(service, DeviceIdentity(tenant_id, charger_id), started_at),
            loop_factory=asyncio.SelectorEventLoop,
        )
        _report_write_counts(attempts)

        stopped = _expect(
            api.post(
                f"{tenant_path}/sessions/{session_id}/stop",
                headers=headers | {"Idempotency-Key": "billing-stop"},
            )
        ).json()
        assert stopped["state"] == "stopped"
        stopped_at = datetime.fromisoformat(stopped["stopped_at"])

        charge_path = f"{tenant_path}/billing/charges/{session_id}"
        _expect(api.post(charge_path), 401)
        _expect(api.post(charge_path, headers=outsider), 404)
        charge = _expect(api.post(charge_path, headers=headers)).json()
        energy_wh = 500  # 300 + 100 from the first boot, 100 from the second.
        energy_minor = (energy_wh * energy_minor_per_kwh + 500) // 1000
        expected_charge = {
            "session_id": session_id,
            "tariff_id": tariff["id"],
            "tariff_version": 1,
            "currency": "EUR",
            "energy_wh": energy_wh,
            "energy_minor_per_kwh": energy_minor_per_kwh,
            "energy_minor": energy_minor,
            "session_fee_minor": fee,
            "total_minor": energy_minor + fee,
        }
        assert {key: charge[key] for key in expected_charge} == expected_charge
        assert _expect(api.post(charge_path, headers=headers)).json() == charge

        # The period is half-open; include the stop without waiting for a calendar boundary.
        period_end = stopped_at + timedelta(microseconds=1)
        period = {"period_start": started_at.isoformat(), "period_end": period_end.isoformat()}
        invoice_path = f"{tenant_path}/billing/invoices"
        _expect(api.post(invoice_path, json=period), 401)
        _expect(api.post(invoice_path, json=period, headers=outsider), 404)
        invoice = _expect(api.post(invoice_path, json=period, headers=headers)).json()
        expected_invoice = {
            "starts": 1,
            "completed_sessions": 1,
            "currency": "USD",
            "rate_minor_per_completed_session": 5,
            "total_minor": 5,
        }
        assert {key: invoice[key] for key in expected_invoice} == expected_invoice
        assert datetime.fromisoformat(invoice["period_start"]) == started_at
        assert datetime.fromisoformat(invoice["period_end"]) == period_end
        assert _expect(api.post(invoice_path, json=period, headers=headers)).json() == invoice
        assert _expect(api.get(invoice_path, headers=headers)).json() == {
            "items": [invoice],
            "next_cursor": None,
        }
