#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    from dotenv import load_dotenv
except ImportError:  # Optional convenience dependency.
    load_dotenv = None


def detect_base_dir() -> Path:
    override = os.getenv("WRITING_CRITIC_BASE_DIR")
    if override:
        candidate = Path(override).expanduser()
        if not candidate.is_absolute():
            candidate = Path.cwd() / candidate
        return candidate.resolve()

    if getattr(sys, "frozen", False):
        cwd = Path.cwd().resolve()
        if (cwd / "critique_schema.json").exists() and (cwd / "chapter_summary_schema.json").exists():
            return cwd
        return Path(sys.executable).resolve().parent

    return Path(__file__).resolve().parent


BASE_DIR = detect_base_dir()
LORE_DIR = BASE_DIR / "lore"
MANUSCRIPT_DIR = BASE_DIR / "manuscript"
CHAPTERS_DIR = MANUSCRIPT_DIR / "chapters"
SUMMARIES_DIR = MANUSCRIPT_DIR / "summaries"
REPORTS_DIR = BASE_DIR / "reports"
TEMP_DIR = BASE_DIR / ".tmp"
SCHEMA_PATH = BASE_DIR / "critique_schema.json"
SUMMARY_SCHEMA_PATH = BASE_DIR / "chapter_summary_schema.json"
DEFAULT_MODEL = "gpt-4o-mini"
MAX_LORE_CHARS = 60_000
MAX_NEIGHBOR_CHARS = 14_000
MAX_TARGET_CHAPTER_CHARS = 24_000
MAX_SUMMARY_SOURCE_CHARS = 16_000
MAX_ALL_SUMMARIES_CHARS = 36_000
CODEX_CALL_TIMEOUT_SEC = 600
_CODEX_RUNTIME: tuple[str, dict[str, str]] | None = None
LOGGER = logging.getLogger("writing_critic")


@dataclass
class CritiqueConfig:
    provider: str
    model: str | None
    temperature: float
    max_context_chapters: int
    refresh_summaries: bool
    codex_timeout_sec: int


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Critique a manuscript chapter against your lore using Codex or OpenAI."
    )
    parser.add_argument(
        "chapter",
        help="Chapter filename or path (e.g. chapter_12.md or manuscript/chapter_12.md).",
    )
    parser.add_argument(
        "--provider",
        choices=["codex", "openai"],
        default="codex",
        help="Critique provider. Default: codex",
    )
    parser.add_argument(
        "--model",
        default=None,
        help=(
            "Model name override. For --provider codex, passed to `codex exec -m`. "
            f"For --provider openai, defaults to OPENAI_MODEL or {DEFAULT_MODEL}."
        ),
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=0.3,
        help="Sampling temperature for critique generation.",
    )
    parser.add_argument(
        "--max-context-chapters",
        type=int,
        default=2,
        help="Number of neighboring chapters on each side to include as context.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Load everything and print what would be sent, without calling the API.",
    )
    parser.add_argument(
        "--refresh-summaries",
        action="store_true",
        help="Regenerate cached chapter summaries for distant chapters.",
    )
    parser.add_argument(
        "--manuscript-root",
        default=str(MANUSCRIPT_DIR),
        help="Manuscript root directory (contains chapters/, summaries/, notes/).",
    )
    parser.add_argument(
        "--lore-root",
        default=str(LORE_DIR),
        help="Lore root directory.",
    )
    parser.add_argument(
        "--reports-root",
        default=str(REPORTS_DIR),
        help="Reports output directory.",
    )
    parser.add_argument(
        "--codex-timeout-sec",
        type=int,
        default=int(os.getenv("CODEX_TIMEOUT_SEC", str(CODEX_CALL_TIMEOUT_SEC))),
        help="Timeout in seconds for each Codex exec call.",
    )
    return parser.parse_args()


def resolve_runtime_path(path_value: str, default: Path) -> Path:
    candidate = Path(path_value).expanduser() if path_value else default
    if not candidate.is_absolute():
        candidate = BASE_DIR / candidate
    return candidate.resolve()


def configure_runtime_paths(*, lore_root: str, manuscript_root: str, reports_root: str) -> None:
    global LORE_DIR, MANUSCRIPT_DIR, CHAPTERS_DIR, SUMMARIES_DIR, REPORTS_DIR
    LORE_DIR = resolve_runtime_path(lore_root, BASE_DIR / "lore")
    MANUSCRIPT_DIR = resolve_runtime_path(manuscript_root, BASE_DIR / "manuscript")
    CHAPTERS_DIR = MANUSCRIPT_DIR / "chapters"
    SUMMARIES_DIR = MANUSCRIPT_DIR / "summaries"
    REPORTS_DIR = resolve_runtime_path(reports_root, BASE_DIR / "reports")


