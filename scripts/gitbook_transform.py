#!/usr/bin/env python3
"""Rewrite src/*.md into GitBook-flavoured markdown.

Used to build the generated `main-gitbook` branch. Does not touch `main`.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

SKIP_NAMES = {"SUMMARY.md", "GITBOOK_SUMMARY.md"}
CALLOUT_RE = re.compile(r"^> \[!([A-Za-z][\w-]*)\]([+-]?)[ \t]*(.*)$")
FENCE_OPEN_RE = re.compile(r"^(`{3,})(.*)$")
HINT_STYLE = {
    "info": "info",
    "note": "info",
    "todo": "info",
    "abstract": "info",
    "summary": "info",
    "tldr": "info",
    "hint": "success",
    "tip": "success",
    "success": "success",
    "check": "success",
    "done": "success",
    "warn": "warning",
    "warning": "warning",
    "attention": "warning",
    "question": "warning",
    "help": "warning",
    "faq": "warning",
    "danger": "danger",
    "caution": "danger",
    "error": "danger",
    "failure": "danger",
    "fail": "danger",
    "bug": "danger",
}
LANG_MAP = {
    "x86asm": "asm",
    "shellscript": "bash",
    "sh": "bash",
}
LINKER_LANGS = {"linker", "ld", "ldscript"}
SKIP_EXPAND_LANGS = {"mermaid"}
LONG_BLOCK_LINES = 20


def strip_blockquote_prefix(line: str) -> str:
    if line.startswith("> "):
        return line[2:]
    if line.startswith(">"):
        return line[1:]
    return line


def convert_callouts(text: str) -> str:
    lines = text.splitlines()
    out: list[str] = []
    i = 0
    in_fence = False
    fence_ticks = ""

    while i < len(lines):
        line = lines[i]
        fence = FENCE_OPEN_RE.match(line)

        if in_fence:
            out.append(line)
            if fence and fence.group(1) == fence_ticks and fence.group(2).strip() == "":
                in_fence = False
                fence_ticks = ""
            i += 1
            continue

        if fence:
            in_fence = True
            fence_ticks = fence.group(1)
            out.append(line)
            i += 1
            continue

        m = CALLOUT_RE.match(line)
        if not m:
            out.append(line)
            i += 1
            continue

        kind = m.group(1).lower()
        title = m.group(3).strip().rstrip("：:")
        style = HINT_STYLE.get(kind, "info")
        body_lines: list[str] = []
        i += 1
        while i < len(lines) and lines[i].startswith(">"):
            body_lines.append(strip_blockquote_prefix(lines[i]))
            i += 1

        while body_lines and not body_lines[0].strip():
            body_lines.pop(0)
        while body_lines and not body_lines[-1].strip():
            body_lines.pop()

        hint: list[str] = ['{% hint style="' + style + '" %}']
        if title:
            hint.append("**" + title + "**")
            if body_lines:
                hint.append("")
        hint.extend(body_lines)
        hint.append("{% endhint %}")
        out.extend(hint)

    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def parse_info(info: str) -> tuple[str, str]:
    info = info.strip()
    if not info:
        return "", ""
    lang, _, rest = info.partition(" ")
    return lang.strip(), rest.strip()


def convert_code_blocks(text: str) -> str:
    lines = text.splitlines()
    out: list[str] = []
    i = 0
    while i < len(lines):
        fence = FENCE_OPEN_RE.match(lines[i])
        if not fence:
            out.append(lines[i])
            i += 1
            continue

        ticks = fence.group(1)
        info = fence.group(2)
        i += 1
        body: list[str] = []
        closed = False
        while i < len(lines):
            close = FENCE_OPEN_RE.match(lines[i])
            if close and close.group(1) == ticks and close.group(2).strip() == "":
                closed = True
                i += 1
                break
            body.append(lines[i])
            i += 1

        lang, extra = parse_info(info)
        mapped = LANG_MAP.get(lang, lang)
        nlines = len(body)
        attrs: list[str] = []
        if lang in LINKER_LANGS or mapped in LINKER_LANGS:
            mapped = "c"
            attrs.append('title="linker.ld"')
        if mapped not in SKIP_EXPAND_LANGS and nlines >= LONG_BLOCK_LINES:
            attrs.append('expandable="true"')
            attrs.append('lineNumbers="true"')

        inner_info = " ".join(x for x in (mapped, extra) if x)
        inner = f"{ticks}{inner_info}\n" + "\n".join(body) + f"\n{ticks}"
        if not closed:
            out.append(inner)
            continue
        if attrs:
            attr_s = " ".join(attrs)
            out.append("{% code " + attr_s + " %}\n\n" + inner + "\n\n{% endcode %}")
        else:
            out.append(inner)

    result = "\n".join(out)
    if text.endswith("\n"):
        result += "\n"
    return result


def transform(text: str) -> str:
    return convert_code_blocks(convert_callouts(text))


def transform_tree(src: Path) -> int:
    changed = 0
    for path in sorted(src.glob("*.md")):
        if path.name in SKIP_NAMES:
            continue
        original = path.read_text(encoding="utf-8")
        updated = transform(original)
        if updated != original:
            path.write_text(updated, encoding="utf-8")
            changed += 1
    return changed


def _self_test() -> None:
    callout = transform(
        "> [!info] 为什么要用原子的 `usize` 呢？\n"
        ">\n"
        "> 虽然我们的确可以定义一个全局可变的变量。\n"
        "\n"
        "接下来。\n"
    )
    assert '{% hint style="info" %}' in callout
    assert "**为什么要用原子的 `usize` 呢？**" in callout
    assert "{% endhint %}" in callout
    assert "接下来。" in callout

    warn = transform("> [!warn]\n> 注意 canary。\n")
    assert '{% hint style="warning" %}' in warn
    assert "注意 canary。" in warn

    nested = transform(
        "> [!hint]\n"
        "> 编译器可能会报这警告：\n"
        ">\n"
        "> ```\n"
        "> warning: avoid using `.intel_syntax`\n"
        ">\n"
        ">```\n"
        ">\n"
        "> 把那句话删掉即可。\n"
    )
    assert '{% hint style="success" %}' in nested
    assert "```\nwarning: avoid using `.intel_syntax`" in nested
    assert "把那句话删掉即可。" in nested

    quote = transform("> 普通引用不要动。\n")
    assert quote.startswith("> 普通引用")

    asm = transform("```x86asm\nmov ax, 1\n```\n")
    assert asm.startswith("```asm\n")

    linker = transform(
        "```linker\nSECTIONS\n{\n    . = 0;\n}\n```\n"
    )
    assert 'title="linker.ld"' in linker
    assert linker.count("```c") == 1

    long_body = "\n".join(f"line{i}" for i in range(20))
    long = transform(f"```rust\n{long_body}\n```\n")
    assert 'expandable="true"' in long
    assert "```rust" in long

    short = transform("```rust\nfn main() {}\n```\n")
    assert "expandable" not in short

    mermaid = transform("```mermaid\n" + "\n".join(["a"] * 25) + "\n```\n")
    assert "expandable" not in mermaid


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--src", type=Path, default=Path("src"))
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        _self_test()
        print("ok")
        return 0
    n = transform_tree(args.src)
    print(f"updated {n} files under {args.src}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
