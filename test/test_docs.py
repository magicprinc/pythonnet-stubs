"""Tests for XML documentation extraction and docstring rendering."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import clr
import pytest
from conftest import TEST_LIB
from conftest import TL_SKELETON

from stubgen.build_stubs import Builder
from stubgen.build_stubs import build_stubs
from stubgen.extract_stubs import DocContent
from stubgen.extract_stubs import extract_assemblies
from stubgen.extract_stubs import parse_xml_docs
from stubgen.model import CAssembly
from stubgen.model import DocNode
from stubgen.model import DocTree

if TYPE_CHECKING:  # pragma: no cover
    from pathlib import Path

    from System.Reflection import Assembly


@pytest.fixture(scope="module")
def testlib_assembly() -> Assembly:
    """Load the TestLib assembly and its XML documentation fixture."""
    return clr.AddReference(TEST_LIB)  # ty:ignore[unresolved-attribute]


def test_parse_xml_docs(tmp_path: Path) -> None:
    """Parse XML documentation into summary, parameters, returns, and exceptions."""
    xml_file: Path = tmp_path / "Sample.xml"
    xml_file.write_text(
        "<doc><members>"
        '<member name="M:Sample.Type.Method(System.String)">'
        '<summary>Summary with <see cref="T:Sample.Other"/> and '
        '<paramref name="value"/>, <see langword="null"/>.</summary>'
        "<remarks>Second paragraph.</remarks>"
        '<param name="value">The value.</param>'
        "<returns>The result.</returns>"
        '<exception cref="T:System.ArgumentNullException">When null.</exception>'
        "</member>"
        "</members></doc>",
    )

    docs = parse_xml_docs(xml_file)

    assert docs["M:Sample.Type.Method(System.String)"] == DocContent(
        doc="Summary with Other and value, null.\nSecond paragraph.",
        parameters={"value": "The value."},
        returns="The result.",
        exceptions={"ArgumentNullException": "When null."},
    )


def test_extract_assemblies_with_xml_docs(tmp_path: Path, testlib_assembly: Assembly) -> None:
    """Populate doc JSON and generated stub docstrings from TestLib.xml."""
    assert testlib_assembly.GetName().Name == TEST_LIB
    extract_assemblies([TEST_LIB], output_dir=tmp_path, threads=1)

    doc_tree: DocTree = DocTree.from_json(
        json.loads((tmp_path / "TestLib_1.0.0.0_doc.json").read_text()),
    )

    class_node: DocNode | None = doc_tree.find("TestLib.ClassBasic")
    assert class_node is not None
    assert class_node.doc == "Basic class summary with ClassBasic and value."

    constructor: DocNode | None = doc_tree.find(
        "TestLib.ClassConstructors.__init__(System:Int32, System:Int32)",
    )
    assert constructor is not None
    assert constructor.parameter_docs == {"param0": "First value.", "param1": "Second value."}

    method: DocNode | None = doc_tree.find(
        "TestLib.ExtractMethod[$T].GenericMethod($T0, $T1)",
    )
    assert method is not None
    assert method.doc == "Generic method summary."
    assert method.parameter_docs == {
        "param0": "First generic value.",
        "param1": "Second generic value.",
    }
    assert method.exception_docs == {"ArgumentNullException": "When param0 is null."}

    out_method: DocNode | None = doc_tree.find("TestLib.ExtractMethod[$T].Out(System:*Int32)")
    assert out_method is not None
    assert out_method.parameter_docs == {"param": "Output value."}
    assert out_method.return_doc == "Always zero."

    operator: DocNode | None = doc_tree.find(
        "TestLib.ClassDunderMethods.op_Addition(TestLib:ClassDunderMethods, "
        "TestLib:ClassDunderMethods)",
    )
    assert operator is not None
    assert operator.doc == "Addition operator summary."
    assert operator.parameter_docs == {"left": "Left operand.", "right": "Right operand."}

    alias: DocNode | None = doc_tree.find(
        "TestLib.ClassDunderMethods.__add__(TestLib:ClassDunderMethods)",
    )
    assert alias is not None
    assert alias.doc == "Addition operator summary."
    assert alias.parameter_docs == {"other": "Right operand."}

    indexer: DocNode | None = doc_tree.find("TestLib.ClassListMethods.__getitem__(System:Int32)")
    assert indexer is not None
    assert indexer.doc == "Indexer getter summary."
    assert indexer.parameter_docs == {"index": "Index value."}

    enum: DocNode | None = doc_tree.find("TestLib.EnumFields")
    assert enum is not None
    assert enum.doc == "Enum summary.\nEnum remarks."
    field: DocNode | None = doc_tree.find("TestLib.EnumFields.Field0")
    assert field is not None
    assert field.doc == "Field0 summary."

    delegate: DocNode | None = doc_tree.find(
        "TestLib.DelegateParameters(System:Int32, System:Int32)",
    )
    assert delegate is not None
    assert delegate.doc == "Delegate summary."
    assert delegate.parameter_docs == {
        "param0": "First delegate value.",
        "param1": "Second delegate value.",
    }

    skeleton: CAssembly = CAssembly.from_json(json.loads((tmp_path / TL_SKELETON).read_text()))
    builder: Builder = Builder(line_length=100, doc_tree=doc_tree)
    stubs_dir: Path = tmp_path / "stubs"
    build_stubs(builder, list(skeleton.namespaces.values()), stubs_dir, threads=1)
    stub_text: str = (stubs_dir / "TestLib-stubs" / "__init__.pyi").read_text()
    assert '"""Basic class summary with ClassBasic and value."""' in stub_text
    assert ":param param0: First generic value." in stub_text
    assert ":return: Always zero." in stub_text
    assert "Addition operator summary." in stub_text


def test_docstring_escapes_quotes_and_backslashes() -> None:
    """Escape quotes and backslashes so generated docstrings remain valid Python."""
    node: DocNode = DocNode("A", doc='Say "hi" at C:\\temp')

    assert node.doc_string(200) == ['"""Say \\"hi\\" at C:\\\\temp"""']


def test_skip_failed_assemblies(tmp_path: Path) -> None:
    """Skip missing assemblies only when skip_failed is requested."""
    with pytest.raises(Exception):  # noqa: B017, PT011
        extract_assemblies(["__NoSuchStubgenAssembly__"], output_dir=tmp_path, threads=1)

    extract_assemblies(
        ["__NoSuchStubgenAssembly__"],
        output_dir=tmp_path,
        threads=1,
        skip_failed=True,
    )
