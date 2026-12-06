"""Golden metering decisions through a mocked tenant transaction."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import UUID

import pytest
from psycopg import AsyncConnection

from herbie.domain.billing import BillingStore
from herbie.telemetry.contracts import ChargerStatus, MessageType, TelemetryEvent, TelemetryPayload
from herbie.telemetry.repository import StoredTelemetry
from herbie.tenancy.fleet import FleetTransaction

TENANT = UUID(int=1)
CHARGER = UUID(int=2)
SESSION = UUID(int=3)
START = datetime(2026, 1, 1, tzinfo=UTC)

# Input: message, boot, boot time, sequence, event time, cumulative Wh.
# Expected persisted decision: kind, delta Wh, session Wh.
GOLDEN = (
    ((1, 1, 0, 10, 10, 10_000), ("baseline", 0, 0)),
    ((2, 1, 0, 12, 12, 10_625), ("advanced", 625, 625)),
    ((2, 1, 0, 12, 12, 10_625), ("advanced", 625, 625)),  # Exact Dynamo retry.
    ((3, 1, 0, 11, 11, 99_999), ("stale_sequence", 0, 625)),
    ((4, 1, 0, 16, 11, 99_999), ("stale_time", 0, 625)),
    ((5, 1, 0, 15, 15, 10_000), ("regressed_counter", 0, 625)),
    ((6, 1, 0, 13, 12, 10_625), ("advanced", 0, 625)),
    ((7, 1, 0, 14, 14, 10_800), ("advanced", 175, 800)),
    ((8, 3, 7, 0, 13, 300), ("stale_time", 0, 800)),
    ((9, 2, 20, 0, 20, 50), ("new_boot", 0, 800)),
    ((10, 4, 20, 1, 21, 250), ("stale_boot", 0, 800)),
    ((11, 1, 0, 17, 21, 99_999), ("stale_boot", 0, 800)),
    ((12, 2, 19, 1, 21, 250), ("stale_boot", 0, 800)),
    ((13, 2, 20, 2, 22, 1_750), ("advanced", 1_700, 2_500)),
    ((5, 1, 0, 15, 15, 10_000), ("regressed_counter", 0, 625)),  # Ignored retry, too.
)


def _reading(
    message: int, boot: int, boot_s: int, sequence: int, at_s: int, counter: int
) -> StoredTelemetry:
    occurred = START + timedelta(seconds=at_s)
    event = TelemetryEvent(
        schema_version="1.0",
        message_id=UUID(int=message),
        message_type=MessageType.TELEMETRY_REPORTED,
        occurred_at=occurred,
        sent_at=occurred,
        boot_id=UUID(int=boot),
        boot_started_at=START + timedelta(seconds=boot_s),
        sequence=sequence,
        tenant_id=TENANT,
        charger_id=CHARGER,
        connector_id=1,
        payload=TelemetryPayload(
            cumulative_energy_wh=counter, power_w=100, status=ChargerStatus.CHARGING
        ),
    )
    return StoredTelemetry(
        event, "test-topic", occurred + timedelta(seconds=1), event.semantic_fingerprint()
    )


@pytest.fixture
def transaction() -> MagicMock:
    tx = MagicMock(spec=FleetTransaction)
    tx.tenant_id = TENANT
    tx.connection = MagicMock(spec=AsyncConnection)
    return tx


@pytest.mark.asyncio
async def test_meter_applies_golden_ledger_without_replacing_duplicate_decisions(
    transaction: MagicMock,
) -> None:
    meter = BillingStore(transaction)
    persisted: dict[UUID, tuple[str, int, int]] = {}
    checkpoint: list[dict[str, object]] = []
    for sample, expected in GOLDEN:
        reading = _reading(*sample)
        event = reading.event
        transaction.rows.reset_mock()
        transaction.rows.side_effect = [[{"id": SESSION}], [], checkpoint]
        transaction.connection.execute.reset_mock()

        await meter.meter(reading)

        session, charge, previous = transaction.rows.await_args_list
        query, params = session.args
        assert "tenant_id = %s AND charger_id = %s AND connector_id = %s" in query
        assert "started_at <= %s AND %s <= COALESCE(stopped_at, statement_timestamp())" in query
        assert "LIMIT 1 FOR NO KEY UPDATE" in query
        assert params == (TENANT, CHARGER, 1, event.occurred_at, event.occurred_at)
        assert "FROM control.session_charges" in charge.args[0]
        assert "decision IN ('baseline', 'new_boot', 'advanced')" in previous.args[0]
        assert "ORDER BY boot_started_at DESC, sequence DESC LIMIT 1" in previous.args[0]
        assert charge.args[1] == previous.args[1] == (TENANT, SESSION)

        transaction.connection.execute.assert_awaited_once()
        query, params = transaction.connection.execute.await_args.args
        assert "INSERT INTO control.session_meter_decisions" in query
        assert "ON CONFLICT (tenant_id, session_id, message_id) DO NOTHING" in query
        assert params[:8] == (
            TENANT,
            SESSION,
            event.message_id,
            event.boot_id,
            event.boot_started_at,
            event.sequence,
            event.occurred_at,
            event.payload.cumulative_energy_wh,
        )
        # Model the primary key and feed the golden advancing checkpoint to the next call.
        first = event.message_id not in persisted
        assert persisted.setdefault(event.message_id, params[8:]) == expected
        if first and expected[0] in {"baseline", "new_boot", "advanced"}:
            checkpoint = [
                {
                    "boot_id": event.boot_id,
                    "boot_started_at": event.boot_started_at,
                    "sequence": event.sequence,
                    "occurred_at": event.occurred_at,
                    "cumulative_energy_wh": event.payload.cumulative_energy_wh,
                    "energy_wh": Decimal(expected[2]),
                }
            ]
    assert len(persisted) == 13
    assert checkpoint[0]["energy_wh"] == 2_500


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["wrong-tenant", "ahead-of-receipt", "no-session", "charged"])
async def test_meter_does_not_write_without_an_eligible_session(
    transaction: MagicMock, case: str
) -> None:
    reading = _reading(1, 1, 0, 1, 10, 10_000)
    meter = BillingStore(transaction)
    if case == "wrong-tenant":
        event = reading.event.model_copy(update={"tenant_id": UUID(int=99)})
        with pytest.raises(ValueError, match="transaction tenant"):
            await meter.meter(replace(reading, event=event))
    else:
        if case == "ahead-of-receipt":
            reading = replace(reading, received_at=START)
        elif case == "no-session":
            transaction.rows.side_effect = [[]]
        else:
            transaction.rows.side_effect = [
                [{"id": SESSION}],
                [
                    {
                        "session_id": SESSION,
                        "tariff_id": UUID(int=4),
                        "tariff_version": 1,
                        "currency": "USD",
                        "energy_wh": Decimal(2_500),
                        "energy_minor_per_kwh": 35,
                        "energy_minor": Decimal(88),
                        "session_fee_minor": 50,
                        "total_minor": Decimal(138),
                        "charged_at": START + timedelta(minutes=1),
                    }
                ],
            ]
        await meter.meter(reading)

    row_reads = {"wrong-tenant": 0, "ahead-of-receipt": 0, "no-session": 1, "charged": 2}
    assert transaction.rows.await_count == row_reads[case]
    transaction.connection.execute.assert_not_awaited()
