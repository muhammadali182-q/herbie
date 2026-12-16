"""Control worker coverage without external services."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import cast
from unittest.mock import AsyncMock, MagicMock, call
from uuid import UUID

import aio_pika
import pytest
from aio_pika import DeliveryMode, Message
from aio_pika.abc import (
    AbstractChannel,
    AbstractConnection,
    AbstractExchange,
    AbstractIncomingMessage,
    AbstractQueue,
)
from aio_pika.exceptions import PublishError
from aiormq import spec
from psycopg import OperationalError
from pydantic import SecretStr

from herbie import worker
from herbie.config import Settings
from herbie.domain import control
from herbie.domain.sessions import CommandAck, PowerCommand, SessionStore
from herbie.telemetry.rabbitmq import CONTROL_BINDING, CONTROL_QUEUE
from herbie.tenancy.fleet import FleetTransaction, PostgresFleet

TENANT = UUID("aaaaaaaa-0000-4000-8000-000000000001")
CHARGER = UUID("bbbbbbbb-0000-4000-8000-000000000002")
OTHER_ID = UUID("cccccccc-0000-4000-8000-000000000003")
REGISTRY = (f"{TENANT}/{CHARGER}",)
PREFIX = f"herbie.v1.tenants.{TENANT}.chargers.{CHARGER}"
ACK_ROUTE = f"{PREFIX}.up.control.ack"
ACK = CommandAck(command_id=OTHER_ID, connector_id=1, version=2, applied_w=7_200)
ACK_BODY = ACK.model_dump_json().encode()


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    store = MagicMock(spec=SessionStore)
    monkeypatch.setattr(control, "SessionStore", MagicMock(return_value=store))
    return store


@pytest.fixture
def command() -> PowerCommand:
    now = datetime.now(UTC)
    return PowerCommand(
        id=ACK.command_id,
        tenant_id=TENANT,
        charger_id=CHARGER,
        connector_id=ACK.connector_id,
        target_w=ACK.applied_w,
        version=ACK.version,
        issued_at=now,
        expires_at=now + timedelta(seconds=30),
    )


def _fleet(commit: Callable[[], None] | None = None) -> MagicMock:
    @asynccontextmanager
    async def transaction(tenant_id: UUID) -> AsyncIterator[MagicMock]:
        assert tenant_id == TENANT
        yield MagicMock(spec=FleetTransaction)
        if commit is not None:
            commit()

    fleet = MagicMock(spec=PostgresFleet)
    fleet.service_transaction.side_effect = transaction
    return fleet


def _delivery(
    route: str | None = ACK_ROUTE, body: bytes = ACK_BODY, exchange: str = "amq.topic"
) -> MagicMock:
    message = MagicMock(spec=AbstractIncomingMessage)
    message.routing_key = route
    message.body = body
    message.exchange = exchange
    return message


@pytest.mark.asyncio
async def test_publish_filters_tenant_charger_and_expiry_before_confirmed_mark(
    store: MagicMock, command: PowerCommand
) -> None:
    exchange = MagicMock(spec=AbstractExchange)
    store.pending_commands.return_value = [
        command.model_copy(update={"tenant_id": OTHER_ID}),
        command.model_copy(update={"charger_id": OTHER_ID}),
        command.model_copy(update={"expires_at": command.issued_at}),
        command,
    ]

    async def confirm(
        message: Message, *, routing_key: str, mandatory: bool, timeout: float
    ) -> spec.Basic.Ack:
        store.mark_published.assert_not_awaited()
        assert mandatory and timeout > 0
        assert routing_key == f"{PREFIX}.down.commands"
        assert message.delivery_mode == DeliveryMode.PERSISTENT
        assert message.message_id == str(command.id)
        assert message.content_type == "application/json"
        assert PowerCommand.model_validate_json(message.body) == command
        expiration = message.expiration
        assert isinstance(expiration, timedelta)
        assert timedelta(0) < expiration <= timedelta(seconds=30)
        return spec.Basic.Ack(delivery_tag=1)

    exchange.publish.side_effect = confirm
    fleet = _fleet()
    await control.ControlWorker(cast(PostgresFleet, fleet), REGISTRY).publish_pending(exchange)

    exchange.publish.assert_awaited_once()
    store.mark_published.assert_awaited_once_with(command.id)
    assert fleet.service_transaction.call_args_list == [call(TENANT), call(TENANT)]


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["return", "nack", "missing"])
async def test_unconfirmed_commands_stay_pending(
    store: MagicMock, command: PowerCommand, outcome: str
) -> None:
    store.pending_commands.return_value = [command]
    exchange = MagicMock(spec=AbstractExchange)
    if outcome == "return":
        frame = spec.Basic.Return(
            reply_code=312,
            reply_text="NO_ROUTE",
            exchange="amq.topic",
            routing_key=f"{PREFIX}.down.commands",
        )
        exchange.publish.side_effect = PublishError(MagicMock(delivery=frame), frame)
    else:
        exchange.publish.return_value = spec.Basic.Nack() if outcome == "nack" else None

    await control.ControlWorker(cast(PostgresFleet, _fleet()), REGISTRY).publish_pending(exchange)

    exchange.publish.assert_awaited_once()
    store.mark_published.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("route", "body", "exchange"),
    [
        (None, ACK_BODY, "amq.topic"),
        (ACK_ROUTE, ACK_BODY, ""),
        (ACK_ROUTE + ".extra", ACK_BODY, "amq.topic"),
        (ACK_ROUTE.replace(str(TENANT), str(TENANT).upper()), ACK_BODY, "amq.topic"),
        (ACK_ROUTE.replace(str(CHARGER), str(OTHER_ID)), ACK_BODY, "amq.topic"),
        (ACK_ROUTE, ACK_BODY.replace(str(OTHER_ID).encode(), OTHER_ID.hex.encode()), "amq.topic"),
        (ACK_ROUTE, ACK_BODY.replace(b'"version":2', b'"version":"2"'), "amq.topic"),
        (ACK_ROUTE, b"not JSON", "amq.topic"),
        (ACK_ROUTE, ACK_BODY + b" " * 1_024, "amq.topic"),
    ],
)
async def test_poison_ack_never_opens_a_transaction(
    route: str | None, body: bytes, exchange: str
) -> None:
    message, fleet = _delivery(route, body, exchange), _fleet()

    await control.ControlWorker(cast(PostgresFleet, fleet), REGISTRY).handle_ack(message)

    fleet.service_transaction.assert_not_called()
    message.ack.assert_not_awaited()
    message.reject.assert_awaited_once_with(requeue=False)


@pytest.mark.asyncio
async def test_ack_matching_persisted_command_is_settled_after_commit_retry(
    store: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[str] = []
    message = _delivery()
    store.acknowledge.return_value = True
    retry = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", retry)

    def commit() -> None:
        message.ack.assert_not_awaited()
        if not events:
            events.append("commit_failed")
            raise OperationalError("connection lost at commit")
        events.append("committed")

    async def ack() -> None:
        events.append("broker_ack")

    message.ack.side_effect = ack
    await control.ControlWorker(cast(PostgresFleet, _fleet(commit)), REGISTRY).handle_ack(message)

    assert events == ["commit_failed", "committed", "broker_ack"]
    assert store.acknowledge.await_args_list == [call(CHARGER, ACK)] * 2
    retry.assert_awaited_once_with(0.25)
    message.reject.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("transient", [False, True])
async def test_only_transient_store_failure_is_requeued(
    store: MagicMock, monkeypatch: pytest.MonkeyPatch, transient: bool
) -> None:
    message = _delivery()
    store.acknowledge.return_value = False
    if transient:
        store.acknowledge.side_effect = OperationalError("database unavailable")
    retry = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", retry)

    await control.ControlWorker(cast(PostgresFleet, _fleet()), REGISTRY).handle_ack(message)

    assert retry.await_args_list == ([call(0.25), call(0.5), call(1.0)] if transient else [])
    assert store.acknowledge.await_count == (4 if transient else 1)
    message.ack.assert_not_awaited()
    message.reject.assert_awaited_once_with(requeue=transient)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("dsn", "registry", "error"),
    [
        (None, REGISTRY, "HERBIE_DATABASE_URL"),
        (SecretStr("user=herbie_bootstrap"), REGISTRY, "serving login"),
        (SecretStr("user=herbie_api"), (), "HERBIE_REGISTERED_DEVICES"),
        (SecretStr("user=herbie_api"), (REGISTRY[0].upper(),), "canonical lowercase UUIDs"),
    ],
)
async def test_control_role_fails_closed_on_unsafe_configuration(
    monkeypatch: pytest.MonkeyPatch,
    dsn: SecretStr | None,
    registry: tuple[str, ...],
    error: str,
) -> None:
    monkeypatch.delenv("HERBIE_DATABASE_URL", raising=False)
    settings = Settings(
        worker_role="control", database_url=dsn, registered_devices=registry, _env_file=None
    )

    with pytest.raises(ValueError, match=error):
        await control.run_control_worker(settings, asyncio.Event())


@pytest.mark.asyncio
async def test_control_role_uses_only_the_control_queue_and_closes_on_stop(
    store: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    dsn = SecretStr("user=herbie_api")
    settings = Settings(
        worker_role="control", database_url=dsn, registered_devices=REGISTRY, _env_file=None
    )
    monkeypatch.setattr(worker, "get_settings", lambda: settings)
    postgres = MagicMock(return_value=_fleet())
    monkeypatch.setattr(control, "PostgresFleet", postgres)
    store.pending_commands.return_value = []
    queue = MagicMock(spec=AbstractQueue)
    channel = MagicMock(spec=AbstractChannel)
    channel.declare_queue.return_value = queue
    channel.closed.return_value = asyncio.get_running_loop().create_future()
    connection = MagicMock(spec=AbstractConnection)
    connection.__aenter__.return_value = connection
    connection.channel = AsyncMock(return_value=channel)
    monkeypatch.setattr(aio_pika, "connect", AsyncMock(return_value=connection))
    ready, stopped = asyncio.Event(), asyncio.Event()

    async def consume(callback: object, *, no_ack: bool) -> str:
        assert callable(callback) and not no_ack
        ready.set()
        return "control-consumer"

    queue.consume.side_effect = consume
    task = asyncio.create_task(worker.serve(stopped))
    try:
        await asyncio.wait_for(ready.wait(), timeout=2)
    finally:
        stopped.set()
        await asyncio.wait_for(task, timeout=2)

    postgres.assert_called_once_with(dsn.get_secret_value())
    connection.channel.assert_awaited_once_with(publisher_confirms=True, on_return_raises=True)
    channel.get_exchange.assert_awaited_once_with("amq.topic", ensure=False)
    channel.declare_queue.assert_awaited_once_with(
        CONTROL_QUEUE, durable=True, arguments={"x-queue-type": "classic"}
    )
    queue.bind.assert_awaited_once_with(channel.get_exchange.return_value, CONTROL_BINDING)
    connection.__aexit__.assert_awaited_once()
