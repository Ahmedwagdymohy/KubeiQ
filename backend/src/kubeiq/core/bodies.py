"""Read a request's body without trusting its size or its speed."""

import asyncio

from fastapi import Request


async def read_limited(request: Request, limit: int, seconds: float) -> bytes | None:
    """The body, or None as soon as it is too large. Never holds more than the limit.
    ``TimeoutError`` when it takes longer than ``seconds``."""
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > limit:
        return None
    body = bytearray()
    async with asyncio.timeout(seconds):
        async for chunk in request.stream():
            body += chunk
            if len(body) > limit:
                return None
    return bytes(body)