def configure_logging() -> Path:
    log_dir = REPORTS_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"critique_run_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"

    LOGGER.handlers.clear()
    LOGGER.setLevel(logging.INFO)
    LOGGER.propagate = False

    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    LOGGER.addHandler(file_handler)
    LOGGER.info("Logging initialized.")
    return log_path


def run_subprocess(
    command: list[str],
    *,
    env: dict[str, str] | None = None,
    timeout_sec: int = CODEX_CALL_TIMEOUT_SEC,
    input_text: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        cwd=str(BASE_DIR),
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        input=input_text,
        env=env,
        check=False,
        timeout=timeout_sec,
    )


def trim_text_for_log(text: str, limit: int = 3000) -> str:
    value = (text or "").strip()
    if len(value) <= limit:
        return value
    head = value[:1800]
    tail = value[-900:]
    removed = len(value) - len(head) - len(tail)
    return f"{head}\n...[TRUNCATED {removed} CHARS]...\n{tail}"


def summarize_subprocess_output(result: subprocess.CompletedProcess[str]) -> str:
    stdout = trim_text_for_log(result.stdout or "")
    stderr = trim_text_for_log(result.stderr or "")
    if stdout and stderr:
        return f"STDERR:\n{stderr}\n\nSTDOUT:\n{stdout}"
    return stderr or stdout


def cleanup_empty_temp_files() -> None:
    if not TEMP_DIR.exists():
        return
    for stale in TEMP_DIR.glob("codex_last_message_*.json"):
        try:
            if stale.stat().st_size == 0:
                stale.unlink(missing_ok=True)
        except OSError:
            continue


def path_for_display(path: Path, *, base: Path = BASE_DIR) -> str:
    try:
        return path.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return str(path.resolve())


def resolve_chapter_path(chapter_input: str) -> Path:
    candidate = Path(chapter_input)
    options = []

    if candidate.is_absolute():
        options.append(candidate)
    else:
        options.extend(
            [
                BASE_DIR / candidate,
                MANUSCRIPT_DIR / candidate,
                CHAPTERS_DIR / candidate,
            ]
        )

    for path in options:
        if path.exists() and path.is_file():
            return path.resolve()

    # Convenience: allow short names like `chapter_12.md` for nested chapter folders.
    # Also supports legacy paths whose filename still exists under manuscript/chapters.
    if candidate.name:
        for chapter_path in get_chapter_files():
            if chapter_path.name.lower() == candidate.name.lower():
                return chapter_path.resolve()

    available = ", ".join(p.relative_to(MANUSCRIPT_DIR).as_posix() for p in get_chapter_files())
    raise FileNotFoundError(
        f"Could not find chapter '{chapter_input}'. Available manuscript files: {available or '[none]'}"
    )


def read_markdown(path: Path, max_chars: int | None = None) -> str:
    text = path.read_text(encoding="utf-8")
    if max_chars is not None and len(text) > max_chars:
        return text[:max_chars] + "\n\n[TRUNCATED]"
    return text


def load_lore_context(max_chars: int = MAX_LORE_CHARS) -> str:
    if not LORE_DIR.exists():
        return "[No lore folder found.]"

    lore_files = get_lore_markdown_files()
    if not lore_files:
        return "[No lore markdown files found.]"

    sections: list[str] = []
    used = 0

    for md_file in lore_files:
        rel = path_for_display(md_file)
        content = read_markdown(md_file)
        section = f"### {rel}\n{content}\n"
        if used + len(section) > max_chars:
            remaining = max_chars - used
            if remaining > 120:
                sections.append(section[:remaining] + "\n[TRUNCATED]")
            break
        sections.append(section)
        used += len(section)

    return "\n".join(sections)


def chapter_sort_key(path: Path) -> tuple[int, int | str]:
    match = re.search(r"(\d+)", path.stem.lower())
    if match:
        return (0, int(match.group(1)))
    return (1, path.stem.lower())


def get_lore_markdown_files() -> list[Path]:
    all_files = sorted(LORE_DIR.rglob("*.md"))
    if not all_files:
        return []

    curated = [
        file_path
        for file_path in all_files
        if "exported_lore" not in {part.lower() for part in file_path.parts}
    ]
    # Prefer populated folders over raw exports to avoid duplicate/redundant context.
    return curated if curated else all_files


