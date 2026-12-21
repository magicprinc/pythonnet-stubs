"""Classes that represent C# object."""

from __future__ import annotations

import re
from abc import ABC
from abc import abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from textwrap import TextWrapper
from typing import TYPE_CHECKING
from typing import Any
from typing import ClassVar
from typing import Self
from typing import cast
from typing import override

from stubgen.log import get_logger
from stubgen.util import compare_boolean
from stubgen.util import compare_string
from stubgen.util import compare_version
from stubgen.util import merge_mapping
from stubgen.util import merge_sequence
from stubgen.util import merge_string

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Sequence
    from logging import Logger

    from stubgen.util import CompareResults

    type JsonType = int | float | str | Sequence | Mapping | None

logger: Logger = get_logger(__name__)


def _escape_docstring(text: str) -> str:
    """Escape characters that would break a triple-quoted docstring."""
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _as_mapping(value: JsonType, context: str) -> Mapping[str, Any]:
    """Validate that a decoded JSON value is an object."""
    if not isinstance(value, Mapping):
        raise TypeError(f"{context} must be a JSON object, got {type(value).__name__}")
    return value


def _merge_strings(x: str, y: str) -> str:
    return merge_string(x, y) or ""


def _merge_line_sequences(x: Sequence[str], y: Sequence[str]) -> Sequence[str]:
    return merge_sequence(x, y, _merge_strings) or []


@dataclass(frozen=True)
class DocTree:
    """A tree data structure for representing doc-strings for C# objects."""

    children: Sequence[DocNode] = field(default_factory=list)

    def __getitem__(self, node: str, /) -> DocNode | None:
        """Get a descendant node of this tree.

        :param node: The fully qualified name of the node to get.
        :return: The DocNode node, if it exists.
        """
        return self._get_node(self.children, self._split_node_string(node))

    def find(self, node: str, /) -> DocNode | None:
        """Get a descendant node of this tree, or None if it does not exist."""
        return self._find_node(self.children, self._split_node_string(node))

    def to_json(self) -> JsonType:
        """Convert this DocTree into a JSON compatible object."""
        return {c.name: c.to_json() for c in self.children}

    @classmethod
    def from_json(cls, obj: JsonType) -> Self:
        """Convert a JSON object into a DocTree."""
        data: Mapping[str, Any] = _as_mapping(obj, "DocTree")

        return cls(children=[DocNode.from_json(k, v) for k, v in data.items()])

    @classmethod
    def merge(cls, obj1: Self, obj2: Self) -> Self:
        """Merge two DocTrees into a single DocTree."""
        children: Mapping[str, DocNode] = (
            merge_mapping(
                {c.name: c for c in obj1.children},
                {c.name: c for c in obj2.children},
                DocNode.merge,
            )
            or {}
        )

        return cls(children=sorted(children.values(), key=lambda c: c.name))

    @staticmethod
    def _find_node(children: Sequence[DocNode], nodes: Sequence[str]) -> DocNode | None:
        nodes_len: int = len(nodes)
        if nodes_len == 0:
            return None
        child: DocNode
        for child in children:
            if child.name == nodes[0]:
                return child if nodes_len == 1 else DocTree._find_node(child.children, nodes[1:])
        return None

    @staticmethod
    def _get_node(children: Sequence[DocNode], nodes: Sequence[str]) -> DocNode | None:
        if len(nodes) == 0:
            return None
        node: DocNode | None = DocTree._find_node(children, nodes)
        return node if node is not None else DocNode(nodes[-1])

    @staticmethod
    def split_path(string: str) -> Sequence[str]:
        """Split a fully qualified DocTree path into node names."""
        result: list[str] = []
        i: int
        s: str
        brackets: int = 0
        start: int = 0
        for i, s in enumerate(string):
            match s:
                case "." | ":" if brackets == 0:
                    result.append(string[start:i])
                    start = i + 1
                case "[" | "(":
                    brackets += 1
                case "]" | ")":
                    brackets -= 1
        if start != len(string):
            result.append(string[start:])
        return result

    @staticmethod
    def _split_node_string(string: str) -> Sequence[str]:
        return DocTree.split_path(string)


