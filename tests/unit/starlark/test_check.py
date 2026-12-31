import json
import pathlib
import subprocess
import sys

import pytest
import yaml

from tavern._core import exceptions
from tavern._core.dict_util import format_keys
from tavern._core.loader import IncludeLoader
from tavern._core.starlark.check import check_script

STARLARK_TESTS = pathlib.Path(__file__).parents[2] / "integration/starlark"


def _underlined(key, script):
    """Get the text each problem points at, and what kind of problem it is"""
    lines = script.split("\n")
    return [
        (lines[p.line - 1][p.column - 1 : p.end_column - 1], p.kind)
        for p in check_script(key, script)
    ]


class TestCheckScript:
    @pytest.mark.parametrize(
        "file",
        ["test_control_flow_inline.tavern.yaml", "test_stage_conditions.tavern.yaml"],
    )
    def test_integration_test_scripts_are_valid(self, file):
        with (STARLARK_TESTS / file).open(encoding="utf-8") as f:
            tests = list(yaml.load_all(f, Loader=IncludeLoader))  # noqa: S506

        checked = 0
        for test in tests:
            # These load a script which is meant to be broken
            if test.get("_xfail") == "verify":
                continue
            for block in [test, *test.get("stages", [])]:
                for key in ("control_flow", "if", "retry_until", "fail_if"):
                    if key in block:
                        assert check_script(key, block[key]) == [], block[key]
                        checked += 1

        assert checked > 5

    def test_syntax_error(self):
        script = (
            'load("@tavern_helpers.star", "run_stage")\nwhile True:\n    run_stage("a")'
        )

        assert _underlined("control_flow", script) == [("while", "syntax-error")]
        (problem,) = check_script("control_flow", script)
        assert problem.message == "cannot use reserved keyword `while`"

    def test_undefined_names(self):
        """Starlark stops at the first undefined name in an assignment, but all of them are reported"""
        script = (
            'resp = 1\nfor i in range(3):\n    log(rsep.body)\nx = "é😀" + foo\ny = bar'
        )

        assert _underlined("control_flow", script) == [
            ("rsep", "undefined-name"),
            ("foo", "undefined-name"),
            ("bar", "undefined-name"),
        ]
        assert all(
            p.message.startswith("Variable `") and "not found" in p.message
            for p in check_script("control_flow", script)
        )

    def test_every_use_of_an_undefined_name(self):
        script = "x = foo\ny = [foo, foo]\nfoo\ndef f(foo):\n    return foo"

        assert _underlined("control_flow", script) == [("foo", "undefined-name")] * 4

    def test_placeholders_are_not_suggested(self):
        problems = check_script("control_flow", "a = x\ny")

        assert [p.message for p in problems] == [
            "Variable `x` not found",
            "Variable `y` not found, did you mean `a`?",
        ]

    def test_type_error_in_a_function(self):
        script = 'def f():\n    x = 1\n    return x + "a"'

        assert _underlined("control_flow", script) == [('x + "a"', "type-error")]

    def test_helper_which_was_not_loaded(self):
        assert _underlined("control_flow", 'run_stage("a")') == [
            ("run_stage", "undefined-name")
        ]

    @pytest.mark.parametrize("key", ["retry_until", "fail_if"])
    @pytest.mark.parametrize(
        "script",
        ["response.status_code == 200", "status = response.status_code\nstatus == 200"],
    )
    def test_response_is_available_after_the_request(self, key, script):
        assert check_script(key, script) == []
        assert _underlined("if", script) == [("response", "undefined-name")]

    def test_scripts_can_reuse_the_names_in_scope(self):
        assert check_script("retry_until", "response = 1\nresponse == 1") == []
        assert (
            check_script("control_flow", 'load("@tavern_helpers.star", "log")\nlog(1)')
            == []
        )

    @pytest.mark.parametrize(
        "script",
        [
            "{var_x} > 2",
            "{my-thing} > 4",
            "'{name}' == 'bob'",
            "{thing.a[0]} == 1 and '{my_float:.2f}' == '1.50'",
            "{{'a': 1}}['a'] == {x}",
            "x = {prefix}_id + 1\nx == 2",
            "'{number}abc' == 'x'",
            "{x:{width}} == 1",
            "{x:{fill}>{width}} == 1",
            "{{'a': {x}}} == {{'a': 1}}",
            "0x{hex} == 255",
            "1{x} == 1.{x}",
            "{whole}.5 == {a}{b}.5",
            "1e{x} > 1e-{digits}",
            "a1e = 1\na1e-{x} == 0",
            "response = {x}\nresponse.{attribute} == 1",
        ],
    )
    def test_format_variables(self, script):
        assert check_script("if", script) == []

    @pytest.mark.parametrize("variable", ["{var_x}", "{var_x:}", "{var_x:{width}}"])
    def test_format_variables_do_not_move_later_problems(self, variable):
        assert _underlined("if", f"{variable} > 2 and foo") == [
            ("foo", "undefined-name")
        ]

    @pytest.mark.parametrize(
        ("script", "problem", "message"),
        [
            ("x = {}", "{}", "has no name"),
            ("{var_x} == {0}", "{0}", "has no name"),
            ("{:>5} == 1", "{:>5}", "has no name"),
            ("{x:{}} == 1", "{x:{}}", "has no name"),
            ("'{' == {x}", "{", "Unmatched `{`"),
            ("'{' and {x} and '}'", "{", "Unmatched `{`"),
            ("{x}} == 1", "}", "Unmatched `}`"),
        ],
    )
    def test_format_syntax_which_always_fails(self, script, problem, message):
        assert _underlined("if", script) == [(problem, "syntax-error")]
        assert message in check_script("if", script)[0].message
        with pytest.raises((exceptions.TavernException, ValueError)):
            format_keys(script, {"x": 1, "var_x": 1})

    def test_format_variable_split_across_lines(self):
        (problem,) = check_script("if", "True\nx = {\n  'a': 1\n}")

        assert problem.kind == "syntax-error"
        assert "split across lines" in problem.message
        assert (problem.line, problem.column) == (2, 5)
        assert (problem.end_line, problem.end_column) == (4, 2)

    def test_names_which_look_like_placeholders(self):
        assert _underlined("if", "missing___name") == [
            ("missing___name", "undefined-name")
        ]

    def test_control_flow_is_not_formatted(self):
        assert check_script("control_flow", 'x = {"a": {"b": 1}}') == []


