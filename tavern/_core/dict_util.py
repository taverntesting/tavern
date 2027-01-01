import functools
import logging
import os
import string
import typing
from collections.abc import Collection, Iterator, Mapping, Sequence
from typing import Any, Union

import box
import jmespath.exceptions
import jmespath.visitor
from box.box import Box

from tavern._core import exceptions
from tavern._core.loader import (
    ANYTHING,
    ForceIncludeToken,
    RegexSentinel,
    TypeConvertToken,
    TypeSentinel,
)

from .formatted_str import FormattedString
from .strict_util import StrictSetting, StrictSettingKinds, extract_strict_setting

logger: logging.Logger = logging.getLogger(__name__)


def _get_format_value(
    formatter: string.Formatter, to_format: str, field_name: str, box_vars: Box
) -> Any:
    """Get the value that a format placeholder refers to

    Args:
        formatter: Formatter to look up the field with
        to_format: Whole string that the placeholder is in, for error messages
        field_name: Name from the placeholder, eg 'a.b[0]'
        box_vars: Box object containing variables for formatting

    Raises:
        BadSchemaError: If the name of the variable has invalid syntax
        MissingFormatError: If the variable is not in box_vars

    Returns:
        Value of the variable
    """
    try:
        return formatter.get_field(field_name, [], box_vars)[0]
    except ValueError as e:
        raise exceptions.BadSchemaError(
            f"Format string '{to_format}' contains invalid syntax: {e}"
        ) from e
    except (KeyError, IndexError, AttributeError, TypeError) as e:
        logger.error(
            "Failed to resolve string '%s' with variables '%s'", to_format, box_vars
        )
        logger.error("Key(s) not found in format: %s", field_name)
        raise exceptions.MissingFormatError(
            field_name or f"Format variable has no name in '{to_format}'"
        ) from e


def _check_and_format_values(to_format: str, box_vars: Box) -> str:
    """Checks and formats a string with the given variables.

    Parses the input string to identify format placeholders and verifies that
    all required variables exist in the provided box_vars. Performs string
    formatting after validation, optionally ignoring missing format variables.

    Args:
        to_format: String with format placeholders to be formatted
        box_vars: Box object containing variables for formatting

    Raises:
        BadSchemaError: If the string has invalid syntax, or a value can not be
            formatted using the given format spec
        MissingFormatError: If a required format variable is not found in
            box_vars

    Returns:
        Formatted string with variables replaced by their values
    """
    formatter = string.Formatter()
    try:
        would_format = list(formatter.parse(to_format))
    except ValueError as e:
        raise exceptions.BadSchemaError(
            f"Format string '{to_format}' contains invalid syntax (unmatched '{{' or '}}')."
            " Escape literal braces as '{{{{' and '}}}}' if they are not format placeholders."
        ) from e

    for _, field_name, _, _ in would_format:
        if field_name is None:
            continue

        would_replace = _get_format_value(formatter, to_format, field_name, box_vars)
        if not isinstance(would_replace, str | int | float):
            logger.warning(
                "Formatting '%s' will result in it being coerced to a string (it is a %s)",
                field_name,
                type(would_replace),
            )

    try:
        return to_format.format_map(box_vars)
    except (ValueError, TypeError) as e:
        raise exceptions.BadSchemaError(f"Unable to format '{to_format}': {e}") from e


