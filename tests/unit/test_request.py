import dataclasses
import os
import tempfile
from contextlib import ExitStack
from textwrap import dedent
from unittest.mock import Mock

import pytest
import requests
import yaml
from requests.cookies import RequestsCookieJar

from tavern._core import exceptions
from tavern._core.extfunctions import update_from_ext
from tavern._core.files import FileSendSpec
from tavern._core.loader import ForceIncludeToken
from tavern._plugins.rest.request import (
    RestRequest,
    _check_allow_redirects,
    _read_expected_cookies,
    _set_cookies_for_request,
    get_file_arguments,
    get_request_args,
)


@pytest.fixture(name="req")
def fix_example_request():
    spec = {
        "url": "{request.prefix:s}{request.url:s}",
        "method": "POST",
        "headers": {
            "Content-Type": "application/x-www-form-urlencoded",
            "Authorization": "Basic {test_auth_token:s}",
        },
        "data": {
            "a_thing": "authorization_code",
            "code": "{code:s}",
            "url": "{callback_url:s}",
            "array": ["{code:s}", "{code:s}"],
        },
    }

    return spec.copy()


class TestRequests:
    def test_unknown_fields(self, req, includes):
        """Unknown args should raise an error"""
        req["fodokfowe"] = "Hello"

        with pytest.raises(exceptions.UnexpectedKeysError):
            RestRequest(Mock(), req, includes)

    def test_missing_format(self, req, includes):
        """All format variables should be present"""
        del includes.variables["code"]

        with pytest.raises(exceptions.MissingFormatError):
            RestRequest(Mock(), req, includes)

    def test_bad_get_body(self, req, includes):
        """Can't add a body with a GET request"""
        req["method"] = "GET"

        with pytest.warns(RuntimeWarning):
            RestRequest(
                Mock(spec=requests.Session, cookies=RequestsCookieJar()), req, includes
            )


class TestHttpRedirects:
    def test_session_called_no_redirects(self, req, includes):
        """Always disable redirects by default"""

        assert _check_allow_redirects(req, includes) is False

    @pytest.mark.parametrize("do_follow", [True, False])
    def test_session_do_follow_redirects_based_on_test(self, req, includes, do_follow):
        """Locally enable following redirects in test"""

        req["follow_redirects"] = do_follow

        assert _check_allow_redirects(req, includes) == do_follow

    @pytest.mark.parametrize("do_follow", [True, False])
    def test_session_do_follow_redirects_based_on_global_flag(
        self, req, includes, do_follow
    ):
        """Globally enable following redirects in test"""

        includes = dataclasses.replace(includes, follow_redirects=do_follow)

        assert _check_allow_redirects(req, includes) == do_follow


