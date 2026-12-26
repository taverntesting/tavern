import dataclasses

import pytest
import starlark

from tavern._core import exceptions
from tavern._core.starlark.types import to_starlark


@dataclasses.dataclass
class _Point:
    x: int


def test_dataclass_instance_is_converted_to_dict():
    assert to_starlark(_Point(x=1)) == {"x": 1}


def test_nested_dict_keys_are_converted_to_strings():
    assert to_starlark({"a": [{1: {None: "x"}}]}) == {"a": [{"1": {"None": "x"}}]}


def test_keys_which_convert_to_the_same_string_are_an_error():
    with pytest.raises(exceptions.StarlarkConversionError, match="'1'"):
        to_starlark({"codes": {1: "one", "1": "string-one"}})


def test_dataclass_class_is_opaque():
    assert isinstance(to_starlark(_Point), starlark.OpaquePythonObject)