def get_chapter_files() -> list[Path]:
    chapter_files: list[Path] = []

    if CHAPTERS_DIR.exists():
        chapter_files.extend(CHAPTERS_DIR.rglob("*.md"))

    # Backward compatibility for earlier flat layout.
    chapter_files.extend(MANUSCRIPT_DIR.glob("*.md"))

    seen: set[Path] = set()
    deduped: list[Path] = []
    for file_path in chapter_files:
        resolved = file_path.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        deduped.append(file_path)

    return sorted(deduped, key=chapter_sort_key)


def find_neighbor_chapters(target_path: Path, max_context_chapters: int) -> list[Path]:
    files = get_chapter_files()
    target_resolved = target_path.resolve()
    try:
        idx = [p.resolve() for p in files].index(target_resolved)
    except ValueError:
        return []

    neighbors: list[Path] = []
    for offset in range(1, max_context_chapters + 1):
        left = idx - offset
        right = idx + offset
        if left >= 0:
            neighbors.append(files[left])
        if right < len(files):
            neighbors.append(files[right])

    return neighbors


def find_distant_chapters(target_path: Path, max_context_chapters: int) -> list[Path]:
    target_resolved = target_path.resolve()
    neighbors = {path.resolve() for path in find_neighbor_chapters(target_path, max_context_chapters)}
    distant: list[Path] = []
    for chapter in get_chapter_files():
        resolved = chapter.resolve()
        if resolved == target_resolved:
            continue
        if resolved in neighbors:
            continue
        distant.append(chapter)
    return distant


def load_manuscript_context(target_path: Path, max_context_chapters: int) -> str:
    neighbors = find_neighbor_chapters(target_path, max_context_chapters=max_context_chapters)
    if not neighbors:
        return "[No neighboring chapters found.]"

    chunks = []
    for chapter in neighbors:
        rel = path_for_display(chapter)
        content = read_markdown(chapter, max_chars=MAX_NEIGHBOR_CHARS)
        chunks.append(f"### Context: {rel}\n{content}")

    return "\n\n".join(chunks)


def build_system_prompt() -> str:
    return (
        "You are a rigorous developmental editor and continuity critic for long-form fantasy fiction. "
        "You identify pacing issues, character inconsistency, lore conflicts, style weaknesses, and unclear prose. "
        "Be specific and evidence-driven. Return valid JSON only."
    )


def build_user_prompt(
    chapter_name: str, chapter_text: str, lore_text: str, context_text: str, distant_summaries_text: str
) -> str:
    schema = {
        "overall_assessment": "string",
        "overall_score_10": "integer (1-10)",
        "strengths": [
            {"title": "string", "evidence": "string", "impact": "string"},
        ],
        "issues": [
            {
                "severity": "high|medium|low",
                "category": "plot|character|worldbuilding|magic_system|style|pacing|continuity",
                "description": "string",
                "evidence": "string",
                "suggested_fix": "string",
            }
        ],
        "continuity_checks": [
            {
                "item": "string",
                "status": "pass|warning|fail|unknown",
                "notes": "string",
            }
        ],
        "line_level_suggestions": [
            {"original_excerpt": "string", "suggested_revision": "string", "reason": "string"},
        ],
        "revision_plan": ["string"],
    }

    return (
        f"Critique chapter: {chapter_name}\n\n"
        "Task requirements:\n"
        "- Use lore and context to evaluate consistency.\n"
        "- Focus on practical revision guidance.\n"
        "- Be concrete; reference exact lines/excerpts when possible.\n"
        "- Prioritize high-impact fixes.\n"
        "- Return JSON only in the required shape.\n\n"
        f"Required JSON shape:\n{json.dumps(schema, indent=2)}\n\n"
        "=== LORE FILES ===\n"
        f"{lore_text}\n\n"
        "=== MANUSCRIPT CONTEXT ===\n"
        f"{context_text}\n\n"
        "=== DISTANT CHAPTER SUMMARIES ===\n"
        f"{distant_summaries_text}\n\n"
        "=== TARGET CHAPTER ===\n"
        f"{chapter_text}\n"
    )


def resolve_provider_model(provider: str, model_arg: str | None) -> str | None:
    if provider == "openai":
        return model_arg or os.getenv("OPENAI_MODEL", DEFAULT_MODEL)
    return model_arg


