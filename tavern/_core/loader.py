# https://gist.github.com/joshbode/569627ced3076931b02f
import dataclasses
import logging
import os.path
import pathlib
import re
import typing
import uuid
from abc import abstractmethod
from collections.abc import Iterable
from itertools import chain
from typing import Optional

import pytest
import yaml

try:
    from pytest import Approx as ApproxBase
except ImportError:
    # pytest < 9.2
    from _pytest.python_api import ApproxBase  # ty: ignore[import-not-found]
from yaml.composer import Composer, ComposerError
from yaml.constructor import SafeConstructor
from yaml.nodes import Node, ScalarNode
from yaml.parser import Parser
from yaml.reader import Reader
from yaml.resolver import Resolver
from yaml.scanner import Scanner

from tavern._core import exceptions
from tavern._core.exceptions import BadSchemaError
from tavern._core.strtobool import strtobool

logger: logging.Logger = logging.getLogger(__name__)


def makeuuid(loader, node) -> str:
    return str(uuid.uuid4())


class RememberComposer(Composer):
    """A composer that doesn't forget anchors across documents"""

    def get_event(self) -> None: ...

    def compose_document(self) -> Node | None:
        # Drop the DOCUMENT-START event.
        self.get_event()

        # Compose the root node.
        node = self.compose_node(None, None)

        # Drop the DOCUMENT-END event.
        self.get_event()

        # If we don't drop the anchors here, then we can keep anchors across
        # documents.
        # self.anchors = {}

        return node


def create_node_class(cls):
    class node_class(cls):
        def __init__(self, x, start_mark, end_mark):
            cls.__init__(self, x)
            self.start_mark = start_mark
            self.end_mark = end_mark

    node_class.__name__ = f"{cls.__name__}_node"
    return node_class


dict_node = create_node_class(dict)
list_node = create_node_class(list)


class SourceMappingConstructor(SafeConstructor):
    # To support lazy loading, the original constructors first yield
    # an empty object, then fill them in when iterated. Due to
    # laziness we omit this behaviour (and will only do "deep
    # construction") by first exhausting iterators, then yielding
    # copies.
    def construct_yaml_map(self, node):
        (obj,) = SafeConstructor.construct_yaml_map(self, node)
        return dict_node(obj, node.start_mark, node.end_mark)

    def construct_yaml_seq(self, node):
        (obj,) = SafeConstructor.construct_yaml_seq(self, node)
        return list_node(obj, node.start_mark, node.end_mark)


SourceMappingConstructor.add_constructor(
    "tag:yaml.org,2002:map", SourceMappingConstructor.construct_yaml_map
)

SourceMappingConstructor.add_constructor(
    "tag:yaml.org,2002:seq", SourceMappingConstructor.construct_yaml_seq
)

yaml.add_representer(dict_node, yaml.representer.SafeRepresenter.represent_dict)
yaml.add_representer(list_node, yaml.representer.SafeRepresenter.represent_list)


class IncludeLoader(
    Reader,
    Scanner,
    Parser,
    RememberComposer,
    Resolver,
    SourceMappingConstructor,
    SafeConstructor,
):
    """YAML Loader with `!include` constructor and which can remember anchors
    between documents"""

    def __init__(self, stream):
        try:
            self._root = os.path.split(stream.name)[0]
        except AttributeError:
            self._root = os.path.curdir

        Reader.__init__(self, stream)
        Scanner.__init__(self)
        Parser.__init__(self)
        RememberComposer.__init__(self)
        SafeConstructor.__init__(self)
        Resolver.__init__(self)
        SourceMappingConstructor.__init__(self)

    env_path_list: Optional[list] = None
    env_var_name = "TAVERN_INCLUDE"

    def process_empty_scalar(self, mark):
        # A whole document can be empty, eg if there is a '---' at the end of the file
        if self.state == self.parse_document_content:
            return super().process_empty_scalar(mark)

        location = f"{mark.name}:{mark.line + 1:d} - column {mark.column + 1:d}"
        raise BadSchemaError(
            f"Error at {location} - cannot define an empty value in test - either give it a value or explicitly set it to None"
        )


def get_include_dirs(loader_list: list[str]) -> Iterable[str]:
    """Get the list of directories to search for include files.

    Initializes and retrieves the combined list of include directories from both
    the provided loader list and the environment variable TAVERN_INCLUDE. The
    environment variable paths are lazily loaded on first access and cached for
    subsequent calls.

    Args:
        loader_list: A list of directory paths to search for include files.

    Returns:
        An iterable containing the combined loader_list and
        environment-based include paths.

    Note:
        The TAVERN_INCLUDE environment variable should contain directory paths
        separated by os.pathsep (':' on Linux and macOS, ';' on Windows). Environment variables in the paths will be expanded
        using os.path.expandvars().
    """
    if IncludeLoader.env_path_list is None:
        if IncludeLoader.env_var_name in os.environ:
            IncludeLoader.env_path_list = [
                os.path.expandvars(path_part)
                for path_part in os.environ[IncludeLoader.env_var_name].split(
                    os.pathsep
                )
            ]
        else:
            IncludeLoader.env_path_list = []

    return chain(loader_list, IncludeLoader.env_path_list)