class TestCookies:
    @pytest.fixture
    def mock_session(self):
        return Mock(spec=requests.Session, cookies=RequestsCookieJar())

    def test_no_expected_none_available(self, mock_session, req, includes):
        """No cookies expected and none available = OK"""

        req["cookies"] = []

        assert _read_expected_cookies(mock_session, req, includes) == {}

    def test_available_not_waited(self, req, includes):
        """some available but not set"""

        cookiejar = RequestsCookieJar()
        cookiejar.set("a", "2")
        mock_session = Mock(spec=requests.Session, cookies=cookiejar)

        assert _read_expected_cookies(mock_session, req, includes) is None

    def test_ask_for_nothing(self, req, includes):
        """explicitly ask for no cookies"""

        cookiejar = RequestsCookieJar()
        cookiejar.set("a", "2")
        mock_session = Mock(spec=requests.Session, cookies=cookiejar)

        req["cookies"] = []

        assert _read_expected_cookies(mock_session, req, includes) == {}

    def test_not_available_but_wanted(self, mock_session, req, includes):
        """Some wanted but not available"""

        req["cookies"] = ["a"]

        with pytest.raises(exceptions.MissingCookieError):
            _read_expected_cookies(mock_session, req, includes)

    def test_available_and_waited(self, req, includes):
        """some available and wanted"""

        cookiejar = RequestsCookieJar()
        cookiejar.set("a", "2")

        req["cookies"] = ["a"]

        mock_session = Mock(spec=requests.Session, cookies=cookiejar)

        assert _read_expected_cookies(mock_session, req, includes) == {"a": "2"}

    def test_format_cookies(self, req, includes):
        """cookies in request should be formatted"""

        cookiejar = RequestsCookieJar()
        cookiejar.set("a", "2")

        req["cookies"] = ["{cookiename}"]
        includes.variables["cookiename"] = "a"

        mock_session = Mock(spec=requests.Session, cookies=cookiejar)

        assert _read_expected_cookies(mock_session, req, includes) == {"a": "2"}

    def test_no_overwrite_cookie(self, req, includes):
        """cannot redefine a cookie from previous request"""

        cookiejar = RequestsCookieJar()
        cookiejar.set("a", "2")

        req["cookies"] = ["a", {"a": "sjidfsd"}]

        mock_session = Mock(spec=requests.Session, cookies=cookiejar)

        with pytest.raises(exceptions.DuplicateCookieError):
            _read_expected_cookies(mock_session, req, includes)

    def test_no_duplicate_cookie(self, req, includes):
        """Can't override a cookie value twice"""

        cookiejar = RequestsCookieJar()

        req["cookies"] = [{"a": "sjidfsd"}, {"a": "fjhj"}]

        mock_session = Mock(spec=requests.Session, cookies=cookiejar)

        with pytest.raises(exceptions.DuplicateCookieError):
            _read_expected_cookies(mock_session, req, includes)

    @pytest.mark.parametrize(
        ("overrides", "expected"),
        [
            ([{"a": "first", "b": "second"}], {"a": "first", "b": "second"}),
            (
                [{"a": "first"}, {"b": "second", "c": "third"}],
                {"a": "first", "b": "second", "c": "third"},
            ),
        ],
    )
    def test_multi_cookie_overrides(
        self, mock_session, req, includes, overrides, expected
    ):
        req["cookies"] = overrides

        assert _read_expected_cookies(mock_session, req, includes) == expected

    def test_duplicate_multi_cookie_overrides(self, mock_session, req, includes):
        req["cookies"] = [{"a": "first", "b": "second"}, {"a": "replacement"}]

        with pytest.raises(exceptions.DuplicateCookieError):
            _read_expected_cookies(mock_session, req, includes)

    def test_cookies_restored_after_request_exception(self, req, includes):
        """Cookies must be restored even if the request raises an exception"""
        from requests.utils import dict_from_cookiejar

        cookiejar = RequestsCookieJar()
        cookiejar.set("a", "1")

        mock_session = Mock(spec=requests.Session, cookies=cookiejar)

        req["cookies"] = ["b"]

        with pytest.raises(RuntimeError):
            with _set_cookies_for_request(mock_session, req):
                raise RuntimeError("request failed")

        assert dict_from_cookiejar(mock_session.cookies) == {"a": "1"}


