from unittest.mock import Mock, patch

import pytest

from tavern._core import exceptions
from tavern._core.plugins import _PluginCache, get_request_type


@pytest.mark.parametrize("found", ([], ["one", "two"]))
def test_needs_exactly_one_plugin(includes, found):
    extensions = []
    for name in found:
        extension = Mock()
        extension.name = name
        extensions.append(extension)

    with patch(
        "tavern._core.plugins.stevedore.EnabledExtensionManager",
        return_value=Mock(extensions=extensions),
    ):
        with pytest.raises(exceptions.PluginLoadError, match="exactly one plugin"):
            _PluginCache()(includes)


def test_unknown_backend_name(includes):
    includes.tavern_internal.backends["http"] = "not-a-plugin"

    with pytest.raises(exceptions.PluginLoadError, match="not-a-plugin"):
        _PluginCache()(includes)


def test_duplicate_request_types_are_named(includes):
    stage = {"name": "a", "request": {}, "mqtt_publish": {}}

    with pytest.raises(exceptions.DuplicateKeysError) as excinfo:
        get_request_type(stage, includes, {})

    assert "mqtt_publish" in str(excinfo.value)
    assert "grpc_request" not in str(excinfo.value)
