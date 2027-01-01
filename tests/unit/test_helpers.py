import contextlib
import json
import tempfile
from textwrap import dedent
from unittest.mock import Mock, patch

import pytest
import yaml
from box import Box
from pydantic import BaseModel

from tavern._core import exceptions
from tavern._core.dict_util import _check_and_format_values, format_keys
from tavern._core.loader import ForceIncludeToken
from tavern._core.pytest.item import YamlItem
from tavern._core.schema.extensions import validate_file_spec
from tavern._core.strict_util import (
    StrictLevel,
    StrictSetting,
    validate_and_parse_option,
)
from tavern.core import run
from tavern.helpers import (
    validate_content,
    validate_pydantic,
    validate_pykwalify,
    validate_regex,
)

# Pydantic models for testing validate_pydantic
# Defined at module level so they can be imported dynamically


class PydanticTestModel(BaseModel):
    name: str
    value: int


class PydanticTestModelWithRequired(BaseModel):
    name: str
    required_field: int


class PydanticInnerModel(BaseModel):
    inner_value: str


class PydanticOuterModel(BaseModel):
    outer_name: str
    nested: "PydanticInnerModel"


class FakeResponse:
    def __init__(self, text):
        self.text = text
        self.headers = {"test_header": text}


class TestRegex:
    def test_regex_match(self):
        response = FakeResponse("abchelloabc")

        matched = validate_regex(response, "(?P<greeting>hello)")

        assert "greeting" in matched["regex"]

    def test_regex_no_match(self):
        response = FakeResponse("abchelloabc")

        with pytest.raises(exceptions.RegexAccessError):
            validate_regex(response, "(?P<greeting>hola)")

    def test_regex_match_header(self):
        response = FakeResponse("abchelloabc")

        matched = validate_regex(response, "(?P<greeting>hello)", header="test_header")

        assert "greeting" in matched["regex"]

    def test_regex_no_match_header(self):
        response = FakeResponse("abchelloabc")

        with pytest.raises(exceptions.RegexAccessError):
            validate_regex(response, "(?P<greeting>hola)", header="test_header")

    @pytest.mark.parametrize(
        "match",
        (
            (r"val(?P<num>\d)", "path1", "val1"),
            (r"val(?P<num>\d)", "path2[0]", "val2"),
            (r"val(?P<num>\d)", "path3.sub", "val3"),
        ),
    )
    def test_in_jmespath(self, match):
        response = FakeResponse(
            json.dumps({"path1": "val1", "path2": ["val2"], "path3": {"sub": "val3"}})
        )

        expression, path, expected = match

        result = validate_regex(response, expression, in_jmespath=path)

        assert result["regex"]["num"] == expected[-1]


class TestRunAlone:
    def test_run_calls_pytest(self):
        """This should just return from pytest.main()"""

        with patch("tavern.core.pytest.main") as pmock:
            run("abc")

        assert pmock.called

    def test_normal_args(self):
        with patch("tavern.core.pytest.main") as pmock:
            run(
                **{
                    "tavern_global_cfg": None,
                    "in_file": "kfdoskdof",
                    "tavern_http_backend": "requests",
                    "tavern_mqtt_backend": "paho-mqtt",
                    "tavern_strict": True,
                }
            )

        assert pmock.called

    def test_extra_args(self):
        with pytest.raises(TypeError):
            with patch("tavern.core.pytest.main") as pmock:
                run(
                    **{
                        "tavern_global_cfg": None,
                        "in_file": "kfdoskdof",
                        "tavern_http_backend": "requests",
                        "tavern_mqtt_backend": "paho-mqtt",
                        "tavern_strict": True,
                        "gfg": "2efsf",
                    }
                )

        assert not pmock.called


class TestOptionParsing:
    valid = [
        f"{section:s}:{setting:s}"
        for section in ("json", "headers", "redirect_params")
        for setting in ("on", "off")
    ]

    @pytest.mark.parametrize("optval", valid)
    def test_strictness_parsing_good(self, pytestconfig, optval):
        args = pytestconfig._parser.parse_known_args([f"--tavern-strict={optval}"])
        assert "tavern_strict" in args
        assert args.tavern_strict == [optval]


