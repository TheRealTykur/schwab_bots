import shutil
import sys
import types
from pathlib import Path

import pytest

# The real bots/<bot>/config.py files hold per-machine settings and are
# gitignored, so a fresh clone only has config.py.example. Create any missing
# config.py from its template so the suite runs anywhere. An existing config.py
# is never touched.
_ROOT = Path(__file__).resolve().parent.parent
for _bot in ("dca", "balance"):
    _real = _ROOT / "bots" / _bot / "config.py"
    _example = _real.with_name("config.py.example")
    if not _real.exists() and _example.exists():
        shutil.copyfile(_example, _real)


# Unit tests never contact Schwab. If schwab-py is not installed in the
# environment running the unit tests, provide the minimal import surface
# required by the bot modules. In a normal project environment the real
# schwab-py package is used instead.
try:
    import schwab  # noqa: F401
except ImportError:
    schwab = types.ModuleType("schwab")
    schwab_auth = types.ModuleType("schwab.auth")
    schwab_orders = types.ModuleType("schwab.orders")
    schwab_equities = types.ModuleType("schwab.orders.equities")

    schwab_auth.easy_client = lambda **kwargs: None
    schwab_auth.client_from_token_file = lambda **kwargs: None
    schwab_auth.client_from_login_flow = lambda **kwargs: None
    schwab_auth.client_from_manual_flow = lambda **kwargs: None
    schwab_equities.equity_buy_market = lambda symbol, quantity: None

    sys.modules["schwab"] = schwab
    sys.modules["schwab.auth"] = schwab_auth
    sys.modules["schwab.orders"] = schwab_orders
    sys.modules["schwab.orders.equities"] = schwab_equities


class FakeResponse:
    def __init__(self, data=None, status_code=200):
        self._data = data
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._data


@pytest.fixture(autouse=True)
def _no_container_login_flag(monkeypatch):
    # The container image sets SCHWAB_NO_LOGIN; unit tests must not inherit it.
    monkeypatch.delenv("SCHWAB_NO_LOGIN", raising=False)


@pytest.fixture
def fake_response():
    return FakeResponse