@dataclass(frozen=True)
class DocNode:
    """A node for a tree data structure for representing doc-strings for C# objects."""

    name: str
    doc: str = ""
    doc_formatted: Mapping[str, Sequence[str]] = field(default_factory=dict)
    parameter_docs: Mapping[str, str] | None = None
    return_doc: str | None = None
    exception_docs: Mapping[str, str] | None = None
    children: Sequence[DocNode] = field(default_factory=list)

    def doc_string(self, line_length: int, indent: int = 0) -> Sequence[str]:  # noqa: C901
        """Generate a doc-string sequence for this tree."""
        indent_str: str = "    " * indent

        params: list[str] = []
        if self.parameter_docs is not None:
            params = [f":param {k}: {_escape_docstring(v)}" for k, v in self.parameter_docs.items()]
        exceptions: list[str] = []
        if self.exception_docs is not None:
            exceptions = [
                f":except {_escape_docstring(k)}: {_escape_docstring(v)}"
                for k, v in self.exception_docs.items()
            ]

        doc: str = _escape_docstring(self.doc)
        simple_doc: bool = len(params) == 0 and self.return_doc is None and len(exceptions) == 0

        if simple_doc and "\n" not in self.doc:
            line: str = f'{indent_str}"""{doc}"""'
            if len(line) > line_length:
                line += "   # noqa: E501"
            return [line]

        result: list[str] = []
        doc_wrapper: TextWrapper = TextWrapper(
            width=line_length,
            initial_indent=indent_str,
            subsequent_indent=indent_str,
        )
        paragraph: str
        for paragraph in f'"""{doc.replace("\n", "\n\n")}'.splitlines():
            if paragraph == "":
                result.append("")
            else:
                result.extend(doc_wrapper.wrap(paragraph))

        if not simple_doc:
            result.append("")

            extra_wrapper: TextWrapper = TextWrapper(
                width=line_length,
                initial_indent=indent_str,
                subsequent_indent=f"{indent_str}  ",
            )

            param: str
            for param in params:
                result.extend(extra_wrapper.wrap(param))

            if self.return_doc is not None:
                result.extend(
                    extra_wrapper.wrap(f":return: {_escape_docstring(self.return_doc)}"),
                )

            exception: str
            for exception in exceptions:
                result.extend(extra_wrapper.wrap(exception))

        if len(self.doc_formatted) > 0:
            line_index: int = 0
            while line_index < len(result):
                line = result[line_index]
                for replace_str, replace_seq in self.doc_formatted.items():
                    replace_str = f"%{replace_str}%"
                    if replace_str in line:
                        result[line_index] = line.replace(replace_str, replace_seq[0])
                        for new_line in reversed(replace_seq[1:]):
                            result.insert(line_index + 1, indent_str + new_line)
                line_index += 1

        result.append(f'{indent_str}"""')
        return result

    def to_json(self) -> JsonType:
        """Convert this DocNode into a JSON compatible object."""
        obj: dict[str, Any] = {
            "doc": self.doc,
            "doc_formatted": self.doc_formatted,
        }
        if self.parameter_docs is not None:
            obj["parameters"] = self.parameter_docs
        if self.return_doc is not None:
            obj["return"] = self.return_doc
        if self.exception_docs is not None:
            obj["exceptions"] = self.exception_docs
        child: DocNode
        for child in self.children:
            obj[child.name] = child.to_json()
        return obj

    @classmethod
    def from_json(cls, name: str, obj: JsonType) -> Self:
        """Convert a JSON object into a DocTree."""
        data: dict[str, Any] = dict(_as_mapping(obj, "DocNode"))
        return cls(
            name=name,
            doc=data.pop("doc", ""),
            doc_formatted=data.pop("doc_formatted", {}),
            parameter_docs=data.pop("parameters", None),
            return_doc=data.pop("return", None),
            exception_docs=data.pop("exceptions", None),
            children=[cls.from_json(k, v) for k, v in data.items()],
        )

    @classmethod
    def merge(cls, obj1: Self, obj2: Self) -> Self:
        """Merge two DocNodes into a single DocNode."""
        logger.debug("Merging DocNode %r and %r", obj1.name, obj2.name)

        doc: str = merge_string(obj1.doc, obj2.doc) or ""

        doc_formatted: Mapping[str, Sequence[str]] = (
            merge_mapping(
                obj1.doc_formatted,
                obj2.doc_formatted,
                _merge_line_sequences,
            )
            or {}
        )

        parameter_docs: Mapping[str, str] | None = merge_mapping(
            obj1.parameter_docs,
            obj2.parameter_docs,
            _merge_strings,
        )

        return_doc: str | None = merge_string(obj1.return_doc, obj2.return_doc)

        exception_docs: Mapping[str, str] | None = merge_mapping(
            obj1.exception_docs,
            obj2.exception_docs,
            _merge_strings,
        )
        if exception_docs is not None:
            exception_docs = dict(sorted(exception_docs.items()))

        children: Mapping[str, DocNode] = (
            merge_mapping(
                {c.name: c for c in obj1.children},
                {c.name: c for c in obj2.children},
                DocNode.merge,
            )
            or {}
        )

        return cls(
            name=obj1.name,
            doc=doc,
            doc_formatted=doc_formatted,
            parameter_docs=parameter_docs,
            return_doc=return_doc,
            exception_docs=exception_docs,
            children=sorted(children.values(), key=lambda c: c.name),
        )