class TestTavernRepr:
    @pytest.fixture(name="fake_item")
    def fix_fake_item(self, request):
        item = YamlItem.from_parent(
            name="Fake Test Item",
            parent=request.node.parent,
            spec={},
            path="/tmp/hello",
        )
        return item

    @pytest.fixture(autouse=True, scope="session")
    def add_opts(self, pytestconfig):
        from tavern._core.pytest.hooks import pytest_addoption  # noqa: PLC0415

        with contextlib.suppress(ValueError):
            pytest_addoption(pytestconfig._parser)

    def _make_fake_exc_info(self, exc_type):
        """Create a pytest.ExceptionInfo using the public API"""
        # Prefer constructing ExceptionInfo via the public context manager
        try:
            with pytest.raises(exc_type) as excinfo:
                # Raise without args where possible
                raise exc_type
        except TypeError:
            # Fallback for exceptions that require a message/args
            with pytest.raises(exc_type) as excinfo:
                # Chain from None to avoid confusion with the previous TypeError (ruff B904)
                raise exc_type("test") from None

        return excinfo

    def test_not_called_for_normal_exception(self, fake_item):
        """Does not call tavern repr for non tavern errors"""
        fake_info = self._make_fake_exc_info(RuntimeError)

        with patch("tavern._core.pytest.item.ReprdError") as rmock:
            fake_item.repr_failure(fake_info)

        assert not rmock.called

    @pytest.mark.parametrize("ini_flag", [True, False])
    def test_not_called_for_badschema_tavern_exception_(self, fake_item, ini_flag):
        """Does not call taven repr for badschemerror - tavern repr gives no useful information in this case"""
        fake_info = self._make_fake_exc_info(exceptions.BadSchemaError)

        with patch.object(fake_item.config, "getini", return_value=ini_flag):
            with patch("tavern._core.pytest.item.ReprdError") as rmock:
                fake_item.repr_failure(fake_info)

        assert not rmock.called

    def test_not_called_ini(self, fake_item):
        """Enable ini flag, should call old style"""
        fake_info = self._make_fake_exc_info(exceptions.InvalidSettingsError)

        with patch.object(fake_item.config, "getini", return_value=True):
            with patch("tavern._core.pytest.item.ReprdError") as rmock:
                fake_item.repr_failure(fake_info)

        assert not rmock.called

    def test_not_called_cli(self, fake_item):
        """Enable cli flag, should call old style"""
        fake_info = self._make_fake_exc_info(exceptions.InvalidSettingsError)

        with patch.object(fake_item.config, "getoption", return_value=True):
            with patch("tavern._core.pytest.item.ReprdError") as rmock:
                fake_item.repr_failure(fake_info)

        assert not rmock.called


@pytest.fixture(name="nested_response")
def fix_nested_response():
    class response_content:
        content = {
            "top": {
                "Thing": "value",
                "float": 0.1,
                "nested": {"doubly": {"inner_value": "value", "inner_list": [1, 2, 3]}},
            },
            "an_integer": 123,
            "a_string": "abc",
            "a_bool": True,
        }

        def json(self):
            return self.content

    return response_content()


class TestContent:
    def test_correct_jmes_path(self, nested_response):
        comparisons = [
            {"jmespath": "top.Thing", "operator": "eq", "expected": "value"},
            {"jmespath": "an_integer", "operator": "eq", "expected": 123},
            {
                "jmespath": "top.nested.doubly.inner_list",
                "operator": "type",
                "expected": "list",
            },
        ]
        validate_content(nested_response, comparisons)
        assert True

    def test_incorrect_jmes_path(self, nested_response):
        comparisons = [{"jmespath": "userId", "operator": "eq", "expected": 1}]
        with pytest.raises(exceptions.JMESError):
            validate_content(nested_response, comparisons)

    def test_incorrect_value(self, nested_response):
        comparisons = [{"jmespath": "a_bool", "operator": "eq", "expected": False}]
        with pytest.raises(exceptions.JMESError):
            validate_content(nested_response, comparisons)


