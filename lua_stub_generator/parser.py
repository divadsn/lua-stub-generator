"""Line-by-line state machine parser for Lua source files."""

from __future__ import annotations

import re
from enum import Enum, auto
from pathlib import Path

from .models import (
    LuaClass,
    LuaEnum,
    LuaGlobal,
    LuaInclude,
    LuaItem,
    LuaMethod,
    ParsedFile,
)

# ---------------------------------------------------------------------------
# Compiled regexes
# ---------------------------------------------------------------------------

# LuaDoc annotation line: starts with optional whitespace then exactly ---
RE_LUADOC_LINE = re.compile(r"^\s*---")

# include("path")
RE_INCLUDE = re.compile(r"^\s*include\s*\(")

# ClassName = Class(...) definition
RE_CLASS_DEF = re.compile(r"^\s*(\w+)\s*=\s*Class\s*\(")

# EnumName = {  (used together with a preceding @enum annotation)
RE_ENUM_BODY_START = re.compile(r"^\s*(\w+)\s*=\s*\{")

# function keyword (optional leading local)
RE_FUNCTION = re.compile(r"^\s*(local\s+)?function\b")

# ClassName.FIELD = value — excludes "= function" assignments
RE_GLOBAL_ASSIGN = re.compile(r"^\s*(\w+)\.(\w+)\s*=\s*(?!function\b)")

# Lines to skip unconditionally (SavegameUtil.* / InitializeClassReference)
RE_SKIP_CALL = re.compile(r"^\s*(SavegameUtil|InitializeClassReference)\s*[.:(]")

# LuaDoc tag matchers
RE_STUB_GENERATE = re.compile(r"---@stub\s+generate")
RE_CLASS_ANNOTATION = re.compile(r"---@class\s+(\w+)")
RE_ENUM_ANNOTATION = re.compile(r"---@enum\s+(\w+)")

# Class name extraction from a function definition line
RE_FUNC_CLASS = re.compile(r"^\s*(?:local\s+)?function\s+([\w]+)[.:]")

# Block depth keywords (function/if/for/while/do → +1, end → -1)
RE_OPEN_KW = re.compile(r"\b(function|if|for|while|do)\b")
RE_CLOSE_KW = re.compile(r"\bend\b")

# String/comment stripping
RE_STRIP_DQUOTE = re.compile(r'"(?:[^"\\]|\\.)*"')
RE_STRIP_SQUOTE = re.compile(r"'(?:[^'\\]|\\.)*'")
RE_STRIP_LONG_STR = re.compile(r"\[=*\[.*?\]=*\]")
RE_STRIP_COMMENT = re.compile(r"--.*$")


# ---------------------------------------------------------------------------
# Internal state
# ---------------------------------------------------------------------------


class _State(Enum):
    NORMAL = auto()
    IN_BLOCK_COMMENT = auto()
    IN_FUNCTION_BODY = auto()  # skipping a function body (depth = function/end balance)
    IN_ENUM_BODY = auto()  # collecting enum { ... }
    IN_SKIP_CALL = auto()  # skipping a multi-line call (SavegameUtil etc.)
    IN_SKIP_TABLE = auto()  # skipping the body of a multi-line table global value


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _strip_code(line: str) -> str:
    """Remove string literals and line comments for safe token counting."""
    line = RE_STRIP_LONG_STR.sub("", line)
    line = RE_STRIP_DQUOTE.sub("", line)
    line = RE_STRIP_SQUOTE.sub("", line)
    line = RE_STRIP_COMMENT.sub("", line)
    return line


def _block_depth_delta(line: str) -> int:
    """Net change in function/if/for/while/do...end depth for one line."""
    clean = _strip_code(line)
    return len(RE_OPEN_KW.findall(clean)) - len(RE_CLOSE_KW.findall(clean))


def _paren_depth_delta(line: str) -> int:
    """Net change in parenthesis depth for one line."""
    clean = _strip_code(line)
    return clean.count("(") - clean.count(")")


def _brace_depth_delta(line: str) -> int:
    """Net change in brace depth for one line."""
    clean = _strip_code(line)
    return clean.count("{") - clean.count("}")


def _has_stub_generate(luadoc: list[str]) -> bool:
    return any(RE_STUB_GENERATE.search(ln) for ln in luadoc)


def _class_from_luadoc(luadoc: list[str]) -> str | None:
    for ln in luadoc:
        m = RE_CLASS_ANNOTATION.search(ln)
        if m:
            return m.group(1)
    return None


def _enum_from_luadoc(luadoc: list[str]) -> str | None:
    for ln in luadoc:
        m = RE_ENUM_ANNOTATION.search(ln)
        if m:
            return m.group(1)
    return None


def _class_from_signature(line: str) -> str | None:
    """Extract class name from 'function ClassName:method(...)' or '.method'."""
    m = RE_FUNC_CLASS.match(line)
    return m.group(1) if m else None