class TestRequestArgs:
    def test_default_method(self, req, includes):
        del req["method"]
        del req["data"]

        args = get_request_args(req, includes)

        assert args["method"] == "GET"

    @pytest.mark.parametrize("body_key", ("json", "data"))
    def test_default_method_raises_with_body(self, req, includes, body_key):
        del req["method"]
        del req["data"]

        req[body_key] = {"a": "b"}

        with pytest.warns(RuntimeWarning):
            get_request_args(req, includes)

    def test_no_override_method(self, req, includes):
        req["method"] = "POST"

        args = get_request_args(req, includes)

        assert args["method"] == "POST"

    @pytest.mark.parametrize("extra", [{}, {"json": [1, 2, 3]}, {"data": {"a": 2}}])
    def test_no_default_content_type(self, req, includes, extra):
        del req["headers"]["Content-Type"]
        req.pop("json", {})
        req.pop("data", {})

        req.update(**extra)

        args = get_request_args(req, includes)

        # Requests will automatically set content type headers for json/form encoded data so we don't need to
        with pytest.raises(KeyError):
            assert args["headers"]["content-type"]

    def test_no_set_content_type(self, req, includes):
        del req["headers"]["Content-Type"]

        args = get_request_args(req, includes)

        with pytest.raises(KeyError):
            assert args["headers"]["content-type"]

    def test_cannot_send_data_and_json(self, req, includes):
        req["json"] = [1, 2, 3]
        req["data"] = [1, 2, 3]

        with pytest.raises(exceptions.BadSchemaError):
            get_request_args(req, includes)

    def test_no_override_content_type(self, req, includes):
        req["headers"]["Content-Type"] = "application/x-www-form-urlencoded"

        args = get_request_args(req, includes)

        assert args["headers"]["Content-Type"] == "application/x-www-form-urlencoded"

    def test_no_override_content_type_case_insensitive(self, req, includes):
        del req["headers"]["Content-Type"]
        req["headers"]["content-type"] = "application/x-www-form-urlencoded"

        args = get_request_args(req, includes)

        assert args["headers"]["content-type"] == "application/x-www-form-urlencoded"

    def test_nested_params_encoded(self, req, includes):
        req["params"] = {"a": {"b": {"c": "d"}}}

        args = get_request_args(req, includes)

        assert args["params"]["a"] == "%7B%22b%22%3A+%7B%22c%22%3A+%22d%22%7D%7D"

    def test_array_substitution(self, req, includes):
        args = get_request_args(req, includes)

        assert args["data"]["array"] == ["def456", "def456"]

    def test_file_and_json_fails(self, req, includes):
        """Can't send json and files at once"""
        req["files"] = ["abc"]
        req["json"] = {"key": "value"}

        with pytest.raises(exceptions.BadSchemaError):
            get_request_args(req, includes)

    def test_file_and_data_succeeds(self, req, includes):
        """Can send form data and files at once"""
        req["files"] = ["abc"]

        get_request_args(req, includes)

    @pytest.mark.parametrize("extra_headers", ({}, {"x-cool-header": "plark"}))
    def test_headers_no_content_type_change(self, req, includes, extra_headers):
        """Sending a file doesn't set the content type as json"""
        del req["data"]
        req["files"] = ["abc"]

        args = get_request_args(req, includes)

        assert "content-type" not in [i.lower() for i in args["headers"].keys()]

    @pytest.mark.parametrize("cert_value", ("a", ("a", "b"), ["a", "b"]))
    def test_cert_with_valid_values(self, req, includes, cert_value):
        req["cert"] = cert_value
        args = get_request_args(req, includes)
        if isinstance(cert_value, list):
            assert args["cert"] == (cert_value[0], cert_value[1])
        else:
            assert args["cert"] == cert_value

    @pytest.mark.parametrize("verify_values", (True, False, "a"))
    def test_verity_with_valid_values(self, req, includes, verify_values):
        req["verify"] = verify_values
        args = get_request_args(req, includes)

        assert args["verify"] == verify_values


