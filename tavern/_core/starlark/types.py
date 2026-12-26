import dataclasses
import logging
from typing import Any

_STARLARK_PRIMITIVES = (str, int, float, bool, type(None))

logger = logging.getLogger(__name__)


def to_starlark(obj: Any) -> Any:
    """Recursively convert an arbitrary Python object to a Starlark-safe value.

    Primitives, dicts and lists are kept as-is (recursed), except that dict keys are
    converted to strings, the only type of key starlark accepts from Python.
    Everything else is wrapped in an ``OpaquePythonObject`` so it can be passed
    through Starlark without triggering JSON serialisation.
    """
    # Local import so that import_starlark() can report that the 'scriptable' extra is missing
    import starlark

    if isinstance(obj, _STARLARK_PRIMITIVES):
        return obj
    if isinstance(obj, starlark.OpaquePythonObject):
        return obj  # already wrapped
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return to_starlark(dataclasses.asdict(obj))
    if isinstance(obj, dict):
        return {str(k): to_starlark(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [to_starlark(item) for item in obj]
    return starlark.OpaquePythonObject(obj)


def from_starlark(obj: Any) -> Any:
    """Recursively convert a Starlark value back to a plain Python object.

    Primitives, dicts and lists are recursed into; anything else is returned
    as-is. Values wrapped in an ``OpaquePythonObject`` on the way in are already
    unwrapped by the time they arrive back here, so there is nothing to undo.
    """
    if isinstance(obj, _STARLARK_PRIMITIVES):
        return obj
    if isinstance(obj, dict):
        return {k: from_starlark(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [from_starlark(item) for item in obj]
    return obj
