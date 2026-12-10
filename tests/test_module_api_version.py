"""The module installer gates on the module contract version, not the product version."""
from backend import module_registry as mr


def test_module_api_version_is_read_from_pyproject():
    assert mr.MODULE_API_VERSION == "0.6.0"
    assert mr.APP_VERSION != mr.MODULE_API_VERSION


def test_is_compatible_uses_the_module_contract_version():
    assert mr.is_compatible("0.6.0")
    assert not mr.is_compatible("0.7.0")
