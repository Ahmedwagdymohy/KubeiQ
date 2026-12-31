"""What must stay out of the server log."""

import subprocess
import sys

PROGRAM = """
import asyncio
from kubeiq.core.logging import setup_logging
setup_logging("DEBUG" if {debug} else "INFO")
from kubeiq.agent import prices
prices.litellm()
asyncio.run(prices.litellm().acompletion(
    model="openai/any", api_key="sk-the-key-0042", mock_response="the-answer",
    messages=[{{"role": "user", "content": "the-question"}}],
))
"""


def test_prompts_and_answers_are_not_logged() -> None:
    """In a process of its own: the library sets its logging up once, when it is imported."""
    for debug in (False, True):
        done = subprocess.run(  # noqa: S603 - our own program
            [sys.executable, "-c", PROGRAM.format(debug=debug)],
            capture_output=True,
            text=True,
            check=True,
        )
        for secret in ("the-question", "the-answer", "0042"):
            assert secret not in done.stdout + done.stderr


def test_one_time_codes_in_an_address_are_not_logged() -> None:
    """The access log repeats the address that was asked for, and the log outlives the code."""
    import logging

    from loguru import logger

    from kubeiq.core.logging import setup_logging

    setup_logging("INFO")
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(str(message)), level="INFO")
    try:
        access = logging.getLogger("uvicorn.access")
        access.info(
            '1.2.3.4 - "GET /api/v1/agent/install.yaml?code=kqi_SECRET&url=https://x HTTP/1.1" 200'
        )
        access.info(
            '1.2.3.4 - "GET /api/v1/auth/google/callback?code=4/SECRET&state=s HTTP/1.1" 302'
        )
        access.info('1.2.3.4 - "GET /api/v1/clusters?all=true HTTP/1.1" 200')
    finally:
        logger.remove(sink)
    text = "".join(lines)
    assert "SECRET" not in text and "install.yaml?..." in text
    assert "/api/v1/clusters?all=true" in text  # other addresses stay whole