def find_include(loader, node) -> str:
    """Locate an include file and return the abs path."""
    for directory in get_include_dirs([loader._root]):
        filename = os.path.abspath(
            os.path.join(directory, loader.construct_scalar(node))
        )
        if os.access(filename, os.R_OK):
            return filename

    raise BadSchemaError(
        f"{loader.construct_scalar(node)} not found in include path: {[str(d) for d in get_include_dirs([loader._root])]}\n{node.start_mark}"
    )


def construct_include(loader, node: yaml.ScalarNode):
    """Include file referenced at node."""

    filename = find_include(loader, node)
    resolved_path = pathlib.Path(filename)
    extension = resolved_path.suffix.lstrip(".").lower()

    if extension in ("yaml", "yml", "json"):
        return load_single_document_yaml(filename)
    elif extension == "graphql":
        return resolved_path.read_text(encoding="utf-8")
    elif extension == "star":
        return resolved_path.read_text(encoding="utf-8")

    raise BadSchemaError(
        f"Unknown filetype '{filename}' (included files must be in YAML, JSON, or GraphQL format with extensions .yaml, .yml, .json, or .graphql)\n{node.start_mark}"
    )


def construct_include_raw(loader, node: yaml.ScalarNode):
    """Include any file as raw text.

    This is useful for including text files for response body validation.
    """
    filename = find_include(loader, node)
    resolved_path = pathlib.Path(filename)

    if not resolved_path.exists():
        raise BadSchemaError(f"Include file not found: '{filename}'\n{node.start_mark}")

    return resolved_path.read_text(encoding="utf-8")


IncludeLoader.add_constructor("!include", construct_include)
IncludeLoader.add_constructor("!include_raw", construct_include_raw)
IncludeLoader.add_constructor("!uuid", makeuuid)


class TypeSentinel(yaml.YAMLObject):
    """This is a sentinel for expecting a type in a response. Any value
    associated with these is going to be ignored - these are only used as a
    'hint' to the validator that it should expect a specific type in the
    response.
    """

    yaml_loader = IncludeLoader

    allowed_types: typing.ClassVar

    @classmethod
    def from_yaml(cls, loader, node) -> "TypeSentinel":
        return cls()

    def __str__(self) -> str:
        return f"<Tavern YAML sentinel for {self.allowed_types}>"

    @classmethod
    def to_yaml(cls, dumper, data) -> ScalarNode:
        node = yaml.nodes.ScalarNode(cls.yaml_tag, "", style=cls.yaml_flow_style)
        return node


class NumberSentinel(TypeSentinel):
    yaml_tag = "!anynumber"
    # Tuple of allowed types - this needs special handling wherever it's used
    allowed_types = (int, float)


class IntSentinel(TypeSentinel):
    yaml_tag = "!anyint"
    allowed_types = int


class FloatSentinel(TypeSentinel):
    yaml_tag = "!anyfloat"
    allowed_types = float


class StrSentinel(TypeSentinel):
    yaml_tag = "!anystr"
    allowed_types = str


class BoolSentinel(TypeSentinel):
    yaml_tag = "!anybool"
    allowed_types = bool


class ListSentinel(TypeSentinel):
    yaml_tag = "!anylist"
    allowed_types = list


class DictSentinel(TypeSentinel):
    yaml_tag = "!anydict"
    allowed_types = dict


@dataclasses.dataclass
class RegexSentinel(TypeSentinel):
    """Sentinel that matches a regex in a part of the response

    This shouldn't be used directly and instead one of the below match/fullmatch/search tokens will be used
    """

    allowed_types = str
    compiled: re.Pattern

    def __str__(self) -> str:
        return f"<Tavern Regex sentinel for {self.compiled.pattern}>"

    @property
    def yaml_tag(self):  # ty: ignore[incompatible-property-override]
        raise NotImplementedError

    @abstractmethod
    def passes(self, string):
        raise NotImplementedError

    @classmethod
    def from_yaml(cls, loader, node) -> "RegexSentinel":
        try:
            return cls(re.compile(node.value))
        except (re.error, TypeError) as e:
            raise BadSchemaError(
                f"Invalid regex '{node.value}' for {node.tag}: {e}\n{node.start_mark}"
            ) from e


class _RegexMatchSentinel(RegexSentinel):
    yaml_tag = "!re_match"

    def passes(self, string) -> bool:
        return self.compiled.match(string) is not None


class _RegexFullMatchSentinel(RegexSentinel):
    yaml_tag = "!re_fullmatch"

    def passes(self, string) -> bool:
        return self.compiled.fullmatch(string) is not None


