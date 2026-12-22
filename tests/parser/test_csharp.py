from pathlib import Path

from deepdoc.planner import scan_repo
from deepdoc.repo_model import ParseStatus, build_repo_model_from_scan


def test_scan_csharp_types_members_and_source_ranges(tmp_path: Path):
    content = """global using IO = System.IO;
namespace Catalog;
// public class CommentOnly {}
public record Item(int Id);
public interface IStore { int Count(); }
[Obsolete]
public class Café : IStore {
    int first, last;
    public string Label { get; set; }
    public Café() { }
    public int Count()
    {
        const string text = "class StringOnly {}";
        using var file = IO.File.OpenRead(text);
        return first;
    }
    private struct Entry { public int Read() => 1; }
}
"""
    (tmp_path / "Store.CS").write_text(content, encoding="utf-8")
    scan = scan_repo(tmp_path, {})
    assert scan.languages == {"csharp": 1}
    assert ".cs" not in scan.unsupported_extensions
    parsed = scan.parsed_files["Store.CS"]
    assert parsed.imports == ["global using IO = System.IO;"]
    assert [(s.kind, s.name) for s in parsed.symbols] == [
        ("class", "Item"),
        ("interface", "IStore"),
        ("method", "Count"),
        ("class", "Café"),
        ("method", "Café"),
        ("method", "Count"),
        ("class", "Entry"),
        ("method", "Read"),
    ]
    _record, _iface, iface_method, cls, ctor, method, nested, nested_method = (
        parsed.symbols
    )
    assert iface_method.is_exported
    assert cls.fields == ["first", "last", "Label"]
    assert cls.decorators == ["[Obsolete]"]
    assert ctor.signature == "public Café()"
    assert method.normalized_range() == (11, 16)
    assert method.signature == "public int Count()"
    assert "return first;" in method.body_preview
    assert nested.visibility == "private"
    assert not nested_method.is_exported
    model = build_repo_model_from_scan(scan, str(tmp_path))
    assert model.get_file("Store.CS").language.parse_status == ParseStatus.FULL


def test_block_namespace_and_conditional_declarations(tmp_path: Path):
    (tmp_path / "Mode.cs").write_text(
        """namespace Catalog {
    using static System.Math;
    enum Mode { Quick, Thorough }
    #if DIAGNOSTICS
    delegate void Report(string value);
    #endif
}
""",
        encoding="utf-8",
    )
    parsed = scan_repo(tmp_path, {}).parsed_files["Mode.cs"]
    assert parsed.imports == ["using static System.Math;"]
    mode, report = parsed.symbols
    assert (mode.kind, mode.fields, mode.visibility) == (
        "enum",
        ["Quick", "Thorough"],
        "internal",
    )
    assert (report.kind, report.name) == ("type", "Report")