class TestContentBooleans:
    """True == 1 and False == 0 in Python, but not in a response"""

    @pytest.fixture(name="response")
    def fix_response(self):
        class Response:
            @staticmethod
            def json():
                return {"flag": True, "count": 1, "flags": [True], "counts": [0, 1]}

        return Response()

    @pytest.mark.parametrize(
        ("jmespath", "operator", "expected"),
        [
            ("flag", "eq", 1),
            ("count", "eq", True),
            ("counts", "equals", [False, True]),
            ("flag", "type", "int"),
            ("flag", "type", "number"),
            ("flags", "contains", 1),
            ("count", "contained_by", [True]),
        ],
    )
    def test_boolean_does_not_match_number(
        self, response, jmespath, operator, expected
    ):
        comparisons = [
            {"jmespath": jmespath, "operator": operator, "expected": expected}
        ]
        with pytest.raises(exceptions.JMESError):
            validate_content(response, comparisons)

    @pytest.mark.parametrize(
        ("jmespath", "operator", "expected"),
        [
            ("flag", "ne", 1),
            ("count", "not_equals", True),
            ("flag", "eq", True),
            ("count", "eq", 1.0),
            ("counts", "eq", [0, 1]),
            ("flag", "type", "bool"),
            ("count", "type", "number"),
            ("flags", "contains", True),
            ("counts", "contains", 1),
            ("count", "contained_by", [0, 1]),
        ],
    )
    def test_matching_values(self, response, jmespath, operator, expected):
        comparisons = [
            {"jmespath": jmespath, "operator": operator, "expected": expected}
        ]
        validate_content(response, comparisons)


class TestPykwalifyExtension:
    def test_validate_schema_correct(self, nested_response):
        correct_schema = dedent(
            """
              type: map
              required: true
              mapping:
                top:
                  type: map
                  required: true
                  mapping:
                    Thing:
                      type: str
                    float:
                      type: float
                    nested:
                      type: any
                an_integer:
                  type: int
                a_string:
                  type: str
                a_bool:
                  type: bool
        """
        )

        validate_pykwalify(
            nested_response, yaml.load(correct_schema, Loader=yaml.SafeLoader)
        )

    def test_validate_schema_incorrect(self, nested_response):
        correct_schema = dedent(
            """
              type: seq
              required: true
              sequence:
                - type: str
        """
        )

        with pytest.raises(exceptions.BadSchemaError):
            validate_pykwalify(
                nested_response, yaml.load(correct_schema, Loader=yaml.SafeLoader)
            )


class TestValidatePykwalify:
    def test_non_json_response_raises_bad_schema_error(self):
        schema = yaml.load("type: map", Loader=yaml.SafeLoader)

        class NonJsonResponse:
            def json(self):
                raise ValueError("not json")

        with pytest.raises(exceptions.BadSchemaError) as exc_info:
            validate_pykwalify(NonJsonResponse(), schema)

        assert "non-json response" in str(exc_info.value)


class TestCheckParseValues:
    @pytest.mark.parametrize("item", [yaml, yaml.load, yaml.SafeLoader])
    def test_warns_bad_type(self, item):
        with patch("tavern._core.dict_util.logger.warning") as wmock:
            _check_and_format_values("{fd}", Box({"fd": item}))

        wmock.assert_called_with(
            "Formatting '%s' will result in it being coerced to a string (it is a %s)",
            "fd",
            type(item),
        )

    @pytest.mark.parametrize(
        "item",
        [
            [134],
            {"a": 2},
        ],
    )
    def test_warns_bad_type_box(self, item):
        box = Box({"fd": item})
        with patch("tavern._core.dict_util.logger.warning") as wmock:
            _check_and_format_values("{fd}", box)

        wmock.assert_called_with(
            "Formatting '%s' will result in it being coerced to a string (it is a %s)",
            "fd",
            type(box["fd"]),
        )

    @pytest.mark.parametrize("item", [1, "a", 1.3, format_keys("{s}", {"s": 2})])
    def test_no_warn_good_type(self, item):
        with patch("tavern._core.dict_util.logger.warning") as wmock:
            _check_and_format_values("{fd}", Box({"fd": item}))

        assert not wmock.called

    def test_format_with_array_access(self):
        """Test accessing using array indexing format"""

        assert "hello" == _check_and_format_values(
            "{a.b.c[0].d}", Box({"a": {"b": {"c": [{"d": "hello"}]}}})
        )

    def test_format_with_dict_access(self):
        """Test accessing using dict indexing format"""

        assert "hello" == _check_and_format_values(
            "{a[b].c[0].d}", Box({"a": {"b": {"c": [{"d": "hello"}]}}})
        )