class DocNodeMixin(ABC):
    """A mixin for objects that can provide DocNoes."""

    @abstractmethod
    def doc_node(self) -> DocNode:
        """Convert this object into a DocNode."""


class MergeMixin(ABC):
    """A mixin for objects that can be merged."""

    @classmethod
    @abstractmethod
    def merge(cls, obj1: Self, obj2: Self) -> Self:
        """Merge two objects into a one."""


@dataclass(frozen=True, kw_only=True)
class CWrapper(ABC):
    """Base class for C# wrappers."""

    name: str

    def __lt__(self, other: CWrapper) -> bool:
        """Compare two C# wrappers."""
        return self.compare(self, other) < 0

    def __le__(self, other: CWrapper) -> bool:
        """Compare two C# wrappers."""
        return self.compare(self, other) <= 0

    def __gt__(self, other: CWrapper) -> bool:
        """Compare two C# wrappers."""
        return self.compare(self, other) > 0

    def __ge__(self, other: CWrapper) -> bool:
        """Compare two C# wrappers."""
        return self.compare(self, other) >= 0

    @property
    def unique_name(self) -> str:
        """Get the simple name of the wrapped object."""
        return self.name

    @abstractmethod
    def to_json(self) -> JsonType:
        """Convert this object into a JSON compatible object."""

    @classmethod
    @abstractmethod
    def from_json(cls, json: JsonType) -> Self | None:
        """Convert a JSON compatible object into a C# wrapper object."""

    @classmethod
    def compare(cls, x: Self, y: Self) -> CompareResults:
        """Compare two C# wrappers."""
        return compare_string(x.name, y.name)

    @classmethod
    def compare_seq(cls, x: Sequence[Self], y: Sequence[Self]) -> CompareResults:
        """Compare two sequences of C# wrappers."""
        x_len: int = len(x)
        y_len: int = len(y)
        if x_len < y_len:
            return -1
        if x_len > y_len:
            return 1

        _x: Self
        _y: Self
        c: CompareResults
        for _x, _y in zip(x, y, strict=False):
            if (c := cls.compare(_x, _y)) != 0:
                return c
        return 0


@dataclass(frozen=True, kw_only=True)
class CType(CWrapper):
    """C# Type wrapper."""

    VOID: ClassVar[CType]

    namespace: str | None = None
    inner: Sequence[CType] = field(default_factory=list)
    reference: bool = False
    generic: bool = False
    nullable: bool = False

    @override
    def __hash__(self) -> int:
        return hash(self.full_name)

    @property
    def import_name(self) -> str:
        """Get the name to use when importing this CType."""
        name: str = self.name
        if self.namespace is not None:
            name = f"{self.namespace}.{name}"
        return name

    @property
    def doc_path(self) -> str:
        """Get the fully qualified path of this type in a DocTree."""
        name: str = self.name
        if len(self.inner) > 0:
            name = f"{name}[{', '.join(t.full_name for t in self.inner)}]"
        if self.namespace is not None:
            name = f"{self.namespace}.{name}"
        return name

    @property
    @override
    def unique_name(self) -> str:
        name: str = self.name
        if len(self.inner) > 0:
            name = f"{name}[{', '.join(t.unique_name for t in self.inner)}]"
        return name

    @property
    def full_name(self) -> str:
        """Get the full name representation of this CType."""
        name: str = self.name
        if self.reference:
            name = f"*{name}"
        if self.generic:
            name = f"${name}"
        if self.nullable:
            name = f"{name}?"
        if self.namespace is not None:
            name = f"{self.namespace}:{name}"
        if len(self.inner) > 0:
            name = f"{name}[{', '.join(t.full_name for t in self.inner)}]"
        return name

    @override
    def to_json(self) -> JsonType:
        return self.full_name

    @classmethod
    @override
    def from_json(cls, json: JsonType) -> Self | None:
        if json is None:
            return None
        if not isinstance(json, str):
            raise TypeError(f"CType JSON must be a string, got {type(json).__name__}")

        match: re.Match[str] | None = re.match(
            r"(?:(\w+(?:\.\w+)*):)?(\$?\*?\w+(?:\.\w+)*\??)(?:\[(.*)])?",
            json,
        )
        if match is None:
            return None

        name: str = match.group(2)
        inner: Sequence[CType] = []
        if (inner_str := match.group(3)) is not None:
            # Split inner types on comma-space pairs that are not between brackets
            inner = _parse_type_list(re.split(r", (?![^\[\]]*])", inner_str))
        return cls(
            name=re.sub(r"[?$*]", "", name),
            namespace=match.group(1),
            inner=inner,
            reference="*" in name,
            generic="$" in name,
            nullable="?" in name,
        )

    @classmethod
    @override
    def compare(cls, x: Self, y: Self) -> CompareResults:  # ty:ignore[invalid-method-override]
        c: CompareResults
        if (c := compare_string(x.namespace, y.namespace)) != 0:
            return c
        if (c := compare_string(x.name, y.name)) != 0:
            return c
        if (c := CType.compare_seq(x.inner, y.inner)) != 0:
            return c
        if (c := compare_boolean(x.reference, y.reference)) != 0:
            return c
        if (c := compare_boolean(x.generic, y.generic)) != 0:
            return c
        if (c := compare_boolean(x.nullable, y.nullable)) != 0:
            return c
        return 0