class TestExtFunctions:
    def test_get_from_function(self, req, includes):
        """Make sure ext functions work in request

        This is a bit of a silly example because we're passing a dictionary
        instead of a string like it would be from the test, but it saves us
        having to define another external function just for this test
        """
        to_copy = {"thing": "value"}
        original_json = {"test": "test"}

        req["json"] = {
            "$ext": {"function": "copy:copy", "extra_args": [to_copy]},
            **original_json,
        }

        update_from_ext(req, ["json"])

        assert req["json"] == dict(**to_copy, **original_json)

    def test_nested_ext_in_list_merges_mapping(self, req):
        """$ext inside a list item merges returned mapping into sibling keys (#563)."""
        req["json"] = [
            {
                "some_id": 123,
                "gender": "Female",
                "$ext": {
                    "function": "copy:copy",
                    "extra_args": [{"building": "01"}],
                },
            }
        ]

        update_from_ext(req, ["json"])

        assert req["json"] == [{"some_id": 123, "gender": "Female", "building": "01"}]

    def test_nested_ext_in_list_replaces_when_no_siblings(self, req):
        """$ext as the sole key in a list item replaces that element."""
        req["json"] = [{"$ext": {"function": "copy:copy", "extra_args": ["scalar"]}}]

        update_from_ext(req, ["json"])

        assert req["json"] == ["scalar"]

    def test_nested_ext_in_nested_dict(self, req):
        """$ext inside nested dicts resolves recursively."""
        req["json"] = {
            "outer": {
                "inner": {"$ext": {"function": "copy:copy", "extra_args": [{"a": 1}]}},
                "keep": True,
            }
        }

        update_from_ext(req, ["json"])

        assert req["json"] == {"outer": {"inner": {"a": 1}, "keep": True}}

    def test_nested_ext_non_mapping_with_siblings_raises(self, req):
        """Non-mapping $ext return alongside sibling keys raises BadSchemaError."""
        req["json"] = [
            {
                "some_id": 123,
                "$ext": {"function": "copy:copy", "extra_args": ["scalar"]},
            }
        ]

        with pytest.raises(exceptions.BadSchemaError):
            update_from_ext(req, ["json"])

    def test_nested_ext_leaves_tuples_untouched(self, req):
        """Tuples (e.g. from !force_include) are not recursed into."""
        literal_tuple = ({"$ext": "not_a_function"},)
        req["json"] = {"payload": literal_tuple}

        update_from_ext(req, ["json"])

        assert req["json"] == {"payload": literal_tuple}

    def test_nested_ext_reused_dict_in_list(self, req):
        """Reusing the same $ext dict object twice resolves both entries without mutating input."""
        shared_item = {
            "$ext": {"function": "copy:copy", "extra_args": [{"building": "01"}]}
        }
        req["json"] = [shared_item, shared_item]

        update_from_ext(req, ["json"])

        assert req["json"] == [{"building": "01"}, {"building": "01"}]
        assert "$ext" in shared_item

    def test_nested_ext_skips_force_included_variables(self, req, includes):
        """$ext inside force-included variables (e.g. saved response data) is sent literally."""
        del req["data"]
        saved_dict = {
            "nested": {"$ext": {"function": "nonexistent.module:should_not_run"}}
        }
        saved_list = [{"$ext": {"function": "nonexistent.module:should_not_run"}}]
        includes.variables["saved_dict"] = saved_dict
        includes.variables["saved_list"] = saved_list
        req["json"] = {
            "from_dict": ForceIncludeToken("{saved_dict}"),
            "from_list": ForceIncludeToken("{saved_list}"),
            "from_spec": {"$ext": {"function": "copy:copy", "extra_args": ["ok"]}},
        }

        mock_session = Mock(spec=requests.Session, cookies=RequestsCookieJar())
        rr = RestRequest(mock_session, req, includes)

        assert rr.request_vars["json"] == {
            "from_dict": saved_dict,
            "from_list": saved_list,
            "from_spec": "ok",
        }

    def test_nested_ext_in_params(self, req, includes):
        """Nested $ext inside REST params resolves before JSON/URL encoding."""
        req["params"] = {
            "filter": {
                "$ext": {
                    "function": "copy:copy",
                    "extra_args": [{"status": "open"}],
                }
            },
            "token": {
                "$ext": {
                    "function": "copy:copy",
                    "extra_args": ["abc123"],
                }
            },
        }

        mock_session = Mock(spec=requests.Session, cookies=RequestsCookieJar())
        rr = RestRequest(mock_session, req, includes)

        assert rr.request_vars["params"] == {
            "filter": "%7B%22status%22%3A+%22open%22%7D",
            "token": "abc123",
        }


class TestOptionalDefaults:
    @pytest.mark.parametrize("verify", (True, False))
    def test_passthrough_verify(self, req, includes, verify):
        """Should be able to pass 'verify' through to requests.request"""

        req["verify"] = verify

        args = get_request_args(req, includes)

        assert args["verify"] == verify


