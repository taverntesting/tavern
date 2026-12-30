import copy
import dataclasses
import logging
import ssl
import threading
import time
from collections.abc import Mapping, MutableMapping
from queue import Empty, Full, Queue
from typing import Any

import paho.mqtt.client as paho
from paho.mqtt.client import MQTTMessageInfo

from tavern._core import exceptions
from tavern._core.pydantic_models import (
    MQTTAuthArgs,
    MQTTClientArgs,
    MQTTClientTopLevel,
    MQTTConnectArgs,
    MQTTSSLContextArgs,
    MQTTTLSArgs,
)

# MQTT error values
_err_vals = {
    -1: "MQTT_ERR_AGAIN",
    0: "MQTT_ERR_SUCCESS",
    1: "MQTT_ERR_NOMEM",
    2: "MQTT_ERR_PROTOCOL",
    3: "MQTT_ERR_INVAL",
    4: "MQTT_ERR_NO_CONN",
    5: "MQTT_ERR_CONN_REFUSED",
    6: "MQTT_ERR_NOT_FOUND",
    7: "MQTT_ERR_CONN_LOST",
    8: "MQTT_ERR_TLS",
    9: "MQTT_ERR_PAYLOAD_SIZE",
    10: "MQTT_ERR_NOT_SUPPORTED",
    11: "MQTT_ERR_AUTH",
    12: "MQTT_ERR_ACL_DENIED",
    13: "MQTT_ERR_UNKNOWN",
    14: "MQTT_ERR_ERRNO",
    15: "MQTT_ERR_QUEUE_SIZE",
}

logger: logging.Logger = logging.getLogger(__name__)


@dataclasses.dataclass
class _Subscription:
    topic: str
    subscribed: bool = False

    # Arbitrary number, could just be 1 and only accept 1 message per stages
    # but we might want to raise an error if more than 1 message is received
    # during a test stage.
    queue: Queue = dataclasses.field(default_factory=lambda: Queue(maxsize=30))


def check_file_exists(key, filename) -> None:
    try:
        with open(filename, encoding="utf-8"):
            pass
    except OSError as e:
        raise exceptions.MQTTTLSError(f"Couldn't load '{key}' from '{filename}'") from e


def _handle_tls_args(
    tls_args: MutableMapping,
) -> Mapping | None:
    """Make sure TLS options are valid"""

    if not tls_args:
        return None

    # This is not an argument to tls_set, so it has to be removed
    if not tls_args.pop("enable", True):
        # if enable=false, return immediately
        return None

    _check_and_update_common_tls_args(tls_args, ["certfile", "keyfile", "ca_certs"])

    return tls_args


def _handle_ssl_context_args(
    ssl_context_args: MutableMapping,
) -> Mapping | None:
    """Make sure SSL Context options are valid"""
    if not ssl_context_args:
        return None

    _check_and_update_common_tls_args(
        ssl_context_args, ["certfile", "keyfile", "ca_certs"]
    )

    return ssl_context_args


def _check_and_update_common_tls_args(
    tls_args: MutableMapping, check_file_keys: list[str]
) -> None:
    """Checks common args between ssl/tls args"""

    # could be moved to schema validation stage
    for key in check_file_keys:
        if key in tls_args:
            check_file_exists(key, tls_args[key])

    if "keyfile" in tls_args and "certfile" not in tls_args:
        raise exceptions.MQTTTLSError(
            "If specifying a TLS keyfile, a certfile also needs to be specified"
        )

    for key in ["cert_reqs", "tls_version"]:
        if key not in tls_args:
            logger.debug("No %s specified in TLS arguments", key)
            continue

        try:
            tls_args[key] = getattr(ssl, tls_args[key])
        except AttributeError as e:
            raise exceptions.MQTTTLSError(
                f"Error getting {key} from "
                f"ssl module - ssl module had no attribute '{tls_args[key]}'. Check the "
                "documentation for the version of python you're using to see "
                "if this a valid option."
            ) from e


