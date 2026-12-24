from __future__ import annotations

import math
import sys

import pytest

from persista.utils.lazy import LazyModule, lazy_import

################################
#     Tests for LazyModule     #
################################


def test_lazy_module_attribute() -> None:
    assert LazyModule("math").floor is math.floor


def test_lazy_module_does_not_import_on_creation() -> None:
    LazyModule("persista_missing_module")
    assert "persista_missing_module" not in sys.modules


def test_lazy_module_missing_module() -> None:
    module = LazyModule("persista_missing_module")
    with pytest.raises(ModuleNotFoundError, match=r"persista_missing_module"):
        _ = module.floor


def test_lazy_module_missing_attribute() -> None:
    module = LazyModule("math")
    with pytest.raises(AttributeError, match=r"missing"):
        _ = module.missing


def test_lazy_module_dir() -> None:
    assert dir(LazyModule("math")) == dir(math)


#################################
#     Tests for lazy_import     #
#################################


def test_lazy_import_type() -> None:
    assert isinstance(lazy_import("math"), LazyModule)


def test_lazy_import_name() -> None:
    assert lazy_import("os.path").__name__ == "os.path"
