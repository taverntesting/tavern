"""Conversion of a plugin response object into a dict for use in Starlark."""

import logging
from typing import TYPE_CHECKING, Any

import requests

from tavern._core import exceptions

if TYPE_CHECKING:
    from tavern._plugins.grpc.request import WrappedFuture

logger: logging.Logger = logging.getLogger(__name__)

# The plugin responses which can be used from Starlark. WrappedFuture is only imported for
# type checking because the 'grpc' extra is optional - a 'type' alias is not evaluated at runtime
type StarlarkResponse = requests.Response | WrappedFuture


def create_response_struct(
    response: "StarlarkResponse | None",
    *,
    success: bool,
    request_vars: dict[str, Any],
    stage_name: str,
) -> dict[str, Any]:
    """Convert a response from running a stage into a dict of Starlark-safe values.

    The returned dict is intended to be splatted into a Starlark ``struct()`` so that
    users can write ``response.status_code`` etc.

    Args:
        response: the response from the plugin that ran the stage, if any
        success: whether the stage passed all of its verifications
        request_vars: any variables captured during the request
        stage_name: name of the stage that was run

    Returns:
        dict of response values

    Raises:
        exceptions.InvalidJSONResponseError: if the response has a JSON content type but the
            body is not valid JSON
        NotImplementedError: if the response is from a plugin which is not supported yet
    """
    base_dict: dict[str, Any] = {
        # Add "failed" so people don't have to do "if not resp.success" when people will almost certainly
        # want to do "if resp.failed" most of the time
        "failed": not success,
        "success": success,
        "request_vars": request_vars,
        "stage_name": stage_name,
    }

    if response is None:
        return base_dict

    if isinstance(response, requests.Response):
        content_type = response.headers.get("Content-Type", "")

        if "application/json" in content_type:
            try:
                body = response.json()
            except ValueError as e:
                raise exceptions.InvalidJSONResponseError(
                    f"Response from stage '{stage_name}' (status code {response.status_code}) "
                    f"had Content-Type '{content_type}' but the body was not valid JSON: {e}"
                ) from e
        else:
            body = response.content

        base_dict.update(
            {
                "status_code": response.status_code,
                "body": body,
                # Plain dicts, because Starlark cannot read the requests types. A dict is not
                # case insensitive, so make the header names predictable
                "headers": {k.lower(): v for k, v in response.headers.items()},
                "cookies": requests.utils.dict_from_cookiejar(response.cookies),
            }
        )
        return base_dict

    if (grpc_values := _grpc_response_values(response)) is not None:
        base_dict.update(grpc_values)
        return base_dict

    raise NotImplementedError(
        f"MQTT, GraphQL, etc. are not supported yet. Got {type(response)}"
    )


def _grpc_response_values(response: "StarlarkResponse") -> dict[str, Any] | None:
    """Convert a gRPC response into a dict of Starlark-safe values.

    The keys have the same names as the ones in the 'grpc_response' block of a stage.

    Returns:
        dict of response values, or None if this is not a gRPC response
    """
    try:
        import grpc
        from google.protobuf import json_format
        from google.protobuf.message import DecodeError

        from tavern._plugins.grpc.request import WrappedFuture
        from tavern._plugins.grpc.response import get_error_details, message_to_dict
    except ImportError:
        # The 'grpc' extra is not installed, so this cannot be a gRPC response
        return None

    if not isinstance(response, WrappedFuture):
        return None

    call = response.response

    try:
        body = message_to_dict(call.result())
    except grpc.RpcError:
        # A non-OK response has no message attached to it
        # TODO: 'retry_until: response.body["key"] == ...' is an EvalError when this is None, which
        #  stops the retries, eg if the server is still starting. HTTP connection errors are retried
        body = None

    try:
        details = get_error_details(call) or []
    except (ValueError, json_format.Error, TypeError, DecodeError) as e:
        # The details do not match the status, are of a type which was never loaded, or are corrupt
        logger.warning(
            "Could not decode the error details of the response from '%s': %s",
            response.service_name,
            e,
        )
        details = []

    return {
        "status": call.code().name,
        "error_message": call.details() or "",
        "body": body,
        "details": details,
    }
