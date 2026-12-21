"""Extract stubs from C# libraries to create skeleton files."""

from __future__ import annotations

import json
import re
import sys
from argparse import ZERO_OR_MORE
from collections import defaultdict
from concurrent.futures import Executor
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING
from typing import override

# Reads local compiler-generated XML documentation.
from xml.etree import ElementTree as ET  # nosec B405

import clr
from System import Delegate
from System import MulticastDelegate
from System import Nullable
from System import TypeLoadException
from System.Reflection import BindingFlags
from System.Reflection import TypeInfo

from stubgen.command import CommandArguments
from stubgen.log import get_logger
from stubgen.model import CAssembly
from stubgen.model import CClass
from stubgen.model import CConstructor
from stubgen.model import CDelegate
from stubgen.model import CEnum
from stubgen.model import CEvent
from stubgen.model import CField
from stubgen.model import CMember
from stubgen.model import CMethod
from stubgen.model import CNamespace
from stubgen.model import CParameter
from stubgen.model import CProperty
from stubgen.model import CType
from stubgen.model import CTypeDefinition
from stubgen.model import DocNode
from stubgen.model import DocTree
from stubgen.util import _is_valid_python_name
from stubgen.util import make_python_name

if TYPE_CHECKING:  # pragma: no cover
    from argparse import ArgumentParser

    # noinspection PyProtectedMember
    from argparse import _SubParsersAction
    from collections.abc import Callable
    from collections.abc import Iterable
    from collections.abc import Mapping
    from collections.abc import Sequence
    from logging import Logger

    from System import Type as ClrType
    from System.Reflection import Assembly
    from System.Reflection import ConstructorInfo
    from System.Reflection import EventInfo
    from System.Reflection import FieldInfo
    from System.Reflection import MethodInfo
    from System.Reflection import ParameterInfo
    from System.Reflection import PropertyInfo

    from stubgen.command import CommandResult
    from stubgen.model import CWrapper

    type ExtractFunc[M, T] = Callable[[M], T]
    type MemberFunc[T] = Callable[[TypeInfo, BindingFlags], Iterable[T]]

logger: Logger = get_logger(__name__)

# TODO(Ryan): Extract generic parameter constraints GetGenericParameterConstraints()
# TODO(Ryan): Out generic parameter type is not recognized as generic


# noinspection PyUnreachableCode
def extract_type(info: TypeInfo | None, use_generic: bool = False) -> CType | None:
    """Extract a TypeInfo object into a CType."""
    if info is None:
        return None

    if use_generic and info.IsConstructedGenericType:
        # Converts IEquatable[Class] -> IEquatable[$T]
        info = info.GetGenericTypeDefinition()

    name: str = make_python_name(info.Name)
    if info.IsArray and name != "Array":
        inner: CType | None = extract_type(info.GetElementType())
        return CType(
            name="Array",
            namespace="System",
            inner=[] if inner is None else [inner],
        )

    reference: bool = info.IsByRef
    nullable: bool = False

    underlying_type: TypeInfo | None = Nullable.GetUnderlyingType(info)  # ty:ignore[unresolved-attribute]
    if underlying_type is not None:
        info = underlying_type
        name = make_python_name(info.Name)
        nullable = True

    generic: bool = info.IsGenericParameter
    if info.IsNested and not generic:
        parent: TypeInfo = info.DeclaringType
        while parent is not None:
            name = f"{make_python_name(parent.Name)}.{name}"
            parent = parent.DeclaringType

    extracted: CType = CType(
        name=name,
        namespace=None if generic else info.Namespace,
        inner=_extract_type_list(info.GetGenericArguments()),
        reference=reference,
        generic=generic,
        nullable=nullable,
    )

    if info.IsArray and extracted.name != "Array":
        return CType(name="Array", namespace="System", inner=[extracted])
    return extracted


def _extract_type_list(infos: Iterable[ClrType | None]) -> list[CType]:
    extracted: list[CType] = []
    for info in infos:
        ctype: CType | None = extract_type(info)
        if ctype is not None:
            extracted.append(ctype)
    return extracted


def extract_parameter(info: ParameterInfo) -> CParameter:
    """Extract a ParameterInfo object into a CParameter."""
    default: bool
    try:
        # This is here because record methods don't have "HasDefaultValue"
        default = info.HasDefaultValue
    except TypeLoadException:  # ty:ignore[invalid-exception-caught]
        default = info.IsOptional

    return CParameter(
        name="param" if info.Name is None else make_python_name(info.Name),
        type=extract_type(info.ParameterType) or CType.VOID,
        default=default,
        out=info.IsOut,
    )


