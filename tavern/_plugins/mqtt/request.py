import functools
import json
import logging

from box.box import Box

from tavern._core import exceptions
from tavern._core.dict_util import format_keys
from tavern._core.extfunctions import update_from_ext
from tavern._core.pydantic_models import MQTTRequestSpec
from tavern._core.pytest.config import TestConfig
from tavern._core.report import attach_yaml
from tavern._plugins.mqtt.client import MQTTClient
from tavern.request import BaseRequest

logger: logging.Logger = logging.getLogger(__name__)


def get_publish_args(rspec: dict, test_block_config: TestConfig) -> dict:
    """Format mqtt request args and update using ext functions"""

    fspec = format_keys(rspec, test_block_config.variables)

    if "json" in fspec:
        if "payload" in fspec:
            raise exceptions.BadSchemaError(
                "Can only specify one of 'payload' or 'json' in MQTT request"
            )

        update_from_ext(fspec, ["json"])

        try:
            fspec["payload"] = json.dumps(fspec.pop("json"))
        except (TypeError, ValueError) as e:
            raise exceptions.BadSchemaError(
                f"Unable to convert 'json' in MQTT request to json: {e}"
            ) from e

    return fspec


class MQTTRequest(BaseRequest):
    """Wrapper for a single mqtt request on a client

    Similar to RestRequest, publishes a single message.
    """

    def __init__(
        self, client: MQTTClient, rspec: dict, test_block_config: TestConfig
    ) -> None:
        MQTTRequestSpec.validate_keys(rspec)

        publish_args = get_publish_args(rspec, test_block_config)

        self._publish_args = publish_args
        self._prepared = functools.partial(client.publish, **publish_args)

        # Need to do this here because get_publish_args will modify the original
        # input, which we might want to use to format. No error handling because
        # all the error handling is done in the previous call
        self._original_publish_args = format_keys(rspec, test_block_config.variables)

        # TODO
        # From paho:
        # > raise TypeError('payload must be a string, bytearray, int, float or None.')
        # Need to be able to take all of these somehow, and also match these
        # against any payload received on the topic

    def run(self):
        attach_yaml(
            self._original_publish_args,
            name="mqtt_request",
        )

        try:
            return self._prepared()
        except (ValueError, TypeError) as e:
            logger.exception("Error publishing")
            raise exceptions.MQTTRequestException(f"Error publishing: {e}") from e

    @property
    def request_vars(self) -> Box:
        return Box(self._original_publish_args)