def _make_ssl_context(ssl_context_args: Mapping) -> ssl.SSLContext:
    """Create an SSLContext from the 'ssl_context' block"""
    if "tls_version" in ssl_context_args:
        # User explicitly specified tls_version, use it
        context = ssl.SSLContext(ssl_context_args["tls_version"])
    else:
        # Use create_default_context which handles protocol selection
        context = ssl.create_default_context()

    certfile = ssl_context_args.get("certfile")
    keyfile = ssl_context_args.get("keyfile")
    password = ssl_context_args.get("password")

    # Configure context
    if certfile is not None:
        context.load_cert_chain(certfile, keyfile, password)

    cert_reqs = ssl_context_args.get("cert_reqs")
    if cert_reqs == ssl.CERT_NONE and hasattr(context, "check_hostname"):
        context.check_hostname = False

    context.verify_mode = ssl.CERT_REQUIRED if cert_reqs is None else cert_reqs

    ca_certs = ssl_context_args.get("ca_certs")
    if ca_certs is not None:
        context.load_verify_locations(ca_certs)
    else:
        context.load_default_certs()

    ciphers = ssl_context_args.get("ciphers")
    if ciphers is not None:
        context.set_ciphers(ciphers)

    alpn_protocols = ssl_context_args.get("alpn_protocols")
    if alpn_protocols is not None:
        context.set_alpn_protocols(alpn_protocols)

    return context