def find_codex_command() -> str:
    command = shutil.which("codex")
    if command:
        return command

    windows_candidates = [
        Path.home() / "miniconda3" / "Scripts" / "codex.exe",
        Path.home() / "AppData" / "Local" / "Programs" / "codex" / "codex.exe",
    ]
    for candidate in windows_candidates:
        if candidate.exists():
            return str(candidate)

    # Fallback for VS Code ChatGPT extension bundled Codex CLI.
    vscode_ext_root = Path.home() / ".vscode" / "extensions"
    if vscode_ext_root.exists():
        bundled = sorted(
            vscode_ext_root.glob("openai.chatgpt-*/bin/windows-*/codex.exe"),
            key=lambda p: p.parent.parent.parent.name,
            reverse=True,
        )
        for candidate in bundled:
            if candidate.exists():
                return str(candidate)

    raise RuntimeError(
        "Codex CLI was not found on PATH.\n"
        "Install or expose Codex CLI, then run `codex login` and choose `Sign in with ChatGPT`."
    )


def resolve_codex_home() -> str | None:
    explicit = os.getenv("CODEX_HOME")
    if explicit:
        return explicit

    candidates: list[Path] = []
    userprofile = os.getenv("USERPROFILE")
    if userprofile:
        candidates.append(Path(userprofile) / ".codex")
    home_candidate = Path.home() / ".codex"
    if not candidates or home_candidate != candidates[-1]:
        candidates.append(home_candidate)

    for candidate in candidates:
        if (candidate / "auth.json").exists():
            return str(candidate)
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return None


def build_codex_env() -> dict[str, str]:
    env = os.environ.copy()
    codex_home = resolve_codex_home()
    if codex_home:
        env["CODEX_HOME"] = codex_home
    return env


def assert_codex_logged_in(codex_command: str, codex_env: dict[str, str]) -> None:
    status = run_subprocess([codex_command, "login", "status"], env=codex_env, timeout_sec=45)
    combined = f"{status.stdout}\n{status.stderr}".lower()
    looks_logged_in = "logged in" in combined and "not logged in" not in combined
    if status.returncode == 0 and looks_logged_in:
        LOGGER.info("Codex login status confirmed.")
        return

    LOGGER.error("Codex login check failed. returncode=%s output=%s", status.returncode, combined.strip())
    raise RuntimeError(
        "Codex is not logged in.\n"
        "Run `codex login`, then choose `Sign in with ChatGPT`, and retry.\n"
        "If VS Code shows you logged in but CLI does not, set `CODEX_HOME` to your profile `.codex` folder."
    )


def get_codex_runtime() -> tuple[str, dict[str, str]]:
    global _CODEX_RUNTIME
    if _CODEX_RUNTIME is not None:
        return _CODEX_RUNTIME

    codex_command = find_codex_command()
    codex_env = build_codex_env()
    assert_codex_logged_in(codex_command, codex_env)
    _CODEX_RUNTIME = (codex_command, codex_env)
    return _CODEX_RUNTIME


def build_codex_exec_prompt(system_prompt: str, user_prompt: str) -> str:
    return (
        "SYSTEM INSTRUCTIONS\n"
        f"{system_prompt}\n\n"
        "USER REQUEST\n"
        f"{user_prompt}\n\n"
        "Return only JSON that satisfies the provided output schema."
    )


def parse_json_object(raw: str, error_prefix: str) -> dict[str, Any]:
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
        raise RuntimeError(f"{error_prefix} top-level response was not a JSON object.")
    except json.JSONDecodeError:
        start = raw.find("{")
        end = raw.rfind("}")
        if start != -1 and end != -1 and end > start:
            data = json.loads(raw[start : end + 1])
            if isinstance(data, dict):
                return data
            raise RuntimeError(f"{error_prefix} top-level response was not a JSON object.")
        raise RuntimeError(f"{error_prefix} response was not valid JSON.")