class TestCommand:
    def _run(self, scripts, *args):
        return subprocess.run(
            [sys.executable, *args],
            input=json.dumps(scripts, ensure_ascii=False).encode(),
            capture_output=True,
            check=False,
        )

    def test_reports_problems_for_each_script(self):
        result = self._run(
            [
                {"key": "if", "script": "{x} == 'é'"},
                {"key": "if", "script": "1 =="},
                {"key": "retry_until", "script": "x = foo"},
            ],
            "-m",
            "tavern.check_starlark",
        )

        assert result.returncode == 0, result.stderr
        valid, syntax_error, undefined = json.loads(result.stdout)
        assert valid == []
        assert len(syntax_error) == 1
        assert undefined == [
            {
                "kind": "undefined-name",
                "line": 1,
                "column": 5,
                "end_line": 1,
                "end_column": 8,
                "message": "Variable `foo` not found",
            }
        ]

    def test_starlark_not_installed(self):
        result = self._run(
            [{"key": "if", "script": "True"}],
            "-c",
            "import sys; sys.modules['starlark'] = None; "
            "from tavern.check_starlark import main; main()",
        )

        assert result.returncode == 1
        assert b"DependencyMissingError" in result.stderr
        assert b"pip install tavern[scriptable]" in result.stderr
        assert result.stdout == b""
