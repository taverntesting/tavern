"""Find mistakes in Starlark scripts without running them."""

import dataclasses
import re
from typing import TYPE_CHECKING, Literal

from .builtins import get_dialect, get_globals
from .expressions import import_starlark

if TYPE_CHECKING:
    import starlark

ProblemKind = Literal["syntax-error", "undefined-name", "type-error"]

# Names bound before each key's script runs, as well as Starlark's own builtins. Keep in step with
# StarlarkPipelineRunner._setup_builtins and eval_expression.
_NAMES_IN_SCOPE: dict[str, set[str]] = {
    "control_flow": {"log"},
    "if": set(),
    "retry_until": {"response"},
    "fail_if": {"response"},
}

# Not string.Formatter, which does not give the position of a variable. A format spec can contain another
# variable, as in '{x:{width}}'.
_FORMAT_SYNTAX = re.compile(r"\{\{|\}\}|\{(?:[^{}\n]|\{[^{}\n]*\})+\}")

# The shortest format variable is '{x}', so its placeholder has at least three underscores. Text next to
# a variable, as in '{prefix}_id', becomes part of the same name.
_PLACEHOLDER_NAME = re.compile(r"\w*___\w*")

_FILENAME = "script"


@dataclasses.dataclass(frozen=True)
class ScriptProblem:
    """A mistake in a script.

    Lines and columns count characters from 1, and the end column is exclusive.
    """

    kind: ProblemKind
    line: int
    column: int
    end_line: int
    end_column: int
    message: str


def check_script(key: str, script: str) -> list[ScriptProblem]:
    """Find syntax errors, undefined names and type errors in a script without running it

    Args:
        key: name of the key the script came from, which decides the names it can use
        script: the script, before any format variables are filled in

    Returns:
        problems in the order they appear. A syntax error hides any other problems.

    Raises:
        exceptions.DependencyMissingError: if starlark is not installed
    """
    starlark = import_starlark()
    names = set(_NAMES_IN_SCOPE[key])

    # Everything except 'control_flow' has format variables filled in before it is parsed
    if key != "control_flow":
        script = _FORMAT_SYNTAX.sub(_hide_format_syntax, script)
        names |= {n for n in _PLACEHOLDER_NAME.findall(script) if n.isidentifier()}

    try:
        starlark.parse(_FILENAME, script, dialect=get_dialect())
    except starlark.StarlarkError as e:
        return [_from_parse_error(str(e))]

    lines = script.split("\n")
    undefined = []
    problems = _typecheck(script, names)
    # Starlark stops at the first undefined name in an assignment, so define it and try again
    while unresolved := [p for p in problems if "unresolved ident" in p.message]:
        problem = unresolved[0]
        name = lines[problem.line - 1][problem.column - 1 : problem.end_column - 1]
        if name in names or not name.isidentifier():
            break
        names.add(name)
        undefined.append(
            dataclasses.replace(
                problem, kind="undefined-name", message=f"Variable `{name}` not found"
            )
        )
        problems = _typecheck(script, names)

    return sorted(undefined + problems, key=lambda p: (p.line, p.column))


def _typecheck(script: str, names: set[str]) -> list[ScriptProblem]:
    """Check a script which can use the given names as well as its own"""
    starlark = import_starlark()

    # Loading a name gives it an unknown type. The load goes last so that no lines move.
    if names:
        symbols = ", ".join(f'"{name}"' for name in sorted(names))
        script = f'{script}\nload("@names", {symbols})\n'

    ast = starlark.parse(_FILENAME, script, dialect=get_dialect())
    errors, _, _ = ast.typecheck(get_globals(), {})
    return [_from_type_error(e) for e in errors]


def _from_type_error(error: "starlark.Error") -> ScriptProblem:
    message = _get_message(str(error))
    kind: ProblemKind = (
        "undefined-name" if message.startswith("Variable `") else "type-error"
    )
    if error.span is None:
        return ScriptProblem(kind, 1, 1, 1, 1, message)

    begin, end = error.span.span.begin, error.span.span.end
    return ScriptProblem(
        kind=kind,
        line=begin.line + 1,
        column=begin.column + 1,
        end_line=end.line + 1,
        end_column=end.column + 1,
        message=message,
    )


def _hide_format_syntax(match: re.Match) -> str:
    """Replace format syntax with valid Starlark of the same length, so that positions do not move"""
    text = match.group()
    if text in ("{{", "}}"):
        return text[0] + " "
    return "_" * len(text)


def _get_message(error: str) -> str:
    """Get the message from an error, without the source snippet that follows it"""
    message = re.split(r"\n *--> ", error, maxsplit=1)[0]
    return message.removeprefix("error: ").removeprefix("Parse error: ")


def _from_parse_error(error: str) -> ScriptProblem:
    """Parse errors only have their position in the text of the error, where it is underlined with '^'"""
    position = re.search(rf"--> {_FILENAME}:(\d+):(\d+)", error)
    line, column = (int(i) for i in position.groups()) if position else (1, 1)
    underline = re.search(r"\| +(\^+)", error)
    length = len(underline.group(1)) if underline else 1

    return ScriptProblem(
        kind="syntax-error",
        line=line,
        column=column,
        end_line=line,
        end_column=column + length,
        message=_get_message(error),
    )
