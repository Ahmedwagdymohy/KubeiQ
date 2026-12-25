"""The activity log outside KubeiQ: export, retention and the live stream (ADR 0033)."""

from kubeiq.core.extensions import Extensions
from kubeiq_ee.audit.api import build_router
from kubeiq_ee.audit.retention import cleaner
from kubeiq_ee.audit.stream import Stream


def register(extensions: Extensions, stream: Stream | None = None) -> None:
    """``stream`` is an argument so tests can pass one with a receiver of their own."""
    stream = stream or Stream()
    cleaning = cleaner()
    extensions.routers.append(build_router(stream, cleaning))
    extensions.tasks += [stream.run, cleaning.run]
