from unittest.mock import Mock, patch

import pytest
import requests
from graphql import ExecutionResult

from tavern._core import exceptions
from tavern._core.strict_util import StrictLevel
from tavern._plugins.graphql.client import GraphQLClient, GraphQLResponseLike
from tavern._plugins.graphql.response import GraphQLResponse


class TestGraphQLResponse:
    def test_init_defaults(self, graphql_test_block_config):
        session = Mock(spec=GraphQLClient)
        expected = {}

        response = GraphQLResponse(session, "test", expected, graphql_test_block_config)

        assert response.expected["status_code"] == 200

    def test_init_custom_status_code(self, graphql_test_block_config):
        session = Mock(spec=GraphQLClient)
        expected = {"status_code": 201}

        response = GraphQLResponse(session, "test", expected, graphql_test_block_config)

        assert response.expected["status_code"] == 201

    def test_init_list_status_code(self, graphql_test_block_config):
        session = Mock(spec=GraphQLClient)
        expected = {"status_code": [200, 201]}

        response = GraphQLResponse(session, "test", expected, graphql_test_block_config)

        assert response.expected["status_code"] == [200, 201]

    def test_str_with_response(self, graphql_test_block_config):
        session = Mock(spec=GraphQLClient)
        expected = {}

        mock_response = Mock(spec=requests.Response)
        mock_response.text = '{"data": {"hello": "world"}}'

        response = GraphQLResponse(session, "test", expected, graphql_test_block_config)
        response.response = mock_response

        assert str(response) == '{"data": {"hello": "world"}}'

    def test_str_without_response(self, graphql_test_block_config):
        session = Mock(spec=GraphQLClient)
        expected = {}

        response = GraphQLResponse(session, "test", expected, graphql_test_block_config)

        assert str(response) == "<Not run yet>"

    def test_validate_response_format_valid_data(self, graphql_test_block_config):
        session = Mock(spec=GraphQLClient)
        expected = {}

        response = GraphQLResponse(session, "test", expected, graphql_test_block_config)

        # Should not raise any exception
        response._validate_graphql_response_structure({"data": {"hello": "world"}})
        assert len(response.errors) == 0

    def test_validate_response_format_valid_errors(self, graphql_test_block_config):
        session = Mock(spec=GraphQLClient)
        expected = {}

        response = GraphQLResponse(session, "test", expected, graphql_test_block_config)

        # Should not raise any exception, just log warning
        response._validate_graphql_response_structure(
            {"errors": [{"message": "Something went wrong"}]}
        )
        assert len(response.errors) == 0

    def test_validate_response_format_invalid_no_data_or_errors(
        self, graphql_test_block_config
    ):
        session = Mock(spec=GraphQLClient)
        expected = {}

        response = GraphQLResponse(session, "test", expected, graphql_test_block_config)

        response._validate_graphql_response_structure({"other": "field"})
        assert len(response.errors) == 2
        assert (
            "Response must contain either 'data' or 'errors' at the top level"
            in response.errors[0]
        )
        assert (
            "Invalid GraphQL top-level keys: {'other'}. Only 'data' and 'errors' are allowed"
            in response.errors[1]
        )