class MQTTClient:
    def __init__(self, **kwargs) -> None:
        sanitised_kwargs = copy.deepcopy(kwargs)
        if auth := kwargs.get("auth"):
            if "password" in auth:
                sanitised_kwargs["auth"]["password"] = "******"  # noqa

        logger.debug("Initialising MQTT client with %s", sanitised_kwargs)

        # check main block first
        MQTTClientTopLevel.validate_keys(kwargs)

        # then check constructor/connect/tls_set args
        self._client_args = kwargs.pop("client", {})
        MQTTClientArgs.validate_keys(self._client_args)

        self._connect_args = kwargs.pop("connect", {})
        MQTTConnectArgs.validate_keys(self._connect_args)

        self._auth_args = kwargs.pop("auth", {})
        if self._auth_args:
            MQTTAuthArgs.validate_keys(self._auth_args)

        if "host" not in self._connect_args:
            msg = "Need 'host' in 'connect' block for mqtt"
            raise exceptions.MissingKeysError(msg)

        self._connect_timeout = self._connect_args.pop("timeout", 3)

        # If there is any tls or ssl_context kwarg, configure tls encryption
        file_tls_args = kwargs.pop("tls", {})
        file_ssl_context_args = kwargs.pop("ssl_context", {})

        if file_tls_args and file_ssl_context_args:
            msg = (
                "'tls' and 'ssl_context' are both specified but are mutually exclusive"
            )
            raise exceptions.MQTTTLSError(msg)

        MQTTTLSArgs.validate_keys(file_tls_args)
        self._tls_args = _handle_tls_args(file_tls_args)
        logger.debug(
            "TLS is %s", "enabled" if self._tls_args is not None else "disabled"
        )

        # If there is any SSL kwarg, enable tls through the SSL context
        MQTTSSLContextArgs.validate_keys(file_ssl_context_args)
        self._ssl_context_args = _handle_ssl_context_args(file_ssl_context_args)

        logger.debug("Paho client args: %s", self._client_args)
        try:
            self._client = paho.Client(**self._client_args)
        except ValueError as e:
            raise exceptions.MQTTError(f"Invalid 'client' block for mqtt: {e}") from e
        self._client.enable_logger()

        if self._auth_args:
            logger.debug("authenticating as '%s'", self._auth_args.get("username"))
            self._client.username_pw_set(**self._auth_args)

        self._client.on_message = self._on_message
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_connect_fail = self._on_connect_fail
        self._client.on_socket_open = self._on_socket_open
        self._client.on_socket_close = self._on_socket_close

        if self._tls_args is not None:
            try:
                self._client.tls_set(**self._tls_args)
            except (OSError, ValueError) as e:
                # incorrect cipher, invalid certificate, etc. SSLError is an OSError
                raise exceptions.MQTTTLSError(f"Error enabling TLS: {e}") from e

        if self._ssl_context_args:
            try:
                context = _make_ssl_context(self._ssl_context_args)
            except (OSError, ValueError) as e:
                raise exceptions.MQTTTLSError(
                    f"Error creating SSL context from 'ssl_context' block: {e}"
                ) from e

            self._client.tls_set_context(context)

            if self._ssl_context_args.get("cert_reqs") != ssl.CERT_NONE:
                # Default to secure, sets context.check_hostname attribute
                # if available
                self._client.tls_insecure_set(False)
            else:
                # But with ssl.CERT_NONE, we can not check_hostname
                self._client.tls_insecure_set(True)

        # Topics to subscribe to - mapping of subscription message id to subscription object
        self._subscribed: dict[int, _Subscription] = {}
        # Lock to ensure there is no race condition when subscribing
        self._subscribe_lock = threading.RLock()
        # callback
        self._client.on_subscribe = self._on_subscribe

        # Mapping of topic -> subscription id, for indexing into self._subscribed
        self._subscription_mappings: dict[str, int] = {}
        self._userdata = {
            "_subscription_mappings": self._subscription_mappings,
            "_subscribed": self._subscribed,
            # Set to the reason given by the broker once it has replied
            "_connect_result": "no response from broker",
        }
        self._client.user_data_set(self._userdata)

    @staticmethod
    def _on_message(
        client, userdata: Mapping[str, Any], message: paho.MQTTMessage
    ) -> None:
        """Add any messages received to the queue

        Todo:
            If the queue is full trigger an error in main thread somehow
        """

        logger.info("Received mqtt message on %s", message.topic)

        try:
            for sub_topic, sub_id in userdata["_subscription_mappings"].items():
                if paho.topic_matches_sub(sub_topic, message.topic):
                    userdata["_subscribed"][sub_id].queue.put(message, timeout=1)
                    break
            else:
                # This runs in paho's network thread, which an exception would stop
                logger.error(
                    "Message received on unregistered topic: %s", message.topic
                )
        except Full:
            logger.exception("message queue full")

    @staticmethod
    def _on_connect(client, userdata, flags, rc: int) -> None:
        userdata["_connect_result"] = paho.connack_string(rc)
        logger.debug(
            "Client '%s' connected to the broker with result code '%s'",
            client._client_id.decode(),
            paho.connack_string(rc),
        )

    @staticmethod
    def _on_disconnect(client, userdata, rc: int) -> None:
        if rc == paho.CONNACK_ACCEPTED:
            logger.debug(
                "Client '%s' successfully disconnected from the broker with result code '%s'",
                client._client_id.decode(),
                paho.connack_string(rc),
            )
        else:
            logger.warning(
                "Client %s failed to disconnect cleanly due to %s, possibly from a network error",
                client._client_id.decode(),
                paho.connack_string(rc),
            )

    @staticmethod
    def _on_connect_fail(client, userdata) -> None:
        logger.error(
            "Failed to connect client '%s' to the broker", client._client_id.decode()
        )

    @staticmethod
    def _on_socket_open(client, userdata, socket) -> None:
        logger.debug("MQTT socket opened")

    @staticmethod
    def _on_socket_close(client, userdata, socket) -> None:
        logger.debug("MQTT socket closed")

    def message_received(
        self, topic: str, timeout: float | int = 1
    ) -> paho.MQTTMessage | None:
        """Check that a message is in the message queue

        Args:
            topic: topic to fetch message for
            timeout: How long to wait before signalling that the message
                was not received.

        Returns:
            the message, if one was received, otherwise None

        Todo:
            Allow regexes for topic names? Better validation for mqtt payloads
        """

        try:
            with self._subscribe_lock:
                queue = self._subscribed[self._subscription_mappings[topic]].queue
        except KeyError as e:
            raise exceptions.MQTTTopicException(f"Unregistered topic: {topic}") from e

        try:
            msg = queue.get(block=True, timeout=timeout)
        except Empty:
            logger.error("Message not received after %d seconds", timeout)
            return None

        return msg

    def publish(
        self,
        topic: str,
        payload: bytearray | bytes | float | str | None = None,
        qos: int | None = None,
        retain: bool | None = None,
    ) -> MQTTMessageInfo:
        """publish message using paho library"""
        self._wait_for_subscriptions()

        logger.debug("Publishing on '%s'", topic)

        kwargs: dict[str, Any] = {}
        if qos is not None:
            kwargs["qos"] = qos
        if retain is not None:
            kwargs["retain"] = retain
        msg = self._client.publish(topic, payload, **kwargs)

        # Wait for 2*connect timeout which should be plenty to publish the message even with qos 2
        # TODO: configurable
        try:
            msg.wait_for_publish(self._connect_timeout * 2)
        except (RuntimeError, ValueError) as e:
            raise exceptions.MQTTError(f"could not publish message: {e}") from e

        if not msg.is_published():
            if msg.rc == paho.MQTT_ERR_SUCCESS:
                raise exceptions.MQTTError(
                    f"timed out after {self._connect_timeout * 2} seconds waiting for message to be published"
                )
            raise exceptions.MQTTError(
                "err {:s}: {:s}".format(
                    _err_vals.get(msg.rc, "unknown"), paho.error_string(msg.rc)
                )
            )

        return msg

    def _wait_for_subscriptions(self) -> None:
        """Wait for all pending subscriptions to finish"""
        logger.debug("Checking subscriptions")

        def not_finished_subscribing_to():
            """Get topic names for topics which have not finished subcribing to"""
            return [i.topic for i in self._subscribed.values() if not i.subscribed]

        to_wait_for = not_finished_subscribing_to()

        if to_wait_for:
            elapsed = 0.0
            while elapsed < self._connect_timeout:
                # TODO
                # configurable?
                time.sleep(0.25)
                elapsed += 0.25

                to_wait_for = not_finished_subscribing_to()

                if not to_wait_for:
                    break

                logger.debug(
                    "Not finished subscribing to '%s' after %.2f seconds",
                    to_wait_for,
                    elapsed,
                )

            if to_wait_for:
                logger.warning(
                    "Did not finish subscribing to '%s' before publishing - going ahead anyway",
                    to_wait_for,
                )

        if not to_wait_for:
            logger.debug("Finished subscribing to all topics")

    def subscribe(self, topic: str, *args, **kwargs) -> None:
        """Subscribe to topic

        should be called for every expected message in mqtt_response
        """
        logger.debug("Subscribing to topic '%s'", topic)

        try:
            (status, mid) = self._client.subscribe(topic, *args, **kwargs)
        except ValueError as e:
            raise exceptions.MQTTError(f"Error subscribing to '{topic}': {e}") from e

        if status == 0:
            with self._subscribe_lock:
                self._subscription_mappings[topic] = mid
                self._subscribed[mid] = _Subscription(topic)
        else:
            raise exceptions.MQTTError(
                f"Error subscribing to '{topic}' (err code {status})"
            )

    def unsubscribe_all(self) -> None:
        """Unsubscribe from all topics"""
        with self._subscribe_lock:
            for subscription in self._subscribed.values():
                self._client.unsubscribe(subscription.topic)

    def _on_subscribe(self, client, userdata, mid: int, granted_qos) -> None:
        with self._subscribe_lock:
            if mid in self._subscribed:
                self._subscribed[mid].subscribed = True
                logger.debug(
                    "Successfully subscribed to '%s'", self._subscribed[mid].topic
                )
            else:
                logger.debug("Only tracking: %s", self._subscribed.keys())
                logger.warning(
                    "Got SUBACK message with mid '%s', but did not recognise that mid - will try later",
                    mid,
                )

    def __enter__(self) -> "MQTTClient":
        logger.debug("Connecting to %s", self._connect_args)

        try:
            self._client.connect_async(**self._connect_args)
        except ValueError as e:
            raise exceptions.MQTTError(f"Invalid 'connect' block for mqtt: {e}") from e
        self._client.loop_start()

        elapsed = 0.0

        while elapsed < self._connect_timeout:
            if self._client.is_connected():
                logger.debug("Connected to broker at %s", self._connect_args["host"])
                return self
            else:
                logger.debug("Not connected after %s seconds - waiting", elapsed)

            # TODO
            # configurable?
            time.sleep(0.25)
            elapsed += 0.25

        self._disconnect()
        logger.error(
            "Could not connect to broker after %s seconds", self._connect_timeout
        )
        raise exceptions.MQTTError(
            f"Could not connect to broker after {self._connect_timeout} seconds: {self._userdata['_connect_result']}"
        )

    def __exit__(self, *args) -> None:
        self._disconnect()

    def _disconnect(self) -> None:
        self._client.disconnect()
        self._client.loop_stop()
