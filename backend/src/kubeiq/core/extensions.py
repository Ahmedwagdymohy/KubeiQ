"""The extension point for code that ships next to the core, such as the commercial ``ee/``.

Core never imports ``ee/``. At startup it looks for one optional package, by name, and calls its
``register(extensions)``. The package adds what it brings through ``Extensions``; when it is not
there, nothing is registered and KubeiQ is the free core (ADR 0020).

The package is found in ``ee/src`` beside the ``backend`` folder. That holds for a source checkout
and for the image, where the backend is in ``/app`` and ``ee`` is in ``/ee``.
"""

import sys
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from importlib import import_module
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from loguru import logger

from kubeiq.auth.plan import PlanSource
from kubeiq.auth.providers import SignInSource

PACKAGE = "kubeiq_ee"
EE_SOURCE = Path(__file__).resolve().parents[4] / "ee" / "src"


@dataclass
class Extensions:
    """Everything an extension may add. Grows one field at a time, when a feature needs it."""

    # Raises limits and turns features on (auth/plan.py).
    plan_source: PlanSource | None = None
    # Mounted under /api/v1 for signed-in users. Routes check access themselves, like in core.
    routers: list[APIRouter] = field(default_factory=list)
    # Mounted under /api/v1 for everyone, signed in or not. Only for what a browser needs before
    # there is a session, such as the answer of an identity provider.
    public_routers: list[APIRouter] = field(default_factory=list)
    # More ways to sign in (auth/providers.py).
    sign_in: SignInSource | None = None
    # Run beside the app: started once the database is ready. When the app stops they are cancelled
    # and get a few seconds to finish what they are in the middle of.
    tasks: list[Callable[[], Coroutine[Any, Any, None]]] = field(default_factory=list)


def load_extensions() -> Extensions:
    extensions = Extensions()
    if EE_SOURCE.is_dir() and str(EE_SOURCE) not in sys.path:
        sys.path.append(str(EE_SOURCE))
    try:
        package = import_module(PACKAGE)
    except ModuleNotFoundError as exc:
        if exc.name != PACKAGE:  # it is there but broken: say so instead of running without it
            raise
        return extensions
    package.register(extensions)
    logger.debug("Loaded the extensions in {}", EE_SOURCE.parent)
    return extensions
