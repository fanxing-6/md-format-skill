#!/usr/bin/env python3
"""检查常见 Markdown 渲染风险，不修改文件。"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Issue:
    line: int
    severity: str
    code: str
    message: str

    def render(self) -> str:
        location = f"第 {self.line} 行" if self.line else "文件"
        return f"{self.severity} {self.code} 于{location}：{self.message}"


HEADING_RE = re.compile(r"^(#{1,6})\s+\S")
IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
TABLE_SEPARATOR_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$")
LIST_RE = re.compile(r"^(?P<indent>\s*)(?P<marker>(?:[-+*])|(?:\d+[.)]))\s+")


def blockquote_content(line: str) -> str:
    stripped = line.lstrip()
    while stripped.startswith(">"):
        stripped = stripped[1:].lstrip()
    return stripped


def strip_code_spans(line: str) -> str:
    return re.sub(r"`[^`]*`", "", line)


def is_table_line(line: str) -> bool:
    stripped = blockquote_content(line).strip()
    if not stripped or "|" not in stripped:
        return False
    return stripped.startswith("|") and stripped.endswith("|")


def pipe_count(line: str) -> int:
    return blockquote_content(line).strip().count("|")


def check_frontmatter(lines: list[str]) -> list[Issue]:
    issues: list[Issue] = []
    delimiter_lines = [idx + 1 for idx, line in enumerate(lines) if line.strip() == "---"]
    if delimiter_lines and delimiter_lines[0] == 1:
        if len(delimiter_lines) < 2:
            issues.append(Issue(1, "FAIL", "FRONTMATTER_UNCLOSED", "frontmatter 起始分隔符没有对应的结束分隔符"))
        elif delimiter_lines[1] == 2:
            issues.append(Issue(1, "WARN", "FRONTMATTER_EMPTY", "frontmatter 为空"))
    return issues


def check_fences_and_math(lines: list[str]) -> list[Issue]:
    issues: list[Issue] = []
    fence_stack: list[tuple[int, str]] = []
    math_open_line: int | None = None

    for idx, line in enumerate(lines, start=1):
        stripped = blockquote_content(line).strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            marker = stripped[:3]
            if fence_stack and fence_stack[-1][1] == marker:
                fence_stack.pop()
            elif not fence_stack:
                fence_stack.append((idx, marker))
            continue

        if fence_stack:
            continue

        if stripped == "$$" or stripped.startswith("$$ ") or stripped.endswith(" $$"):
            if stripped.count("$$") == 2 and stripped != "$$":
                continue
            if math_open_line is None:
                math_open_line = idx
            else:
                math_open_line = None

    for line_no, marker in fence_stack:
        issues.append(Issue(line_no, "FAIL", "CODE_FENCE_UNCLOSED", f"{marker} 代码块起始标记没有对应的结束标记"))
    if math_open_line is not None:
        issues.append(Issue(math_open_line, "FAIL", "MATH_BLOCK_UNCLOSED", "$$ 显示公式起始分隔符没有对应的结束分隔符"))
    return issues


def check_emphasis(lines: list[str]) -> list[Issue]:
    issues: list[Issue] = []
    punctuation = "，,。；;：:、"
    for idx, line in enumerate(lines, start=1):
        cleaned = strip_code_spans(line)
        if cleaned.count("**") % 2:
            issues.append(Issue(idx, "FAIL", "BOLD_UNBALANCED", "本行 `**` 标记数量为奇数，粗体可能未闭合"))
        if cleaned.count("__") % 2:
            issues.append(Issue(idx, "WARN", "UNDERSCORE_BOLD_UNBALANCED", "本行 `__` 标记数量为奇数，粗体可能未闭合"))
        for match in re.finditer(r"\*\*(.+?)\*\*", cleaned):
            content = match.group(1).strip()
            if content and (content[0] in punctuation or content[-1] in punctuation):
                issues.append(Issue(idx, "WARN", "BOLD_PUNCTUATION", "标点位于粗体标记内部，可能导致样式范围不够干净"))
                break
    return issues


def check_tables(lines: list[str]) -> list[Issue]:
    issues: list[Issue] = []
    start = None
    counts: list[tuple[int, int]] = []

    def flush() -> None:
        nonlocal start, counts
        if not counts:
            return
        expected = counts[0][1]
        for line_no, count in counts:
            if count != expected:
                issues.append(Issue(line_no, "FAIL", "TABLE_COLUMN_MISMATCH", f"表格行包含 {count} 个管道符，预期为 {expected} 个"))
        if len(counts) >= 2:
            separator = blockquote_content(lines[counts[1][0] - 1]).strip()
            if not TABLE_SEPARATOR_RE.match(separator):
                issues.append(Issue(counts[1][0], "WARN", "TABLE_SEPARATOR", "表格第二行看起来不像标准 Markdown 分隔行"))
        start = None
        counts = []

    for idx, line in enumerate(lines, start=1):
        if is_table_line(line):
            if start is None:
                start = idx
            counts.append((idx, pipe_count(line)))
        else:
            flush()
    flush()
    return issues


def check_headings(lines: list[str]) -> list[Issue]:
    issues: list[Issue] = []
    previous_level: int | None = None
    for idx, line in enumerate(lines, start=1):
        match = HEADING_RE.match(line)
        if not match:
            continue
        level = len(match.group(1))
        if previous_level is not None and level > previous_level + 1:
            issues.append(Issue(idx, "WARN", "HEADING_LEVEL_JUMP", f"标题层级从 H{previous_level} 跳到 H{level}"))
        previous_level = level
    return issues


def check_lists(lines: list[str]) -> list[Issue]:
    issues: list[Issue] = []
    previous_list: tuple[int, str, int] | None = None
    for idx, line in enumerate(lines, start=1):
        match = LIST_RE.match(line)
        if not match:
            previous_list = None
            continue
        indent = len(match.group("indent").replace("\t", "    "))
        marker = match.group("marker")
        marker_kind = "ordered" if marker[0].isdigit() else "unordered"
        if indent % 2:
            issues.append(Issue(idx, "WARN", "LIST_ODD_INDENT", "列表项使用了奇数个前导空格，缩进可能不稳定"))
        if previous_list:
            prev_indent, prev_kind, prev_line = previous_list
            if indent > prev_indent and indent - prev_indent < 4:
                issues.append(Issue(idx, "WARN", "LIST_NESTING_INDENT", f"相对第 {prev_line} 行只缩进了 {indent - prev_indent} 个空格，嵌套列表建议缩进 4 个空格"))
            if indent == prev_indent and marker_kind != prev_kind:
                issues.append(Issue(idx, "WARN", "LIST_MARKER_MIX", f"与第 {prev_line} 行同级的列表标记类型发生变化"))
        previous_list = (indent, marker_kind, idx)
    return issues


def check_images(lines: list[str]) -> list[Issue]:
    issues: list[Issue] = []
    for idx, line in enumerate(lines, start=1):
        for match in IMAGE_RE.finditer(line):
            alt, url = match.groups()
            if not alt.strip():
                issues.append(Issue(idx, "WARN", "IMAGE_ALT_MISSING", f"图片缺少 alt 文本：{url}"))
    return issues


def run_checks(path: Path) -> list[Issue]:
    text = path.read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    issues: list[Issue] = []
    for checker in (
        check_frontmatter,
        check_fences_and_math,
        check_emphasis,
        check_tables,
        check_headings,
        check_lists,
        check_images,
    ):
        issues.extend(checker(lines))
    return sorted(issues, key=lambda item: (item.severity != "FAIL", item.line, item.code))


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("markdown_file", type=Path, help="要检查的 Markdown 文件路径")
    args = parser.parse_args(argv)

    path = args.markdown_file
    if not path.exists():
        print(f"FAIL FILE_NOT_FOUND 于文件：找不到路径 {path}", file=sys.stderr)
        return 2
    if not path.is_file():
        print(f"FAIL NOT_A_FILE 于文件：目标不是普通文件 {path}", file=sys.stderr)
        return 2

    issues = run_checks(path)
    if not issues:
        print(f"PASS {path}")
        return 0

    for issue in issues:
        print(issue.render())
    return 1 if any(issue.severity == "FAIL" for issue in issues) else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
