from __future__ import annotations


from deepdoc.parser.routes.comment_mask import mask_comments


def test_mask_comments_preserves_offsets_and_strings() -> None:
    src = 'a := "http://x/y" // trailing\n/* block\nspan */ b := `//raw`\n'
    masked = mask_comments(src)
    assert len(masked) == len(src)
    assert masked.count("\n") == src.count("\n")
    assert '"http://x/y"' in masked
    assert "`//raw`" in masked
    assert "trailing" not in masked and "block" not in masked


def test_mask_comments_php_hash_but_not_attribute() -> None:
    src = "# note\n#[Attr]\n$a = '#not a comment';\n"
    masked = mask_comments(src, hash_comments=True)
    assert "note" not in masked
    assert "#[Attr]" in masked
    assert "'#not a comment'" in masked