def extract_field(info: FieldInfo) -> CField:
    """Extract a FieldInfo object into a CField."""
    return CField(
        name=make_python_name(info.Name),
        declaring_type=extract_type(info.DeclaringType, use_generic=True) or CType.VOID,
        return_type=extract_type(info.FieldType) or CType.VOID,
        static=info.IsStatic,
    )


def extract_constructor(info: ConstructorInfo) -> CConstructor:
    """Extract a ConstructorInfo object into a CConstructor."""
    return CConstructor(
        declaring_type=extract_type(info.DeclaringType, use_generic=True) or CType.VOID,
        parameters=list(map(extract_parameter, info.GetParameters())),
    )


def extract_property(info: PropertyInfo) -> CProperty:
    """Extract a PropertyInfo object into a CProperty."""
    get_method: MethodInfo = info.GetGetMethod()
    set_method: MethodInfo = info.GetSetMethod()

    declaring_type: TypeInfo = info.DeclaringType
    # noinspection PyUnreachableCode
    if get_method is not None:
        declaring_type = get_method.GetBaseDefinition().DeclaringType

    return CProperty(
        name=make_python_name(info.Name),
        declaring_type=extract_type(declaring_type, use_generic=True) or CType.VOID,
        type=extract_type(info.PropertyType) or CType.VOID,
        setter=set_method is not None,
        static=get_method is not None and get_method.IsStatic,
    )


def extract_method(info: MethodInfo) -> CMethod:
    """Extract a MethodInfo object into a CMethod."""
    return_types: list[CType] = [extract_type(info.ReturnType) or CType.VOID]

    parameters: list[CParameter] = []
    for parameter_info in info.GetParameters():
        parameter: CParameter = extract_parameter(parameter_info)
        parameters.append(parameter)
        if parameter.out:
            return_types.append(parameter.type)

    return CMethod(
        name=make_python_name(info.Name),
        declaring_type=extract_type(info.GetBaseDefinition().DeclaringType, use_generic=True)
        or CType.VOID,
        parameters=parameters,
        return_types=return_types,
        static=info.IsStatic,
    )


def extract_event(info: EventInfo) -> CEvent:
    """Extract a EventInfo object into a CEvent."""
    return CEvent(
        name=make_python_name(info.Name),
        declaring_type=extract_type(info.DeclaringType) or CType.VOID,
        type=extract_type(info.EventHandlerType) or CType.VOID,
    )


def _extract_members[T: CWrapper](
    type_info: TypeInfo,
    member_func: MemberFunc,
    skip_parents: bool = False,
) -> dict[str, T]:
    binding_flags: BindingFlags = BindingFlags.Public | BindingFlags.Instance | BindingFlags.Static
    found: dict[str, T] = {obj.unique_name: obj for obj in member_func(type_info, binding_flags)}

    def get_parents(type_info: TypeInfo) -> list[TypeInfo]:
        parents: list[TypeInfo] = []
        if type_info.BaseType is not None:
            parents.append(type_info.BaseType)
            parents.extend(get_parents(type_info.BaseType))
        interface: TypeInfo
        for interface in type_info.GetInterfaces():
            parents.append(interface)
            parents.extend(get_parents(interface))
        return parents

    if skip_parents:
        return found

    binding_flags = BindingFlags.Public | BindingFlags.Instance
    parent: TypeInfo
    for parent in get_parents(type_info):
        member: T
        for member in member_func(parent, binding_flags):
            key: str = member.unique_name
            try:
                existing: T = found[key]
                if isinstance(existing, CTypeDefinition) and isinstance(
                    member,
                    CTypeDefinition,
                ):
                    found[key] = replace(existing, parent=member.parent)
                elif isinstance(existing, CMember) and isinstance(member, CMember):
                    found[key] = replace(existing, declaring_type=member.declaring_type)
                else:
                    found[key] = member
            except KeyError:
                found[key] = member

    return dict(sorted(found.items()))


def _get_fields(type_info: TypeInfo, binding_flags: BindingFlags) -> Iterable[CField]:
    return map(extract_field, type_info.GetFields(binding_flags))


def _get_constructors(type_info: TypeInfo, binding_flags: BindingFlags) -> Iterable[CConstructor]:
    return map(extract_constructor, type_info.GetConstructors(binding_flags))


def _get_properties(type_info: TypeInfo, binding_flags: BindingFlags) -> Iterable[CProperty]:
    return map(extract_property, type_info.GetProperties(binding_flags))


