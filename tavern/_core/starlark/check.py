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

# Not string.Formatter, which does not give the position of a variable
_FORMAT_SYNTAX = re.compile(
    r"""
      \{\{ | \}\}                             # escaped brace
    | \{ [^{}:]*                              # variable, up to any format spec
         (?: : (?: [^{}] | \{[^{}]*\} )* )?   # format spec, which can contain variables
      \}
    | [{}]                                    # unmatched brace
    """,
    re.VERBOSE,
)

# Tavern only formats with named variables, so '{}', '{0}' and '{:>5}' always fail
_UNNAMED_VARIABLE = re.compile(r"\{\d*[}:!.\[]")

# Stands for each character of a format variable until the text around it is known
_HIDDEN = "\0"

# A name or number with any format variables that are part of it, as in '{prefix}_id' or '1e-{digits}'
_WORD = re.compile(
    rf"""
    (?:
        [\w.{_HIDDEN}]
      | (?<=\d[eE]) [+-]   # sign of an exponent
    )+
    """,
    re.VERBOSE,
)

# The start of a word which is a number
_NUMBER = re.compile(
    rf"""
      \.? \d                 # '0x{{hex}}' or '1.{{x}}'
    | {_HIDDEN}+ \d* \. \d   # '{{whole}}.5'
    """,
    re.VERBOSE,
)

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
        if format_problem := _find_format_problem(script):
            return [format_problem]
        script, placeholders = _hide_format_syntax(script)
        names |= placeholders

    try:
        starlark.parse(_FILENAME, script, dialect=get_dialect())
    except starlark.StarlarkError as e:
        return [_from_parse_error(str(e))]

    lines = script.split("\n")
    undefined = []
    problems = _typecheck(script, names)
    # Starlark stops at the first undefined name in an assignment, so hide that use of it and try again
    while unresolved := [p for p in problems if "unresolved ident" in p.message]:
        problem = unresolved[0]
        line = lines[problem.line - 1]
        start, end = problem.column - 1, problem.end_column - 1
        name = line[start:end]
        if name in names or not name.isidentifier():
            break
        placeholder = "_" * len(name)
        names.add(placeholder)
        lines[problem.line - 1] = line[:start] + placeholder + line[end:]
        undefined.append(
            dataclasses.replace(
                problem, kind="undefined-name", message=f"Variable `{name}` not found"
            )
        )
        problems = _typecheck("\n".join(lines), names)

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
    # Do not suggest a placeholder, which is not in the original script
    message = re.sub(r", did you mean `_+`\?", "", _get_message(str(error)))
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


def _find_format_problem(script: str) -> ScriptProblem | None:
    """Find the first format syntax which fails whatever variables there are"""
    for match in _FORMAT_SYNTAX.finditer(script):
        text = match.group()
        if text in ("{", "}"):
            message = f"Unmatched `{text}`"
        elif "\n" in text:
            message = "Format variable is split across lines"
        elif _UNNAMED_VARIABLE.search(text):
            message = "Format variable has no name"
        else:
            continue

        line, column = _get_position(script, match.start())
        end_line, end_column = _get_position(script, match.end())
        return ScriptProblem(
            kind="syntax-error",
            line=line,
            column=column,
            end_line=end_line,
            end_column=end_column,
            message=f"{message}, use `{{{{` and `}}}}` for literal braces",
        )

    return None


def _get_position(script: str, offset: int) -> tuple[int, int]:
    """Get the line and column of an offset into a script, both counted from 1"""
    return script.count("\n", 0, offset) + 1, offset - script.rfind("\n", 0, offset)


def _hide_format_syntax(script: str) -> tuple[str, set[str]]:
    """Replace format syntax with valid Starlark of the same length, so that positions do not move

    Returns:
        the new script, and the names in it which contain a format variable
    """
    names: set[str] = set()

    def hide(match: re.Match) -> str:
        text = match.group()
        if text in ("{{", "}}"):
            return text[0] + " "
        return _HIDDEN * len(text)

    def fill(match: re.Match) -> str:
        word = match.group()
        if _NUMBER.match(word):
            return word.replace(_HIDDEN, "1")
        for part in re.split(r"[.+-]", word):
            name = part.replace(_HIDDEN, "_")
            if _HIDDEN in part and name.isidentifier():
                names.add(name)
        return word.replace(_HIDDEN, "_")

    return _WORD.sub(fill, _FORMAT_SYNTAX.sub(hide, script)), names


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
