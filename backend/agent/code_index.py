"""Symbol index of a project's own C/C++ code (ctags-style, no dependencies).

The agent used to find code with ``grep_search`` and guesses. This index
answers "where is X defined, what is its signature, who uses it" and gives a
compact map of the project, so the agent reads the right lines instead of
whole files.

It is a scanner, not a compiler: comments and strings are blanked (keeping
line numbers), then top-level statements are classified by shape. That is
enough for firmware projects; macros that generate functions are not followed.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass

SOURCE_SUFFIXES = (".c", ".h", ".cpp", ".hpp", ".cc", ".cxx", ".hh", ".ino", ".s", ".S")
MAX_FILE_BYTES = 400_000

_KEYWORDS = {"if", "for", "while", "switch", "return", "sizeof", "do", "else", "case", "defined"}
_DEFINE = re.compile(r"^[ \t]*#[ \t]*define[ \t]+([A-Za-z_]\w*)(\()?", re.M)
_FUNC = re.compile(r"([A-Za-z_][\w:~]*)\s*\(([^;{}]*)\)\s*(?:const\s*)?(?:noexcept\s*)?(?:override\s*)?$", re.S)
_TYPE = re.compile(r"^(?:typedef\s+)?(struct|enum|union|class)\b\s*([A-Za-z_]\w*)?")
_NAME_BEFORE = re.compile(r"([A-Za-z_]\w*)\s*(?:\[[^\]]*\]\s*)*(?:=.*)?$", re.S)
# Strings are blanked before parsing, so extern "C" reads as extern "  ".
_TRANSPARENT = re.compile(r'^(?:extern\s+"[^"]*"|namespace(?:\s+\w+)?)\s*$')
_WORD = re.compile(r"[A-Za-z_]\w*")


@dataclass
class Symbol:
    name: str
    kind: str  # function, prototype, macro, struct, enum, union, class, typedef, variable
    path: str
    line: int
    signature: str

    def to_dict(self) -> dict:
        return asdict(self)


def _blank(code: str) -> str:
    """Comments, strings and char literals replaced by spaces; newlines kept."""
    out, i, n = [], 0, len(code)
    while i < n:
        c = code[i]
        nxt = code[i + 1] if i + 1 < n else ""
        if c == "/" and nxt == "/":
            j = code.find("\n", i)
            j = n if j < 0 else j
            out.append(" " * (j - i))
            i = j
        elif c == "/" and nxt == "*":
            j = code.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append("".join(ch if ch == "\n" else " " for ch in code[i:j]))
            i = j
        elif c in "\"'":
            j = i + 1
            while j < n and code[j] != c and code[j] != "\n":
                j += 2 if code[j] == "\\" else 1
            j = min(j + 1, n)
            out.append(c + " " * max(0, j - i - 2) + (c if j - i >= 2 else ""))
            i = j
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _strip_preprocessor(code: str) -> str:
    """Preprocessor lines (with continuations) blanked, so they are not parsed as C."""
    lines = code.split("\n")
    cont = False
    for idx, line in enumerate(lines):
        if cont or line.lstrip().startswith("#"):
            cont = line.rstrip().endswith("\\")
            lines[idx] = ""
    return "\n".join(lines)


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def scan(path: str, code: str) -> list[Symbol]:
    symbols: list[Symbol] = []
    clean = _blank(code)
    for match in _DEFINE.finditer(clean):
        line = clean.count("\n", 0, match.start()) + 1
        raw = code.splitlines()[line - 1] if line - 1 < len(code.splitlines()) else ""
        symbols.append(Symbol(match.group(1), "macro", path, line, _squash(raw)[:160]))

    body = _strip_preprocessor(clean)
    depth = 0          # real brace depth inside functions/types
    transparent = 0    # extern "C" { / namespace { levels, which do not count
    stack: list[str] = []  # what each open brace is: "t" transparent, "x" other
    start, line_no = 0, 1
    stmt_line = 1
    pending_typedef: Symbol | None = None
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "\n":
            line_no += 1
        if depth == 0 and ch in ";{}":
            text = body[start:i]
            stripped = text.strip()
            # line of the statement's first non-blank character
            lead = len(text) - len(text.lstrip())
            stmt_line = body.count("\n", 0, start + lead) + 1
            sq = _squash(stripped)
            if ch == "{" and "=" in sq and not sq.startswith(("typedef", "struct", "enum", "union", "class")) \
                    and not ("(" in sq and _FUNC.search(sq)):
                # An initializer ("buf[4] = {0}"): skip to its closing brace and
                # keep reading the same statement.
                level, j = 0, i
                while j < len(body):
                    if body[j] == "{":
                        level += 1
                    elif body[j] == "}":
                        level -= 1
                        if level == 0:
                            break
                    j += 1
                line_no += body.count("\n", i, j)
                i = j + 1
                continue
            if ch == "{":
                if _TRANSPARENT.match(sq):
                    stack.append("t")
                    transparent += 1
                else:
                    stack.append("x")
                    depth += 1
                    type_m = _TYPE.match(sq)
                    func_m = _FUNC.search(sq) if "(" in sq else None
                    if type_m and not func_m:
                        kind, name = type_m.group(1), type_m.group(2) or ""
                        sym = Symbol(name, kind, path, stmt_line, sq[:160])
                        if sq.startswith("typedef"):
                            pending_typedef = sym
                        if name:
                            symbols.append(sym)
                    elif func_m and func_m.group(1) not in _KEYWORDS and "=" not in sq.split("(")[0]:
                        symbols.append(Symbol(func_m.group(1), "function", path, stmt_line, sq[:200]))
            elif ch == "}":
                if stack and stack[-1] == "t":
                    stack.pop()
                    transparent -= 1
            elif ch == ";" and sq:
                if sq.startswith("typedef"):
                    words = _WORD.findall(re.sub(r"\(.*\)", "", sq))
                    fp = re.search(r"\(\s*\*\s*([A-Za-z_]\w*)\s*\)", sq)
                    name = fp.group(1) if fp else (words[-1] if words else "")
                    if name:
                        symbols.append(Symbol(name, "typedef", path, stmt_line, sq[:160]))
                elif "(" in sq and _FUNC.search(sq) and "=" not in sq.split("(")[0]:
                    name = _FUNC.search(sq).group(1)
                    if name not in _KEYWORDS:
                        symbols.append(Symbol(name, "prototype", path, stmt_line, sq[:200]))
                elif not sq.startswith(("using", "return", "template", "struct", "enum", "union", "class")) \
                        and "(" not in sq.split("=")[0]:
                    # "static uint8_t buf[4] = {0}, count;" -> buf, count
                    parts = re.split(r",(?![^{]*\})", sq)
                    first_words = _WORD.findall(parts[0].split("=")[0])
                    if len(first_words) >= 2:  # a type and a name
                        for part in parts:
                            m = _NAME_BEFORE.search(part.split("=")[0].strip())
                            if m and m.group(1) not in _KEYWORDS:
                                symbols.append(Symbol(m.group(1), "variable", path, stmt_line, sq[:160]))
            start = i + 1
        elif depth > 0 and ch == "{":
            depth += 1
            stack.append("x")
        elif depth > 0 and ch == "}":
            depth -= 1
            if stack:
                stack.pop()
            if depth == 0:
                start = i + 1
                if pending_typedef is not None:
                    rest = body[i + 1:]
                    end = rest.find(";")
                    names = _WORD.findall(rest[:end]) if end >= 0 else []
                    for name in names:
                        if name not in {"__attribute__", "packed", "aligned"}:
                            symbols.append(Symbol(name, "typedef", path, pending_typedef.line,
                                                  f"typedef {pending_typedef.kind} {{...}} {name};"))
                    if end >= 0:
                        i += end + 1
                        line_no += rest[:end].count("\n")
                        start = i + 1
                    pending_typedef = None
        i += 1
    # The same prototype is often declared in a header and defined in a .c file:
    # keep both, but drop exact duplicates.
    seen, unique = set(), []
    for sym in symbols:
        key = (sym.name, sym.kind, sym.path, sym.line)
        if key not in seen:
            seen.add(key)
            unique.append(sym)
    return unique


def _is_source(path: str) -> bool:
    return path.endswith(SOURCE_SUFFIXES) and not path.startswith((".pio/", ".git/"))


class CodeIndex:
    def __init__(self, files: dict[str, str]):
        self.files = {p: c for p, c in files.items() if _is_source(p) and len(c) <= MAX_FILE_BYTES}
        self.symbols: list[Symbol] = []
        for path in sorted(self.files):
            self.symbols.extend(scan(path, self.files[path]))

    @classmethod
    def from_project(cls, files: dict[str, dict]) -> "CodeIndex":
        return cls({p: str((m or {}).get("content") or "") for p, m in files.items()})

    # -- queries ---------------------------------------------------------------------

    def find(self, name: str) -> list[Symbol]:
        name = (name or "").strip().split("(")[0].strip()
        exact = [s for s in self.symbols if s.name == name]
        if exact:
            return exact
        low = name.lower()
        return [s for s in self.symbols if low and low in s.name.lower()][:25]

    def references(self, name: str, limit: int = 30) -> list[tuple[str, int, str]]:
        pattern = re.compile(rf"\b{re.escape(name)}\b")
        refs = []
        for path, code in self.files.items():
            clean = _blank(code).split("\n")
            raw = code.split("\n")
            for idx, line in enumerate(clean, start=1):
                if pattern.search(line):
                    refs.append((path, idx, raw[idx - 1].strip()[:160]))
                    if len(refs) >= limit:
                        return refs
        return refs

    def outline(self, path: str) -> list[Symbol]:
        return [s for s in self.symbols if s.path == path]

    def describe_symbol(self, name: str) -> str:
        found = self.find(name)
        if not found:
            return f"No symbol named '{name}' in the project's code. Try grep_search for text, or project_map()."
        exact = all(s.name == found[0].name for s in found)
        lines = [f"{'Definitions of' if exact else 'Symbols matching'} '{name}':"]
        for s in found:
            lines.append(f"  {s.kind:9} {s.path}:{s.line}  {s.signature}")
        if exact:
            defined = {(s.path, s.line) for s in found}
            refs = [r for r in self.references(found[0].name) if (r[0], r[1]) not in defined]
            if refs:
                lines.append(f"Used in {len(refs)} place(s){' (first 30)' if len(refs) >= 30 else ''}:")
                lines += [f"  {p}:{n}  {text}" for p, n, text in refs]
        return "\n".join(lines)

    def describe_outline(self, path: str) -> str:
        if path not in self.files:
            return f"'{path}' is not a C/C++ source file in the project."
        items = self.outline(path)
        if not items:
            return f"{path}: no top-level symbols found."
        return f"{path}:\n" + "\n".join(f"  {s.line:5}  {s.kind:9} {s.signature}" for s in items)

    def project_map(self, max_lines: int = 120) -> str:
        if not self.files:
            return "The project has no C/C++ source files yet."
        lines = [f"{len(self.files)} source file(s), {len(self.symbols)} symbol(s)."]
        for path in sorted(self.files):
            items = self.outline(path)
            funcs = [s.name for s in items if s.kind == "function"]
            protos = [s.name for s in items if s.kind == "prototype"]
            types = [s.name for s in items if s.kind in {"struct", "enum", "union", "class", "typedef"}]
            macros = [s.name for s in items if s.kind == "macro"]
            parts = []
            if funcs:
                parts.append("functions: " + ", ".join(funcs[:15]) + (" …" if len(funcs) > 15 else ""))
            if protos:
                parts.append("declares: " + ", ".join(protos[:12]) + (" …" if len(protos) > 12 else ""))
            if types:
                parts.append("types: " + ", ".join(dict.fromkeys(types))[:200])
            if macros:
                parts.append(f"{len(macros)} macro(s)")
            lines.append(f"- {path}: " + ("; ".join(parts) if parts else "no symbols"))
            if len(lines) >= max_lines:
                lines.append("…")
                break
        return "\n".join(lines)


_CACHE: dict[str, CodeIndex] = {}


def index_for(files: dict[str, dict]) -> CodeIndex:
    """Cached by content, so repeated tool calls in a run cost nothing."""
    digest = hashlib.sha1()
    for path in sorted(files):
        if _is_source(path):
            digest.update(path.encode())
            digest.update(str((files[path] or {}).get("content") or "").encode("utf-8", "replace"))
    key = digest.hexdigest()
    if key not in _CACHE:
        if len(_CACHE) > 32:
            _CACHE.clear()
        _CACHE[key] = CodeIndex.from_project(files)
    return _CACHE[key]