class TestFileBody:
    def test_file_body_format(self, req, includes):
        """Test getting file body"""

        req.pop("data")

        with tempfile.NamedTemporaryFile(encoding="utf8", mode="w") as tmpin:
            tmpin.write("OK")
            includes.variables["tmpfile_loc"] = tmpin.name

            req["file_body"] = "{tmpfile_loc}"

            args = get_request_args(req, includes)

        assert args["file_body"] == tmpin.name

    def test_file_body_content_type(self, req, includes):
        """Test inferring content type etc. works"""

        req.pop("data")
        req.pop("headers")

        with tempfile.NamedTemporaryFile(
            encoding="utf8", mode="w", suffix=".json"
        ) as tmpin:
            tmpin.write("OK")

            req["file_body"] = tmpin.name

            args = get_request_args(req, includes)

        assert args["file_body"] == tmpin.name
        assert args["headers"]["content-type"] == "application/json"

    def test_file_body_content_encoding(self, req, includes):
        """Test inferring content type etc. works"""

        req.pop("data")
        req.pop("headers")

        with tempfile.NamedTemporaryFile(
            encoding="utf8", mode="w", suffix=".tar.gz"
        ) as tmpin:
            tmpin.write("OK")

            req["file_body"] = tmpin.name

            args = get_request_args(req, includes)

        assert args["file_body"] == tmpin.name
        assert args["headers"]["content-type"] == "application/x-tar"
        assert args["headers"]["Content-Encoding"] == "gzip"

    def test_file_body_relative_path(self, req, includes, tmp_path):
        """Test resolving a relative file_body path from the test file directory"""
        req.pop("data")
        req.pop("headers")

        test_dir = tmp_path / "tests"
        test_dir.mkdir()
        test_file = test_dir / "test.yaml"
        test_file.write_text("test")

        f = test_dir / "body.json"
        f.write_text('{"ok": true}')

        includes = dataclasses.replace(includes, test_file_path=str(test_file))
        req["file_body"] = "body.json"

        args = get_request_args(req, includes)

        assert args["file_body"] == str(f)

    def test_file_body_relative_path_from_env(
        self, req, includes, tmp_path, monkeypatch
    ):
        """Test resolving a relative file_body path from TAVERN_INCLUDE"""
        req.pop("data")
        req.pop("headers")

        include_dir = tmp_path / "includes"
        include_dir.mkdir()
        f = include_dir / "body.json"
        f.write_text('{"ok": true}')

        # Change to an empty dir so the file isn't found in cwd
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("TAVERN_INCLUDE", str(include_dir))
        req["file_body"] = "body.json"

        args = get_request_args(req, includes)

        assert args["file_body"] == str(f)

    def test_file_body_not_found(self, req, includes, tmp_path, monkeypatch):
        """Test that a missing relative file_body raises an error"""
        req.pop("data")
        req.pop("headers")

        monkeypatch.chdir(tmp_path)
        req["file_body"] = "nonexistent_file.txt"

        with pytest.raises(exceptions.IncludedFileNotFoundError):
            get_request_args(req, includes)

    def test_file_body_absolute_path(self, req, includes, tmp_path):
        """Test that an absolute file_body path passes through unchanged"""
        req.pop("data")
        req.pop("headers")

        f = tmp_path / "body.json"
        f.write_text('{"ok": true}')
        req["file_body"] = str(f)

        args = get_request_args(req, includes)

        assert args["file_body"] == str(f)


