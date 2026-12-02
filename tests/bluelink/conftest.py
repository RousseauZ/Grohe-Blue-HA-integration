"""Test bench for the bluelink package.

The package is imported as top-level ``bluelink``, never through
``custom_components``: that package's ``__init__`` imports Home Assistant,
which these tests must not need.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_PACKAGE = _HERE.parents[1] / "custom_components" / "grohe_blue" / "bluelink"
if "bluelink" not in sys.modules:
    _spec = importlib.util.spec_from_file_location(
        "bluelink", _PACKAGE / "__init__.py", submodule_search_locations=[str(_PACKAGE)]
    )
    assert _spec is not None and _spec.loader is not None
    _module = importlib.util.module_from_spec(_spec)
    sys.modules["bluelink"] = _module
    _spec.loader.exec_module(_module)
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))  # for fake_tap, whatever the import mode

try:
    import pytest_asyncio  # noqa: F401
except ImportError:
    # On a plain Python with only pytest, the async tests run here, each on a loop of its own.
    import asyncio
    import inspect

    import pytest

    @pytest.hookimpl(tryfirst=True)
    def pytest_pyfunc_call(pyfuncitem: pytest.Function) -> bool | None:
        """Run a coroutine test to its end, with a time limit."""
        if not inspect.iscoroutinefunction(pyfuncitem.obj):
            return None
        arguments = {name: pyfuncitem.funcargs[name] for name in pyfuncitem._fixtureinfo.argnames}
        asyncio.run(asyncio.wait_for(pyfuncitem.obj(**arguments), 10))
        return True