DUNDER_METHODS: Mapping[str, tuple[str, bool]] = {
    "op_Addition": ("__add__", True),
    "op_BitwiseAnd": ("__and__", True),
    "op_BitwiseOr": ("__or__", True),
    # op_Decrement
    "op_Division": ("__truediv__", True),
    "op_Equality": ("__eq__", True),
    "op_ExclusiveOr": ("__xor__", True),
    "op_GreaterThan": ("__gt__", True),
    "op_GreaterThanOrEqual": ("__ge__", True),
    # op_Implicit
    # op_Increment
    "op_Inequality": ("__ne__", True),
    "op_LeftShift": ("__lshift__", True),
    "op_LessThan": ("__lt__", True),
    "op_LessThanOrEqual": ("__le__", True),
    "op_Modulus": ("__mod__", True),
    "op_Multiply": ("__mul__", True),
    "op_OnesComplement": ("__invert__", True),
    "op_RightShift": ("__rshift__", True),
    "op_Subtraction": ("__sub__", True),
    "op_UnaryNegation": ("__neg__", True),
    "op_UnaryPlus": ("__pos__", True),
    # op_UnsignedRightShift
    "get_Item": ("__getitem__", False),
    "set_Item": ("__setitem__", False),
    "Remove": ("__delitem__", False),
    "get_Count": ("__len__", False),
    "Contains": ("__contains__", False),
    "ContainsKey": ("__contains__", False),
}


def _get_methods(type_info: TypeInfo) -> dict[str, CMethod]:
    def _get(type_info: TypeInfo, binding_flags: BindingFlags) -> Iterable[CMethod]:
        return map(extract_method, type_info.GetMethods(binding_flags))

    methods: dict[str, CMethod] = _extract_members(type_info, _get)

    dunder_methods: list[CMethod] = []
    method: CMethod
    for method in methods.values():
        if method.name in DUNDER_METHODS:
            dunder_name: str
            remove_param: bool
            dunder_name, remove_param = DUNDER_METHODS[method.name]
            dunder_methods.append(
                replace(
                    method,
                    name=dunder_name,
                    parameters=(
                        [replace(p, name="other") for p in method.parameters[1:]]
                        if remove_param
                        else method.parameters
                    ),
                    static=False,
                ),
            )
        elif method.name == "GetEnumerator":
            dunder_methods.append(
                replace(
                    method,
                    name="__iter__",
                    return_types=[
                        replace(
                            method.return_types[0],
                            name="Iterator",
                            namespace="collections.abc",
                        ),
                    ],
                ),
            )
    methods.update({m.unique_name: m for m in dunder_methods})

    return {
        k: m
        for k, m in methods.items()
        if not m.name.startswith(("get_", "set_", "add_", "remove_"))
    }


def _get_events(type_info: TypeInfo, binding_flags: BindingFlags) -> Iterable[CEvent]:
    return map(extract_event, type_info.GetEvents(binding_flags))


def _get_nested(
    type_info: TypeInfo, binding_flags: BindingFlags
) -> Iterable[CTypeDefinition | None]:
    return map(extract_type_def, type_info.GetNestedTypes(binding_flags))


def extract_type_def(info: TypeInfo) -> CTypeDefinition | None:
    """Extract a TypeInfo into a wrapper."""
    if info.IsValueType:
        if info.IsEnum:
            return extract_enum(info)
        return extract_class(info)
    if info.IsInterface:
        return extract_class(info)
    # noinspection PyTypeChecker
    if info not in (Delegate, MulticastDelegate) and info.IsSubclassOf(Delegate):  # ty:ignore[invalid-argument-type]
        return extract_delegate(info)
    if info.IsClass:
        return extract_class(info)
    # This should never be reached unless C# adds a new fundamental type
    return None  # pragma: no cover


def extract_class(info: TypeInfo) -> CClass:
    """Extract a TypeInfo object into a CClass."""
    logger.info("Extracting class '%s.%s'", info.Namespace, info.Name)

    return CClass(
        name=make_python_name(info.Name),
        namespace=info.Namespace,
        parent=extract_type(info.DeclaringType),
        abstract=info.IsAbstract,
        generic_args=_extract_type_list(info.GetGenericArguments()),
        super_class=extract_type(info.BaseType),
        interfaces=sorted(_extract_type_list(info.GetInterfaces())),
        fields=_extract_members(info, _get_fields),
        constructors=_extract_members(info, _get_constructors, skip_parents=True),
        properties=_extract_members(info, _get_properties),
        methods=_get_methods(info),
        events=_extract_members(info, _get_events),
        nested_types=_extract_members(info, _get_nested),
    )