def run_codex_exec_json(
    prompt: str, schema_path: Path, model: str | None, timeout_sec: int = CODEX_CALL_TIMEOUT_SEC
) -> dict[str, Any]:
    if not schema_path.exists():
        raise RuntimeError(f"Missing schema file at {schema_path}.")

    codex_command, codex_env = get_codex_runtime()
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    output_path = TEMP_DIR / f"codex_last_message_{os.getpid()}_{int(datetime.now().timestamp() * 1000)}.json"
    command = [
        codex_command,
        "exec",
        "--skip-git-repo-check",
        "--output-schema",
        str(schema_path),
        "--output-last-message",
        str(output_path),
    ]
    if model:
        command.extend(["-m", model])
    command.append("-")

    LOGGER.info("Starting codex exec call. schema=%s model=%s", schema_path.name, model or "codex-default")
    try:
        result = run_subprocess(
            command,
            env=codex_env,
            timeout_sec=timeout_sec,
            input_text=prompt,
        )
    except subprocess.TimeoutExpired:
        LOGGER.error("Codex exec timed out after %ss for schema=%s", timeout_sec, schema_path.name)
        raise RuntimeError(
            f"Codex call timed out after {timeout_sec}s. "
            "Try rerunning, reducing context, or regenerating summaries separately."
        )

    if result.returncode != 0:
        detail = summarize_subprocess_output(result)
        LOGGER.error("Codex exec failed. returncode=%s detail=%s", result.returncode, detail)
        try:
            output_path.unlink(missing_ok=True)
        except OSError:
            pass
        cleanup_empty_temp_files()
        lowered = detail.lower()
        if "no last agent message" in lowered or "stream disconnected before completion" in lowered:
            raise RuntimeError(
                "Codex did not return a model message before the connection closed.\n"
                "This is usually a network/session interruption. Retry the command; "
                "if it persists, run `codex login status` and verify internet/firewall access."
            )
        raise RuntimeError(
            "Codex run failed.\n"
            f"{detail}\n\n"
            "If needed, run `codex login` and choose `Sign in with ChatGPT`."
        )

    if not output_path.exists():
        LOGGER.error("Codex exec succeeded but output file was missing: %s", output_path)
        raise RuntimeError("Codex did not write the expected output-last-message file.")
    raw = output_path.read_text(encoding="utf-8").strip()
    try:
        output_path.unlink(missing_ok=True)
    except OSError:
        pass

    if not raw:
        LOGGER.error("Codex exec produced an empty last message for schema=%s", schema_path.name)
        raise RuntimeError("Codex returned an empty last message.")
    LOGGER.info("Codex exec completed successfully for schema=%s", schema_path.name)
    return parse_json_object(raw, "Codex")


def call_openai_for_critique(config: CritiqueConfig, system_prompt: str, user_prompt: str) -> dict[str, Any]:
    try:
        from openai import OpenAI
    except ImportError as exc:
        raise RuntimeError("Missing dependency: openai. Run `pip install -r requirements.txt`.") from exc

    if not config.model:
        raise RuntimeError("No OpenAI model resolved. Pass --model or set OPENAI_MODEL.")

    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is not set. Add it to your environment or a .env file.")

    client = OpenAI(api_key=api_key)
    response = client.chat.completions.create(
        model=config.model,
        temperature=config.temperature,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    )
    content = response.choices[0].message.content
    if not content:
        raise RuntimeError("Model returned an empty response.")

    return parse_json_object(content, "OpenAI")


def call_codex_for_critique(config: CritiqueConfig, system_prompt: str, user_prompt: str) -> dict[str, Any]:
    prompt = build_codex_exec_prompt(system_prompt, user_prompt)
    return run_codex_exec_json(
        prompt=prompt,
        schema_path=SCHEMA_PATH,
        model=config.model,
        timeout_sec=config.codex_timeout_sec,
    )


def build_summary_system_prompt() -> str:
    return (
        "You summarize novel chapters for continuity recall. "
        "Be concrete, concise, and spoiler-accurate."
    )


def build_summary_user_prompt(chapter_rel: str, chapter_text: str) -> str:
    return (
        f"Summarize chapter `{chapter_rel}` for continuity context.\n"
        "Return JSON only with fields:\n"
        "- summary: string (3-6 sentences)\n"
        "- key_events: array of short strings\n"
        "- character_updates: array of short strings\n"
        "- continuity_flags: array of short strings (can be empty)\n\n"
        "Chapter text:\n"
        f"{chapter_text}\n"
    )


def call_openai_for_summary(config: CritiqueConfig, chapter_rel: str, chapter_text: str) -> dict[str, Any]:
    try:
        from openai import OpenAI
    except ImportError as exc:
        raise RuntimeError("Missing dependency: openai. Run `pip install -r requirements.txt`.") from exc

    if not config.model:
        raise RuntimeError("No OpenAI model resolved. Pass --model or set OPENAI_MODEL.")

    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is not set. Add it to your environment or a .env file.")

    client = OpenAI(api_key=api_key)
    response = client.chat.completions.create(
        model=config.model,
        temperature=min(config.temperature, 0.4),
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": build_summary_system_prompt()},
            {"role": "user", "content": build_summary_user_prompt(chapter_rel, chapter_text)},
        ],
    )
    content = response.choices[0].message.content
    if not content:
        raise RuntimeError("Model returned an empty summary response.")
    return parse_json_object(content, "OpenAI summary")


