import dataclasses
import functools
import json
import logging

from box import Box

from tavern._core import exceptions
from tavern._core.dict_util import format_keys
from tavern._core.pydantic_models import GRPCRequestSpec
from tavern._core.pytest.config import TestConfig
from tavern._plugins.grpc.client import GRPCCallFuture, GRPCClient
from tavern.request import BaseRequest

logger: logging.Logger = logging.getLogger(__name__)


def get_grpc_args(rspec: dict, test_block_config: TestConfig) -> dict:
    """Format GRPC request args"""

    fspec = format_keys(rspec, test_block_config.variables)

    # FIXME: Clarify 'json' and 'body' for grpc requests
    # FIXME 2: also it should allow proto text format. Maybe binary.
    if "json" in rspec:
        if "body" in rspec:
            raise exceptions.BadSchemaError(
                "Can only specify one of 'body' or 'json' in GRPC request"
            )

        fspec["body"] = json.dumps(fspec.pop("json"))

    return fspec


@dataclasses.dataclass
class WrappedFuture:
    """The result of running a GRPCRequest

    Attributes:
        response: the call to the server. It is not necessarily finished - getting the status
            or the result from it waits for the server to respond
        service_name: full name of the method that was called, e.g.
            'helloworld.v1.Greeter/SayHello'. Used to look up the type of the response message
    """

    response: GRPCCallFuture
    service_name: str


class GRPCRequest(BaseRequest):
    """Wrapper for a single GRPC request on a client

    Similar to RestRequest, publishes a single message.
    """

    def __init__(
        self, client: GRPCClient, request_spec: dict, test_block_config: TestConfig
    ) -> None:
        GRPCRequestSpec.validate_keys(request_spec)

        grpc_args = get_grpc_args(request_spec, test_block_config)

        self._prepared = functools.partial(client.call, **grpc_args)

        try:
            self._service_name = grpc_args["service"]
        except KeyError as e:
            raise exceptions.BadSchemaError("No service specified in request") from e

        # Need to do this here because get_publish_args will modify the original
        # input, which we might want to use to format. No error handling because
        # all the error handling is done in the previous call
        self._original_request_vars = format_keys(
            request_spec, test_block_config.variables
        )

    def run(self) -> WrappedFuture:
        try:
            return WrappedFuture(
                response=self._prepared(), service_name=self._service_name
            )
        except ValueError as e:
            logger.exception("Error executing request")
            raise exceptions.GRPCRequestException from e

    @property
    def request_vars(self) -> Box:
        return Box(self._original_request_vars)
