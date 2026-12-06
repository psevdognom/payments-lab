import asyncio
import logging

from aio_pika import connect_robust
from aio_pika.abc import AbstractRobustConnection
from django.conf import settings

from infrastructure.observability import log_event

log = logging.getLogger(__name__)


def _log_reconnect(_connection: AbstractRobustConnection) -> None:
    log_event(log, logging.INFO, "rabbitmq_reconnected", "RabbitMQ reconnected")


class _RabbitClient:
    """Share a RabbitMQ connection among callers on one event loop."""

    def __init__(self) -> None:
        self._connection: AbstractRobustConnection | None = None
        self._lock = asyncio.Lock()

    async def connect(self) -> AbstractRobustConnection:
        async with self._lock:
            if self._connection is None or self._connection.is_closed:
                try:
                    connection = await connect_robust(settings.CELERY_BROKER_URL, timeout=5)
                except Exception as error:
                    log_event(log, logging.WARNING, "rabbitmq_connection_failed", "RabbitMQ connection failed",
                              error_type=type(error).__name__)
                    raise
                connection.reconnect_callbacks.add(_log_reconnect)
                self._connection = connection
                log_event(log, logging.INFO, "rabbitmq_connected", "RabbitMQ connected")
            return self._connection

    async def close(self) -> None:
        async with self._lock:
            if self._connection is not None:
                await self._connection.close()
                self._connection = None
                log_event(log, logging.INFO, "rabbitmq_closed", "RabbitMQ connection closed")


rabbit_client = _RabbitClient()


class RabbitConnection:
    """Context manager for a RabbitMQ connection."""

    def __init__(self, client: _RabbitClient):
        self._client = client

    async def __aenter__(self) -> AbstractRobustConnection:
        return await self._client.connect()

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        await self._client.close()


if __name__ == "__main__":
    async def main():
        print("Connecting to RabbitMQ...")
        async with RabbitConnection(rabbit_client) as connection:
            print("Connected to RabbitMQ:", connection)

    asyncio.run(main())
