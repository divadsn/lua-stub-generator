"""Data models for parsed Lua source elements."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class LuaInclude:
    """Represents an include(...) statement."""

    line: str


@dataclass
class LuaClass:
    """Represents a class definition (annotation block + optional assignment)."""

    luadoc: list[str]
    name: str
    definition_line: str | None  # "ClassName = Class(...)" — None for pure-annotation classes
    has_stub_generate: bool


@dataclass
class LuaEnum:
    """Represents an @enum block with its value table."""

    luadoc: list[str]
    name: str
    body_lines: list[str]  # lines of the { ... } body, including braces
    has_stub_generate: bool


@dataclass
class LuaMethod:
    """Represents a method or function definition (body stripped)."""

    luadoc: list[str]
    signature: str  # full "function Cls:method(args)" line (no body, no end)
    class_name: str | None  # class extracted from signature (e.g. "Cls" from "Cls:method")


@dataclass
class LuaGlobal:
    """Represents a global constant/field assignment (non-function)."""

    luadoc: list[str]
    line: str
    class_name: str  # the ClassName part of "ClassName.FIELD = value"


# Union type for all items emitted in source order
LuaItem = LuaInclude | LuaClass | LuaEnum | LuaMethod | LuaGlobal


@dataclass
class ParsedFile:
    """All extracted items from a single Lua source file, in source order."""

    source_path: Path
    items: list[LuaItem] = field(default_factory=list)