CType.VOID = CType(name="Void", namespace="System")


def _parse_type_list(values: Sequence[JsonType]) -> list[CType]:
    parsed: list[CType] = []
    for value in values:
        ctype: CType | None = CType.from_json(value)
        if ctype is None:
            raise ValueError(f"Invalid CType JSON: {value!r}")
        parsed.append(ctype)
    return parsed


@dataclass(frozen=True, kw_only=True)
class CParameter(CWrapper):
    """C# Parameter wrapper."""

    type: CType
    default: bool = False
    out: bool = False

    @override
    def to_json(self) -> JsonType:
        return {
            "name": self.name,
            "type": self.type.to_json(),
            "default": self.default,
            "out": self.out,
        }

    @classmethod
    @override
    def from_json(cls, json: JsonType) -> Self:
        data = _as_mapping(json, "CParameter")

        return cls(
            name=data["name"],
            type=CType.from_json(data["type"]) or CType.VOID,
            default=data["default"],
            out=data["out"],
        )

    @classmethod
    @override
    def compare(cls, x: Self, y: Self) -> CompareResults:  # ty:ignore[invalid-method-override]
        """Compare two C# wrappers."""
        return CType.compare(x.type, y.type)


@dataclass(frozen=True, kw_only=True)
class CMember(CWrapper, DocNodeMixin, ABC):
    """C# Member wrapper."""

    declaring_type: CType

    @property
    def doc_path(self) -> str:
        """Get the fully qualified path of this member in a DocTree."""
        return f"{self.declaring_type.doc_path}.{self.unique_name}"


@dataclass(frozen=True, kw_only=True)
class CField(CMember):
    """C# Field wrapper."""

    return_type: CType
    # TODO(Ryan): Check for readonly to influence Final or not
    static: bool = False

    @override
    def to_json(self) -> JsonType:
        return {
            "name": self.name,
            "declaring_type": self.declaring_type.to_json(),
            "return_type": self.return_type.to_json(),
            "static": self.static,
        }

    @override
    def doc_node(self) -> DocNode:
        return_doc: str | None = None
        if self.return_type is not None and self.return_type != CType.VOID:
            return_doc = ""
        return DocNode(name=self.unique_name, return_doc=return_doc)

    @classmethod
    @override
    def from_json(cls, json: JsonType) -> Self:
        data = _as_mapping(json, "CField")

        return cls(
            name=data["name"],
            declaring_type=CType.from_json(data["declaring_type"]) or CType.VOID,
            return_type=CType.from_json(data["return_type"]) or CType.VOID,
            static=data["static"],
        )


