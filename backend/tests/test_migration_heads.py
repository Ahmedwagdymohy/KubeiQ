"""Each branch chains its migrations on the last one, so `upgrade head` has one target."""

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

BACKEND = Path(__file__).resolve().parents[1]


def test_migrations_have_a_single_head() -> None:
    config = Config(str(BACKEND / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND / "src/kubeiq/db/migrations"))
    assert len(ScriptDirectory.from_config(config).get_heads()) == 1