class _RegexSearchSentinel(RegexSentinel):
    yaml_tag = "!re_search"

    def passes(self, string) -> bool:
        return self.compiled.search(string) is not None


class AnythingSentinel(TypeSentinel):
    yaml_tag = "!anything"
    constructor = str

    allowed_types = "<anything>"

    @classmethod
    def from_yaml(cls, loader, node):
        return ANYTHING

    def __deepcopy__(self, memo):
        """Return ANYTHING when doing a deep copy

        This is required because the checks in various parts of the code assume
        that ANYTHING is a singleton, but doing a deep copy creates a new object
        by default
        """
        return ANYTHING


# One instance of this (see above)
ANYTHING = AnythingSentinel()


class TypeConvertToken(yaml.YAMLObject):
    """This is a sentinel for something that should be converted to a different
    type. The rough load order is:

    1. Test data is loaded for schema validation
    2. Test data is dumped again so that pykwalify can read it (the actual
        values don't matter at all at this point, because we're just checking
        that the structure is correct)
    3. Test data is loaded and formatted

    So this preserves the actual value that the type should be up until the
    point that it actually needs to be formatted
    """

    yaml_loader = IncludeLoader

    @staticmethod
    def constructor(_):
        raise NotImplementedError

    def __init__(self, value) -> None:
        self.value = value

    @classmethod
    def from_yaml(cls, loader, node):
        value = loader.construct_scalar(node)

        try:
            # See if it's already a valid value (eg, if we do `!int "2"`)
            converted = cls.constructor(value)
        except ValueError:
            # If not (eg, `!int "{int_value:d}"`)
            return cls(value)
        else:
            return converted

    @classmethod
    def to_yaml(cls, dumper, data) -> ScalarNode:
        return yaml.nodes.ScalarNode(
            cls.yaml_tag, data.value, style=cls.yaml_flow_style
        )


class IntToken(TypeConvertToken):
    yaml_tag = "!int"
    constructor = int


class FloatToken(TypeConvertToken):
    yaml_tag = "!float"
    constructor = float


class StrToBoolConstructor:
    """Using `bool` as a constructor directly will evaluate all strings to `True`."""

    def __new__(cls, s: str) -> bool:
        return strtobool(s)


class BoolToken(TypeConvertToken):
    yaml_tag = "!bool"
    constructor = StrToBoolConstructor


class StrToRawConstructor:
    """Used when we want to ignore brace formatting syntax"""

    def __new__(cls, s) -> str:
        return str(s.replace("{", "{{").replace("}", "}}"))


class RawStrToken(TypeConvertToken):
    yaml_tag = "!raw"
    constructor = StrToRawConstructor


class ForceIncludeToken(TypeConvertToken):
    """Magic tag that changes the way string formatting works"""

    yaml_tag = "!force_original_structure"

    @staticmethod
    def constructor(_):
        raise ValueError


class DeprecatedForceIncludeToken(ForceIncludeToken):
    """Old name for the above"""

    yaml_tag = "!force_format_include"

    @staticmethod
    def constructor(_):
        raise ValueError


# Sort-of hack to try and avoid future API changes
ApproxScalar = type(pytest.approx(1.0))


class ApproxSentinel(yaml.YAMLObject):
    yaml_tag = "!approx"
    yaml_loader = IncludeLoader

    @classmethod
    def from_yaml(cls, loader, node) -> ApproxBase:
        try:
            val = float(node.value)
        except (ValueError, TypeError) as e:
            msg = f"Could not coerce '{node.value}' to a float for use with !approx\n{node.start_mark}"
            logger.error(msg)
            raise BadSchemaError(msg) from e
        else:
            return pytest.approx(val)

    @classmethod
    def to_yaml(cls, dumper, data) -> ScalarNode:
        return yaml.nodes.ScalarNode(
            "!approx", str(data.expected), style=cls.yaml_flow_style
        )


# Apparently this isn't done automatically?
yaml.dumper.Dumper.add_representer(ApproxScalar, ApproxSentinel.to_yaml)


def load_single_document_yaml(filename: str | os.PathLike) -> dict:
    """
    Load a yaml file and expect only one document

    Args:
        filename: path to document

    Returns:
        content of file

    Raises:
        BadSchemaError: If the file was not valid yaml
        UnexpectedDocumentsError: If more than one document was in the file
    """

    with open(filename, encoding="utf-8") as fileobj:
        try:
            contents = yaml.load(fileobj, Loader=IncludeLoader)  # noqa  # ty: ignore[invalid-argument-type]
        except yaml.YAMLError as e:
            # The same class is used for other mistakes, such as an undefined alias
            if (
                isinstance(e, ComposerError)
                and e.context == "expected a single document in the stream"
            ):
                raise exceptions.UnexpectedDocumentsError(
                    f"Expected only one document in '{filename}' but found multiple"
                ) from e

            raise BadSchemaError(f"Error loading '{filename}': {e}") from e

    return contents