@dataclass(frozen=True, kw_only=True)
class CConstructor(CMember):
    """C# Constructor wrapper."""

    name: str = "__init__"
    parameters: Sequence[CParameter] = field(default_factory=list)

    @property
    def unique_name(self) -> str:
        """Get the name that appears when generating the doc JSON."""
        param_types: str = ", ".join(p.type.full_name for p in self.parameters)
        return f"{self.name}({param_types})"

    @override
    def to_json(self) -> JsonType:
        return {
            "declaring_type": self.declaring_type.to_json(),
            "parameters": [p.to_json() for p in self.parameters],
        }

    @override
    def doc_node(self) -> DocNode:
        parameter_docs: Mapping[str, str] | None = None
        if len(self.parameters) > 0:
            parameter_docs = {p.name: "" for p in self.parameters}
        return DocNode(name=self.unique_name, parameter_docs=parameter_docs)

    @classmethod
    @override
    def from_json(cls, json: JsonType) -> Self:
        data = _as_mapping(json, "CConstructor")

        return cls(
            declaring_type=CType.from_json(data["declaring_type"]) or CType.VOID,
            parameters=list(map(CParameter.from_json, data["parameters"])),
        )

    @classmethod
    @override
    def compare(cls, x: Self, y: Self) -> CompareResults:  # ty:ignore[invalid-method-override]
        return CParameter.compare_seq(x.parameters, y.parameters)


@dataclass(frozen=True, kw_only=True)
class CProperty(CMember):
    """C# Property wrapper."""

    type: CType
    setter: bool = False
    static: bool = False

    @override
    def to_json(self) -> JsonType:
        return {
            "name": self.name,
            "declaring_type": self.declaring_type.to_json(),
            "type": self.type.to_json(),
            "setter": self.setter,
            "static": self.static,
        }

    @override
    def doc_node(self) -> DocNode:
        return_doc: str | None = None
        if self.type is not None and self.type != CType.VOID:
            return_doc = ""
        return DocNode(name=self.unique_name, return_doc=return_doc)

    @classmethod
    @override
    def from_json(cls, json: JsonType) -> Self:
        data = _as_mapping(json, "CProperty")

        return cls(
            name=data["name"],
            declaring_type=CType.from_json(data["declaring_type"]) or CType.VOID,
            type=CType.from_json(data["type"]) or CType.VOID,
            setter=data["setter"],
            static=data["static"],
        )


@dataclass(frozen=True, kw_only=True)
class CMethod(CMember):
    """C# Method wrapper."""

    parameters: Sequence[CParameter] = field(default_factory=list)
    return_types: Sequence[CType] = field(default_factory=list)
    static: bool = False

    @property
    def unique_name(self) -> str:
        """Get the name that appears when generating the doc JSON."""
        param_types: str = ", ".join(p.type.full_name for p in self.parameters)
        return f"{self.name}({param_types})"

    @override
    def to_json(self) -> JsonType:
        return {
            "name": self.name,
            "declaring_type": self.declaring_type.to_json(),
            "parameters": [p.to_json() for p in self.parameters],
            "return_types": [r.to_json() for r in self.return_types],
            "static": self.static,
        }

    @override
    def doc_node(self) -> DocNode:
        parameter_docs: Mapping[str, str] | None = None
        if len(self.parameters) > 0:
            parameter_docs = {p.name: "" for p in self.parameters}
        return_doc: str | None = None
        if len(self.return_types) > 0 and self.return_types[0] != CType.VOID:
            return_doc = ""
        return DocNode(
            name=self.unique_name,
            parameter_docs=parameter_docs,
            return_doc=return_doc,
            exception_docs={},
        )

    @classmethod
    @override
    def from_json(cls, json: JsonType) -> Self:
        data = _as_mapping(json, "CMethod")

        return cls(
            name=data["name"],
            declaring_type=CType.from_json(data["declaring_type"]) or CType.VOID,
            parameters=list(map(CParameter.from_json, data["parameters"])),
            return_types=_parse_type_list(data["return_types"]),
            static=data["static"],
        )

    @classmethod
    @override
    def compare(cls, x: Self, y: Self) -> CompareResults:  # ty:ignore[invalid-method-override]
        c: CompareResults
        if (c := compare_string(x.name, y.name)) != 0:
            return c
        if (c := CParameter.compare_seq(x.parameters, y.parameters)) != 0:
            return c
        return 0


@dataclass(frozen=True, kw_only=True)
class CEvent(CMember):
    """C# Event wrapper."""

    type: CType

    @override
    def to_json(self) -> JsonType:
        return {
            "name": self.name,
            "declaring_type": self.declaring_type.to_json(),
            "type": self.type.to_json(),
        }

    @override
    def doc_node(self) -> DocNode:
        return DocNode(name=self.unique_name)

    @classmethod
    @override
    def from_json(cls, json: JsonType) -> Self:
        data = _as_mapping(json, "CEvent")

        return cls(
            name=data["name"],
            declaring_type=CType.from_json(data["declaring_type"]) or CType.VOID,
            type=CType.from_json(data["type"]) or CType.VOID,
        )