def extract_enum(info: TypeInfo) -> CEnum:
    """Extract a TypeInfo object into a CEnum."""
    logger.info("Extracting enum '%s.%s'", info.Namespace, info.Name)

    return CEnum(
        name=make_python_name(info.Name),
        namespace=info.Namespace,
        parent=extract_type(info.DeclaringType),
        fields=list(map(make_python_name, info.GetEnumNames())),
    )


def extract_delegate(info: TypeInfo) -> CDelegate:
    """Extract a TypeInfo object into a CDelegate."""
    logger.info("Extracting delegate '%s.%s'", info.Namespace, info.Name)

    invoke: MethodInfo = info.GetMethod("Invoke")

    return CDelegate(
        name=make_python_name(info.Name),
        namespace=info.Namespace,
        parent=extract_type(info.DeclaringType),
        parameters=list(map(extract_parameter, invoke.GetParameters())),
        return_type=extract_type(invoke.ReturnType) or CType.VOID,
    )


def _is_valid_type(type_info: TypeInfo) -> bool:
    if type_info.Namespace is None or type_info.IsNested:
        return False
    if "." in type_info.Namespace:
        return all(map(_is_valid_python_name, type_info.Namespace.split(".")))
    return _is_valid_python_name(type_info.Namespace)


@dataclass(frozen=True)
class DocContent:
    """Documentation parsed from one compiler XML documentation member."""

    doc: str = ""
    parameters: Mapping[str, str] = field(default_factory=dict)
    returns: str | None = None
    exceptions: Mapping[str, str] = field(default_factory=dict)