def call_provider_for_summary(config: CritiqueConfig, chapter_rel: str, chapter_text: str) -> dict[str, Any]:
    if config.provider == "openai":
        return call_openai_for_summary(config, chapter_rel, chapter_text)

    prompt = build_codex_exec_prompt(
        build_summary_system_prompt(),
        build_summary_user_prompt(chapter_rel=chapter_rel, chapter_text=chapter_text),
    )
    return run_codex_exec_json(
        prompt=prompt,
        schema_path=SUMMARY_SCHEMA_PATH,
        model=config.model,
        timeout_sec=config.codex_timeout_sec,
    )


def summary_cache_path(chapter_path: Path) -> Path:
    return SUMMARIES_DIR / f"{chapter_path.stem}_summary.md"


def format_summary_markdown(chapter_rel: str, summary_data: dict[str, Any]) -> str:
    summary = str(summary_data.get("summary", "")).strip()
    key_events = normalize_list(summary_data.get("key_events"))
    character_updates = normalize_list(summary_data.get("character_updates"))
    continuity_flags = normalize_list(summary_data.get("continuity_flags"))

    lines: list[str] = []
    lines.append(f"# Summary: {chapter_rel}")
    lines.append("")
    lines.append(f"- Generated: {datetime.now().isoformat(timespec='seconds')}")
    lines.append("")
    lines.append("## Summary")
    lines.append(summary or "No summary generated.")
    lines.append("")
    lines.append("## Key Events")
    if key_events:
        lines.extend(f"- {item}" for item in key_events)
    else:
        lines.append("- None")
    lines.append("")
    lines.append("## Character Updates")
    if character_updates:
        lines.extend(f"- {item}" for item in character_updates)
    else:
        lines.append("- None")
    lines.append("")
    lines.append("## Continuity Flags")
    if continuity_flags:
        lines.extend(f"- {item}" for item in continuity_flags)
    else:
        lines.append("- None")
    lines.append("")
    return "\n".join(lines)


def build_fallback_summary_markdown(chapter_path: Path) -> str:
    chapter_rel = path_for_display(chapter_path)
    text = read_markdown(chapter_path, max_chars=MAX_SUMMARY_SOURCE_CHARS)
    paragraphs = [line.strip() for line in text.splitlines() if line.strip()]
    opening = paragraphs[1:4]
    closing = paragraphs[-3:] if len(paragraphs) > 6 else []
    summary_lines = [" ".join(opening).strip()] if opening else []
    if closing:
        summary_lines.append(" ".join(closing).strip())
    return format_summary_markdown(
        chapter_rel=chapter_rel,
        summary_data={
            "summary": "\n\n".join(summary_lines) or "Fallback summary generated from chapter excerpts.",
            "key_events": ["Fallback summary used due summary generation failure."],
            "character_updates": [],
            "continuity_flags": [],
        },
    )


def get_or_create_chapter_summary(
    chapter_path: Path, config: CritiqueConfig, generate_missing: bool = True
) -> str:
    cache_path = summary_cache_path(chapter_path)
    chapter_mtime = chapter_path.stat().st_mtime
    cache_is_valid = cache_path.exists() and cache_path.stat().st_mtime >= chapter_mtime and not config.refresh_summaries
    if cache_is_valid:
        return cache_path.read_text(encoding="utf-8")

    if not generate_missing:
        if cache_path.exists():
            return cache_path.read_text(encoding="utf-8")
        rel = path_for_display(chapter_path)
        return f"# Summary: {rel}\n\n- Summary not generated (dry-run).\n"

    chapter_rel = path_for_display(chapter_path)
    chapter_text = read_markdown(chapter_path, max_chars=MAX_SUMMARY_SOURCE_CHARS)
    try:
        summary_data = call_provider_for_summary(config, chapter_rel=chapter_rel, chapter_text=chapter_text)
        summary_markdown = format_summary_markdown(chapter_rel=chapter_rel, summary_data=summary_data)
        LOGGER.info("Generated summary for %s", chapter_rel)
    except Exception as exc:
        LOGGER.warning("Summary generation failed for %s; using fallback. error=%s", chapter_rel, exc)
        summary_markdown = build_fallback_summary_markdown(chapter_path)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(summary_markdown, encoding="utf-8")
    return summary_markdown