@dataclass(frozen=True, kw_only=True)
class CTypeDefinition(CWrapper, DocNodeMixin, MergeMixin, ABC):
    """Base class for C# type definition wrappers."""

    namespace: str | None = None
    parent: CType | None = None

    @property
    def qualified_name(self) -> str:
        """Get the full qualified name."""
        if self.parent is None:
            return self.name
        return f"{self.parent.name}.{self.name}"

    @property
    @override
    def unique_name(self) -> str:
        name: str = super().unique_name
        generic_args: Sequence[CType] = getattr(self, "generic_args", [])
        if len(generic_args) > 0:
            generic: str = ", ".join(t.full_name for t in generic_args)
            name = f"{name}[{generic}]"
        return name

    @property
    def doc_path(self) -> str:
        """Get the fully qualified path of this type in a DocTree."""
        prefix: str = self.parent.doc_path if self.parent is not None else (self.namespace or "")
        return f"{prefix}.{self.unique_name}" if prefix else self.unique_name

    @classmethod
    @override
    def from_json(cls, json: JsonType) -> Self:
        data = _as_mapping(json, "CTypeDefinition")

        match data["type"]:
            case "class":
                return cast("Self", CClass.from_json(json))
            case "enum":
                return cast("Self", CEnum.from_json(json))
            case "delegate":
                return cast("Self", CDelegate.from_json(json))
        raise NotImplementedError  # pragma: no cover

    @classmethod
    @override
    def merge(cls, obj1: Self, obj2: Self) -> Self:  # ty:ignore[invalid-method-override]
        match obj1, obj2:
            case CClass(), CClass():
                return cast("Self", CClass.merge(obj1, obj2))
            case CEnum(), CEnum():
                return cast("Self", CEnum.merge(obj1, obj2))
            case CDelegate(), CDelegate():
                return cast("Self", CDelegate.merge(obj1, obj2))
        # noinspection PyUnreachableCode
        raise TypeError(
            f"Type definitions are not the same: {type(obj1)} != {type(obj2)}",
        )  # pragma: no cover


