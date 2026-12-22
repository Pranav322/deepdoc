from pathlib import Path

from deepdoc.parser.api_detector import detect_endpoints
from deepdoc.planner import scan_repo


def test_controller_path_aliases_verbs_and_method_location(tmp_path: Path):
    source = """import org.springframework.stereotype.Controller;
import org.springframework.web.bind.annotation.*;
import static org.springframework.web.bind.annotation.RequestMethod.HEAD;
@Controller
@RequestMapping(path = {"/v1", "/v2"})
class Api {
    @RequestMapping(value = {"/items", "/products/"}, method = {RequestMethod.GET, HEAD})
    String list() { return "items"; }
    @PutMapping(path = "/{id}")
    void update() {}
    @RequestMapping
    void index() {}
}
"""
    (tmp_path / "Api.java").write_text(source)
    scan = scan_repo(tmp_path, {})
    assert scan.file_frameworks["Api.java"] == ["spring"]
    assert {
        (ep["method"], ep["path"], ep["handler"], ep["line"])
        for ep in scan.published_api_endpoints
        if ep["framework"] == "spring"
    } == {
        (method, parent + path, handler, line)
        for parent in ("/v1", "/v2")
        for method, path, handler, line in (
            ("GET", "/items", "list", 7),
            ("HEAD", "/items", "list", 7),
            ("GET", "/products/", "list", 7),
            ("HEAD", "/products/", "list", 7),
            ("PUT", "/{id}", "update", 9),
            ("ANY", "", "index", 11),
        )
    }


def test_only_grounded_mappings_on_concrete_spring_controllers():
    source = """
import org.springframework.web.bind.annotation.*;
import example.GetMapping;
@RestController
@RequestMapping("/ok")
class Api {
    @interface PatchMapping { String value(); }
    @GetMapping("/foreign") void foreignAnnotation() {}
    @PatchMapping("/shadowed") void nestedAnnotation() {}
    @PostMapping(BASE + "/unknown") void unknown() {}
    @PostMapping("${prefix}/unknown") void placeholder() {}
    // @DeleteMapping("/comment")
    String text = "@PatchMapping";
    @org.springframework.web.bind.annotation.GetMapping("/one") void one() {}
}
class Other { @PostMapping("/outside") void unrelated() {} }
@RestController @RequestMapping(BASE)
class Dynamic { @PostMapping("/unknown") void unmapped() {} }
@RestController abstract class Base { @PostMapping("/abstract") void example() {} }
"""
    endpoints = detect_endpoints(Path("Api.java"), source, "java")
    assert [(ep.method, ep.path, ep.handler) for ep in endpoints] == [
        ("GET", "/ok/one", "one")
    ]