def _attempt_find_include(to_format: str, box_vars: box.Box) -> str | None:
    """Attempts to find and return a value to include based on a format string.

    This function parses the format string expecting exactly one format placeholder
    and retrieves the corresponding value from the box variables. It supports
    conversion specifiers and validates the format string against expected patterns.

    Args:
        to_format: String with format placeholders to be parsed
        box_vars: Box object containing variables to retrieve values from

    Raises:
        InvalidFormattedJsonError: If the format string doesn't meet the
            requirements for inclusion (e.g., has multiple format values)
        MissingFormatError: If the variable is not in box_vars

    Returns:
        The retrieved value after applying any conversion
    """
    formatter = string.Formatter()
    try:
        would_format = list(formatter.parse(to_format))
    except ValueError as e:
        raise exceptions.BadSchemaError(
            f"Format string '{to_format}' contains invalid syntax (unmatched '{{' or '}}')."
            " Escape literal braces as '{{{{' and '}}}}' if they are not format placeholders."
        ) from e

    yaml_tag = ForceIncludeToken.yaml_tag

    if len(would_format) != 1:
        raise exceptions.InvalidFormattedJsonError(
            f"When using {yaml_tag}, there can only be one exactly format value, but got {len(would_format)}"
        )

    (literal_text, field_name, format_spec, conversion) = would_format[0]

    if field_name is None:
        raise exceptions.InvalidFormattedJsonError(
            f"Invalid string used for {yaml_tag}"
        )

    if literal_text:
        raise exceptions.InvalidFormattedJsonError(
            f"Invalid format specifier '{to_format}' for {yaml_tag}"
        )

    if format_spec:
        logger.warning(
            "Conversion specifier '%s' will be ignored for %s", format_spec, to_format
        )

    would_replace = _get_format_value(formatter, to_format, field_name, box_vars)

    if conversion is None:
        return would_replace

    try:
        return formatter.convert_field(would_replace, conversion)
    except ValueError as e:
        raise exceptions.InvalidFormattedJsonError(
            f"Invalid conversion in '{to_format}' for {yaml_tag}: {e}"
        ) from e


def format_keys[T: (str, dict, list, tuple)](
    val: T,
    variables: Mapping | Box,
    *,
    no_double_format: bool = True,
    dangerously_ignore_string_format_errors: bool = False,
) -> T:
    """recursively format a dictionary with the given values

    Args:
        val: Input thing to format
        variables: Dictionary of keys to format it with
        no_double_format: Whether to use the 'inner formatted string' class to avoid double formatting
            This is required if passing something via pytest-xdist, such as markers:
            https://github.com/taverntesting/tavern/issues/431
        dangerously_ignore_string_format_errors: whether to ignore any string formatting errors. This will result
            in broken output, only use for debugging purposes.

    Raises:
        BadSchemaError: if a string could not be formatted, or a formatted value could
            not be converted to the type that was asked for
        MissingFormatError: if a format variable was not found in variables

    Returns:
        recursively formatted values
    """
    format_keys_ = functools.partial(
        format_keys,
        dangerously_ignore_string_format_errors=dangerously_ignore_string_format_errors,
    )

    if not isinstance(variables, Box):
        box_vars = Box(variables)
    else:
        box_vars = variables

    if isinstance(val, dict):
        return {key: format_keys_(val[key], box_vars) for key in val}  # ty: ignore[invalid-explicit-return]
    elif isinstance(val, tuple):
        return tuple(format_keys_(item, box_vars) for item in val)  # ty: ignore[invalid-explicit-return]
    elif isinstance(val, list):
        return [format_keys_(item, box_vars) for item in val]  # ty: ignore[invalid-explicit-return]
    elif isinstance(val, FormattedString):
        logger.debug("Already formatted %s, not double-formatting", val)
    elif isinstance(val, str):
        formatted = val
        try:
            formatted = _check_and_format_values(val, box_vars)
        except exceptions.MissingFormatError:
            if not dangerously_ignore_string_format_errors:
                raise

        if no_double_format:
            formatted = FormattedString(formatted)

        return formatted  # ty: ignore[invalid-explicit-return]
    elif isinstance(val, TypeConvertToken):
        logger.debug("Got type convert token '%s'", val)
        if isinstance(val, ForceIncludeToken):
            return _attempt_find_include(val.value, box_vars)
        elif isinstance(val.constructor, tuple):
            raise exceptions.BadSchemaError(
                f"Can not use {val.yaml_tag} for formatting as it has multiple possible constructors"
            )
        else:
            value = format_keys_(val.value, box_vars)
            try:
                return val.constructor(value)
            except (ValueError, TypeError) as e:
                raise exceptions.BadSchemaError(
                    f"Unable to convert '{value}' with {val.yaml_tag}: {e}"
                ) from e
    else:
        logger.debug("Not formatting something of type '%s'", type(val))

    return val