@dataclass(frozen=True, kw_only=True)
class CClass(CTypeDefinition):
    """C# Class wrapper."""

    abstract: bool = False
    generic_args: Sequence[CType] = field(default_factory=list)
    super_class: CType | None = None
    interfaces: Sequence[CType] = field(default_factory=list)
    fields: Mapping[str, CField] = field(default_factory=dict)
    constructors: Mapping[str, CConstructor] = field(default_factory=dict)
    properties: Mapping[str, CProperty] = field(default_factory=dict)
    methods: Mapping[str, CMethod] = field(default_factory=dict)
    events: Mapping[str, CEvent] = field(default_factory=dict)
    nested_types: Mapping[str, CTypeDefinition] = field(default_factory=dict)

    @override
    def to_json(self) -> JsonType:
        return {
            "type": "class",
            "name": self.name,
            "namespace": self.namespace,
            "parent": None if self.parent is None else self.parent.to_json(),
            "abstract": self.abstract,
            "generic_args": [a.to_json() for a in self.generic_args],
            "super_class": None if self.super_class is None else self.super_class.to_json(),
            "interfaces": sorted(i.to_json() for i in self.interfaces),  # ty:ignore[invalid-argument-type]
            "fields": {k: v.to_json() for k, v in self.fields.items()},
            "constructors": {k: v.to_json() for k, v in self.constructors.items()},
            "properties": {k: v.to_json() for k, v in self.properties.items()},
            "methods": {k: v.to_json() for k, v in self.methods.items()},
            "events": {k: v.to_json() for k, v in self.events.items()},
            "nested_types": {k: v.to_json() for k, v in self.nested_types.items()},
        }

    @override
    def doc_node(self) -> DocNode:
        members: Sequence[CMember] = (
            *self.fields.values(),
            *self.constructors.values(),
            *self.properties.values(),
            *self.methods.values(),
            *self.events.values(),
        )
        return DocNode(
            self.unique_name,
            children=[
                *(
                    m.doc_node()
                    for m in members
                    if m.declaring_type.namespace == self.namespace
                    and m.declaring_type.name == self.qualified_name
                ),
                *(c.doc_node() for c in self.nested_types.values()),
            ],
        )

    @classmethod
    @override
    def from_json(cls, json: JsonType) -> Self:
        data = _as_mapping(json, "CClass")

        return cls(
            name=data["name"],
            namespace=data["namespace"],
            parent=CType.from_json(data["parent"]),
            abstract=data["abstract"],
            generic_args=_parse_type_list(data["generic_args"]),
            super_class=CType.from_json(data["super_class"]),
            interfaces=_parse_type_list(data["interfaces"]),
            fields={k: CField.from_json(v) for k, v in data["fields"].items()},
            constructors={k: CConstructor.from_json(v) for k, v in data["constructors"].items()},
            properties={k: CProperty.from_json(v) for k, v in data["properties"].items()},
            methods={k: CMethod.from_json(v) for k, v in data["methods"].items()},
            events={k: CEvent.from_json(v) for k, v in data["events"].items()},
            nested_types={k: CTypeDefinition.from_json(v) for k, v in data["nested_types"].items()},
        )

    @classmethod
    @override
    def merge(cls, obj1: Self, obj2: Self) -> Self:  # ty:ignore[invalid-method-override]
        logger.debug("Merging CClasses %r and %r", obj1.name, obj2.name)

        def first[T: CWrapper](o1: T, _: T) -> T:  # pragma: no cover
            return o1

        interfaces: Sequence[CType] = merge_sequence(obj1.interfaces, obj2.interfaces, first) or []
        fields: Mapping[str, CField] = (
            merge_mapping(
                obj1.fields,
                obj2.fields,
                first,
            )
            or {}
        )
        constructors: Mapping[str, CConstructor] = (
            merge_mapping(
                obj1.constructors,
                obj2.constructors,
                first,
            )
            or {}
        )
        properties: Mapping[str, CProperty] = (
            merge_mapping(
                obj1.properties,
                obj2.properties,
                first,
            )
            or {}
        )
        methods: Mapping[str, CMethod] = (
            merge_mapping(
                obj1.methods,
                obj2.methods,
                first,
            )
            or {}
        )
        events: Mapping[str, CEvent] = (
            merge_mapping(
                obj1.events,
                obj2.events,
                first,
            )
            or {}
        )
        nested_types: Mapping[str, CTypeDefinition] = (
            merge_mapping(
                obj1.nested_types,
                obj2.nested_types,
                CTypeDefinition.merge,
            )
            or {}
        )

        return cls(
            name=obj1.name,
            namespace=obj1.namespace,
            parent=obj1.parent,
            abstract=obj1.abstract,
            generic_args=obj1.generic_args,
            super_class=obj1.super_class,
            interfaces=sorted(interfaces),
            fields=dict(sorted(fields.items())),
            constructors=dict(sorted(constructors.items())),
            properties=dict(sorted(properties.items())),
            methods=dict(sorted(methods.items())),
            events=dict(sorted(events.items())),
            nested_types=dict(sorted(nested_types.items())),
        )


@dataclass(frozen=True, kw_only=True)
class CEnum(CTypeDefinition):
    """C# Enum wrapper."""

    fields: Sequence[str] = field(default_factory=list)

    @override
    def to_json(self) -> JsonType:
        return {
            "type": "enum",
            "name": self.name,
            "namespace": self.namespace,
            "parent": None if self.parent is None else self.parent.to_json(),
            "fields": self.fields,
        }

    @override
    def doc_node(self) -> DocNode:
        return DocNode(
            self.unique_name,
            children=[DocNode(f) for f in self.fields],
        )

    @classmethod
    @override
    def from_json(cls, json: JsonType) -> Self:
        data = _as_mapping(json, "CEnum")

        return cls(
            name=data["name"],
            namespace=data["namespace"],
            parent=CType.from_json(data["parent"]),
            fields=list(data["fields"]),
        )

    @classmethod
    @override
    def merge(cls, obj1: Self, obj2: Self) -> Self:  # ty:ignore[invalid-method-override]
        logger.debug("Merging CEnums %r and %r", obj1.name, obj2.name)

        return cls(
            name=obj1.name,
            namespace=obj1.namespace,
            parent=obj1.parent,
            fields=obj1.fields,
        )


