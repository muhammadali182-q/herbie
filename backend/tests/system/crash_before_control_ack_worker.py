"""Run the real control worker and die at its broker ACK boundary."""

import os
from unittest.mock import patch

from aio_pika import IncomingMessage

from herbie.worker import run


async def _crash(_message: IncomingMessage, multiple: bool = False) -> None:
    os._exit(23)


if __name__ == "__main__":
    with patch.object(IncomingMessage, "ack", _crash):
        run()