class TestFormatWithJson:
    @pytest.mark.parametrize(
        "item", [[134], {"a": 2}, yaml, yaml.load, yaml.SafeLoader]
    )
    def test_custom_format(self, item):
        """Can format everything"""
        val = format_keys(ForceIncludeToken("{fd}"), {"fd": item})

        assert val == item

    @pytest.mark.parametrize(
        ("to_format", "expected"),
        [
            ("{users[0]}", {"id": 7}),
            ("{users[1][id]}", 8),
            ("{response.results[0].tags}", ["a", "b"]),
            ("{response[results][0][tags][1]}", "b"),
        ],
    )
    def test_custom_format_indexed(self, to_format, expected):
        """Can use an index or a key in the format string"""
        val = format_keys(
            ForceIncludeToken(to_format),
            {
                "users": [{"id": 7}, {"id": 8}],
                "response": {"results": [{"tags": ["a", "b"]}]},
            },
        )

        assert val == expected

    @pytest.mark.parametrize("to_format", ["gg{fd[0]}", "{fd[0]}gg"])
    def test_bad_format_string_extra_indexed(self, to_format):
        """Extra things around an indexed value are still an error"""
        with pytest.raises(exceptions.InvalidFormattedJsonError):
            format_keys(ForceIncludeToken(to_format), {"fd": ["123"]})

    def test_bad_format_string_extra(self):
        """Extra things in format string"""
        with pytest.raises(exceptions.InvalidFormattedJsonError):
            format_keys(ForceIncludeToken("{fd}gg"), {"fd": "123"})

    def test_bad_format_string_conversion(self):
        """No format string"""
        with pytest.raises(exceptions.InvalidFormattedJsonError):
            format_keys(ForceIncludeToken(""), {"fd": "123"})

    def test_bad_format_string_multiple(self):
        """Multple format spec in string is disallowed"""
        with pytest.raises(exceptions.InvalidFormattedJsonError):
            format_keys(ForceIncludeToken("{a}{b}"), {"fd": "123"})


class TestCheckFileSpec:
    def _wrap_test_block(self, dowith):
        validate_file_spec({"files": dowith}, Mock(), Mock())

    def test_string_valid(self):
        with tempfile.NamedTemporaryFile() as tfile:
            self._wrap_test_block(tfile.name)

    def test_dict_valid(self):
        with tempfile.NamedTemporaryFile() as tfile:
            self._wrap_test_block({"file_path": tfile.name})

    def test_nonexistsnt_string(self):
        with pytest.raises(exceptions.BadSchemaError):
            self._wrap_test_block("kdsfofs")

    def nonexistent_dict(self):
        with pytest.raises(exceptions.BadSchemaError):
            self._wrap_test_block({"file_path": "gogfgl"})

    def extra_keys_dict(self):
        with pytest.raises(exceptions.BadSchemaError):
            self._wrap_test_block({"file_path": "gogfgl", "blop": 123})


