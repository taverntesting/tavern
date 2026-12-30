import operator
import re
from collections.abc import Sized
from typing import Any

from tavern._core import exceptions
from tavern._core.dict_util import _bools_match


def test_type(val, mytype) -> bool:
    """Check value fits one of the types, if so return true, else false"""
    typelist = TYPES.get(str(mytype).lower())
    if typelist is None:
        raise TypeError(
            f"Type {str(mytype).lower()} is not a valid type to test against!"
        )
    # bool is a subclass of int in Python, but true is not a number in a response
    if isinstance(val, bool) and bool not in typelist:
        return False
    return isinstance(val, tuple(typelist))


def equal(x, y) -> bool:
    """Whether two values are equal, where True is not 1 and False is not 0"""
    return x == y and _bools_match(y, x)


def contains(container, item) -> bool:
    """Whether item is in container, where [True] does not contain 1"""
    if isinstance(container, list):
        return any(equal(element, item) for element in container)
    return operator.contains(container, item)


COMPARATORS = {
    "count_eq": lambda x, y: safe_length(x) == y,
    "lt": operator.lt,
    "less_than": operator.lt,
    "eq": equal,
    "equals": equal,
    "str_eq": lambda x, y: operator.eq(str(x), str(y)),
    "ne": lambda x, y: not equal(x, y),
    "not_equals": lambda x, y: not equal(x, y),
    "gt": operator.gt,
    "greater_than": operator.gt,
    "contains": lambda x, y: x and contains(x, y),  # is y in x
    "contained_by": lambda x, y: y and contains(y, x),  # is x in y
    "regex": lambda x, y: regex_compare(str(x), str(y)),
    "type": test_type,
}
TYPES: dict[str, list[Any]] = {
    "none": [type(None)],
    "number": [int, float],
    "int": [int],
    "float": [float],
    "bool": [bool],
    "str": [str],
    "list": [list],
    "dict": [dict],
}


def regex_compare(_input, regex) -> bool:
    return bool(re.search(regex, _input))


def safe_length(var: Sized) -> int:
    """Exception-safe length check, returns -1 if no length on type or error"""
    try:
        return len(var)
    except TypeError:
        return -1


def validate_comparison(each_comparison: dict[Any, Any]):
    if extra := set(each_comparison.keys()) - {"jmespath", "operator", "expected"}:
        raise exceptions.BadSchemaError(
            f"Invalid keys given to JMES validation function (got extra keys: {extra})"
        )

    jmespath, _operator, expected = (
        each_comparison["jmespath"],
        each_comparison["operator"],
        each_comparison["expected"],
    )

    try:
        COMPARATORS[_operator]
    except KeyError as e:
        raise exceptions.BadSchemaError("Invalid comparator given") from e

    return jmespath, _operator, expected


def actual_validation(
    _operator: str, _actual, expected, _expression, expression
) -> None:
    if not COMPARATORS[_operator](_actual, expected):
        raise exceptions.JMESError(f"Validation '{expression}' ({_expression}) failed!")
