#!/usr/bin/env python3
from __future__ import annotations

import json
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
LORE_EXPORT_DIR = BASE_DIR / "lore" / "exported_lore"
MANUSCRIPT_EXPORT_DIR = BASE_DIR / "manuscript" / "exported_manuscript"

LORE_TARGET_MAP = {
    "characters": BASE_DIR / "lore" / "characters",
    "locations": BASE_DIR / "lore" / "worldbuilding" / "locations",
    "lore": BASE_DIR / "lore" / "worldbuilding" / "encyclopedia",
    "objects": BASE_DIR / "lore" / "worldbuilding" / "objects",
    "subplots": BASE_DIR / "lore" / "worldbuilding" / "subplots",
    "other": BASE_DIR / "lore" / "worldbuilding" / "other",
}
MAGIC_SYSTEM_DIR = BASE_DIR / "lore" / "magic_system"
CHAPTERS_DIR = BASE_DIR / "manuscript" / "chapters"


def strip_frontmatter(text: str) -> str:
    pattern = re.compile(r"(?s)^---\s*\n.*?\n---\s*\n?")
    return pattern.sub("", text, count=1).strip()


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content.strip() + "\n", encoding="utf-8")


def is_magic_related(name: str, tags: list[str], body: str) -> bool:
    haystack = " ".join([name, " ".join(tags), body]).lower()
    keywords = [
        "magic",
        "rune",
        "arcane",
        "mana",
        "sorcery",
        "wizard",
        "mage",
        "warden",
        "power",
    ]
    return any(keyword in haystack for keyword in keywords)


def render_entry_markdown(
    source_category: str,
    source_dirname: str,
    metadata: dict,
    body_text: str,
    notes_text: str | None,
) -> str:
    attributes = metadata.get("attributes", {})
    name = attributes.get("name", source_dirname)
    entry_id = metadata.get("id", "")
    aliases = attributes.get("aliases") or []
    tags = attributes.get("tags") or []
    source_type = attributes.get("type", source_category)

    lines: list[str] = []
    lines.append(f"# {name}")
    lines.append("")
    lines.append(f"- ID: {entry_id}")
    lines.append(f"- Type: {source_type}")
    lines.append(f"- Source Category: {source_category}")
    lines.append(f"- Source Export Folder: {source_dirname}")
    if aliases:
        lines.append(f"- Aliases: {', '.join(aliases)}")
    if tags:
        lines.append(f"- Tags: {', '.join(tags)}")
    lines.append("")
    lines.append("## Entry")
    lines.append(body_text or "(No entry text.)")
    if notes_text:
        lines.append("")
        lines.append("## Notes")
        lines.append(notes_text)
    return "\n".join(lines)


def populate_lore() -> tuple[int, int]:
    written = 0
    magic_written = 0

    for source_category, target_dir in LORE_TARGET_MAP.items():
        source_root = LORE_EXPORT_DIR / source_category
        if not source_root.exists():
            continue

        target_dir.mkdir(parents=True, exist_ok=True)

        for entry_dir in sorted(source_root.iterdir()):
            if not entry_dir.is_dir():
                continue
            metadata_path = entry_dir / "metadata.json"
            entry_path = entry_dir / "entry.md"
            notes_path = entry_dir / "notes.md"
            if not metadata_path.exists() or not entry_path.exists():
                continue

            metadata = read_json(metadata_path)
            raw_entry = entry_path.read_text(encoding="utf-8")
            body_text = strip_frontmatter(raw_entry)
            notes_text = notes_path.read_text(encoding="utf-8").strip() if notes_path.exists() else None

            output_md = render_entry_markdown(
                source_category=source_category,
                source_dirname=entry_dir.name,
                metadata=metadata,
                body_text=body_text,
                notes_text=notes_text,
            )

            output_path = target_dir / f"{entry_dir.name}.md"
            write_text(output_path, output_md)
            written += 1

            attrs = metadata.get("attributes", {})
            name = attrs.get("name", entry_dir.name)
            tags = attrs.get("tags") or []
            if source_category == "lore" and is_magic_related(name, tags, body_text):
                magic_path = MAGIC_SYSTEM_DIR / f"{entry_dir.name}.md"
                write_text(magic_path, output_md)
                magic_written += 1

    return written, magic_written


def extract_docx_paragraphs(docx_path: Path) -> list[str]:
    with zipfile.ZipFile(docx_path) as archive:
        xml_bytes = archive.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}

    lines: list[str] = []
    for para in root.findall(".//w:p", ns):
        text = "".join(node.text or "" for node in para.findall(".//w:t", ns)).strip()
        if text:
            lines.append(text)
    return lines


def populate_manuscript_chapters() -> tuple[int, str | None]:
    if not MANUSCRIPT_EXPORT_DIR.exists():
        return 0, None

    docx_files = sorted(MANUSCRIPT_EXPORT_DIR.glob("*.docx"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not docx_files:
        return 0, None

    source_docx = docx_files[0]
    lines = extract_docx_paragraphs(source_docx)
    if not lines:
        return 0, source_docx.name

    chapter_pattern = re.compile(r"^chapter\s+(\d+)\b", re.IGNORECASE)
    chapter_markers: list[tuple[int, int]] = []
    for idx, line in enumerate(lines):
        match = chapter_pattern.match(line)
        if match:
            chapter_markers.append((idx, int(match.group(1))))

    CHAPTERS_DIR.mkdir(parents=True, exist_ok=True)

    # Replace prior generated chapter files to avoid stale chapter set drift.
    for old_file in CHAPTERS_DIR.glob("chapter_*.md"):
        old_file.unlink(missing_ok=True)

    written = 0
    if not chapter_markers:
        out = CHAPTERS_DIR / "chapter_0_full_export.md"
        content = "# Exported Manuscript\n\n" + "\n\n".join(lines)
        write_text(out, content)
        return 1, source_docx.name

    first_idx = chapter_markers[0][0]
    if first_idx > 0:
        prologue_lines = lines[:first_idx]
        if prologue_lines:
            heading = prologue_lines[0]
            body = prologue_lines[1:]
            content = f"# {heading}\n\n" + ("\n\n".join(body).strip() if body else "")
            write_text(CHAPTERS_DIR / "chapter_0_prologue.md", content)
            written += 1

    for marker_index, (start_idx, chapter_number) in enumerate(chapter_markers):
        end_idx = chapter_markers[marker_index + 1][0] if marker_index + 1 < len(chapter_markers) else len(lines)
        section = lines[start_idx:end_idx]
        if not section:
            continue
        heading = section[0]
        body = section[1:]
        content = f"# {heading}\n\n" + ("\n\n".join(body).strip() if body else "")
        write_text(CHAPTERS_DIR / f"chapter_{chapter_number}.md", content)
        written += 1

    return written, source_docx.name


def main() -> int:
    lore_count, magic_count = populate_lore()
    chapter_count, source_docx_name = populate_manuscript_chapters()

    print("Populate complete.")
    print(f"- Lore entries written: {lore_count}")
    print(f"- Magic-system mirror entries written: {magic_count}")
    print(f"- Chapter files written: {chapter_count}")
    print(f"- Manuscript source: {source_docx_name or '[none]'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