class TestStrictUtils:
    @pytest.mark.parametrize("section", ["json", "headers", "redirect_query_params"])
    @pytest.mark.parametrize("setting", ["on", "off"])
    def test_parse_option(self, section, setting):
        option = f"{section}:{setting}"
        match = validate_and_parse_option(option)

        assert match.section == section

        if setting == "on":
            assert match.is_on()
        else:
            assert not match.is_on()

    @pytest.mark.parametrize("section", ["json", "headers", "redirect_query_params"])
    def test_unset_defaults(self, section):
        match = validate_and_parse_option(section)

        if section == "json":
            assert match.is_on()
        else:
            assert not match.is_on()

    @pytest.mark.parametrize("setting", ["true", "1", "hi", ""])
    def test_fails_bad_setting(self, setting):
        with pytest.raises(exceptions.InvalidConfigurationException):
            validate_and_parse_option(f"json:{setting}")

    @pytest.mark.parametrize("section", ["json", "headers", "redirect_query_params"])
    def test_defaults_good(self, section):
        level = StrictLevel()

        if section == "json":
            assert level.option_for(section).is_on()
        else:
            assert not level.option_for(section).is_on()

    @pytest.mark.parametrize("section", ["true", "1", "hi", ""])
    def test_defaults_bad(self, section):
        level = StrictLevel()

        with pytest.raises(exceptions.InvalidConfigurationException):
            level.option_for(section)

    # These tests could be removed, they are testing implementation details...
    @pytest.mark.parametrize("section", ["json", "headers", "redirect_query_params"])
    def test_set_on(self, section):
        level = StrictLevel.from_options([section + ":on"])

        assert level.option_for(section).setting == StrictSetting.ON
        assert level.option_for(section).is_on()

    @pytest.mark.parametrize("section", ["json", "headers", "redirect_query_params"])
    def test_set_off(self, section):
        level = StrictLevel.from_options([section + ":off"])

        assert level.option_for(section).setting == StrictSetting.OFF
        assert not level.option_for(section).is_on()

    @pytest.mark.parametrize("section", ["json", "headers", "redirect_query_params"])
    def test_unset(self, section):
        level = StrictLevel.from_options([section])

        assert level.option_for(section).setting == StrictSetting.UNSET


class TestPydanticValidation:
    """Tests for validate_pydantic function"""

    @pytest.fixture(autouse=True)
    def pydantic_available(self):
        """Skip tests if pydantic is not installed"""
        pytest.importorskip("pydantic")

    def test_valid_model_validation(self):
        """Test successful validation against a pydantic model"""

        class ValidResponse:
            def json(self):
                return {"name": "test", "value": 42}

        # Should not raise any exception
        validate_pydantic(ValidResponse(), "tests.unit.test_helpers:PydanticTestModel")

    def test_invalid_model_validation(self):
        """Test validation failure against a pydantic model"""

        class InvalidResponse:
            def json(self):
                return {"name": "test", "value": "not_an_int"}

        with pytest.raises(exceptions.BadSchemaError) as exc_info:
            validate_pydantic(
                InvalidResponse(), "tests.unit.test_helpers:PydanticTestModel"
            )

        assert "pydantic validation" in str(exc_info.value).lower()

    def test_non_json_response(self):
        """Test validation fails when response is not JSON"""

        class NonJsonResponse:
            def json(self):
                raise TypeError("Not JSON")

        with pytest.raises(exceptions.BadSchemaError) as exc_info:
            validate_pydantic(
                NonJsonResponse(), "tests.unit.test_helpers:PydanticTestModel"
            )

        assert "not JSON" in str(exc_info.value)

    def test_missing_required_field(self):
        """Test validation fails when required field is missing"""

        class MissingFieldResponse:
            def json(self):
                return {"name": "test"}

        with pytest.raises(exceptions.BadSchemaError):
            validate_pydantic(
                MissingFieldResponse(),
                "tests.unit.test_helpers:PydanticTestModelWithRequired",
            )

    def test_nested_model_validation(self):
        """Test validation with nested pydantic models"""

        class NestedResponse:
            def json(self):
                return {"outer_name": "test", "nested": {"inner_value": "hello"}}

        # Should not raise any exception
        validate_pydantic(
            NestedResponse(), "tests.unit.test_helpers:PydanticOuterModel"
        )
