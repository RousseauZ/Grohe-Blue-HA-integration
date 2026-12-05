"""Test bench for the cloud client.

The client imports nothing from Home Assistant, so these tests run on a plain Python with pytest, aiohttp
and cryptography. Under Home Assistant's test package they run in its event loop like the others.

The package is imported as top-level ``grohe_cloud``, never through ``custom_components``: that package's
``__init__`` imports Home Assistant, which these tests must not need.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve().parent
_PACKAGE = _HERE.parents[1] / "custom_components" / "grohe_blue" / "cloud"
if "grohe_cloud" not in sys.modules:
    _spec = importlib.util.spec_from_file_location(
        "grohe_cloud", _PACKAGE / "__init__.py", submodule_search_locations=[str(_PACKAGE)]
    )
    assert _spec is not None and _spec.loader is not None
    _module = importlib.util.module_from_spec(_spec)
    sys.modules["grohe_cloud"] = _module
    _spec.loader.exec_module(_module)
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))  # for fake_cloud, whatever the import mode


@pytest.fixture(autouse=True)
def _sockets(request: pytest.FixtureRequest) -> None:
    """Allow the local sockets that the stand-in needs; Home Assistant's test package blocks them by default."""
    try:
        request.getfixturevalue("socket_enabled")
    except pytest.FixtureLookupError:
        pass  # a plain pytest blocks nothing


try:
    import pytest_asyncio  # noqa: F401
except ImportError:
    # On a plain Python with only pytest, the async tests run here, each on a loop of its own.
    import asyncio
    import inspect

    @pytest.hookimpl(tryfirst=True)
    def pytest_pyfunc_call(pyfuncitem: pytest.Function) -> bool | None:
        """Run a coroutine test to its end, with a time limit."""
        if not inspect.iscoroutinefunction(pyfuncitem.obj):
            return None
        arguments = {name: pyfuncitem.funcargs[name] for name in pyfuncitem._fixtureinfo.argnames}
        asyncio.run(asyncio.wait_for(pyfuncitem.obj(**arguments), 30))
        return True
