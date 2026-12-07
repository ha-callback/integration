"""Fixtures.

pytest-homeassistant's `hass` fixture loads custom_components/ by default.
"""

import pytest


@pytest.fixture
def hass_config_dir(hass_tmp_config_dir: str) -> str:
    """Use a writable, per-test config directory (TTS writes its cache there)."""
    return hass_tmp_config_dir