def recurse_access_key(data: Union[list, Mapping], query: str) -> Any:
    """
    Search for something in the given data using the given query.

    Example:

        >>> recurse_access_key({"a": "b"}, "a")
        'b'
        >>> recurse_access_key({"a": {"b": ["c", "d"]}}, "a.b[0]")
        'c'

    Args:
        data: Data to search in
        query: Query to run

    Raises:
        JMESError: if there was an error parsing the query

    Returns:
        Whatever was found by the search
    """

    try:
        from_jmespath = jmespath.search(query, data)
    except jmespath.exceptions.ParseError as e:
        raise exceptions.JMESError("Invalid JMES query") from e

    return from_jmespath


class _MissingKeyInterpreter(jmespath.visitor.TreeInterpreter):
    """Records whether the last lookup failed, as jmespath returns None for missing and null"""

    missing = False

    def visit_field(self, node: Any, value: Any) -> Any:
        self.missing = not (isinstance(value, Mapping) and node["value"] in value)
        return super().visit_field(node, value)

    def visit_index(self, node: Any, value: Any) -> Any:
        size = len(value) if isinstance(value, list) else 0
        self.missing = node["value"] not in range(-size, size)
        return super().visit_index(node, value)


def access_existing_key(data: Union[list, Mapping], query: str) -> Any:
    """
    Like recurse_access_key, but it is an error if there is nothing to find.

    Example:

        >>> access_existing_key({"a": {"b": None}}, "a.b") is None
        True
        >>> access_existing_key({"a": {"b": None}}, "a.c")
        Traceback (most recent call last):
        ...
        tavern._core.exceptions.KeySearchNotFoundError: Nothing found for 'a.c'

    Args:
        data: Data to search in
        query: Query to run

    Raises:
        JMESError: if there was an error parsing the query
        KeySearchNotFoundError: if nothing was found

    Returns:
        Whatever was found by the search
    """
    result = recurse_access_key(data, query)

    if result is None:
        interpreter = _MissingKeyInterpreter()
        interpreter.visit(jmespath.compile(query).parsed, data)
        if interpreter.missing:
            raise exceptions.KeySearchNotFoundError(f"Nothing found for '{query}'")

    return result


def deep_dict_merge(initial_dct: dict, merge_dct: Mapping) -> dict:
    """Recursive dict merge. Instead of updating only top-level keys,
    dict_merge recurses down into dicts nested to an arbitrary depth
    and returns the merged dict. Keys values present in merge_dct take
    precedence over values in initial_dct.

    Params:
        initial_dct: dict onto which the merge is executed
        merge_dct: dct merged into dct

    Returns:
        recursively merged dict
    """
    initial_box = Box(initial_dct)
    initial_box.merge_update(merge_dct)
    return initial_box.to_dict()


_CanCheck = Sequence | Mapping | set | Collection


def check_expected_keys(expected: _CanCheck, actual: _CanCheck) -> None:
    """Check that a set of expected keys is a superset of the actual keys

    Args:
        expected: keys we expect
        actual: keys we have got from the input

    Raises:
        UnexpectedKeysError: If not actual <= expected
    """
    expected = set(expected)
    keyset = set(actual)

    if not keyset <= expected:
        unexpected = keyset - expected

        logger.debug("Valid keys = %s, actual keys = %s", expected, keyset)

        msg = f"Unexpected keys {unexpected}"
        logger.error(msg)
        raise exceptions.UnexpectedKeysError(msg)


