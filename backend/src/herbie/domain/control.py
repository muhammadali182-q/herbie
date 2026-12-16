"""Confirmed power-command dispatch and authenticated MQTT acknowledgement ingestion."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

import aio_pika
import structlog
from aio_pika import DeliveryMode, Message
from aio_pika.abc import AbstractExchange, AbstractIncomingMessage
from aio_pika.exceptions import AMQPException, ChannelInvalidStateError, DeliveryError
from aiormq import spec
from psycopg import OperationalError

from herbie.config import Settings
from herbie.domain.sessions import CommandAck, SessionStore
from herbie.telemetry.rabbitmq import CONTROL_BINDING, CONTROL_QUEUE
from herbie.tenancy.fleet import PostgresFleet

_TOPIC_EXCHANGE = "amq.topic"
_IO_TIMEOUT_SECONDS = 10


class ControlWorker:
    """Dispatch and settle commands using only configured device identities."""

    def __init__(self, fleet: PostgresFleet, registered_devices: tuple[str, ...]) -> None:
        if not registered_devices:
            raise ValueError("the control worker requires HERBIE_REGISTERED_DEVICES")
        self._fleet = fleet
        self._command_routes: dict[UUID, dict[UUID, str]] = {}
        self._ack_routes: dict[str, tuple[UUID, UUID]] = {}
        self._logger = structlog.get_logger("herbie.control")
        for entry in registered_devices:
            tenant, charger = entry.split("/")
            tenant_id, charger_id = UUID(tenant), UUID(charger)
            if entry != f"{tenant_id}/{charger_id}":
                raise ValueError("registered devices must use canonical lowercase UUIDs")
            route = f"herbie.v1.tenants.{tenant_id}.chargers.{charger_id}"
            self._command_routes.setdefault(tenant_id, {})[charger_id] = f"{route}.down.commands"
            self._ack_routes[f"{route}.up.control.ack"] = (tenant_id, charger_id)

    async def publish_pending(self, exchange: AbstractExchange) -> None:
        """Publish eligible outbox rows, leaving returned or unconfirmed rows pending."""

        for tenant_id, routes in self._command_routes.items():
            try:
                async with (
                    asyncio.timeout(_IO_TIMEOUT_SECONDS),
                    self._fleet.service_transaction(tenant_id) as tx,
                ):
                    commands = await SessionStore(tx).pending_commands()
            except (OperationalError, TimeoutError) as error:
                self._logger.warning(
                    "control_outbox_read_failed",
                    tenant_id=str(tenant_id),
                    error=type(error).__name__,
                )
                continue

            for command in commands:
                route = routes.get(command.charger_id)
                if command.tenant_id != tenant_id or route is None:
                    continue
                remaining = command.expires_at - datetime.now(UTC)
                if remaining < timedelta(milliseconds=1):
                    continue
                try:
                    confirmed = await exchange.publish(
                        Message(
                            command.model_dump_json().encode(),
                            content_type="application/json",
                            delivery_mode=DeliveryMode.PERSISTENT,
                            expiration=remaining,
                            message_id=str(command.id),
                        ),
                        routing_key=route,
                        mandatory=True,
                        timeout=_IO_TIMEOUT_SECONDS,
                    )
                except DeliveryError as error:
                    self._logger.debug(
                        "control_publish_not_routed_or_confirmed",
                        command_id=str(command.id),
                        error=type(error).__name__,
                    )
                    continue
                if not isinstance(confirmed, spec.Basic.Ack):
                    continue
                try:
                    async with (
                        asyncio.timeout(_IO_TIMEOUT_SECONDS),
                        self._fleet.service_transaction(tenant_id) as tx,
                    ):
                        await SessionStore(tx).mark_published(command.id)
                except (OperationalError, TimeoutError) as error:
                    self._logger.warning(
                        "control_publish_record_failed",
                        command_id=str(command.id),
                        error=type(error).__name__,
                    )
                    break

    async def handle_ack(self, message: AbstractIncomingMessage) -> None:
        """Settle only after the store transaction has committed."""

        # RabbitMQ must enforce exact per-device MQTT topic permissions on amq.topic.
        identity = self._ack_routes.get(message.routing_key or "")
        if message.exchange != _TOPIC_EXCHANGE or identity is None or len(message.body) > 1_024:
            await message.reject(requeue=False)
            return
        try:
            payload = json.loads(message.body.decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("command ACK must be an object")
            text = payload.get("command_id")
            if not isinstance(text, str) or str(command_id := UUID(text)) != text:
                raise ValueError("command_id must be a canonical UUID")
            payload["command_id"] = command_id
            ack = CommandAck.model_validate(payload, strict=True)
        except (ValueError, RecursionError):
            await message.reject(requeue=False)
            return

        tenant_id, charger_id = identity
        for delay in (0.25, 0.5, 1.0, None):
            try:
                async with (
                    asyncio.timeout(_IO_TIMEOUT_SECONDS),
                    self._fleet.service_transaction(tenant_id) as tx,
                ):
                    accepted = await SessionStore(tx).acknowledge(charger_id, ack)
            except (OperationalError, TimeoutError) as error:
                if delay is None:
                    self._logger.warning(
                        "control_ack_requeued",
                        command_id=str(command_id),
                        error=type(error).__name__,
                    )
                    await message.reject(requeue=True)
                    return
                await asyncio.sleep(delay)
            else:
                if accepted:
                    await message.ack()
                else:
                    await message.reject(requeue=False)
                return

    async def _dispatch(self, exchange: AbstractExchange) -> None:
        while True:
            await self.publish_pending(exchange)
            await asyncio.sleep(1)

    async def _consume(self, deliveries: asyncio.Queue[AbstractIncomingMessage]) -> None:
        while True:
            await self.handle_ack(await deliveries.get())

    async def run(self, amqp_url: str) -> None:
        """Reconnect on broker failures and let closure requeue unsettled deliveries."""

        delay = 1.0
        while True:
            try:
                connection = await aio_pika.connect(amqp_url, timeout=_IO_TIMEOUT_SECONDS)
                async with connection:
                    async with asyncio.timeout(_IO_TIMEOUT_SECONDS):
                        channel = await connection.channel(
                            publisher_confirms=True, on_return_raises=True
                        )
                        await channel.set_qos(prefetch_count=1)
                        exchange = await channel.get_exchange(_TOPIC_EXCHANGE, ensure=False)
                        queue = await channel.declare_queue(
                            CONTROL_QUEUE, durable=True, arguments={"x-queue-type": "classic"}
                        )
                        await queue.bind(exchange, CONTROL_BINDING)
                        deliveries: asyncio.Queue[AbstractIncomingMessage] = asyncio.Queue()
                        await queue.consume(deliveries.put, no_ack=False)
                    delay = 1.0
                    async with asyncio.TaskGroup() as tasks:
                        dispatch = tasks.create_task(self._dispatch(exchange))
                        consume = tasks.create_task(self._consume(deliveries))
                        try:
                            await asyncio.shield(channel.closed())
                        finally:
                            dispatch.cancel()
                            consume.cancel()
            except* (AMQPException, ChannelInvalidStateError, OSError) as errors:
                self._logger.warning(
                    "control_broker_unavailable", error=type(errors.exceptions[0]).__name__
                )
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30.0)


async def run_control_worker(settings: Settings, stopped: asyncio.Event) -> None:
    """Run the opt-in control role with the database serving login."""

    dsn = settings.database_url
    if dsn is None:
        raise ValueError("the control worker requires HERBIE_DATABASE_URL")
    worker = ControlWorker(PostgresFleet(dsn.get_secret_value()), settings.registered_devices)
    async with asyncio.TaskGroup() as tasks:
        running = tasks.create_task(worker.run(settings.amqp_url))
        await stopped.wait()
        running.cancel()
