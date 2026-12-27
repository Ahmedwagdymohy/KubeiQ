"""Runs before conftest and every test module: tests never touch the dev database or keys."""

import os
import tempfile

_scratch = tempfile.mkdtemp(prefix="kubeiq-tests-")
os.environ["KUBEIQ_DATABASE_URL"] = (
    os.environ.get("KUBEIQ_TEST_DATABASE_URL") or f"sqlite+aiosqlite:///{_scratch}/kubeiq.db"
)
os.environ["KUBEIQ_DATA_DIR"] = _scratch
# Set before any test imports the app, which reads its settings once.
os.environ["KUBEIQ_MASTER_KEY"] = "kiq-test-master-key"
os.environ["KUBEIQ_USAGE_SAMPLE_SECONDS"] = "0"  # no background sampling in tests
os.environ["KUBEIQ_ALERT_SECONDS"] = "0"  # no background alert checks in tests
os.environ["KUBEIQ_WATCH"] = "false"  # no background scans in tests
os.environ["KUBEIQ_SECURITY_SCHEDULE"] = "false"  # no scheduled scans in tests
os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"  # importing LiteLLM downloads nothing
if os.environ.get("KUBEIQ_TEST_DATABASE_URL"):
    # Tests run the app and their own checks on different event loops: no shared connections.
    os.environ["KUBEIQ_DATABASE_POOL"] = "false"
