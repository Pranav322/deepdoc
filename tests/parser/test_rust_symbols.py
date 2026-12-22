from deepdoc.planner import scan_repo


def test_scan_rust_struct_fields_impl_methods_constants_and_trait_signatures(tmp_path):
    source = """pub struct Café { pub id: u64 }
impl Café {
    #[inline]
    pub fn new() -> Self { Café { id: 0 } }
}
pub const LIMIT: u64 = 5;
static STORE: u64 = 0;
pub trait Read {
    fn read(&self);
    fn ready(&self) -> bool { true }
}
"""
    (tmp_path / "lib.rs").write_text(source, encoding="utf-8")
    parsed = scan_repo(tmp_path, {}).parsed_files["lib.rs"]
    symbols = {symbol.name: symbol for symbol in parsed.symbols}
    assert symbols["Café"].fields == ["id"]
    method = symbols["new"]
    assert (method.kind, method.normalized_range(), method.decorators) == (
        "method",
        (4, 4),
        ["#[inline]"],
    )
    assert symbols["LIMIT"].kind == symbols["STORE"].kind == "constant"
    assert symbols["Read"].fields == ["fn read(&self);", "fn ready(&self) -> bool"]
