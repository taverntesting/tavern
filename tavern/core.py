import os
from contextlib import ExitStack

import pytest
from pytest import ExitCode

from tavern._core import exceptions
from tavern._core.schema.files import wrapfile
from tavern._core.strict_util import valid_keys


def _get_or_wrap_global_cfg(stack: ExitStack, tavern_global_cfg: dict | str) -> str:
    """
    Try to parse global configuration from given argument.

    Args:
        stack: context stack for wrapping file if a dictionary is given
        tavern_global_cfg: path to a file or a dictionary with configuration.

    Returns:
        path to global config file

    Raises:
        InvalidSettingsError: If global config was not of the right type or a given path
            does not exist
    """

    if isinstance(tavern_global_cfg, str):
        if not os.path.exists(tavern_global_cfg):
            raise exceptions.InvalidSettingsError(
                f"global config file '{tavern_global_cfg}' does not exist"
            )
        global_filename = tavern_global_cfg
    elif isinstance(tavern_global_cfg, dict):
        global_filename = stack.enter_context(wrapfile(tavern_global_cfg))
    else:
        raise exceptions.InvalidSettingsError(
            f"Invalid format for global settings - must be dict or path to settings file, was {type(tavern_global_cfg)}"
        )

    return global_filename


def run(  # noqa: PLR0917  # public API - keep args positional
    in_file: str,
    tavern_global_cfg: dict | str | None = None,
    tavern_mqtt_backend: str | None = None,
    tavern_http_backend: str | None = None,
    tavern_grpc_backend: str | None = None,
    tavern_strict: bool | str | list[str] | None = None,
    pytest_args: list | None = None,
) -> ExitCode | int:
    """Run all tests contained in a file using pytest.main()

    Args:
        in_file: file to run tests on
        tavern_global_cfg: Extra global config
        tavern_mqtt_backend: name of MQTT plugin to use. If not
            specified, uses tavern-mqtt
        tavern_http_backend: name of HTTP plugin to use. If not
            specified, use tavern-http
        tavern_grpc_backend: name of GRPC plugin to use. If not
            specified, use tavern-grpc
        tavern_strict: Strictness of checking for responses, either True to be
            strict about everything or one or more options such as 'headers:on'.
            See documentation for details
        pytest_args: List of extra arguments to pass directly
            to Pytest as if they were command line arguments

    Returns:
        Whether ALL tests passed or not
    """

    pytest_args = pytest_args or []
    pytest_args += [in_file]

    if tavern_mqtt_backend:
        pytest_args += ["--tavern-mqtt-backend", tavern_mqtt_backend]
    if tavern_http_backend:
        pytest_args += ["--tavern-http-backend", tavern_http_backend]
    if tavern_grpc_backend:
        pytest_args += ["--tavern-grpc-backend", tavern_grpc_backend]
    if tavern_strict:
        if tavern_strict is True:
            tavern_strict = [f"{key}:on" for key in valid_keys]
        elif not isinstance(tavern_strict, list):
            tavern_strict = [tavern_strict]
        pytest_args += ["--tavern-strict", *tavern_strict]

    with ExitStack() as stack:
        if tavern_global_cfg:
            global_filename = _get_or_wrap_global_cfg(stack, tavern_global_cfg)
            pytest_args += ["--tavern-global-cfg", global_filename]
        return pytest.main(args=pytest_args)
