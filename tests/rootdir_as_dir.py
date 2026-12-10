"""Pytest plugin (loaded from pytest.ini). The repo root is the plugin package (it has __init__.py with relative imports).

Collect it as a plain directory so pytest does not import __init__.py on its own;
tests/test_plugin.py loads the package under a proper name instead.
"""

from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]


def pytest_collect_directory(path, parent):
    if Path(path).resolve() == _ROOT:
        return pytest.Dir.from_parent(parent, path=Path(path))
    return None
