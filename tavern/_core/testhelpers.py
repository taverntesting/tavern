import logging
import time
from collections.abc import Callable, Mapping
from functools import wraps
from typing import Any

from tavern._core import exceptions
from tavern._core.dict_util import format_keys
from tavern._core.pytest.config import TestConfig

logger: logging.Logger = logging.getLogger(__name__)


def delay(stage: Mapping, when: str, variables: Mapping) -> None:
    """Look for delay_before/delay_after and sleep

    Args:
        stage: test stage
        when: 'before' or 'after'
        variables: Variables to format with
    """

    try:
        length = format_keys(stage[f"delay_{when}"], variables)
    except KeyError:
        pass
    else:
        logger.debug("Delaying %s request for %.2f seconds", when, length)
        time.sleep(length)


def _check_retry_until(
    retry_until: str,
    stage: Mapping,
    test_block_config: TestConfig,
    response: Any,
) -> bool:
    """Evaluate the 'retry_until' expression against the response from a failed stage

    Args:
        retry_until: Starlark expression from the 'retry_until' key
        stage: test stage
        test_block_config: Configuration for current test
        response: the response from the attempt that just failed

    Returns:
        Whether the stage should be considered finished anyway
    """
    # Local import to avoid a circular dependency, and to keep starlark optional
    from tavern._core.starlark.expressions import eval_response_expression

    return eval_response_expression(
        "retry_until",
        retry_until,
        stage,
        test_block_config,
        response=response,
        success=False,
        request_vars=test_block_config.variables,
    )


def retry(stage: Mapping, test_block_config: TestConfig) -> Callable:
    """Look for retry and try to repeat the stage `retry` times.

    Args:
        stage: test stage
        test_block_config: Configuration for current test
    """

    if r := stage.get("max_retries", None):
        max_retries = maybe_format_max_retries(r, test_block_config)
    else:
        max_retries = 0

    retry_until = stage.get("retry_until", None)

    if retry_until and max_retries == 0:
        raise exceptions.InvalidRetryException(
            f"Stage '{stage['name']}' used 'retry_until' but max_retries was 0 - "
            "'retry_until' requires a nonzero 'max_retries'"
        )

    if max_retries == 0:

        def catch_wrapper(fn):
            @wraps(fn)
            def wrapped(*args, **kwargs):
                res = fn(*args, **kwargs)
                logger.debug("Stage '%s' succeeded.", stage["name"])
                return res

            return wrapped

        return catch_wrapper
    else:

        def retry_wrapper(fn):
            @wraps(fn)
            def wrapped(*args, **kwargs):
                i = 0
                res = None
                for i in range(max_retries + 1):
                    try:
                        res = fn(*args, **kwargs)
                    except exceptions.BadSchemaError:
                        raise
                    except (
                        exceptions.DuplicateKeysError,
                        exceptions.EvalError,
                        exceptions.InvalidExtFunctionError,
                        exceptions.InvalidFormattedJsonError,
                        exceptions.MisplacedExtBlockException,
                        exceptions.MissingFormatError,
                        exceptions.MissingKeysError,
                        exceptions.UnexpectedKeysError,
                    ):
                        # A mistake in the stage, or a broken or disabled stage expression,
                        # won't be fixed by a retry
                        raise
                    except exceptions.FailIfError:
                        # 'fail_if' is a terminal state, there is no point retrying
                        logger.error(
                            "Stage '%s' matched its 'fail_if' expression, not retrying.",
                            stage["name"],
                        )
                        raise
                    except exceptions.TavernException as e:
                        # The stage failed, so if there's a 'retry_until' expression see
                        # whether it considers the stage finished anyway
                        if retry_until:
                            if e.response is not None:
                                if _check_retry_until(
                                    retry_until, stage, test_block_config, e.response
                                ):
                                    logger.info(
                                        "Stage '%s' failed but 'retry_until' was true, continuing.",
                                        stage["name"],
                                    )
                                    # The stage raised before its own delay_after
                                    delay(stage, "after", test_block_config.variables)
                                    res = e.response
                                    break
                            else:
                                logger.debug(
                                    "No response from stage '%s' so 'retry_until' could not be evaluated",
                                    stage["name"],
                                )

                        if i < max_retries:
                            logger.info(
                                "Stage '%s' failed for %i time. Retrying.",
                                stage["name"],
                                i + 1,
                            )
                            delay(stage, "after", test_block_config.variables)
                        else:
                            logger.error(
                                "Stage '%s' did not succeed in %i retries.",
                                stage["name"],
                                max_retries,
                            )

                            if retry_until:
                                raise exceptions.TestFailError(
                                    "Test '{}' failed: stage did not succeed and 'retry_until' was never true in {} retries: {}\nLast failure: {}".format(
                                        stage["name"], max_retries, retry_until, e
                                    ),
                                    failures=getattr(e, "failures", None),
                                ) from e
                            elif isinstance(e, exceptions.TestFailError):
                                raise
                            else:
                                raise exceptions.TestFailError(
                                    "Test '{}' failed: stage did not succeed in {} retries.\nLast failure: {}".format(
                                        stage["name"], max_retries, e
                                    )
                                ) from e
                    else:
                        break

                logger.debug("Stage '%s' succeed after %i retries.", stage["name"], i)
                return res

            return wrapped

        return retry_wrapper


def maybe_format_max_retries(
    max_retries: str | int, test_block_config: TestConfig
) -> int:
    """Possibly handle max_retries validation"""

    formatted = format_keys(max_retries, test_block_config.variables)  # ty: ignore[invalid-argument-type]

    try:
        as_int = int(formatted)
    except (ValueError, TypeError) as e:
        raise exceptions.InvalidRetryException(
            f"max_retries must be an integer, but got '{formatted}'"
        ) from e

    if as_int < 0:
        raise exceptions.InvalidRetryException(
            f"max_retries must not be negative, but got {as_int}"
        )

    return as_int