def yield_keyvals(block: Union[list, dict]) -> Iterator[tuple[list, str, str]]:
    """Return indexes, keys and expected values for matching recursive keys

    Given a list or dict, return a 3-tuple of the 'split' key (key split on
    dots), the original key, and the expected value. If the input is a list, it
    is enumerated so the 'keys' are just [0, 1, 2, ...]

    Example:

        Matching a dictionary with a couple of keys:

        >>> gen = yield_keyvals({"a": {"b": "c"}})
        >>> next(gen)
        (['a'], 'a', {'b': 'c'})

        Matching nested key access:

        >>> gen = yield_keyvals({"a.b.c": "d"})
        >>> next(gen)
        (['a', 'b', 'c'], 'a.b.c', 'd')

        Matching a list of items:

        >>> gen = yield_keyvals(["a", "b", "c"])
        >>> next(gen)
        (['0'], '0', 'a')
        >>> next(gen)
        (['1'], '1', 'b')
        >>> next(gen)
        (['2'], '2', 'c')

    Args:
        block: input matches

    Yields:
        iterable of (key split on dots, key, expected value)
    """
    if isinstance(block, dict):
        for joined_key, expected_val in block.items():
            split_key = joined_key.split(".")
            yield split_key, joined_key, expected_val
    else:
        for idx, val in enumerate(block):
            sidx = str(idx)
            yield [sidx], sidx, val


Checked = typing.TypeVar("Checked", dict, Collection, str)


def _bools_match(expected_val: Any, actual_val: Any) -> bool:
    """Check that two values which compare equal also have bools in the same places

    Python treats False == 0 and True == 1, but they are different values in a response

    Example:

        >>> _bools_match({"a": [1]}, {"a": [1.0]})
        True
        >>> _bools_match({"a": [1]}, {"a": [True]})
        False
    """
    if isinstance(expected_val, dict):
        return all(_bools_match(v, actual_val[k]) for k, v in expected_val.items())
    if isinstance(expected_val, (list, tuple)):
        return all(map(_bools_match, expected_val, actual_val))
    if isinstance(expected_val, bool) or isinstance(actual_val, bool):
        return expected_val is actual_val
    return True


