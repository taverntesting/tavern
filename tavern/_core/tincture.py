import collections.abc
import dataclasses
import inspect
import logging
import sys
from collections.abc import Generator
from typing import TYPE_CHECKING, Any, cast

from tavern._core import exceptions
from tavern._core.extfunctions import get_wrapped_response_function

if TYPE_CHECKING:
    from tavern._core.pytest.config import TestConfig

logger: logging.Logger = logging.getLogger(__name__)


@dataclasses.dataclass
class Tinctures:
    tinctures: list[Any]
    needs_response: list[Generator[None, tuple[Any, Any], None]] = dataclasses.field(
        default_factory=list
    )

    def close(self) -> None:
        """Close any pending generator tinctures and clear the list."""
        if not self.needs_response:
            return

        pending = list(self.needs_response)
        self.needs_response.clear()
        has_active_exc = sys.exc_info()[1] is not None
        first_exc: Exception | None = None

        for n in pending:
            try:
                n.close()
            except Exception as exc:
                if has_active_exc or first_exc is not None:
                    logger.exception("Error closing tincture generator")
                else:
                    first_exc = exc

        if first_exc is not None:
            raise first_exc

    def start_tinctures(self, stage: collections.abc.Mapping) -> None:
        self.close()
        results = [t(stage) for t in self.tinctures]

        try:
            for r in results:
                if inspect.isgenerator(r):
                    # Store generator and start it
                    self.needs_response.append(
                        cast(Generator[None, tuple[Any, Any], None], r)
                    )
                    next(r)
        except BaseException:
            self.close()
            raise

    def end_tinctures(self, expected: collections.abc.Mapping, response) -> None:
        """
        Send the response object to any tinctures that want it

        Args:
            expected: 'expected' from initial test - type varies depending on backend
            response: The response from 'run' for the stage - type varies depending on backend

        Raises:
            exceptions.TinctureError: If a tincture yields more than once
        """
        if self.needs_response is None:
            raise RuntimeError(
                "should not be called before accumulating tinctures which need a response"
            )

        try:
            for n in self.needs_response:
                try:
                    n.send((expected, response))
                except StopIteration:
                    pass
                else:
                    raise exceptions.TinctureError("Tincture had more than one yield")
        finally:
            self.close()


def get_stage_tinctures(
    stage: collections.abc.Mapping,
    test_spec: collections.abc.Mapping,
    global_cfg: "TestConfig | None" = None,
) -> Tinctures:
    """Get all tinctures for a stage, including global tinctures.

    Tinctures are collected and run in order: test-level, stage-level, global.

    Args:
        stage: Stage
        test_spec: Whole test spec
        global_cfg: Global configuration (optional)

    Returns:
        Tinctures: All tinctures for the stage, including global tinctures
    """
    stage_tinctures = []

    def add_tinctures_from_block(maybe_tinctures, blockname: str):
        logger.debug("Trying to add tinctures from %s", blockname)

        def inner_yield():
            if maybe_tinctures is not None:
                if isinstance(maybe_tinctures, list):
                    for vf in maybe_tinctures:
                        yield get_wrapped_response_function(vf)
                elif isinstance(maybe_tinctures, dict):
                    yield get_wrapped_response_function(maybe_tinctures)
                else:
                    raise exceptions.BadSchemaError(
                        f"Badly formatted 'tinctures' block in {blockname}"
                    )

        stage_tinctures.extend(inner_yield())

    add_tinctures_from_block(test_spec.get("tinctures"), "test")
    add_tinctures_from_block(stage.get("tinctures"), "stage")

    if global_cfg is not None:
        add_tinctures_from_block(global_cfg.tinctures, "global")

    logger.debug("%d tinctures for stage %s", len(stage_tinctures), stage["name"])

    return Tinctures(stage_tinctures)