def load_distant_summaries_context(
    target_path: Path, config: CritiqueConfig, generate_missing: bool = True, max_chars: int = MAX_ALL_SUMMARIES_CHARS
) -> str:
    distant_chapters = find_distant_chapters(target_path, max_context_chapters=config.max_context_chapters)
    if not distant_chapters:
        return "[No distant chapter summaries needed.]"

    LOGGER.info("Preparing distant chapter summaries. count=%s generate_missing=%s", len(distant_chapters), generate_missing)
    chunks: list[str] = []
    used = 0
    for chapter in distant_chapters:
        rel = path_for_display(chapter)
        summary_text = get_or_create_chapter_summary(chapter, config=config, generate_missing=generate_missing).strip()
        section = f"### Distant Chapter Summary: {rel}\n{summary_text}\n"
        if used + len(section) > max_chars:
            remaining = max_chars - used
            if remaining > 120:
                chunks.append(section[:remaining] + "\n[TRUNCATED]")
            break
        chunks.append(section)
        used += len(section)

    return "\n\n".join(chunks) if chunks else "[No distant chapter summaries available.]"


def normalize_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    return []


def generate_markdown_report(
    chapter_name: str, model: str, report: dict[str, Any], lore_count: int, context_count: int
) -> str:
    lines: list[str] = []
    lines.append(f"# Critique Report: {chapter_name}")
    lines.append("")
    lines.append(f"- Generated: {datetime.now().isoformat(timespec='seconds')}")
    lines.append(f"- Model: {model}")
    lines.append(f"- Lore files loaded: {lore_count}")
    lines.append(f"- Context chapters loaded: {context_count}")
    lines.append(f"- Overall score (1-10): {report.get('overall_score_10', 'N/A')}")
    lines.append("")
    lines.append("## Overall Assessment")
    lines.append(str(report.get("overall_assessment", "No assessment provided.")))
    lines.append("")

    lines.append("## Strengths")
    strengths = normalize_list(report.get("strengths"))
    if not strengths:
        lines.append("- No strengths listed.")
    for item in strengths:
        if not isinstance(item, dict):
            continue
        title = item.get("title", "Untitled")
        evidence = item.get("evidence", "No evidence provided.")
        impact = item.get("impact", "No impact described.")
        lines.append(f"- **{title}**")
        lines.append(f"  - Evidence: {evidence}")
        lines.append(f"  - Impact: {impact}")
    lines.append("")

    lines.append("## Issues")
    issues = normalize_list(report.get("issues"))
    if not issues:
        lines.append("- No issues listed.")
    for item in issues:
        if not isinstance(item, dict):
            continue
        severity = str(item.get("severity", "unknown")).upper()
        category = item.get("category", "general")
        description = item.get("description", "No description provided.")
        evidence = item.get("evidence", "No evidence provided.")
        fix = item.get("suggested_fix", "No suggested fix provided.")
        lines.append(f"- **[{severity}] {category}**: {description}")
        lines.append(f"  - Evidence: {evidence}")
        lines.append(f"  - Suggested fix: {fix}")
    lines.append("")

    lines.append("## Continuity Checks")
    checks = normalize_list(report.get("continuity_checks"))
    if not checks:
        lines.append("- No continuity checks listed.")
    for item in checks:
        if not isinstance(item, dict):
            continue
        check_item = item.get("item", "Unknown item")
        status = str(item.get("status", "unknown")).upper()
        notes = item.get("notes", "")
        lines.append(f"- **{check_item}**: {status} - {notes}")
    lines.append("")

    lines.append("## Line-Level Suggestions")
    suggestions = normalize_list(report.get("line_level_suggestions"))
    if not suggestions:
        lines.append("- No line-level suggestions listed.")
    for item in suggestions:
        if not isinstance(item, dict):
            continue
        original = item.get("original_excerpt", "")
        revised = item.get("suggested_revision", "")
        reason = item.get("reason", "")
        lines.append("- Original:")
        lines.append(f"  > {original}")
        lines.append("- Suggested:")
        lines.append(f"  > {revised}")
        lines.append(f"- Reason: {reason}")
    lines.append("")

    lines.append("## Revision Plan")
    revision_plan = normalize_list(report.get("revision_plan"))
    if not revision_plan:
        lines.append("- No revision plan listed.")
    for step in revision_plan:
        lines.append(f"- {step}")
    lines.append("")

    return "\n".join(lines)