def check_keys_match_recursive[Checked: (dict, Collection, str)](
    expected_val: Checked,
    actual_val: Checked,
    keys: list[Union[str, int]],
    strict: StrictSettingKinds = True,
) -> None:
    """Utility to recursively check response values

    expected and actual both have to be of the same type or it will raise an
    error.

    Example:

        >>> check_keys_match_recursive({"a": {"b": "c"}}, {"a": {"b": "c"}}, []) is None
        True
        >>> check_keys_match_recursive(
        ...     {"a": {"b": "c"}}, {"a": {"b": "d"}}, []
        ... )  # doctest: +IGNORE_EXCEPTION_DETAIL
        Traceback (most recent call last):
          File "/home/michael/code/tavern/tavern/tavern/_core.util/dict_util.py", line 223, in check_keys_match_recursive
        tavern._core.exceptions.KeyMismatchError: Key mismatch: (expected["a"]["b"] = 'c', actual["a"]["b"] = 'd')

    Todo:
        This could be turned into a single-dispatch function for cleaner
        code and to remove a load of the isinstance checks

    Args:
        expected_val: expected value
        actual_val: actual value
        keys: any keys which have been recursively parsed to get to this
            point. Used for debug output.
        strict: Whether 'strict' key checking should be done. If this is
            False, a mismatch in dictionary keys between the expected and the
            actual values will not raise an error (but a mismatch in value will
            raise an error)

    Raises:
        KeyMismatchError: expected_val and actual_val did not match
    """

    def full_err():
        """Get error in the format:

        a["b"]["c"] = 4, b["b"]["c"] = {'key': 'value'}
        """

        def _format_err(which):
            return "{}{}".format(which, "".join(f'["{key}"]' for key in keys))

        e_formatted = _format_err("expected")
        a_formatted = _format_err("actual")
        return f"{e_formatted} = '{expected_val}' (type = {type(expected_val)}), {a_formatted} = '{actual_val}' (type = {type(actual_val)})"

    actual_type = type(actual_val)

    if expected_val is ANYTHING:
        # Match anything. We could just early exit here but having the debug
        # logging below is useful
        expected_matches = True
    elif isinstance(expected_val, TypeSentinel):
        # If the 'expected' type is actually just a sentinel for another type,
        # then it should match
        if isinstance(expected_val.allowed_types, tuple):
            expected_matches = actual_type in expected_val.allowed_types
        else:
            expected_matches = actual_type == expected_val.allowed_types
    else:
        # Normal matching
        expected_matches = (
            # If they are the same type
            isinstance(expected_val, actual_type)
            or
            # Handles the case where, for example, the 'actual type' returned by
            # a custom backend returns an OrderedDict, which is a subclass of
            # dict but will raise a confusing error if the contents are
            # different
            issubclass(actual_type, type(expected_val))
        )

    strict_bool, strict_setting = extract_strict_setting(strict)

    try:
        assert actual_val == expected_val  # noqa
        assert _bools_match(expected_val, actual_val)  # noqa
    except AssertionError as e:
        # At this point, there is likely to be an error unless we're using any
        # of the type sentinels

        if expected_val is not ANYTHING:
            if not expected_matches:
                if isinstance(expected_val, RegexSentinel):
                    msg = f"Expected a string to match regex '{expected_val.compiled}' ({full_err()})"
                else:
                    msg = f"Type of returned data was different than expected ({full_err()})"

                raise exceptions.KeyMismatchError(msg) from e

        if isinstance(expected_val, dict):
            ekeys = set(expected_val.keys())
            akeys = set(actual_val.keys())

            if akeys != ekeys:
                extra_actual_keys = akeys - ekeys
                extra_expected_keys = ekeys - akeys

                msg = ""
                if extra_actual_keys:
                    msg += f" - Extra keys in response: {extra_actual_keys}"
                if extra_expected_keys:
                    msg += f" - Keys missing from response: {extra_expected_keys}"

                full_msg = f"Structure of returned data was different than expected {msg} ({full_err()})"

                # If there are more keys in 'expected' compared to 'actual',
                # this is still a hard error and we shouldn't continue
                if extra_expected_keys or strict_bool:
                    raise exceptions.KeyMismatchError(full_msg) from e
                else:
                    logger.debug(
                        "Mismatch in returned data, continuing due to strict=%s: %s",
                        strict_bool,
                        full_msg,
                        exc_info=True,
                    )

            # If strict is True, an error will be raised above. If not, recurse
            # through both sets of keys and just ignore missing ones
            to_recurse = akeys | ekeys

            for key in to_recurse:
                try:
                    check_keys_match_recursive(
                        expected_val[key],
                        actual_val[key],  # ty: ignore[not-subscriptable]
                        keys + [key],
                        strict,
                    )
                except KeyError:
                    logger.debug(
                        "Skipping comparing missing key '%s' due to strict=%s",
                        key,
                        strict_bool,
                    )
        elif isinstance(expected_val, list):
            if not strict_bool:
                missing = []

                if strict_setting == StrictSetting.LIST_ANY_ORDER:
                    # Each response item can only be used to satisfy one expected
                    # item. Build a compatibility matrix once so each
                    # expected/actual pair is only compared once, then use
                    # bipartite maximum matching to find the largest set of
                    # expected items satisfied by unique actual items. This
                    # keeps matching polynomial even when broad matchers (e.g.
                    # !anything) can consume many different response items.
                    n_expected = len(expected_val)
                    n_actual = len(actual_val)

                    def _is_compatible(e_val, a_val, e_idx) -> bool:
                        """Check if a single expected item matches a single
                        response item without consuming it."""
                        logger.debug(
                            "Got '%s' from response to check against '%s' from expected",
                            a_val,
                            e_val,
                        )
                        try:
                            check_keys_match_recursive(
                                e_val, a_val, keys + [e_idx], strict
                            )
                        except exceptions.KeyMismatchError:
                            logger.debug(
                                "%s did not match response value %s",
                                e_val,
                                a_val,
                            )
                            return False
                        return True

                    compatible = [
                        [_is_compatible(e_val, a_val, i) for a_val in actual_val]
                        for i, e_val in enumerate(expected_val)
                    ]

                    # match_to_actual[j] = index of the expected item assigned
                    # to actual item j (-1 = unassigned)
                    match_to_actual = [-1] * n_actual

                    def _augment(e_idx: int, seen: set[int]) -> bool:
                        """Find an augmenting path from expected item e_idx to a
                        free actual item, rematching along the way."""
                        for j in range(n_actual):
                            if not compatible[e_idx][j] or j in seen:
                                continue
                            seen.add(j)
                            if match_to_actual[j] == -1 or _augment(
                                match_to_actual[j], seen
                            ):
                                match_to_actual[j] = e_idx
                                return True
                        return False

                    for i in range(n_expected):
                        _augment(i, set())

                    matched_expected = {e for e in match_to_actual if e != -1}
                    for i, e_val in enumerate(expected_val):
                        if i in matched_expected:
                            logger.debug("'%s' present in response", e_val)
                        else:
                            logger.debug("Ran out of list response items to check")
                            missing.append(e_val)
                else:
                    actual_iter = iter(actual_val)

                    # Iterate over list items to see if any of them match _IN ORDER_
                    for i, e_val in enumerate(expected_val):
                        while 1:
                            try:
                                current_response_val = next(actual_iter)
                            except StopIteration:
                                # Still iterating checking for a value, but ran out of response values
                                logger.debug("Ran out of list response items to check")
                                missing.append(e_val)
                                break
                            else:
                                logger.debug(
                                    "Got '%s' from response to check against '%s' from expected",
                                    current_response_val,
                                    e_val,
                                )

                            # Found one - check if it matches
                            try:
                                check_keys_match_recursive(
                                    e_val, current_response_val, keys + [i], strict
                                )
                            except exceptions.KeyMismatchError:
                                # Doesn't match what we're looking for
                                logger.debug(
                                    "%s did not match next response value %s",
                                    e_val,
                                    current_response_val,
                                )
                            else:
                                logger.debug("'%s' present in response", e_val)
                                break

                if missing:
                    msg = f"List item(s) not present in response: {missing}"
                    raise exceptions.KeyMismatchError(msg) from e

                logger.debug("All expected list items present")
            else:
                if len(expected_val) != len(actual_val):
                    raise exceptions.KeyMismatchError(
                        f"Length of returned list was different than expected - expected {len(expected_val)} items from got {len(actual_val)} ({full_err()}"
                    ) from e

                for i, (e_val, a_val) in enumerate(zip(expected_val, actual_val)):
                    try:
                        check_keys_match_recursive(e_val, a_val, keys + [i], strict)
                    except exceptions.KeyMismatchError as sub_e:
                        # This should _ALWAYS_ raise an error (unless the reason it didn't match was the
                        # 'anything' sentinel), but it will be more obvious where the error came from
                        # (in python 3 at least) and will take ANYTHING into account
                        raise sub_e from e
        elif expected_val is ANYTHING:
            logger.debug("Actual value = '%s' - matches !anything", actual_val)
        elif isinstance(expected_val, TypeSentinel) and expected_matches:
            if isinstance(expected_val, RegexSentinel):
                if not expected_val.passes(actual_val):
                    raise exceptions.KeyMismatchError(
                        f"Regex mismatch: ({full_err()})"
                    ) from e

            logger.debug(
                "Actual value = '%s' - matches !any%s",
                actual_val,
                expected_val.allowed_types,
            )
        else:
            raise exceptions.KeyMismatchError(f"Key mismatch: ({full_err()})") from e


def get_tavern_box() -> box.Box:
    """Get the 'tavern' box"""
    return Box({"tavern": {"env_vars": dict(os.environ)}})
