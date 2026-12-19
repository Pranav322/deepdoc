"""Vue Single File Component (.vue) parser.

Extracts the <script> or <script setup> block from .vue files, then delegates
to the JS/TS parser for symbol extraction. Additionally detects Vue-specific
constructs:
  - defineProps() / withDefaults() for component props
  - defineEmits() for emitted events
  - defineExpose() for exposed methods
  - Composition API: ref, reactive, computed, watch, onMounted, etc.
  - Options API: data, methods, computed, watch, props, emits
  - Composables (useXxx imports)

Supports both <script setup> (Composition API) and <script> (Options API) blocks.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
import re

from .base import ParsedFile, ParseStatus, Symbol
from . import js_ts_parser as js
from .js_ts_parser import parse_js_ts


def parse_vue(path: Path, content: str, language: str) -> ParsedFile:
    """Parse a Vue SFC by analyzing every executable script block.

    A component may carry both a normal ``<script>`` and a ``<script setup>``;
    both contribute symbols and imports. Symbol line numbers are mapped back to
    the original ``.vue`` file so downstream range consumers stay correct.
    """
    top_level, complete = _top_level_vue_regions(content)
    regions = tuple(_extract_script_regions(content, top_level))
    script_content = "\n".join(body for body, _, _, _ in regions)
    component_name = _detect_component_name(path, content, script_content)

    if not regions:
        # No script block — still return file with template/style info
        symbols = []
        if component_name:
            symbols.append(_make_component_symbol(component_name))
        return ParsedFile(
            path=path,
            language="vue",
            symbols=symbols,
            imports=[],
            raw_content=content[:12000],
            parse_status=ParseStatus.FULL if complete else ParseStatus.FAILED,
        )

    symbols: list[Symbol] = []
    imports: list[str] = []
    block_statuses: set[ParseStatus] = set()
    for body, script_lang, is_setup, first_line in regions:
        grammar_path, effective_lang = _script_grammar(path, script_lang)
        block = parse_js_ts(grammar_path, body, effective_lang)
        block_statuses.add(block.parse_status)
        if first_line > 1:
            for sym in block.symbols:
                if sym.start_line > 0:
                    sym.start_line += first_line - 1
                    if sym.end_line > 0:
                        sym.end_line += first_line - 1
        block_symbols = block.symbols
        if is_setup:
            _extract_script_setup_constructs(body, block_symbols)
        else:
            _extract_options_api_constructs(body, block_symbols)
        _extract_vue_runtime_features(body, block_symbols)
        known = {(sym.name, sym.kind, sym.start_line) for sym in symbols}
        symbols.extend(
            sym
            for sym in block_symbols
            if (sym.name, sym.kind, sym.start_line) not in known
        )
        imports.extend(imp for imp in block.imports if imp not in imports)

    status = (
        next(iter(block_statuses))
        if complete and len(block_statuses) == 1
        else ParseStatus.PARTIAL
    )
    parsed = ParsedFile(
        path=path,
        language="vue",
        symbols=symbols,
        imports=imports,
        raw_content=script_content[:12000],
        parse_status=status,
    )

    if component_name and component_name not in {s.name for s in parsed.symbols}:
        parsed.symbols.insert(0, _make_component_symbol(component_name))

    # Detect template refs and slots from the template block
    template_content = next(
        (
            content[region.start : region.end].strip()
            for region in top_level
            if region.name == "template"
        ),
        "",
    )
    if template_content:
        _extract_template_info(template_content, parsed.symbols)

    return parsed


# ─────────────────────────────────────────────────────────────────────────────
# Script block extraction
# ─────────────────────────────────────────────────────────────────────────────

_VUE_VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)
_OPTIONAL_END_TAGS = frozenset(
    {
        "li",
        "dt",
        "dd",
        "p",
        "rt",
        "rp",
        "optgroup",
        "option",
        "colgroup",
        "thead",
        "tbody",
        "tfoot",
        "tr",
        "td",
        "th",
    }
)
_VUE_EXECUTABLE_SCRIPT_TYPES = frozenset(
    {
        "module",
        "text/javascript",
        "application/javascript",
        "text/ecmascript",
        "application/ecmascript",
    }
)
_VUE_RUNTIME_LANGUAGES = frozenset(
    {"js", "jsx", "ts", "tsx", "javascript", "typescript"}
)


_TAG = re.compile(r"<(/?)([a-z][a-z0-9_:-]*)", re.IGNORECASE | re.ASCII)
_RAW_CLOSE = {
    name: re.compile(rf"</{name}\s*>", re.IGNORECASE | re.ASCII)
    for name in ("script", "style", "textarea", "title")
}
_NON_NEWLINE = re.compile(r"[^\r\n]")
_LINE_BREAK = re.compile(r"\r\n|\r|\n")


@dataclass(frozen=True)
class _VueRegion:
    name: str
    attrs: dict[str, str]
    start: int
    end: int


def _tag_attributes(text: str) -> dict[str, str]:
    """Read names and values independently of text inside quotes."""
    attrs: dict[str, str] = {}
    pos = 0
    while pos < len(text):
        if text[pos].isspace():
            pos += 1
            continue
        start = pos
        while pos < len(text) and not text[pos].isspace() and text[pos] != "=":
            pos += 1
        if pos == start:
            pos += 1
            continue
        name = text[start:pos].lower()
        while pos < len(text) and text[pos].isspace():
            pos += 1
        value = ""
        if pos < len(text) and text[pos] == "=":
            pos += 1
            while pos < len(text) and text[pos].isspace():
                pos += 1
            if pos < len(text) and text[pos] in {"'", '"'}:
                end = text.find(text[pos], pos + 1)
                if end < 0:
                    break
                value, pos = text[pos + 1 : end], end + 1
            else:
                start = pos
                while pos < len(text) and not text[pos].isspace():
                    pos += 1
                value = text[start:pos]
        attrs.setdefault(name, value)
    return attrs


def _is_executable_vue_script(attrs: dict[str, str]) -> bool:
    if "src" in attrs:
        return False
    script_type = attrs.get("type", "").split(";", 1)[0].strip().lower()
    if script_type and script_type not in _VUE_EXECUTABLE_SCRIPT_TYPES:
        return False
    return (attrs.get("lang", "").lower() or "js") in _VUE_RUNTIME_LANGUAGES


# A regex body can contain escaped slashes or slashes inside character classes.
_REGEX_LITERAL = re.compile(
    r"/(?:\[^\r\n]|\[(?:\[^\r\n]|[^\]\\\r\n])*\]|[^/\[\\\r\n])+/[a-z]*"
)
_IDENTIFIER = re.compile(r"[\w$]+")
_OPERAND_KEYWORDS = frozenset(
    {
        "await",
        "case",
        "delete",
        "in",
        "instanceof",
        "new",
        "return",
        "throw",
        "typeof",
        "void",
        "yield",
    }
)


def _interpolation_end(
    content: str, start: int, parser: js.Parser | None
) -> int | None:
    if parser is None:
        return _unparsed_interpolation_end(content, start)

    first = content.find("}}", start)
    if first < 0:
        return None

    # Charge each overlapping parse against a linear character budget. Most
    # expressions close at the first delimiter. A lexical pass handles longer
    # strings, regexes, and comments before trying more ambiguous candidates.
    remaining = 4 * (len(content) - start)

    def valid(end: int) -> bool:
        nonlocal remaining
        remaining -= end - start + 2
        if remaining < 0:
            return False
        expression = content[start:end]
        return not parser.parse(f"({expression})".encode("utf-8")).root_node.has_error

    if valid(first):
        return first + 2
    lexical_end = _unparsed_interpolation_end(content, start)
    lexical = lexical_end - 2 if lexical_end is not None else -1
    if lexical > first and valid(lexical):
        return lexical_end

    candidate = content.find("}}", first + 1)
    while candidate >= 0 and remaining > 0:
        if candidate != lexical and valid(candidate):
            return candidate + 2
        candidate = content.find("}}", candidate + 1)
    return None


def _unparsed_interpolation_end(text: str, pos: int) -> int | None:
    """Find a delimiter without native parsing, keeping lexical literals opaque."""
    quote = ""
    braces = 0
    expects_operand = True
    while pos < len(text):
        char = text[pos]
        if quote:
            if char == "\\":
                pos += 2
                continue
            if char == quote:
                quote = ""
                expects_operand = False
        elif text.startswith("//", pos):
            end = _LINE_BREAK.search(text, pos + 2)
            if end is None:
                return None
            pos = end.end()
            continue
        elif text.startswith("/*", pos):
            end = text.find("*/", pos + 2)
            if end < 0:
                return None
            pos = end + 2
            continue
        elif char == "/" and expects_operand:
            literal = _REGEX_LITERAL.match(text, pos)
            if literal is None:
                return None
            pos = literal.end()
            expects_operand = False
            continue
        elif char in {"'", '"', "`"}:
            quote = char
        elif char == "{":
            braces += 1
            expects_operand = True
        elif char == "}":
            if braces:
                braces -= 1
            elif text.startswith("}}", pos):
                return pos + 2
            expects_operand = False
        elif token := _IDENTIFIER.match(text, pos):
            expects_operand = token[0] in _OPERAND_KEYWORDS
            pos = token.end()
            continue
        elif char in "+-" and text.startswith(char * 2, pos):
            # Prefix and postfix increments preserve operand expectation.
            pos += 2
            continue
        elif not char.isspace():
            expects_operand = char not in ".)]"
        pos += 1
    return None


def _vue_tag_end(content: str, start: int) -> int | None:
    quote = ""
    for index in range(start, len(content)):
        char = content[index]
        if quote:
            if char == quote:
                quote = ""
        elif char in {"'", '"'}:
            quote = char
        elif char == ">":
            return index
    return None


def _top_level_vue_regions(content: str) -> tuple[list[_VueRegion], bool]:
    """Return top-level SFC spans and whether their boundaries were complete."""
    stack: list[tuple[str, bool]] = []
    regions: list[_VueRegion] = []
    root: tuple[str, dict[str, str], int] | None = None
    parser = None
    complete = True
    position = 0
    while position < len(content):
        tag_start = content.find("<", position)
        if tag_start < 0:
            break
        literal_text = bool(stack and stack[-1][1])
        if stack and stack[0][0] == "template" and not literal_text:
            literal = content.find("{{", position, tag_start)
            if literal >= 0:
                if parser is None and js._TS_AVAILABLE and js.Parser is not None:
                    parser = js.Parser(js.TS_LANGUAGE)
                end = _interpolation_end(content, literal + 2, parser)
                if end is None:
                    return regions, False
                position = end
                continue
        if content.startswith("<!--", tag_start):
            end = content.find("-->", tag_start + 4)
            if end < 0:
                return regions, False
            position = end + 3
            continue
        match = _TAG.match(content, tag_start)
        if match is None:
            if content.startswith(("<!", "<?"), tag_start):
                end = _vue_tag_end(content, tag_start + 2)
                if end is None:
                    return regions, False
                position = end + 1
            else:
                position = tag_start + 1
            continue
        name = match[2].lower()
        end = _vue_tag_end(content, match.end())
        if end is None:
            return regions, False
        position = end + 1
        if match[1]:
            for index in range(len(stack) - 1, -1, -1):
                open_name, _ = stack[index]
                if open_name != name:
                    continue
                optional_children = all(
                    child in _OPTIONAL_END_TAGS for child, _ in stack[index + 1 :]
                )
                if optional_children or name == "template":
                    complete = complete and optional_children
                    del stack[index:]
                    if not stack and root is not None:
                        regions.append(_VueRegion(*root, tag_start))
                        root = None
                break
            continue
        raw_attrs = content[match.end() : end]
        if raw_attrs.rstrip().endswith("/") or name in _VUE_VOID_TAGS:
            continue
        if name in _RAW_CLOSE:
            close = _RAW_CLOSE[name].search(content, position)
            if close is None:
                return regions, False
            if not stack:
                regions.append(
                    _VueRegion(
                        name, _tag_attributes(raw_attrs), position, close.start()
                    )
                )
            position = close.end()
            continue
        attrs = _tag_attributes(raw_attrs)
        if not stack:
            root = (name, attrs, position)
        stack.append((name, literal_text or "v-pre" in attrs))
    return regions, complete and not stack


def _executable_vue_regions(regions: list[_VueRegion]) -> Iterator[_VueRegion]:
    for region in regions:
        if region.name == "script" and _is_executable_vue_script(region.attrs):
            yield region


def _extract_script_regions(
    content: str, regions: list[_VueRegion]
) -> Iterator[tuple[str, str, bool, int]]:
    """Executable bodies with their language, setup flag, and original first line."""
    for region in _executable_vue_regions(regions):
        raw = content[region.start : region.end]
        body = raw.strip()
        if body:
            first = region.start + len(raw) - len(raw.lstrip())
            first_line = 1 + sum(1 for _ in _LINE_BREAK.finditer(content, 0, first))
            yield (
                body,
                region.attrs.get("lang", "").lower() or "js",
                "setup" in region.attrs,
                first_line,
            )


def _script_grammar(path: Path, lang: str) -> tuple[Path, str]:
    if lang == "tsx":
        return path.with_suffix(".tsx"), "typescript"
    if lang in {"ts", "typescript"}:
        return path.with_suffix(".ts"), "typescript"
    return path.with_suffix(".js"), "javascript"


def vue_script_inputs(path: Path, content: str) -> Iterator[tuple[Path, str, str, int]]:
    """Yield independent script inputs with the grammar path and source line."""
    regions, _ = _top_level_vue_regions(content)
    for body, lang, _, first_line in _extract_script_regions(content, regions):
        grammar, language = _script_grammar(path, lang)
        yield grammar, body, language, first_line


def executable_script_view(content: str) -> str:
    """Blank non-executable text while preserving character offsets and newlines."""
    parts = []
    previous = 0
    regions, _ = _top_level_vue_regions(content)
    for region in _executable_vue_regions(regions):
        parts.append(_NON_NEWLINE.sub(" ", content[previous : region.start]))
        parts.append(content[region.start : region.end])
        previous = region.end
    parts.append(_NON_NEWLINE.sub(" ", content[previous:]))
    return "".join(parts)


# ─────────────────────────────────────────────────────────────────────────────
# <script setup> constructs (Composition API)
# ─────────────────────────────────────────────────────────────────────────────


def _extract_script_setup_constructs(script: str, symbols: list[Symbol]) -> None:
    """Extract defineProps, defineEmits, defineExpose from <script setup>."""
    existing_names = {s.name for s in symbols}

    # defineProps<Type>() or defineProps({ ... })
    props_match = re.search(
        r"(?:const\s+(\w+)\s*=\s*)?(?:withDefaults\s*\(\s*)?defineProps\s*(?:<([^>]+)>)?\s*\(([^)]*)\)",
        script,
        re.DOTALL,
    )
    if props_match:
        props_var = props_match.group(1) or "props"
        type_param = props_match.group(2) or ""
        obj_param = props_match.group(3) or ""

        # Extract prop names
        prop_names = []
        if type_param:
            # defineProps<{ name: string; age: number }>()
            for pm in re.finditer(r"(\w+)\s*[?:]", type_param):
                prop_names.append(pm.group(1))
        elif obj_param:
            # defineProps({ name: String, age: { type: Number } })
            for pm in re.finditer(r"(\w+)\s*:", obj_param):
                prop_names.append(pm.group(1))

        if props_var not in existing_names:
            symbols.append(
                Symbol(
                    name=props_var,
                    kind="constant",
                    signature="defineProps()",
                    docstring=f"Component props: {', '.join(prop_names)}"
                    if prop_names
                    else "Component props",
                    props=prop_names,
                    is_exported=True,
                )
            )

    # defineEmits
    emits_match = re.search(
        r"(?:const\s+(\w+)\s*=\s*)?defineEmits\s*(?:<([^>]+)>)?\s*\(([^)]*)\)",
        script,
        re.DOTALL,
    )
    if emits_match:
        emits_var = emits_match.group(1) or "emit"
        events = []
        raw = (emits_match.group(2) or "") + (emits_match.group(3) or "")
        for em in re.finditer(r"['\"](\w+)['\"]", raw):
            events.append(em.group(1))

        if emits_var not in existing_names:
            symbols.append(
                Symbol(
                    name=emits_var,
                    kind="constant",
                    signature="defineEmits()",
                    docstring=f"Emitted events: {', '.join(events)}"
                    if events
                    else "Component emits",
                    fields=events,
                    is_exported=True,
                )
            )

    # defineExpose
    expose_match = re.search(r"defineExpose\s*\(\s*\{([^}]*)\}", script)
    if expose_match:
        exposed = []
        for em in re.finditer(r"(\w+)", expose_match.group(1)):
            exposed.append(em.group(1))
        if exposed:
            symbols.append(
                Symbol(
                    name="expose",
                    kind="constant",
                    signature="defineExpose()",
                    docstring=f"Exposed: {', '.join(exposed)}",
                    fields=exposed,
                )
            )

    # defineModel
    model_match = re.search(
        r"(?:const\s+(\w+)\s*=\s*)?defineModel\s*(?:<[^>]+>)?\s*\(([^)]*)\)",
        script,
        re.DOTALL,
    )
    if model_match:
        model_name = model_match.group(1) or "model"
        raw_args = model_match.group(2) or ""
        named_model = re.search(r"['\"](\w+)['\"]", raw_args)
        doc = (
            f"Two-way binding model: {named_model.group(1)}"
            if named_model
            else "Two-way binding model"
        )
        if model_name not in existing_names:
            symbols.append(
                Symbol(
                    name=model_name,
                    kind="constant",
                    signature="defineModel()",
                    docstring=doc,
                    is_exported=True,
                )
            )
            existing_names.add(model_name)

    # defineSlots
    slots_match = re.search(r"defineSlots\s*<\s*\{([^>]+)\}\s*>", script, re.DOTALL)
    if slots_match and "slots" not in existing_names:
        slot_names = [
            m.group(1) for m in re.finditer(r"(\w+)\s*\??\s*:", slots_match.group(1))
        ]
        symbols.append(
            Symbol(
                name="slots",
                kind="constant",
                signature="defineSlots()",
                docstring=f"Typed slots: {', '.join(slot_names)}"
                if slot_names
                else "Typed slots",
                fields=slot_names,
            )
        )
        existing_names.add("slots")

    # Composition API reactivity primitives
    _extract_composition_refs(script, symbols, existing_names)


def _extract_composition_refs(
    script: str, symbols: list[Symbol], existing_names: set[str]
) -> None:
    """Extract ref(), reactive(), computed() declarations."""
    # const name = ref(initialValue)
    for m in re.finditer(
        r"const\s+(\w+)\s*=\s*(ref|reactive|computed|shallowRef|shallowReactive)\s*[<(]",
        script,
    ):
        name = m.group(1)
        api = m.group(2)
        if name not in existing_names:
            symbols.append(
                Symbol(
                    name=name,
                    kind="constant",
                    signature=f"const {name} = {api}(...)",
                    docstring=f"Reactive state ({api})",
                )
            )
            existing_names.add(name)


# ─────────────────────────────────────────────────────────────────────────────
# Options API constructs
# ─────────────────────────────────────────────────────────────────────────────


def _extract_options_api_constructs(script: str, symbols: list[Symbol]) -> None:
    """Extract props/emits/methods from Options API export default { ... }."""
    existing_names = {s.name for s in symbols}

    # Try to find the default export object
    export_match = re.search(
        r"export\s+default\s*(?:defineComponent\s*\(\s*)?\{(.*)\}",
        script,
        re.DOTALL,
    )
    if not export_match:
        return

    body = export_match.group(1)

    # Extract props
    props_match = re.search(r"props\s*:\s*\{([^}]+)\}", body)
    if props_match:
        prop_names = re.findall(r"(\w+)\s*:", props_match.group(1))
        if "props" not in existing_names and prop_names:
            symbols.append(
                Symbol(
                    name="props",
                    kind="constant",
                    signature="props: { ... }",
                    docstring=f"Component props: {', '.join(prop_names)}",
                    props=prop_names,
                )
            )

    # Extract props as array
    props_arr_match = re.search(r"props\s*:\s*\[([^\]]+)\]", body)
    if props_arr_match and "props" not in existing_names:
        prop_names = re.findall(r"['\"](\w+)['\"]", props_arr_match.group(1))
        if prop_names:
            symbols.append(
                Symbol(
                    name="props",
                    kind="constant",
                    signature="props: [...]",
                    docstring=f"Component props: {', '.join(prop_names)}",
                    props=prop_names,
                )
            )

    # Extract emits
    emits_match = re.search(r"emits\s*:\s*\[([^\]]+)\]", body)
    if emits_match:
        events = re.findall(r"['\"](\w+)['\"]", emits_match.group(1))
        if events and "emits" not in existing_names:
            symbols.append(
                Symbol(
                    name="emits",
                    kind="constant",
                    signature="emits: [...]",
                    docstring=f"Emitted events: {', '.join(events)}",
                    fields=events,
                )
            )

    methods_match = re.search(r"methods\s*:\s*\{([^}]+)\}", body, re.DOTALL)
    if methods_match:
        for method_match in re.finditer(
            r"(\w+)\s*\([^)]*\)\s*\{", methods_match.group(1)
        ):
            method_name = method_match.group(1)
            if method_name not in existing_names:
                symbols.append(
                    Symbol(
                        name=method_name,
                        kind="method",
                        signature=f"{method_name}(...)",
                        docstring="Component method",
                    )
                )
                existing_names.add(method_name)


# ─────────────────────────────────────────────────────────────────────────────
# Template analysis
# ─────────────────────────────────────────────────────────────────────────────


def _extract_template_info(template: str, symbols: list[Symbol]) -> None:
    """Extract component usage and slot info from template block."""
    # Detect child component usage (PascalCase tags)
    components_used = set()
    for m in re.finditer(r"<([A-Z]\w+)", template):
        components_used.add(m.group(1))

    # Detect named slots
    slots = set()
    for m in re.finditer(r'<slot\s+name\s*=\s*["\'](\w+)["\']', template):
        slots.add(m.group(1))
    # Default slot
    if "<slot" in template and not re.search(r"<slot\s+name", template):
        slots.add("default")

    # Add slot info as a symbol if slots exist
    if slots:
        symbols.append(
            Symbol(
                name="slots",
                kind="constant",
                signature=f"slots: [{', '.join(sorted(slots))}]",
                docstring=f"Named slots: {', '.join(sorted(slots))}",
                fields=sorted(slots),
            )
        )

    if components_used:
        symbols.append(
            Symbol(
                name="components",
                kind="constant",
                signature=f"components: [{', '.join(sorted(components_used))}]",
                docstring=f"Child components used: {', '.join(sorted(components_used))}",
                fields=sorted(components_used),
            )
        )


def _detect_component_name(path: Path, content: str, script: str) -> str:
    for source in (script, content):
        if not source:
            continue
        options_match = re.search(r"name\s*:\s*['\"]([A-Za-z][\w-]*)['\"]", source)
        if options_match:
            return options_match.group(1)
        define_options_match = re.search(
            r"defineOptions\s*\(\s*\{[^}]*name\s*:\s*['\"]([A-Za-z][\w-]*)['\"]",
            source,
            re.DOTALL,
        )
        if define_options_match:
            return define_options_match.group(1)
    stem = path.stem.replace("-", " ").replace("_", " ")
    return "".join(part.capitalize() for part in stem.split()) or path.stem


def _make_component_symbol(component_name: str) -> Symbol:
    return Symbol(
        name=component_name,
        kind="component",
        signature=f"component {component_name}",
        docstring="Vue single-file component",
        is_exported=True,
    )


def _extract_vue_runtime_features(script: str, symbols: list[Symbol]) -> None:
    existing_names = {s.name for s in symbols}

    runtime_patterns = [
        (r"\buseRouter\s*\(", "router", "Vue Router instance"),
        (r"\buseRoute\s*\(", "route", "Current Vue Router route"),
        (r"\bdefineStore\s*\(", "store", "Pinia store definition"),
        (r"\bstoreToRefs\s*\(", "storeRefs", "Pinia store refs"),
    ]
    for pattern, name, doc in runtime_patterns:
        if re.search(pattern, script) and name not in existing_names:
            symbols.append(
                Symbol(
                    name=name,
                    kind="constant",
                    signature=f"{name}()",
                    docstring=doc,
                )
            )
            existing_names.add(name)

    import_sources = [
        (r"from\s+['\"]vue-router['\"]", "vue-router", "Uses vue-router"),
        (r"from\s+['\"]pinia['\"]", "pinia", "Uses Pinia state management"),
        (r"from\s+['\"].*stores?/.*['\"]", "stores", "Imports app store modules"),
        (
            r"from\s+['\"].*composables?/.*['\"]",
            "composables",
            "Imports local composables",
        ),
    ]
    for pattern, name, doc in import_sources:
        if re.search(pattern, script) and name not in existing_names:
            symbols.append(
                Symbol(
                    name=name,
                    kind="constant",
                    signature=name,
                    docstring=doc,
                )
            )
            existing_names.add(name)
