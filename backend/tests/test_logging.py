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
