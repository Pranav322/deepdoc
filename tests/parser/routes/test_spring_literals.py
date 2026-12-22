from __future__ import annotations


from .detection import _routes


_SPRING_HEAD = "import org.springframework.web.bind.annotation.*;\n"


def test_spring_escaped_apostrophe_in_path_literal():
    src = _SPRING_HEAD + (
        '@RestController\nclass Api {\n    @GetMapping("/it\\\'s") void one() {}\n}\n'
    )
    assert _routes("Api.java", src, "java") == {("GET", "/it's")}


def test_spring_request_method_with_spaces_around_dot():
    src = _SPRING_HEAD + (
        "@RestController\nclass Api {\n"
        '    @RequestMapping(value = "/x", method = RequestMethod . POST) void x() {}\n'
        "}\n"
    )
    assert _routes("Api.java", src, "java") == {("POST", "/x")}


def test_spring_trailing_wildcard_prefix_combines_like_antpathmatcher():
    src = _SPRING_HEAD + (
        '@RestController\n@RequestMapping("/api/*")\nclass Api {\n'
        '    @GetMapping("/items") void items() {}\n'
        "}\n"
        '@RestController\n@RequestMapping("/only/*")\nclass Bare {\n'
        "    @GetMapping void bare() {}\n"
        "}\n"
        "@RestController\nclass Ok {\n"
        '    @GetMapping("/files/**") void files() {}\n'
        '    @GetMapping("/fine") void fine() {}\n'
        "}\n"
    )
    assert _routes("Api.java", src, "java") == {("GET", "/api/items"), ("GET", "/fine")}
