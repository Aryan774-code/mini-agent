"""Shared test configuration.

The property-based tests use the ``ci`` profile unless ``HYPOTHESIS_PROFILE``
names another one. It is derandomised, so a run on one machine tries the same
examples as a run on any other and a failure can be reproduced. Use
``HYPOTHESIS_PROFILE=explore`` to hunt for new failures with random examples.
"""

from __future__ import annotations

import os

import pytest
from hypothesis import HealthCheck, settings

settings.register_profile(
    "ci",
    derandomize=True,
    deadline=None,
    max_examples=200,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.register_profile(
    "explore",
    deadline=None,
    max_examples=2000,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))


@pytest.fixture(autouse=True)
def _no_anthropic_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hide the developer's own key, address and model from every test.

    A test that wants one sets it itself. Nothing here may reach a real
    service, and a test must not pass or fail because of the machine it runs on.
    """
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "MINI_AGENT_MODEL"):
        monkeypatch.delenv(name, raising=False)