def _xml_tag(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _simplify_cref(cref: str) -> str:
    """Convert an XML documentation cref into a short readable name."""
    name: str = cref.split(":", 1)[1] if ":" in cref else cref
    name = name.split("(", 1)[0]
    name = re.sub(r"\{.*\}", "", name)
    name = re.split(r"[.#]", name)[-1]
    return re.sub(r"`+\d+", "", name)


def _render_xml_text(element: ET.Element) -> str:
    """Render inline XML documentation elements as plain text."""
    parts: list[str] = [] if element.text is None else [element.text]
    for child in element:
        tag: str = _xml_tag(child)
        if tag in {"see", "seealso"}:
            inner: str = _render_xml_text(child).strip()
            if inner:
                parts.append(inner)
            elif cref := child.attrib.get("cref"):
                parts.append(_simplify_cref(cref))
            elif langword := child.attrib.get("langword"):
                parts.append(langword)
            elif href := child.attrib.get("href"):
                parts.append(href)
        elif tag in {"paramref", "typeparamref"}:
            parts.append(child.attrib.get("name", ""))
        elif tag in {"para", "br"}:
            parts.append(f"\n{_render_xml_text(child)}\n")
        else:
            parts.append(_render_xml_text(child))
        if child.tail is not None:
            parts.append(child.tail)
    return "".join(parts)


def _clean_xml_text(element: ET.Element | None) -> str:
    """Normalize rendered XML documentation text while preserving paragraphs."""
    if element is None:
        return ""
    raw: str = _render_xml_text(element)
    lines: list[str] = [re.sub(r"\s+", " ", line).strip() for line in raw.splitlines()]
    return "\n".join(line for line in lines if line)


def parse_xml_docs(xml_path: Path) -> Mapping[str, DocContent]:
    """Parse compiler XML documentation into DocContent keyed by XML member id."""
    # Parses compiler-generated XML documentation next to the assembly.
    root: ET.Element = ET.parse(xml_path).getroot()  # nosec B314
    members: ET.Element | None = root.find("members")
    if members is None:
        return {}

    docs: dict[str, DocContent] = {}
    for member in members:
        name: str | None = member.attrib.get("name")
        if name is None:
            continue

        summary: str = _clean_xml_text(member.find("summary")) or _clean_xml_text(
            member.find("value"),
        )
        remarks: str = _clean_xml_text(member.find("remarks"))
        if summary and remarks:
            summary = f"{summary}\n{remarks}"
        elif remarks:
            summary = remarks

        returns_element: ET.Element | None = member.find("returns")
        if returns_element is None:
            returns_element = member.find("return")

        exceptions: dict[str, str] = {}
        for exception in member.findall("exception"):
            key: str = _simplify_cref(exception.attrib.get("cref", "")) or "Exception"
            text: str = _clean_xml_text(exception)
            if key in exceptions and exceptions[key] and text:
                exceptions[key] = f"{exceptions[key]}\n{text}"
            elif key not in exceptions or text:
                exceptions[key] = text

        docs[name] = DocContent(
            doc=summary,
            parameters={
                param.attrib["name"]: _clean_xml_text(param)
                for param in member.findall("param")
                if "name" in param.attrib
            },
            returns=_clean_xml_text(returns_element) if returns_element is not None else None,
            exceptions=exceptions,
        )
    return docs


def _xml_type_id(info: TypeInfo) -> str:
    """Get the declaring type prefix used in XML documentation member ids."""
    return (info.FullName or info.Name).replace("+", ".")


def _xml_type_name(info: ClrType) -> str:
    """Get the XML documentation type reference for a runtime type."""
    if info.IsByRef:
        return f"{_xml_type_name(info.GetElementType())}@"
    if info.IsPointer:
        return f"{_xml_type_name(info.GetElementType())}*"
    if info.IsArray:
        rank: int = info.GetArrayRank()
        suffix: str = "[]" if rank == 1 else f"[{','.join(['0:'] * rank)}]"
        return f"{_xml_type_name(info.GetElementType())}{suffix}"
    if info.IsGenericParameter:
        prefix: str = "``" if info.DeclaringMethod is not None else "`"
        return f"{prefix}{info.GenericParameterPosition}"
    if info.IsGenericType:
        definition: ClrType = info.GetGenericTypeDefinition()
        name: str = re.sub(r"`\d+", "", (definition.FullName or definition.Name).replace("+", "."))
        args: str = ",".join(_xml_type_name(arg) for arg in info.GetGenericArguments())
        return f"{name}{{{args}}}"
    return (info.FullName or info.Name).replace("+", ".")


def _xml_constructor_id(type_info: TypeInfo, constructor: ConstructorInfo) -> str:
    params: str = ",".join(
        _xml_type_name(param.ParameterType) for param in constructor.GetParameters()
    )
    suffix: str = f"({params})" if params else ""
    return f"M:{_xml_type_id(type_info)}.#ctor{suffix}"


def _xml_method_id(type_info: TypeInfo, method: MethodInfo) -> str:
    name: str = method.Name.replace(".", "#")
    if method.IsGenericMethod:
        name = f"{name}``{len(method.GetGenericArguments())}"
    params: str = ",".join(_xml_type_name(param.ParameterType) for param in method.GetParameters())
    suffix: str = ""
    if method.Name in {"op_Implicit", "op_Explicit"}:
        suffix = f"~{_xml_type_name(method.ReturnType)}"
    if params:
        return f"M:{_xml_type_id(type_info)}.{name}({params}){suffix}"
    return f"M:{_xml_type_id(type_info)}.{name}{suffix}"


def _xml_property_id(type_info: TypeInfo, prop: PropertyInfo) -> str:
    params: str = ",".join(
        _xml_type_name(param.ParameterType) for param in prop.GetIndexParameters()
    )
    suffix: str = f"({params})" if params else ""
    return f"P:{_xml_type_id(type_info)}.{prop.Name.replace('.', '#')}{suffix}"


def _is_delegate_type(info: TypeInfo) -> bool:
    return info not in (Delegate, MulticastDelegate) and info.IsSubclassOf(  # ty:ignore[invalid-argument-type]
        Delegate,
    )


def _model_type_doc_path(info: TypeInfo) -> str:
    """Get the DocTree path that the skeleton model assigns to a runtime type."""
    name: str = make_python_name(info.Name)
    if _is_delegate_type(info):
        invoke: MethodInfo = info.GetMethod("Invoke")
        param_types: list[CType] = [
            extract_type(param.ParameterType) or CType.VOID for param in invoke.GetParameters()
        ]
        unique_name: str = f"{name}({', '.join(t.full_name for t in param_types)})"
    else:
        generic_args: list[CType] = [
            extract_type(arg) or CType.VOID for arg in info.GetGenericArguments()
        ]
        unique_name = name
        if generic_args:
            unique_name = f"{name}[{', '.join(t.full_name for t in generic_args)}]"

    if info.IsNested:
        return f"{_model_type_doc_path(info.DeclaringType)}.{unique_name}"
    namespace: str | None = info.Namespace
    return f"{namespace}.{unique_name}" if namespace else unique_name


def _orig_param_name(parameter: ParameterInfo) -> str:
    return "param" if parameter.Name is None else parameter.Name


def _align_param_docs(
    content: DocContent,
    parameters: Sequence[CParameter],
    orig_names: Sequence[str],
) -> DocContent:
    parameter_docs: dict[str, str] = {
        param.name: content.parameters.get(orig_name, "")
        for param, orig_name in zip(parameters, orig_names, strict=False)
    }
    return replace(content, parameters=parameter_docs)


def _property_for_accessor(
    properties: Sequence[PropertyInfo],
    method: MethodInfo,
) -> PropertyInfo | None:
    for prop in properties:
        if prop.GetGetMethod() == method or prop.GetSetMethod() == method:
            return prop
    return None


def _declared_flags() -> BindingFlags:
    return (
        BindingFlags.Public
        | BindingFlags.Instance
        | BindingFlags.Static
        | BindingFlags.DeclaredOnly
    )


def _collect_type_doc(
    type_info: TypeInfo,
    type_path: str,
    xml_docs: Mapping[str, DocContent],
    docs: dict[str, DocContent],
) -> None:
    content: DocContent | None = xml_docs.get(f"T:{_xml_type_id(type_info)}")
    if content is None:
        return
    if _is_delegate_type(type_info):
        invoke: MethodInfo = type_info.GetMethod("Invoke")
        delegate: CDelegate = extract_delegate(type_info)
        orig_names: list[str] = [_orig_param_name(p) for p in invoke.GetParameters()]
        docs[type_path] = _align_param_docs(content, delegate.parameters, orig_names)
    else:
        docs[type_path] = content


def _collect_constructor_docs(
    type_info: TypeInfo,
    type_path: str,
    xml_docs: Mapping[str, DocContent],
    docs: dict[str, DocContent],
) -> None:
    for constructor in type_info.GetConstructors(_declared_flags()):
        content: DocContent | None = xml_docs.get(_xml_constructor_id(type_info, constructor))
        if content is None:
            continue
        model: CConstructor = extract_constructor(constructor)
        orig_names: list[str] = [_orig_param_name(p) for p in constructor.GetParameters()]
        docs[f"{type_path}.{model.unique_name}"] = _align_param_docs(
            content,
            model.parameters,
            orig_names,
        )


def _collect_property_docs(
    type_info: TypeInfo,
    type_path: str,
    properties: Sequence[PropertyInfo],
    xml_docs: Mapping[str, DocContent],
    docs: dict[str, DocContent],
) -> None:
    for prop in properties:
        content: DocContent | None = xml_docs.get(_xml_property_id(type_info, prop))
        if content is not None:
            docs[f"{type_path}.{make_python_name(prop.Name)}"] = content


def _method_content(
    type_info: TypeInfo,
    method: MethodInfo,
    properties: Sequence[PropertyInfo],
    xml_docs: Mapping[str, DocContent],
) -> DocContent | None:
    if method.Name.startswith(("get_", "set_")):
        prop: PropertyInfo | None = _property_for_accessor(properties, method)
        if prop is None:
            return None
        return xml_docs.get(_xml_property_id(type_info, prop))
    return xml_docs.get(_xml_method_id(type_info, method))


def _collect_method_alias_docs(
    method: MethodInfo,
    model: CMethod,
    content: DocContent,
    orig_names: Sequence[str],
    type_path: str,
    docs: dict[str, DocContent],
) -> None:
    if method.Name in DUNDER_METHODS:
        dunder_name: str
        remove_param: bool
        dunder_name, remove_param = DUNDER_METHODS[method.Name]
        alias: CMethod = replace(
            model,
            name=dunder_name,
            parameters=(
                [replace(p, name="other") for p in model.parameters[1:]]
                if remove_param
                else model.parameters
            ),
            static=False,
        )
        alias_orig: Sequence[str] = orig_names[1:] if remove_param else orig_names
        docs[f"{type_path}.{alias.unique_name}"] = _align_param_docs(
            content,
            alias.parameters,
            alias_orig,
        )
    elif method.Name == "GetEnumerator":
        alias = replace(model, name="__iter__")
        docs[f"{type_path}.{alias.unique_name}"] = _align_param_docs(
            content,
            alias.parameters,
            orig_names,
        )


def _collect_method_docs(
    type_info: TypeInfo,
    type_path: str,
    properties: Sequence[PropertyInfo],
    xml_docs: Mapping[str, DocContent],
    docs: dict[str, DocContent],
) -> None:
    for method in type_info.GetMethods(_declared_flags()):
        content: DocContent | None = _method_content(type_info, method, properties, xml_docs)
        if content is None:
            continue
        model: CMethod = extract_method(method)
        orig_names: list[str] = [_orig_param_name(p) for p in method.GetParameters()]
        if not method.Name.startswith(("get_", "set_", "add_", "remove_")):
            docs[f"{type_path}.{model.unique_name}"] = _align_param_docs(
                content,
                model.parameters,
                orig_names,
            )
        _collect_method_alias_docs(method, model, content, orig_names, type_path, docs)


def _collect_field_event_docs(
    type_info: TypeInfo,
    type_path: str,
    xml_docs: Mapping[str, DocContent],
    docs: dict[str, DocContent],
) -> None:
    for field_info in type_info.GetFields(_declared_flags()):
        content: DocContent | None = xml_docs.get(f"F:{_xml_type_id(type_info)}.{field_info.Name}")
        if content is not None:
            docs[f"{type_path}.{make_python_name(field_info.Name)}"] = content

    for event_info in type_info.GetEvents(_declared_flags()):
        content = xml_docs.get(f"E:{_xml_type_id(type_info)}.{event_info.Name}")
        if content is not None:
            docs[f"{type_path}.{make_python_name(event_info.Name)}"] = content


def _collect_doc_contents(
    type_info: TypeInfo,
    xml_docs: Mapping[str, DocContent],
    docs: dict[str, DocContent],
) -> None:
    type_path: str = _model_type_doc_path(type_info)
    _collect_type_doc(type_info, type_path, xml_docs, docs)
    _collect_constructor_docs(type_info, type_path, xml_docs, docs)
    properties: list[PropertyInfo] = list(type_info.GetProperties(_declared_flags()))
    _collect_property_docs(type_info, type_path, properties, xml_docs, docs)
    _collect_method_docs(type_info, type_path, properties, xml_docs, docs)
    _collect_field_event_docs(type_info, type_path, xml_docs, docs)
    for nested_info in type_info.GetNestedTypes(BindingFlags.Public):
        _collect_doc_contents(nested_info, xml_docs, docs)


def _docs_to_tree(docs: Mapping[str, DocContent]) -> DocTree:
    """Build a DocTree from documentation keyed by fully qualified paths."""

    def build_nodes(entries: Sequence[tuple[Sequence[str], DocContent]]) -> list[DocNode]:
        grouped: dict[
            str,
            tuple[DocContent | None, list[tuple[Sequence[str], DocContent]]],
        ] = {}
        for parts, doc_content in entries:
            name: str = parts[0]
            rest: Sequence[str] = parts[1:]
            existing: tuple[DocContent | None, list[tuple[Sequence[str], DocContent]]] | None = (
                grouped.get(name)
            )
            if existing is None:
                existing = (None, [])
                grouped[name] = existing
            _, children = existing
            if rest:
                children.append((rest, doc_content))
            else:
                grouped[name] = (doc_content, children)

        nodes: list[DocNode] = []
        for name, (node_content, children_entries) in sorted(grouped.items()):
            children_nodes: list[DocNode] = build_nodes(children_entries)
            if node_content is None:
                nodes.append(DocNode(name, children=children_nodes))
                continue
            is_callable: bool = "(" in name
            nodes.append(
                DocNode(
                    name=name,
                    doc=node_content.doc,
                    parameter_docs=(
                        (dict(node_content.parameters) or None) if is_callable else None
                    ),
                    return_doc=node_content.returns,
                    exception_docs=(
                        dict(node_content.exceptions) if node_content.exceptions else None
                    ),
                    children=children_nodes,
                ),
            )
        return nodes

    entries: list[tuple[Sequence[str], DocContent]] = [
        (DocTree.split_path(path), content) for path, content in docs.items()
    ]
    return DocTree(children=build_nodes(entries))


def extract_doc_tree(
    assembly: CAssembly,
    cs_assembly: Assembly,
    xml_path: Path,
) -> DocTree:
    """Create a DocTree for the skeleton enriched with compiler XML documentation."""
    xml_docs: Mapping[str, DocContent] = parse_xml_docs(xml_path)
    docs: dict[str, DocContent] = {}
    info: TypeInfo
    for info in cs_assembly.GetTypes():
        if _is_valid_type(info):
            _collect_doc_contents(info, xml_docs, docs)
    return DocTree.merge(assembly.doc_tree(), _docs_to_tree(docs))


def _extract_assembly(assembly_name: str, output_dir: Path) -> None:
    """Extract type information and documentation from one assembly."""
    logger.info("Extracting assembly: %r", assembly_name)

    cs_assembly: Assembly = clr.AddReference(assembly_name)  # ty:ignore[unresolved-attribute]

    type_definitions: dict[str, list[CTypeDefinition]] = defaultdict(list)
    info: TypeInfo
    # TODO(Ryan): Need better handling for when types cannot be gotten from an assembly
    for info in (t for t in cs_assembly.GetTypes() if _is_valid_type(t)):
        type_definition: CTypeDefinition | None = extract_type_def(info)
        if type_definition is None:
            logger.warning("Unable to parse type: %s", info.FullName)
            continue
        namespace: str | None = type_definition.namespace
        if namespace is None:
            logger.warning("Unable to extract namespace for type: %s", info.FullName)
            continue
        type_definitions[namespace].append(type_definition)

    assembly: CAssembly = CAssembly(
        name=cs_assembly.GetName().Name,
        version=cs_assembly.GetName().Version.ToString(),
        namespaces={
            namespace.name: namespace
            for namespace in sorted(
                CNamespace(name=name, types={t.unique_name: t for t in sorted(types)})
                for name, types in type_definitions.items()
            )
        },
    )
    skeleton_file: Path = output_dir / f"{assembly.name}_{assembly.version}_skeleton.json"
    logger.debug("Generating skeleton file: '%s'", skeleton_file)
    skeleton_file.write_text(json.dumps(assembly.to_json(), indent=2))

    doc_tree: DocTree = assembly.doc_tree()
    location: str = cs_assembly.Location
    xml_path: Path | None = Path(location).with_suffix(".xml") if location else None
    if xml_path is not None and xml_path.is_file():
        try:
            doc_tree = extract_doc_tree(assembly, cs_assembly, xml_path)
        except (OSError, ET.ParseError):
            logger.warning("Unable to parse XML documentation: '%s'", xml_path, exc_info=True)

    doc_file: Path = output_dir / f"{assembly.name}_{assembly.version}_doc.json"
    logger.debug("Generating doc file: '%s'", doc_file)
    doc_file.write_text(json.dumps(doc_tree.to_json(), indent=2))


def extract_assemblies(
    assemblies: Sequence[str],
    output_dir: Path,
    threads: int,
    *,
    skip_failed: bool = False,
) -> None:
    """Extract type information from the provided assemblies."""

    def extract_assembly(assembly_name: str, output_dir: Path = output_dir) -> None:
        try:
            _extract_assembly(assembly_name, output_dir)
        except Exception:
            if not skip_failed:
                raise
            logger.exception("Failed to extract assembly: %r", assembly_name)

    if threads > 1:
        executor: Executor
        with ThreadPoolExecutor(max_workers=threads, thread_name_prefix="Worker") as executor:
            executor.map(extract_assembly, assemblies)
    else:
        assembly_name: str
        for assembly_name in assemblies:
            extract_assembly(assembly_name, output_dir)


@dataclass(frozen=True, kw_only=True)
class ExtractArguments(CommandArguments):
    """Arguments to run the 'extract' command."""

    command: str = "extract"

    skip_failed: bool = False
    paths: Sequence[Path] = ()

    use_all: bool = False
    use_built_in: bool = False
    use_core: bool = False

    assemblies: Sequence[str]

    @classmethod
    @override
    def populate_parser(cls, sub_parser: _SubParsersAction[ArgumentParser]) -> None:
        extract_command = sub_parser.add_parser(
            "extract",
            help="extract types from assemblies to json",
        )
        extract_command.add_argument(
            "-s",
            "--skip-failed",
            action="store_true",
            help="skips failed assemblies",
            dest="skip_failed",
        )
        extract_command.add_argument(
            "-p",
            "--path",
            action="append",
            default=[],
            type=Path,
            help="additional directories to add to the path",
            dest="paths",
        )

        assembly_group = extract_command.add_mutually_exclusive_group()
        assembly_group.add_argument(
            "-a",
            "--all",
            action="store_true",
            help="process all assemblies",
            dest="use_all",
        )
        assembly_group.add_argument(
            "-b",
            "--built_in",
            action="store_true",
            help="process built-in assemblies",
            dest="use_built_in",
        )
        assembly_group.add_argument(
            "-c",
            "--core",
            action="store_true",
            help="process core assemblies",
            dest="use_core",
        )

        extract_command.add_argument(
            "assemblies",
            nargs=ZERO_OR_MORE,
            help="names of dll assemblies to process",
        )


def command_extract(args: ExtractArguments) -> CommandResult:
    """Run the 'extract' command."""
    logger.debug("Arguments: %s", args)

    path: Path
    for path in args.paths:
        path_str: str = str(path.resolve())
        sys.path.append(path_str)

    assembly_names: list[str] = []
    if args.use_all:
        from stubgen.defaults import ASSEMBLIES
        from stubgen.defaults import BUILT_INS
        from stubgen.defaults import CORE

        assembly_names.extend(ASSEMBLIES)
        assembly_names.extend(BUILT_INS)
        assembly_names.extend(CORE)
    elif args.use_built_in:
        from stubgen.defaults import BUILT_INS

        assembly_names.extend(BUILT_INS)
    elif args.use_core:
        from stubgen.defaults import CORE

        assembly_names.extend(CORE)
    assembly_names.extend(args.assemblies)
    assembly_names = sorted(set(assembly_names))

    extract_assemblies(
        assembly_names,
        args.output_dir,
        args.threads,
        skip_failed=args.skip_failed,
    )

    return 0