class TestGraphQLSubscriptionResponse:
    @staticmethod
    def _subscription_generator(*messages):
        async def _gen():
            for message in messages:
                yield message

        return _gen()

    def test_subscription_data_matches(self, graphql_test_block_config):
        expected = {
            "graphql_responses": [
                {
                    "subscription": "GetUser",
                    "data": {"user": {"id": 1, "name": "Alice"}},
                }
            ]
        }

        with GraphQLClient() as client:
            client._subscriptions["GetUser"] = self._subscription_generator(
                {"user": {"id": 1, "name": "Alice"}}
            )
            verifier = GraphQLResponse(
                client, "test", expected, graphql_test_block_config
            )
            verifier.verify(GraphQLResponseLike(result=None))

    def test_subscription_data_mismatch_fails(self, graphql_test_block_config):
        expected = {
            "graphql_responses": [
                {
                    "subscription": "GetUser",
                    "data": {"user": {"id": 1, "name": "Alice"}},
                }
            ]
        }

        with GraphQLClient() as client:
            client._subscriptions["GetUser"] = self._subscription_generator(
                {"user": {"id": 1, "name": "Bob"}}
            )
            verifier = GraphQLResponse(
                client, "test", expected, graphql_test_block_config
            )
            with pytest.raises(exceptions.TestFailError):
                verifier.verify(GraphQLResponseLike(result=None))

    def test_subscription_data_respects_strictness(self, graphql_test_block_config):
        actual = {"user": {"id": 1, "name": "Alice", "extra": "unexpected"}}

        with GraphQLClient() as client:
            client._subscriptions["GetUser"] = self._subscription_generator(actual)
            strict_verifier = GraphQLResponse(
                client,
                "test",
                {
                    "graphql_responses": [
                        {
                            "subscription": "GetUser",
                            "data": {"user": {"id": 1, "name": "Alice"}},
                        }
                    ]
                },
                graphql_test_block_config.with_strictness(StrictLevel.all_on()),
            )
            with pytest.raises(exceptions.TestFailError):
                strict_verifier.verify(GraphQLResponseLike(result=None))

        with GraphQLClient() as client:
            client._subscriptions["GetUser"] = self._subscription_generator(actual)
            lenient_verifier = GraphQLResponse(
                client,
                "test",
                {
                    "graphql_responses": [
                        {
                            "subscription": "GetUser",
                            "data": {"user": {"id": 1, "name": "Alice"}},
                        }
                    ]
                },
                graphql_test_block_config.with_strictness(StrictLevel.all_off()),
            )
            lenient_verifier.verify(GraphQLResponseLike(result=None))

    def test_subscription_without_data_block_passes(self, graphql_test_block_config):
        expected = {
            "graphql_responses": [
                {
                    "subscription": "GetUser",
                }
            ]
        }

        with GraphQLClient() as client:
            client._subscriptions["GetUser"] = self._subscription_generator(
                {"user": {"id": 1, "name": "Alice"}}
            )
            verifier = GraphQLResponse(
                client, "test", expected, graphql_test_block_config
            )
            verifier.verify(GraphQLResponseLike(result=None))

    def test_multiple_subscriptions_validate_each_expected_data(
        self, graphql_test_block_config
    ):
        expected = {
            "graphql_responses": [
                {
                    "subscription": "FirstSub",
                    "data": {"user": {"id": 1, "name": "Alice"}},
                },
                {
                    "subscription": "SecondSub",
                    "data": {"user": {"id": 2, "name": "Bob"}},
                },
            ]
        }

        with GraphQLClient() as client:
            client._subscriptions["FirstSub"] = self._subscription_generator(
                {"user": {"id": 1, "name": "Alice"}}
            )
            client._subscriptions["SecondSub"] = self._subscription_generator(
                {"user": {"id": 2, "name": "Wrong"}}
            )
            verifier = GraphQLResponse(
                client, "test", expected, graphql_test_block_config
            )
            with pytest.raises(exceptions.TestFailError):
                verifier.verify(GraphQLResponseLike(result=None))

    def test_sync_and_subscription_validate_independently(
        self, graphql_test_block_config
    ):
        expected = {
            "graphql_responses": [
                {
                    "subscription": "GetUser",
                    "data": {"user": {"id": 1, "name": "Alice"}},
                },
                {
                    "data": {"updateUser": {"id": 1, "name": "Alice"}},
                },
            ]
        }
        sync_response = GraphQLResponseLike(
            result=ExecutionResult(data={"updateUser": {"id": 1, "name": "Alice"}})
        )

        with GraphQLClient() as client:
            client._subscriptions["GetUser"] = self._subscription_generator(
                {"user": {"id": 1, "name": "Bob"}}
            )
            verifier = GraphQLResponse(
                client, "test", expected, graphql_test_block_config
            )
            with pytest.raises(exceptions.TestFailError):
                verifier.verify(sync_response)

    def test_save_from_sync_and_subscription_responses(self, graphql_test_block_config):
        expected = {
            "graphql_responses": [
                {
                    "subscription": "GetUser",
                    "data": {"user": {"id": 1, "name": "Alice"}},
                    "save": {"data": {"sub_user_id": "data.user.id"}},
                },
                {
                    "data": {"updateUser": {"id": 2, "name": "Alice"}},
                    "save": {"data": {"mut_user_id": "data.updateUser.id"}},
                },
            ]
        }
        sync_response = GraphQLResponseLike(
            result=ExecutionResult(data={"updateUser": {"id": 2, "name": "Alice"}})
        )

        with GraphQLClient() as client:
            client._subscriptions["GetUser"] = self._subscription_generator(
                {"user": {"id": 1, "name": "Alice"}}
            )
            verifier = GraphQLResponse(
                client, "test", expected, graphql_test_block_config
            )
            saved = verifier.verify(sync_response)

        assert saved == {"sub_user_id": 1, "mut_user_id": 2}

    def test_save_from_multiple_subscriptions(self, graphql_test_block_config):
        expected = {
            "graphql_responses": [
                {
                    "subscription": "FirstSub",
                    "data": {"user": {"id": 1, "name": "Alice"}},
                    "save": {"data": {"first_id": "data.user.id"}},
                },
                {
                    "subscription": "SecondSub",
                    "data": {"user": {"id": 2, "name": "Bob"}},
                    "save": {"data": {"second_id": "data.user.id"}},
                },
            ]
        }

        with GraphQLClient() as client:
            client._subscriptions["FirstSub"] = self._subscription_generator(
                {"user": {"id": 1, "name": "Alice"}}
            )
            client._subscriptions["SecondSub"] = self._subscription_generator(
                {"user": {"id": 2, "name": "Bob"}}
            )
            verifier = GraphQLResponse(
                client, "test", expected, graphql_test_block_config
            )
            saved = verifier.verify(GraphQLResponseLike(result=None))

        assert saved == {"first_id": 1, "second_id": 2}

    def test_save_from_sync_not_overwritten_by_subscription_without_save(
        self, graphql_test_block_config
    ):
        expected = {
            "graphql_responses": [
                {
                    "subscription": "GetUser",
                    "data": {"user": {"id": 1, "name": "Alice"}},
                },
                {
                    "data": {"updateUser": {"id": 2, "name": "Alice"}},
                    "save": {"data": {"mut_user_id": "data.updateUser.id"}},
                },
            ]
        }
        sync_response = GraphQLResponseLike(
            result=ExecutionResult(data={"updateUser": {"id": 2, "name": "Alice"}})
        )

        with GraphQLClient() as client:
            client._subscriptions["GetUser"] = self._subscription_generator(
                {"user": {"id": 1, "name": "Alice"}}
            )
            verifier = GraphQLResponse(
                client, "test", expected, graphql_test_block_config
            )
            saved = verifier.verify(sync_response)

        assert saved == {"mut_user_id": 2}

    def test_save_from_subscription_not_overwritten_by_sync_without_save(
        self, graphql_test_block_config
    ):
        expected = {
            "graphql_responses": [
                {
                    "subscription": "GetUser",
                    "data": {"user": {"id": 1, "name": "Alice"}},
                    "save": {"data": {"sub_user_id": "data.user.id"}},
                },
                {
                    "data": {"updateUser": {"id": 2, "name": "Alice"}},
                },
            ]
        }
        sync_response = GraphQLResponseLike(
            result=ExecutionResult(data={"updateUser": {"id": 2, "name": "Alice"}})
        )

        with GraphQLClient() as client:
            client._subscriptions["GetUser"] = self._subscription_generator(
                {"user": {"id": 1, "name": "Alice"}}
            )
            verifier = GraphQLResponse(
                client, "test", expected, graphql_test_block_config
            )
            saved = verifier.verify(sync_response)

        assert saved == {"sub_user_id": 1}

    def test_save_ext_scoped_per_response(self, graphql_test_block_config):
        expected = {
            "graphql_responses": [
                {
                    "subscription": "FirstSub",
                    "data": {"user": {"id": 1}},
                    "save": {"$ext": {"function": "sub_ext"}},
                },
                {
                    "subscription": "SecondSub",
                    "data": {"user": {"id": 3}},
                },
                {
                    "data": {"updateUser": {"id": 2}},
                    "save": {"$ext": {"function": "sync_ext"}},
                },
            ]
        }
        sync_response = GraphQLResponseLike(
            result=ExecutionResult(data={"updateUser": {"id": 2}})
        )
        calls: list[tuple[str, object]] = []

        def fake_get_wrapped(ext):
            fn_name = ext["function"]

            def _save(response):
                calls.append((fn_name, response))
                if fn_name == "sync_ext":
                    return {"sync_id": response.result.data["updateUser"]["id"]}
                return {"sub_id": response["user"]["id"]}

            return _save

        with (
            GraphQLClient() as client,
            patch(
                "tavern.response.get_wrapped_response_function",
                side_effect=fake_get_wrapped,
            ),
        ):
            client._subscriptions["FirstSub"] = self._subscription_generator(
                {"user": {"id": 1}}
            )
            client._subscriptions["SecondSub"] = self._subscription_generator(
                {"user": {"id": 3}}
            )
            verifier = GraphQLResponse(
                client, "test", expected, graphql_test_block_config
            )
            saved = verifier.verify(sync_response)

        assert saved == {"sync_id": 2, "sub_id": 1}
        assert calls == [
            ("sync_ext", sync_response),
            ("sub_ext", {"user": {"id": 1}}),
        ]

    def test_save_block_must_be_dict(self, graphql_test_block_config):
        expected = {
            "graphql_responses": [
                {
                    "data": {"user": {"id": 1}},
                    "save": "invalid",
                }
            ]
        }

        with pytest.raises(exceptions.BadSchemaError):
            GraphQLResponse(
                Mock(spec=GraphQLClient), "test", expected, graphql_test_block_config
            )

    def test_null_save_block_is_skipped(self, graphql_test_block_config):
        expected = {
            "graphql_responses": [
                {
                    "subscription": "SubWithNullSave",
                    "data": {"user": {"id": 1}},
                    "save": None,
                },
                {
                    "data": {"updateUser": {"id": 2}},
                    "save": None,
                },
            ]
        }
        sync_response = GraphQLResponseLike(
            result=ExecutionResult(data={"updateUser": {"id": 2}})
        )

        with GraphQLClient() as client:
            client._subscriptions["SubWithNullSave"] = self._subscription_generator(
                {"user": {"id": 1}}
            )
            verifier = GraphQLResponse(
                client, "test", expected, graphql_test_block_config
            )
            saved = verifier.verify(sync_response)

        assert saved == {}
