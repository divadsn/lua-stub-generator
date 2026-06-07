"""CLI entry point for lua-stub-generator."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .generator import generate_stub
from .parser import parse_file


def _process_file(
    source: Path,
    base_dir: Path,
    output_dir: Path,
    all_mode: bool,
) -> bool:
    """Parse *source*, generate a stub and write it to the output tree.

    Returns ``True`` if a file was written, ``False`` if skipped (nothing to emit).
    """
    try:
        parsed = parse_file(source)
    except Exception as exc:
        print(f"Warning: failed to parse {source}: {exc}", file=sys.stderr)
        return False

    content = generate_stub(parsed, all_mode=all_mode)
    if not content:
        return False

    rel = source.relative_to(base_dir)
    dest = output_dir / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(content, encoding="utf-8")
    print(f"Generated: {dest}")
    return True


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="lua-stub-gen",
        description=(
            "Generate Lua stub files from source code for 3rd party developers. "
            "By default, only items tagged with ---@stub generate are emitted. "
            "Use --all to include every public class, enum, method and global."
        ),
    )
    parser.add_argument(
        "inputs",
        nargs="+",
        metavar="INPUT",
        help="Input .lua files or directories (directories are searched recursively).",
    )
    parser.add_argument(
        "--output",
        "-o",
        required=True,
        metavar="DIR",
        help="Output directory. The input file tree structure is preserved.",
    )
    parser.add_argument(
        "--all",
        "-a",
        action="store_true",
        dest="all_mode",
        help="Include all public items, not just those tagged with ---@stub generate.",
    )
    args = parser.parse_args()

    output_dir = Path(args.output)

    generated = 0
    skipped: list[Path] = []

    for raw_input in args.inputs:
        p = Path(raw_input)
        if not p.exists():
            print(f"Warning: {raw_input!r} does not exist — skipped.", file=sys.stderr)
            continue

        if p.is_file():
            if p.suffix.lower() != ".lua":
                print(f"Warning: {raw_input!r} is not a .lua file — skipped.", file=sys.stderr)
                continue
            ok = _process_file(p, p.parent, output_dir, args.all_mode)
            if ok:
                generated += 1
            else:
                skipped.append(p)

        elif p.is_dir():
            lua_files = sorted(p.rglob("*.lua"))
            if not lua_files:
                print(f"Warning: no .lua files found in {raw_input!r}.", file=sys.stderr)
                continue
            for lua_file in lua_files:
                ok = _process_file(lua_file, p, output_dir, args.all_mode)
                if ok:
                    generated += 1
                else:
                    skipped.append(lua_file)

        else:
            print(f"Warning: {raw_input!r} is neither a file nor a directory — skipped.", file=sys.stderr)

    print(f"\nDone: {generated} file(s) generated, {len(skipped)} skipped (no stub content).")
    if skipped:
        for path in skipped:
            print(f"  Skipped: {path}")
