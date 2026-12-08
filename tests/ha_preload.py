"""Make the 2026.10 test harness load against Home Assistant 2026.11.

* Home Assistant 2026.11 replaces httpx with httpx2 on import and refuses to
  start when httpx was imported first, which the harness does.
* A logger test helper moved to a submodule in 2026.11.
"""

import homeassistant  # noqa: F401
from homeassistant.components import logger as _logger
from homeassistant.components.logger import helpers as _logger_helpers

if not hasattr(_logger, "_clear_logger_overwrites"):
    _logger._clear_logger_overwrites = _logger_helpers._clear_logger_overwrites