def _flush_as_class(luadoc: list[str], items: list[LuaItem]) -> None:
    """If the accumulated luadoc contains a @class annotation, emit a pure-annotation class."""
    if not luadoc:
        return
    class_name = _class_from_luadoc(luadoc)
    if class_name:
        items.append(
            LuaClass(
                luadoc=list(luadoc),
                name=class_name,
                definition_line=None,
                has_stub_generate=_has_stub_generate(luadoc),
            )
        )


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def parse_file(path: Path) -> ParsedFile:
    """Parse a Lua source file and return all stub-relevant items in source order."""
    source = path.read_text(encoding="utf-8")

    parsed = ParsedFile(source_path=path)
    items: list[LuaItem] = parsed.items

    state = _State.NORMAL
    depth = 0
    pending_luadoc: list[str] = []
    current_enum: LuaEnum | None = None

    for raw_line in source.splitlines():
        stripped = raw_line.strip()

        # ------------------------------------------------------------------ #
        # IN_BLOCK_COMMENT: scan for closing ]]                              #
        # ------------------------------------------------------------------ #
        if state == _State.IN_BLOCK_COMMENT:
            if "]]" in raw_line:
                state = _State.NORMAL
            continue

        # ------------------------------------------------------------------ #
        # IN_FUNCTION_BODY: skip lines, track depth                          #
        # ------------------------------------------------------------------ #
        if state == _State.IN_FUNCTION_BODY:
            depth += _block_depth_delta(raw_line)
            if depth <= 0:
                state = _State.NORMAL
            continue

        # ------------------------------------------------------------------ #
        # IN_ENUM_BODY: collect lines until closing brace                    #
        # ------------------------------------------------------------------ #
        if state == _State.IN_ENUM_BODY:
            assert current_enum is not None
            current_enum.body_lines.append(raw_line)
            depth += _brace_depth_delta(raw_line)
            if depth <= 0:
                items.append(current_enum)
                current_enum = None
                state = _State.NORMAL
            continue

        # ------------------------------------------------------------------ #
        # IN_SKIP_CALL: skip a multi-line call by tracking paren depth       #
        # ------------------------------------------------------------------ #
        if state == _State.IN_SKIP_CALL:
            depth += _paren_depth_delta(raw_line)
            if depth <= 0:
                state = _State.NORMAL
            continue

        # ------------------------------------------------------------------ #
        # IN_SKIP_TABLE: skip the body of a multi-line table global value    #
        # ------------------------------------------------------------------ #
        if state == _State.IN_SKIP_TABLE:
            depth += _brace_depth_delta(raw_line)
            if depth <= 0:
                state = _State.NORMAL
            continue

        # ------------------------------------------------------------------ #
        # NORMAL state                                                        #
        # ------------------------------------------------------------------ #

        # Block comment start: --[[
        if stripped.startswith("--[["):
            _flush_as_class(pending_luadoc, items)
            pending_luadoc = []
            # Check if it also closes on the same line
            after_open = stripped[4:]
            if "]]" not in after_open:
                state = _State.IN_BLOCK_COMMENT
            continue

        # LuaDoc annotation line: starts with ---
        if RE_LUADOC_LINE.match(raw_line):
            pending_luadoc.append(raw_line)
            continue

        # Blank line or non-LuaDoc comment: flush pending luadoc
        if not stripped or (stripped.startswith("--") and not stripped.startswith("---")):
            _flush_as_class(pending_luadoc, items)
            pending_luadoc = []
            continue

        # --- Code line: consume the accumulated luadoc block ---
        luadoc = pending_luadoc
        pending_luadoc = []

        # Lines to skip: SavegameUtil.* and InitializeClassReference(...)
        if RE_SKIP_CALL.match(raw_line):
            net = _paren_depth_delta(raw_line)
            if net > 0:
                depth = net
                state = _State.IN_SKIP_CALL
            continue

        # include(...)
        if RE_INCLUDE.match(raw_line):
            items.append(LuaInclude(line=raw_line))
            continue

        # function / local function
        m_func = RE_FUNCTION.match(raw_line)
        if m_func:
            is_local = bool(m_func.group(1))
            if not is_local:
                items.append(
                    LuaMethod(
                        luadoc=list(luadoc),
                        signature=raw_line,
                        class_name=_class_from_signature(raw_line),
                    )
                )
            # Enter function body to skip it (both local and non-local)
            delta = _block_depth_delta(raw_line)
            depth = delta if delta > 0 else 1  # minimum 1 (the function itself)
            state = _State.IN_FUNCTION_BODY
            continue

        # ClassName = Class(...)
        m_class = RE_CLASS_DEF.match(raw_line)
        if m_class:
            class_name = _class_from_luadoc(luadoc) or m_class.group(1)
            items.append(
                LuaClass(
                    luadoc=list(luadoc),
                    name=class_name,
                    definition_line=raw_line,
                    has_stub_generate=_has_stub_generate(luadoc),
                )
            )
            continue

        # EnumName = {  (only if preceding luadoc has @enum)
        enum_name = _enum_from_luadoc(luadoc)
        if enum_name:
            m_enum = RE_ENUM_BODY_START.match(raw_line)
            if m_enum:
                current_enum = LuaEnum(
                    luadoc=list(luadoc),
                    name=enum_name,
                    body_lines=[raw_line],
                    has_stub_generate=_has_stub_generate(luadoc),
                )
                delta = _brace_depth_delta(raw_line)
                if delta <= 0:
                    # Entire enum fits on one line
                    items.append(current_enum)
                    current_enum = None
                else:
                    depth = delta
                    state = _State.IN_ENUM_BODY
                continue

        # ClassName.FIELD = value  (non-function global assignment)
        m_global = RE_GLOBAL_ASSIGN.match(raw_line)
        if m_global:
            brace_delta = _brace_depth_delta(raw_line)
            if brace_delta > 0:
                # Value is a multi-line table — normalise to empty table and skip body
                normalized = raw_line.rstrip().rstrip("{").rstrip() + " {};"
                items.append(
                    LuaGlobal(
                        luadoc=list(luadoc),
                        line=normalized,
                        class_name=m_global.group(1),
                    )
                )
                depth = brace_delta
                state = _State.IN_SKIP_TABLE
            else:
                items.append(
                    LuaGlobal(
                        luadoc=list(luadoc),
                        line=raw_line,
                        class_name=m_global.group(1),
                    )
                )
            continue

        # Anything else: discard (and discard the luadoc)

    # End of file: flush any remaining luadoc
    _flush_as_class(pending_luadoc, items)

    return parsed