class TestGetFiles:
    @pytest.fixture
    def mock_stack(self):
        return Mock(spec=ExitStack)

    def test_get_no_files(self, mock_stack, includes):
        """No files in request -> no files"""

        request_args = {}

        assert get_file_arguments(request_args, mock_stack, includes) == {}

    def test_get_empty_files_list(self, mock_stack, includes):
        """No specific files specified -> no files"""

        request_args = {"files": {}}

        assert get_file_arguments(request_args, mock_stack, includes) == {}

    def test_a_file(self, mock_stack, includes):
        """Json file should have the correct mimetype etc."""

        with tempfile.NamedTemporaryFile(suffix=".json") as tfile:
            request_args = {"files": {"file1": tfile.name}}

            file_spec = get_file_arguments(request_args, mock_stack, includes)

        file = file_spec["files"]["file1"]
        assert file.filename == os.path.basename(tfile.name)
        assert file.content_type == "application/json"

    def test_use_long_form_content_type(self, mock_stack, includes):
        """Use custom content type"""

        with tempfile.NamedTemporaryFile(suffix=".json") as tfile:
            request_args = {
                "files": {
                    "file1": {
                        "file_path": tfile.name,
                        "content_type": "abc123",
                        "content_encoding": "def456",
                    }
                }
            }

            file_spec = get_file_arguments(request_args, mock_stack, includes)

        file = file_spec["files"]["file1"]
        assert file.filename == os.path.basename(tfile.name)
        assert file.content_type == "abc123"
        assert file.content_encoding == {"Content-Encoding": "def456"}

    @pytest.mark.parametrize("suffix", ("", ".gz"))
    def test_content_encoding_without_content_type(self, mock_stack, includes, suffix):
        """Use the given encoding even if the content type can not be guessed"""

        with tempfile.NamedTemporaryFile(suffix=suffix) as tfile:
            request_args = {
                "files": {
                    "file1": {"file_path": tfile.name, "content_encoding": "def456"},
                    "file2": tfile.name,
                }
            }

            file_spec = get_file_arguments(request_args, mock_stack, includes)

        file = file_spec["files"]["file1"]
        assert file.content_type is None
        assert file.content_encoding == {"Content-Encoding": "def456"}

        file = file_spec["files"]["file2"]
        assert file.content_type is None
        assert file.content_encoding is None

    @pytest.mark.parametrize(
        "file_args",
        [
            {
                "file1": {
                    "file_path": "{tmpname}",
                    "content_type": "abc123",
                    "content_encoding": "def456",
                }
            },
            {"file1": "{tmpname}"},
        ],
    )
    def test_format_filename(self, mock_stack, includes, file_args):
        """Filenames should be formatted in short and long styles"""

        with tempfile.NamedTemporaryFile(suffix=".json") as tfile:
            includes.variables["tmpname"] = tfile.name
            request_args = {"files": {"file1": tfile.name}}

            file_spec = get_file_arguments(request_args, mock_stack, includes)

        file = file_spec["files"]["file1"]
        assert file[0] == os.path.basename(tfile.name)

    def test_grouped_file_names(self, mock_stack, includes):
        """Parse grouped names appropriately"""
        with tempfile.NamedTemporaryFile() as tfile:
            raw_yaml_args = """
                # Send file_1.txt and file_2.txt, both with name="input_files", in the multipart data.
                - form_field_name: "input_files"
                  file_path: "%FILENAME%"
                  content_type: "application/customtype"
                  content_encoding: "UTF16"
                - form_field_name: "input_files"
                  file_path: "%FILENAME%"
                  content_type: "application/json"
                """

            raw_yaml_args = raw_yaml_args.replace("%FILENAME%", tfile.name)

            file_args = yaml.safe_load(dedent(raw_yaml_args))

            request_args = {"files": file_args}

            parsed = get_file_arguments(request_args, mock_stack, includes)

            parsed_into = {
                "files": [
                    (
                        "input_files",
                        FileSendSpec(
                            os.path.basename(tfile.name),
                            mock_stack.enter_context.return_value,
                            "application/customtype",
                            {"Content-Encoding": "UTF16"},
                        ),
                    ),
                    (
                        "input_files",
                        FileSendSpec(
                            os.path.basename(tfile.name),
                            mock_stack.enter_context.return_value,
                            "application/json",
                        ),
                    ),
                ],
            }

        assert parsed_into == parsed


class TestPreparedRequest:
    def test_headers_passed_to_session_are_strings(self, req, includes):
        """All header keys and values should be strings when passed to session.request"""

        req["headers"] = {"Content-Type": "application/json", "X-Int-Val": 123}

        mock_session = Mock(spec=requests.Session, cookies=RequestsCookieJar())

        rr = RestRequest(mock_session, req, includes)

        # Inject a non-string key to verify key stringification as well
        rr._request_args["headers"][100] = "non-string-key-value"

        rr.run()

        call_kwargs = mock_session.request.call_args.kwargs
        headers = call_kwargs["headers"]

        for k, v in headers.items():
            assert isinstance(k, str), f"Header key {k!r} is not a string"
            assert isinstance(v, str), (
                f"Header value {v!r} for key {k!r} is not a string"
            )
