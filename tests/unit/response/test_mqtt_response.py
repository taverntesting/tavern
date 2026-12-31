import random
import re
import threading
from unittest.mock import Mock, patch

import hypothesis
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from tavern._core import exceptions
from tavern._core.loader import ANYTHING
from tavern._core.strict_util import StrictLevel
from tavern._plugins.mqtt.client import MQTTClient
from tavern._plugins.mqtt.response import MQTTResponse


def test_nothing_returned_fails(includes):
    """Raises an error if no message was received"""
    fake_client = Mock(spec=MQTTClient, message_received=Mock(return_value=None))

    expected = {"mqtt_responses": [{"topic": "/a/b/c", "payload": "hello"}]}

    verifier = MQTTResponse(
        fake_client,
        "Test stage",
        expected,
        includes.with_strictness(StrictLevel.all_on()),
    )

    with pytest.raises(exceptions.TestFailError):
        verifier.verify(expected)

    assert not verifier.received_messages


class FakeMessage:
    def __init__(self, returned):
        self.topic = returned["topic"]
        self.payload = returned["payload"].encode("utf8")
        self.timestamp = 0


class TestResponse:
    @staticmethod
    def _get_fake_verifier(expected, fake_messages, includes):
        """Given a list of messages, return a mocked version of the MQTT
        response verifier which will take messages off the front of this list as
        if they were published

        This mocks it as if all messages were returned in order, which they
        might not have been...?
        """
        if not isinstance(fake_messages, list):
            pytest.fail("Need to pass a list of messages")

        msg_lock = threading.RLock()

        responses: dict[str, list[FakeMessage]] = {
            message.topic: [] for message in fake_messages
        }
        for message in fake_messages:
            responses[message.topic].append(message)

        def yield_all_messages():
            def inner(topic, timeout):
                try:
                    msg_lock.acquire()

                    r = responses[topic]
                    if len(r) == 0:
                        return None

                    return r.pop(random.randint(0, len(r) - 1))
                finally:
                    msg_lock.release()

            return inner

        fake_client = Mock(
            spec=MQTTClient,
            message_received=yield_all_messages(),
        )

        if not isinstance(expected, list):
            expected = [expected]

        return MQTTResponse(
            fake_client, "Test stage", {"mqtt_responses": expected}, includes
        )

    def test_message_on_same_topic_fails(self, includes):
        """Correct topic, wrong message"""

        expected = {"topic": "/a/b/c", "payload": "hello"}

        fake_message = FakeMessage({"topic": "/a/b/c", "payload": "goodbye"})

        verifier = self._get_fake_verifier(expected, [fake_message], includes)

        with pytest.raises(exceptions.TestFailError):
            verifier.verify(expected)

        assert len(verifier.received_messages) == 1
        assert verifier.received_messages[0].topic == fake_message.topic

    def test_warnings_from_every_topic_reported(self, includes):
        """Each topic's warnings are in the error once, even with a '%' in the payload"""

        expected = [
            {"topic": "/a/b/c", "payload": "hello"},
            {"topic": "/d/e/f", "payload": "hello"},
        ]
        fake_messages = [
            FakeMessage({"topic": "/a/b/c", "payload": "50% done"}),
            FakeMessage({"topic": "/d/e/f", "payload": "goodbye"}),
        ]

        verifier = self._get_fake_verifier(expected, fake_messages, includes)

        with pytest.raises(exceptions.TestFailError) as exc_info:
            verifier.verify(expected)

        message = str(exc_info.value)
        assert (
            message.count("Got unexpected payload on topic '/a/b/c': '50% done'") == 1
        )
        assert message.count("Got unexpected payload on topic '/d/e/f': 'goodbye'") == 1

    @pytest.mark.parametrize(
        "expected_json, payload",
        [
            ([1, {"id": 2}], '[1, {"id": 2}]'),
            (5, "5"),
            ("hello", '"hello"'),
            (False, "false"),
        ],
    )
    def test_json_other_than_object(self, includes, expected_json, payload):
        """'json' can be any json value, not only an object"""

        expected = {"topic": "/a/b/c", "json": expected_json}
        fake_message = FakeMessage({"topic": "/a/b/c", "payload": payload})

        verifier = self._get_fake_verifier(expected, [fake_message], includes)

        verifier.verify(expected)

        assert len(verifier.received_messages) == 1

    def test_json_list_mismatch_fails(self, includes):
        """A list with different items is reported as a normal test failure"""

        expected = {"topic": "/a/b/c", "json": [1, 2]}
        fake_message = FakeMessage({"topic": "/a/b/c", "payload": "[1, 3]"})

        verifier = self._get_fake_verifier(expected, [fake_message], includes)

        with pytest.raises(exceptions.TestFailError):
            verifier.verify(expected)

    def test_multiple_json_on_same_topic(self, includes):
        """A message is checked against every json block for its topic"""

        expected = [
            {"topic": "/a/b/c", "json": {"id": 1}},
            {"topic": "/a/b/c", "json": {"id": 2}},
        ]
        fake_messages = [
            FakeMessage({"topic": "/a/b/c", "payload": '{"id": 2}'}),
            FakeMessage({"topic": "/a/b/c", "payload": '{"id": 1}'}),
        ]

        verifier = self._get_fake_verifier(expected, fake_messages, includes)

        verifier.verify(expected)

        assert len(verifier.received_messages) == 2

    def test_json_bool_does_not_match_number(self, includes):
        """A 0 in the payload is not the same as an expected false"""

        expected = {"topic": "/a/b/c", "json": {"a": False}}
        fake_message = FakeMessage({"topic": "/a/b/c", "payload": '{"a": 0}'})

        verifier = self._get_fake_verifier(expected, [fake_message], includes)

        with pytest.raises(exceptions.TestFailError):
            verifier.verify(expected)

    def test_correct_message(self, includes):
        """Both correct matches"""

        expected = {"topic": "/a/b/c", "payload": "hello"}

        fake_message = FakeMessage(expected)

        verifier = self._get_fake_verifier(expected, [fake_message], includes)

        verifier.verify(expected)

        assert len(verifier.received_messages) == 1
        assert verifier.received_messages[0].topic == fake_message.topic

    @pytest.mark.parametrize("n_messages", (1, 2))
    def test_ext_function_called_save(self, includes, n_messages: int):
        """Make sure that it calls ext functions appropriately on individual MQTT
        responses and saved the response"""
        expecteds = []
        fake_messages = []
        for i in range(n_messages):
            expected = {
                "topic": f"/a/b/c/{i + 1}",
                "payload": "hello",
                "save": {
                    "$ext": {"function": f"function_name_{i + 1}"},
                },
            }

            fake_message = FakeMessage(expected)

            expecteds += [expected]
            fake_messages += [fake_message]

        verifier = self._get_fake_verifier(expecteds, fake_messages, includes)

        def fake_get_wrapped_response():
            def wrap(ext):
                def actual(response, *args, **kwargs):
                    match = re.match(r"function_name_(?P<idx>\d+)", ext["function"])
                    assert match
                    message_number = match.group("idx")
                    return {f"saved_topic_{message_number}": response.topic}

                return actual

            return wrap

        with patch(
            "tavern.response.get_wrapped_response_function",
            new_callable=fake_get_wrapped_response,
        ):
            saved = verifier.verify(None)

        assert len(verifier.received_messages) == n_messages

        for i in range(n_messages):
            assert verifier.received_messages[i].topic == fake_messages[i].topic

            assert len(saved) == n_messages

            assert saved[f"saved_topic_{i + 1}"] == expecteds[i]["topic"]

    def test_correct_message_eventually(self, includes):
        """One wrong messge, then the correct one"""

        expected = {"topic": "/a/b/c", "payload": "hello"}

        fake_message_good = FakeMessage(expected)
        fake_message_bad = FakeMessage({"topic": "/a/b/c", "payload": "goodbye"})

        verifier = self._get_fake_verifier(
            expected, [fake_message_bad, fake_message_good], includes
        )

        verifier.verify(expected)

        assert len(verifier.received_messages) >= 1
        received_topics = [m.topic for m in verifier.received_messages]
        assert fake_message_good.topic in received_topics

    def test_unexpected_fail(self, includes):
        """Messages marked unexpected fail test"""

        expected = {"topic": "/a/b/c", "payload": "hello", "unexpected": True}

        fake_message = FakeMessage(expected)

        verifier = self._get_fake_verifier(expected, [fake_message], includes)

        with pytest.raises(exceptions.TestFailError):
            verifier.verify(expected)

        assert len(verifier.received_messages) == 1
        assert verifier.received_messages[0].topic == fake_message.topic

    @pytest.mark.parametrize(
        "expected_block, payload",
        [
            ({"json": {"status": "error"}}, '{"status": "error"}'),
            ({"payload": ANYTHING}, "hello"),
            ({}, ""),
        ],
    )
    def test_unexpected_fail_shows_received(self, includes, expected_block, payload):
        """The received message is reported whichever way it was matched"""

        expected = {"topic": "/a/b/c", "unexpected": True, **expected_block}
        fake_message = FakeMessage({"topic": "/a/b/c", "payload": payload})

        verifier = self._get_fake_verifier(expected, [fake_message], includes)

        shown = expected_block.get("json", payload)
        with pytest.raises(
            exceptions.TestFailError,
            match=re.escape(f"Got '{shown}' on topic '/a/b/c' marked as unexpected"),
        ):
            verifier.verify(expected)

    @given(st.permutations([0, 1, 2]))
    @settings(
        max_examples=10,
        suppress_health_check=[hypothesis.HealthCheck.function_scoped_fixture],
    )
    def test_multiple_messages(self, includes, perm: list[int]):
        """One wrong message, two correct ones"""

        expected = [
            {"topic": "/a/b/c", "payload": "hello"},
            {"topic": "/d/e/f", "payload": "hellog"},
        ]

        fake_message_good_1 = FakeMessage(expected[0])
        fake_message_good_2 = FakeMessage(expected[1])
        fake_message_bad = FakeMessage({"topic": "/a/b/c", "payload": "goodbye"})

        base_messages = [fake_message_bad, fake_message_good_1, fake_message_good_2]
        messages = [base_messages[i] for i in perm]

        verifier = self._get_fake_verifier(
            expected,
            messages,
            includes,
        )

        verifier.verify(expected)

        assert len(verifier.received_messages) >= 2
        received_topics = [m.topic for m in verifier.received_messages]
        assert fake_message_good_1.topic in received_topics
        assert fake_message_good_2.topic in received_topics

    @given(st.permutations([0, 1]))
    @settings(
        max_examples=10,
        suppress_health_check=[hypothesis.HealthCheck.function_scoped_fixture],
    )
    def test_different_order(self, includes, perm):
        """Messages coming in a different order"""

        expected = [
            {"topic": "/a/b/c", "payload": "hello"},
            {"topic": "/d/e/f", "payload": "hellog"},
        ]

        fake_message_good_1 = FakeMessage(expected[0])
        fake_message_good_2 = FakeMessage(expected[1])

        base_messages = [fake_message_good_1, fake_message_good_2]
        messages = [base_messages[i] for i in perm]

        verifier = self._get_fake_verifier(expected, messages, includes)

        verifier.verify(expected)

        assert len(verifier.received_messages) == 2
        received_topics = [m.topic for m in verifier.received_messages]
        assert fake_message_good_1.topic in received_topics
        assert fake_message_good_2.topic in received_topics

    @pytest.mark.parametrize(
        "payload",
        (
            (
                "!anything",
                ANYTHING,
            ),
            (
                "null",
                None,
            ),
            (
                "goog",
                "goog",
            ),
        ),
    )
    @given(st.permutations([0, 1]))
    @settings(
        max_examples=10,
        suppress_health_check=[hypothesis.HealthCheck.function_scoped_fixture],
    )
    def test_same_topic(self, includes, payload, perm):
        """Messages coming in a different order"""

        expected = [
            {"topic": "/a/b/c", "payload": "hello"},
            {"topic": "/a/b/c", "payload": payload[0]},
        ]

        fake_message_good_1 = FakeMessage(expected[0])
        fake_message_good_2 = FakeMessage(expected[1])

        base_messages = [fake_message_good_1, fake_message_good_2]
        messages = [base_messages[i] for i in perm]

        verifier = self._get_fake_verifier(expected, messages, includes)

        loaded = [
            {"topic": "/a/b/c", "payload": "hello"},
            {"topic": "/a/b/c", "payload": payload[1]},
        ]
        verifier.verify(loaded)

        assert len(verifier.received_messages) == 2
        received_topics = [m.topic for m in verifier.received_messages]
        assert fake_message_good_1.topic in received_topics
        assert fake_message_good_2.topic in received_topics

    @given(st.permutations([0, 1, 2]))
    @settings(
        max_examples=20,
        suppress_health_check=[hypothesis.HealthCheck.function_scoped_fixture],
    )
    def test_repeated_topic_three_expectations(self, includes, perm):
        """[a, b, a] sequence – both 'a' messages must be individually verified"""

        expected = [
            {"topic": "/a/b/c", "payload": "first"},
            {"topic": "/d/e/f", "payload": "middle"},
            {"topic": "/a/b/c", "payload": "second"},
        ]

        fake_message_a1 = FakeMessage({"topic": "/a/b/c", "payload": "first"})
        fake_message_b = FakeMessage({"topic": "/d/e/f", "payload": "middle"})
        fake_message_a2 = FakeMessage({"topic": "/a/b/c", "payload": "second"})

        base_messages = [fake_message_a1, fake_message_b, fake_message_a2]
        messages = [base_messages[i] for i in perm]

        verifier = self._get_fake_verifier(expected, messages, includes)
        verifier.verify(expected)

        assert len(verifier.received_messages) == 3
        received_payloads = [m.payload for m in verifier.received_messages]
        assert "first" in received_payloads
        assert "middle" in received_payloads
        assert "second" in received_payloads

    def test_repeated_topic_wrong_payload_fails(self, includes):
        """[a, b, a] – delivering only one 'a' payload must fail"""

        expected = [
            {"topic": "/a/b/c", "payload": "first"},
            {"topic": "/d/e/f", "payload": "middle"},
            {"topic": "/a/b/c", "payload": "second"},
        ]

        fake_message_a_only = FakeMessage({"topic": "/a/b/c", "payload": "first"})
        fake_message_b = FakeMessage({"topic": "/d/e/f", "payload": "middle"})

        verifier = self._get_fake_verifier(
            expected, [fake_message_a_only, fake_message_b], includes
        )

        with pytest.raises(exceptions.TestFailError):
            verifier.verify(expected)

    def test_repeated_topic_regression_dict_keying(self, includes):
        """
        Regression: old itertools.groupby+dict approach for by_topic would
        produce only 1 entry for topic '/a/b/c' instead of 2, silently
        dropping the first expectation.  Verify both expectations are checked.
        """

        expected = [
            {"topic": "/a/b/c", "payload": "msg-one"},
            {"topic": "/x/y/z", "payload": "unrelated"},
            {"topic": "/a/b/c", "payload": "msg-two"},
        ]

        fake_a1 = FakeMessage({"topic": "/a/b/c", "payload": "msg-one"})
        fake_x = FakeMessage({"topic": "/x/y/z", "payload": "unrelated"})
        fake_a2 = FakeMessage({"topic": "/a/b/c", "payload": "msg-two"})

        verifier = self._get_fake_verifier(
            expected, [fake_a1, fake_x, fake_a2], includes
        )
        verifier.verify(expected)

        assert len(verifier.received_messages) == 3