@dataclass(frozen=True, kw_only=True)
class CDelegate(CTypeDefinition):
    """C# Delegate wrapper."""

    parameters: Sequence[CParameter] = field(default_factory=list)
    return_type: CType = CType.VOID

    @property
    @override
    def unique_name(self) -> str:
        param_types: str = ", ".join(p.type.full_name for p in self.parameters)
        return f"{self.name}({param_types})"

    @override
    def to_json(self) -> JsonType:
        return {
            "type": "delegate",
            "name": self.name,
            "namespace": self.namespace,
            "parent": None if self.parent is None else self.parent.to_json(),
            "parameters": [p.to_json() for p in self.parameters],
            "return_type": self.return_type.to_json(),
        }

    @override
    def doc_node(self) -> DocNode:
        parameter_docs: Mapping[str, str] | None = None
        if len(self.parameters) > 0:
            parameter_docs = {p.name: "" for p in self.parameters}
        return_doc: str | None = None
        if self.return_type is not None and self.return_type != CType.VOID:
            return_doc = ""
        return DocNode(self.unique_name, parameter_docs=parameter_docs, return_doc=return_doc)

    @classmethod
    @override
    def from_json(cls, json: JsonType) -> Self:
        data = _as_mapping(json, "CDelegate")

        return cls(
            name=data["name"],
            namespace=data["namespace"],
            parent=CType.from_json(data["parent"]),
            parameters=list(map(CParameter.from_json, data["parameters"])),
            return_type=CType.from_json(data["return_type"]) or CType.VOID,
        )

    @classmethod
    @override
    def merge(cls, obj1: Self, obj2: Self) -> Self:  # ty:ignore[invalid-method-override]
        logger.debug("Merging CDelegates %r and %r", obj1.name, obj2.name)

        return cls(
            name=obj1.name,
            namespace=obj1.namespace,
            parent=obj1.parent,
            parameters=obj1.parameters,
            return_type=obj1.return_type,
        )


@dataclass(frozen=True, kw_only=True)
class CNamespace(CWrapper, DocNodeMixin, MergeMixin):
    """C# Namespace wrapper."""

    types: Mapping[str, CTypeDefinition] = field(default_factory=dict)

    @override
    def to_json(self) -> JsonType:
        return {
            "name": self.name,
            "types": {k: v.to_json() for k, v in self.types.items()},
        }

    @override
    def doc_node(self) -> DocNode:
        namespaces: Sequence[str] = self.unique_name.split(".")
        node: DocNode = DocNode(
            namespaces[-1],
            children=[t.doc_node() for t in self.types.values()],
        )
        for ns in reversed(namespaces[:-1]):
            node = DocNode(ns, children=[node])
        return node

    @classmethod
    @override
    def from_json(cls, json: JsonType) -> Self:
        data = _as_mapping(json, "CNamespace")

        return cls(
            name=data["name"],
            types={k: CTypeDefinition.from_json(v) for k, v in data["types"].items()},
        )

    @classmethod
    @override
    def merge(cls, obj1: Self, obj2: Self) -> Self:  # ty:ignore[invalid-method-override]
        logger.debug("Merging CNamespaces %r and %r", obj1.name, obj2.name)
        mapping: Mapping[str, CTypeDefinition] = (
            merge_mapping(
                obj1.types,
                obj2.types,
                CTypeDefinition.merge,
            )
            or {}
        )

        return cls(
            name=obj1.name,
            types=dict(sorted(mapping.items())),
        )


@dataclass(frozen=True)
class CAssembly(CWrapper):
    """C# Assembly wrapper."""

    # Default assembly version, not a network bind address.
    version: str = "0.0.0.0"  # nosec B104
    namespaces: Mapping[str, CNamespace] = field(default_factory=dict)

    @override
    def to_json(self) -> JsonType:
        return {
            "name": self.name,
            "version": self.version,
            "namespaces": {k: v.to_json() for k, v in self.namespaces.items()},
        }

    def doc_tree(self) -> DocTree:
        """Create a DocTree for this CAssembly."""
        nodes: dict[str, DocNode] = {}
        namespace: CNamespace
        for namespace in self.namespaces.values():
            ns_node: DocNode = namespace.doc_node()
            if ns_node.name in nodes:
                ns_node = DocNode.merge(ns_node, nodes[ns_node.name])
            nodes[ns_node.name] = ns_node
        return DocTree(children=list(nodes.values()))

    @classmethod
    @override
    def from_json(cls, json: JsonType) -> Self:
        data = _as_mapping(json, "CAssembly")

        return cls(
            name=data["name"],
            version=data["version"],
            namespaces={k: CNamespace.from_json(v) for k, v in data["namespaces"].items()},
        )

    @classmethod
    @override
    def compare(cls, x: Self, y: Self) -> CompareResults:  # ty:ignore[invalid-method-override]
        c: CompareResults
        if (c := compare_string(x.name, y.name)) != 0:
            return c
        if (c := compare_version(x.version, y.version)) != 0:
            return c
        return 0