def ensure_directories() -> None:
    for path in [
        LORE_DIR / "worldbuilding",
        LORE_DIR / "worldbuilding" / "encyclopedia",
        LORE_DIR / "characters",
        LORE_DIR / "magic_system",
        MANUSCRIPT_DIR,
        CHAPTERS_DIR,
        SUMMARIES_DIR,
        MANUSCRIPT_DIR / "notes",
        REPORTS_DIR,
        TEMP_DIR,
    ]:
        path.mkdir(parents=True, exist_ok=True)


def count_lore_files() -> int:
    return len(get_lore_markdown_files()) if LORE_DIR.exists() else 0


def count_context_chapters(target_path: Path, max_context_chapters: int) -> int:
    return len(find_neighbor_chapters(target_path, max_context_chapters=max_context_chapters))


def save_reports(chapter_stem: str, report_json: dict[str, Any], report_markdown: str) -> tuple[Path, Path]:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = REPORTS_DIR / f"{chapter_stem}_critique_{timestamp}.json"
    md_path = REPORTS_DIR / f"{chapter_stem}_critique_{timestamp}.md"
    json_path.write_text(json.dumps(report_json, indent=2), encoding="utf-8")
    md_path.write_text(report_markdown, encoding="utf-8")
    return json_path, md_path


def main() -> int:
    if load_dotenv is not None:
        load_dotenv()

    args = parse_args()
    configure_runtime_paths(
        lore_root=args.lore_root,
        manuscript_root=args.manuscript_root,
        reports_root=args.reports_root,
    )
    ensure_directories()
    cleanup_empty_temp_files()
    log_path = configure_logging()
    config = CritiqueConfig(
        provider=args.provider,
        model=resolve_provider_model(args.provider, args.model),
        temperature=args.temperature,
        max_context_chapters=max(0, args.max_context_chapters),
        refresh_summaries=args.refresh_summaries,
        codex_timeout_sec=max(30, args.codex_timeout_sec),
    )

    try:
        chapter_path = resolve_chapter_path(args.chapter)
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        print(f"Log file: {log_path}", file=sys.stderr)
        return 1

    chapter_name = chapter_path.name
    chapter_text = read_markdown(chapter_path, max_chars=MAX_TARGET_CHAPTER_CHARS)
    lore_text = load_lore_context(max_chars=MAX_LORE_CHARS)
    context_text = load_manuscript_context(chapter_path, max_context_chapters=config.max_context_chapters)
    distant_summaries_text = load_distant_summaries_context(
        chapter_path, config=config, generate_missing=not args.dry_run
    )

    system_prompt = build_system_prompt()
    user_prompt = build_user_prompt(
        chapter_name, chapter_text, lore_text, context_text, distant_summaries_text
    )
    effective_model = config.model or "codex-default"

    if args.dry_run:
        print("Dry run summary:")
        print(f"- Provider: {config.provider}")
        print(f"- Chapter: {chapter_name}")
        print(f"- Model: {effective_model}")
        print(f"- Codex timeout sec: {config.codex_timeout_sec}")
        print(f"- Lore chars: {len(lore_text)}")
        print(f"- Context chars: {len(context_text)}")
        print(f"- Distant summaries chars: {len(distant_summaries_text)}")
        print(f"- Chapter chars: {len(chapter_text)}")
        print(f"- Log file: {log_path}")
        return 0

    try:
        if config.provider == "codex":
            report_json = call_codex_for_critique(config, system_prompt, user_prompt)
        else:
            report_json = call_openai_for_critique(config, system_prompt, user_prompt)
    except Exception as exc:
        print(f"Error while generating critique: {exc}", file=sys.stderr)
        print(f"Log file: {log_path}", file=sys.stderr)
        return 1

    report_md = generate_markdown_report(
        chapter_name=chapter_name,
        model=effective_model,
        report=report_json,
        lore_count=count_lore_files(),
        context_count=count_context_chapters(chapter_path, config.max_context_chapters),
    )

    json_path, md_path = save_reports(chapter_path.stem, report_json, report_md)
    print("Critique complete.")
    print(f"- JSON report: {json_path}")
    print(f"- Markdown report: {md_path}")
    print(f"- Log file: {log_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
