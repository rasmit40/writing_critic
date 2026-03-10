#!/usr/bin/env python3
from __future__ import annotations

import os
import queue
import re
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText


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
DEFAULT_MANUSCRIPT_ROOT = BASE_DIR / "manuscript"
MANUSCRIPTS_ROOT = BASE_DIR / "manuscripts"
DEFAULT_LORE_ROOT = BASE_DIR / "lore"
DEFAULT_REPORTS_ROOT = BASE_DIR / "reports"
CRITIQUE_SCRIPT = BASE_DIR / "critique_chapter.py"


def chapter_sort_key(path_str: str) -> tuple[int, int | str]:
    path = Path(path_str)
    match = re.search(r"(\d+)", path.stem.lower())
    if match:
        return (0, int(match.group(1)))
    return (1, path.stem.lower())


def resolve_display_path(path: Path, base: Path) -> str:
    try:
        return path.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return str(path.resolve())


def discover_manuscript_profiles() -> dict[str, Path]:
    profiles: dict[str, Path] = {}
    if DEFAULT_MANUSCRIPT_ROOT.exists() and (DEFAULT_MANUSCRIPT_ROOT / "chapters").exists():
        profiles["main"] = DEFAULT_MANUSCRIPT_ROOT.resolve()

    if MANUSCRIPTS_ROOT.exists():
        for candidate in sorted(MANUSCRIPTS_ROOT.iterdir(), key=lambda p: p.name.lower()):
            if not candidate.is_dir():
                continue

            direct_root = candidate
            nested_root = candidate / "manuscript"
            if (direct_root / "chapters").exists():
                profiles[candidate.name] = direct_root.resolve()
            elif (nested_root / "chapters").exists():
                profiles[candidate.name] = nested_root.resolve()

    return profiles


def discover_chapters(manuscript_root: Path) -> list[str]:
    chapter_dir = manuscript_root / "chapters"
    if not chapter_dir.exists():
        return []
    chapters = [p.relative_to(manuscript_root).as_posix() for p in chapter_dir.rglob("*.md")]
    return sorted(chapters, key=chapter_sort_key)


def discover_reports(reports_root: Path) -> list[Path]:
    if not reports_root.exists():
        return []
    reports = list(reports_root.glob("*_critique_*.md"))
    return sorted(reports, key=lambda p: p.stat().st_mtime, reverse=True)


def resolve_critique_runner_command() -> list[str]:
    if getattr(sys, "frozen", False):
        bundled_exe = Path(sys.executable).resolve().parent / "critique_chapter.exe"
        if bundled_exe.exists():
            return [str(bundled_exe)]
    return [sys.executable, str(CRITIQUE_SCRIPT)]


class CritiqueGUI(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Writing Critic")
        self.geometry("1240x820")
        self.minsize(1020, 680)

        self.manuscript_var = tk.StringVar()
        self.chapter_var = tk.StringVar()
        self.provider_var = tk.StringVar(value="codex")
        self.model_var = tk.StringVar()
        self.temperature_var = tk.StringVar(value="0.3")
        self.max_context_var = tk.StringVar(value="2")
        self.codex_timeout_var = tk.StringVar(value="600")
        self.refresh_summaries_var = tk.BooleanVar(value=False)
        self.previous_report_var = tk.StringVar()

        self.status_var = tk.StringVar(value="Ready.")
        self.running = False
        self.queue: queue.Queue[tuple[str, str | int]] = queue.Queue()
        self.profile_map: dict[str, Path] = {}
        self.report_lookup: dict[str, Path] = {}
        self.last_markdown_report: Path | None = None
        self.last_json_report: Path | None = None
        self.last_log_file: Path | None = None

        self.manuscript_combo: ttk.Combobox
        self.chapter_combo: ttk.Combobox
        self.previous_report_combo: ttk.Combobox
        self.run_button: ttk.Button
        self.output_text: ScrolledText
        self.report_text: ScrolledText
        self.open_report_button: ttk.Button
        self.open_log_button: ttk.Button
        self.load_report_button: ttk.Button

        self._build_ui()
        self.refresh_manuscripts()
        self.after(120, self._poll_queue)

    def _build_ui(self) -> None:
        root = ttk.Frame(self, padding=10)
        root.pack(fill="both", expand=True)

        controls = ttk.LabelFrame(root, text="Critique Settings", padding=10)
        controls.pack(fill="x")

        ttk.Label(controls, text="Manuscript").grid(row=0, column=0, sticky="w")
        self.manuscript_combo = ttk.Combobox(controls, textvariable=self.manuscript_var, width=30, state="readonly")
        self.manuscript_combo.grid(row=0, column=1, columnspan=2, sticky="ew", padx=(6, 6))
        self.manuscript_combo.bind("<<ComboboxSelected>>", self._on_manuscript_changed)
        ttk.Button(controls, text="Refresh Manuscripts", command=self.refresh_manuscripts).grid(
            row=0, column=3, sticky="ew", padx=(0, 8)
        )

        ttk.Label(controls, text="Chapter").grid(row=0, column=4, sticky="w")
        self.chapter_combo = ttk.Combobox(controls, textvariable=self.chapter_var, width=54, state="normal")
        self.chapter_combo.grid(row=0, column=5, columnspan=3, sticky="ew", padx=(6, 6))
        ttk.Button(controls, text="Browse...", command=self._browse_chapter).grid(row=0, column=8, sticky="ew")

        ttk.Label(controls, text="Provider").grid(row=1, column=0, sticky="w", pady=(8, 0))
        provider_combo = ttk.Combobox(
            controls,
            textvariable=self.provider_var,
            values=["codex", "openai"],
            width=12,
            state="readonly",
        )
        provider_combo.grid(row=1, column=1, sticky="w", padx=(6, 12), pady=(8, 0))

        ttk.Label(controls, text="Model (optional)").grid(row=1, column=2, sticky="w", pady=(8, 0))
        ttk.Entry(controls, textvariable=self.model_var, width=24).grid(
            row=1, column=3, sticky="w", padx=(6, 12), pady=(8, 0)
        )

        ttk.Label(controls, text="Temperature").grid(row=1, column=4, sticky="w", pady=(8, 0))
        ttk.Entry(controls, textvariable=self.temperature_var, width=8).grid(
            row=1, column=5, sticky="w", padx=(6, 12), pady=(8, 0)
        )

        ttk.Label(controls, text="Max Context").grid(row=1, column=6, sticky="w", pady=(8, 0))
        ttk.Entry(controls, textvariable=self.max_context_var, width=6).grid(row=1, column=7, sticky="w", pady=(8, 0))

        ttk.Label(controls, text="Codex Timeout (sec)").grid(row=2, column=4, sticky="w", pady=(8, 0))
        ttk.Entry(controls, textvariable=self.codex_timeout_var, width=8).grid(
            row=2, column=5, sticky="w", padx=(6, 12), pady=(8, 0)
        )

        ttk.Checkbutton(
            controls,
            text="Refresh Distant Summaries",
            variable=self.refresh_summaries_var,
        ).grid(row=2, column=0, columnspan=4, sticky="w", pady=(8, 0))

        self.run_button = ttk.Button(controls, text="Run Critique", command=self.run_critique)
        self.run_button.grid(row=2, column=8, sticky="e", pady=(8, 0))

        for idx in range(9):
            controls.columnconfigure(idx, weight=1 if idx in (1, 2, 5, 7) else 0)

        output_frame = ttk.LabelFrame(root, text="Run Output", padding=8)
        output_frame.pack(fill="both", expand=False, pady=(10, 8))

        self.output_text = ScrolledText(output_frame, height=13, wrap="word")
        self.output_text.pack(fill="both", expand=True)
        self.output_text.configure(state="disabled")

        report_frame = ttk.LabelFrame(root, text="Report Viewer", padding=8)
        report_frame.pack(fill="both", expand=True)

        report_actions = ttk.Frame(report_frame)
        report_actions.pack(fill="x", pady=(0, 6))
        ttk.Label(report_actions, text="Previous Reports").pack(side="left")

        self.previous_report_combo = ttk.Combobox(
            report_actions,
            textvariable=self.previous_report_var,
            state="readonly",
            width=60,
        )
        self.previous_report_combo.pack(side="left", padx=(8, 6))
        self.previous_report_combo.bind("<<ComboboxSelected>>", self._on_previous_report_selected)

        self.load_report_button = ttk.Button(report_actions, text="Load", command=self.load_selected_report, state="disabled")
        self.load_report_button.pack(side="left")

        ttk.Button(report_actions, text="Refresh Reports", command=self.refresh_report_history).pack(side="left", padx=(6, 10))

        self.open_report_button = ttk.Button(
            report_actions,
            text="Open Last Markdown Report",
            command=self.open_last_report,
            state="disabled",
        )
        self.open_report_button.pack(side="left")

        self.open_log_button = ttk.Button(
            report_actions,
            text="Open Last Log File",
            command=self.open_last_log,
            state="disabled",
        )
        self.open_log_button.pack(side="left", padx=(8, 0))

        self.report_text = ScrolledText(report_frame, wrap="word")
        self.report_text.pack(fill="both", expand=True)
        self.report_text.configure(state="disabled")

        status = ttk.Label(root, textvariable=self.status_var, anchor="w")
        status.pack(fill="x", pady=(8, 0))

    def selected_profile_name(self) -> str:
        profile_name = self.manuscript_var.get().strip()
        return profile_name if profile_name in self.profile_map else ""

    def selected_manuscript_root(self) -> Path:
        profile_name = self.selected_profile_name()
        if profile_name:
            return self.profile_map[profile_name]
        return DEFAULT_MANUSCRIPT_ROOT

    def selected_lore_root(self) -> Path:
        profile_name = self.selected_profile_name()
        manuscript_root = self.selected_manuscript_root()
        candidates = [
            manuscript_root / "lore",
            manuscript_root.parent / "lore",
        ]
        if profile_name and profile_name != "main":
            candidates.append(BASE_DIR / "lore" / profile_name)
        candidates.append(DEFAULT_LORE_ROOT)

        for candidate in candidates:
            if candidate.exists():
                return candidate.resolve()
        return DEFAULT_LORE_ROOT.resolve()

    def selected_reports_root(self) -> Path:
        profile_name = self.selected_profile_name()
        if not profile_name or profile_name == "main":
            return DEFAULT_REPORTS_ROOT.resolve()
        return (DEFAULT_REPORTS_ROOT / profile_name).resolve()

    def _append_output(self, text: str) -> None:
        self.output_text.configure(state="normal")
        self.output_text.insert("end", text)
        self.output_text.see("end")
        self.output_text.configure(state="disabled")

    def _set_report_text(self, text: str) -> None:
        self.report_text.configure(state="normal")
        self.report_text.delete("1.0", "end")
        self.report_text.insert("1.0", text)
        self.report_text.configure(state="disabled")

    def _browse_chapter(self) -> None:
        initial_dir = self.selected_manuscript_root() / "chapters"
        if not initial_dir.exists():
            initial_dir = self.selected_manuscript_root()
        selected = filedialog.askopenfilename(
            title="Select chapter markdown file",
            initialdir=str(initial_dir),
            filetypes=[("Markdown", "*.md"), ("All files", "*.*")],
        )
        if not selected:
            return

        selected_path = Path(selected).resolve()
        if self.selected_manuscript_root().resolve() in selected_path.parents:
            rel = selected_path.relative_to(self.selected_manuscript_root()).as_posix()
            self.chapter_var.set(rel)
        else:
            self.chapter_var.set(str(selected_path))

    def refresh_manuscripts(self) -> None:
        self.profile_map = discover_manuscript_profiles()
        names = list(self.profile_map.keys())
        self.manuscript_combo["values"] = names

        current = self.manuscript_var.get().strip()
        if current not in self.profile_map:
            if "main" in self.profile_map:
                self.manuscript_var.set("main")
            elif names:
                self.manuscript_var.set(names[0])
            else:
                self.manuscript_var.set("")

        self.refresh_chapters()
        self.refresh_report_history()
        self.status_var.set(
            f"Ready. Profiles: {len(self.profile_map)} | Chapters: {len(self.chapter_combo['values'])}"
        )

    def _on_manuscript_changed(self, _event: object | None = None) -> None:
        self.refresh_chapters()
        self.refresh_report_history()
        self.status_var.set(
            f"Selected manuscript '{self.selected_profile_name() or 'none'}'. "
            f"Chapters: {len(self.chapter_combo['values'])}"
        )

    def refresh_chapters(self) -> None:
        root = self.selected_manuscript_root()
        values = discover_chapters(root)
        self.chapter_combo["values"] = values
        if self.chapter_var.get() not in values:
            self.chapter_var.set(values[0] if values else "")

    def refresh_report_history(self) -> None:
        reports_root = self.selected_reports_root()
        reports = discover_reports(reports_root)
        self.report_lookup = {path.name: path for path in reports}
        names = list(self.report_lookup.keys())
        self.previous_report_combo["values"] = names
        if names:
            if self.previous_report_var.get() not in self.report_lookup:
                self.previous_report_var.set(names[0])
            self.load_report_button.configure(state="normal")
        else:
            self.previous_report_var.set("")
            self.load_report_button.configure(state="disabled")

    def _on_previous_report_selected(self, _event: object | None = None) -> None:
        self.load_selected_report()

    def _resolve_chapter_argument(self) -> str:
        chapter_text = self.chapter_var.get().strip()
        if not chapter_text:
            raise ValueError("Please choose a chapter file.")

        chapter_path = Path(chapter_text)
        if chapter_path.is_absolute():
            if not chapter_path.exists():
                raise ValueError(f"Chapter file does not exist:\n{chapter_path}")
            return str(chapter_path)

        full = (self.selected_manuscript_root() / chapter_path).resolve()
        if not full.exists():
            raise ValueError(f"Chapter file does not exist:\n{full}")
        return str(full)

    def run_critique(self) -> None:
        if self.running:
            return

        try:
            chapter_arg = self._resolve_chapter_argument()
        except ValueError as exc:
            messagebox.showerror("Missing Chapter", str(exc))
            return

        try:
            temperature = float(self.temperature_var.get().strip())
        except ValueError:
            messagebox.showerror("Invalid Temperature", "Temperature must be a number (for example: 0.3).")
            return

        try:
            max_context = int(self.max_context_var.get().strip())
        except ValueError:
            messagebox.showerror("Invalid Max Context", "Max Context must be an integer.")
            return

        try:
            codex_timeout_sec = int(self.codex_timeout_var.get().strip())
            if codex_timeout_sec < 30:
                raise ValueError
        except ValueError:
            messagebox.showerror("Invalid Timeout", "Codex Timeout must be an integer >= 30.")
            return

        manuscript_root = self.selected_manuscript_root()
        lore_root = self.selected_lore_root()
        reports_root = self.selected_reports_root()

        command = resolve_critique_runner_command() + [
            chapter_arg,
            "--provider",
            self.provider_var.get().strip(),
            "--temperature",
            str(temperature),
            "--max-context-chapters",
            str(max_context),
            "--codex-timeout-sec",
            str(codex_timeout_sec),
            "--manuscript-root",
            str(manuscript_root),
            "--lore-root",
            str(lore_root),
            "--reports-root",
            str(reports_root),
        ]

        model = self.model_var.get().strip()
        if model:
            command.extend(["--model", model])
        if self.refresh_summaries_var.get():
            command.append("--refresh-summaries")

        env = os.environ.copy()
        codex_home = env.get("CODEX_HOME")
        default_codex_home = Path.home() / ".codex"
        if not codex_home and default_codex_home.exists():
            env["CODEX_HOME"] = str(default_codex_home)

        self.running = True
        self.run_button.configure(state="disabled")
        self.last_markdown_report = None
        self.last_json_report = None
        self.last_log_file = None
        self.open_report_button.configure(state="disabled")
        self.open_log_button.configure(state="disabled")
        self._set_report_text("")
        self.output_text.configure(state="normal")
        self.output_text.delete("1.0", "end")
        self.output_text.configure(state="disabled")

        self.status_var.set("Running critique...")
        self._append_output(f"$ {' '.join(command)}\n\n")

        thread = threading.Thread(target=self._run_subprocess, args=(command, env), daemon=True)
        thread.start()

    def _run_subprocess(self, command: list[str], env: dict[str, str]) -> None:
        try:
            process = subprocess.Popen(
                command,
                cwd=str(BASE_DIR),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
            )
        except Exception as exc:
            self.queue.put(("fatal", str(exc)))
            return

        assert process.stdout is not None
        for line in process.stdout:
            self.queue.put(("line", line))

        rc = process.wait()
        self.queue.put(("done", rc))

    def _poll_queue(self) -> None:
        while True:
            try:
                event, payload = self.queue.get_nowait()
            except queue.Empty:
                break

            if event == "line":
                line = str(payload)
                self._append_output(line)
                self._parse_output_line(line)
            elif event == "fatal":
                self.running = False
                self.run_button.configure(state="normal")
                self.status_var.set(f"Failed to start process: {payload}")
                messagebox.showerror("Process Error", str(payload))
            elif event == "done":
                self.running = False
                self.run_button.configure(state="normal")
                rc = int(payload)
                if rc == 0:
                    self.status_var.set("Critique completed successfully.")
                    if self.last_markdown_report and self.last_markdown_report.exists():
                        self._load_report_file(self.last_markdown_report)
                        self.open_report_button.configure(state="normal")
                    if self.last_log_file and self.last_log_file.exists():
                        self.open_log_button.configure(state="normal")
                    self.refresh_report_history()
                else:
                    self.status_var.set("Critique failed. See run output/log for details.")
                    if self.last_log_file and self.last_log_file.exists():
                        self.open_log_button.configure(state="normal")
            else:
                self._append_output(f"[Unknown event: {event}] {payload}\n")

        self.after(120, self._poll_queue)

    def _parse_output_line(self, line: str) -> None:
        stripped = line.strip()
        if stripped.startswith("- Markdown report:"):
            self.last_markdown_report = Path(stripped.split(":", 1)[1].strip())
        elif stripped.startswith("- JSON report:"):
            self.last_json_report = Path(stripped.split(":", 1)[1].strip())
        elif stripped.startswith("Log file:") or stripped.startswith("- Log file:"):
            self.last_log_file = Path(stripped.split(":", 1)[1].strip())

    def _load_report_file(self, path: Path) -> None:
        try:
            text = path.read_text(encoding="utf-8")
        except Exception as exc:
            messagebox.showerror("Read Error", f"Could not read report file:\n{path}\n\n{exc}")
            return
        self._set_report_text(text)

    def load_selected_report(self) -> None:
        name = self.previous_report_var.get().strip()
        path = self.report_lookup.get(name)
        if not path:
            messagebox.showinfo("Report", "No previous report selected.")
            return
        self._load_report_file(path)
        self.last_markdown_report = path
        self.open_report_button.configure(state="normal")

    def _open_path(self, path: Path | None, label: str) -> None:
        if path is None:
            messagebox.showinfo(label, f"No {label.lower()} available yet.")
            return
        if not path.exists():
            messagebox.showerror(label, f"Path does not exist:\n{path}")
            return
        try:
            os.startfile(path)  # type: ignore[attr-defined]
        except Exception as exc:
            messagebox.showerror(label, f"Could not open path:\n{path}\n\n{exc}")

    def open_last_report(self) -> None:
        self._open_path(self.last_markdown_report, "Markdown Report")

    def open_last_log(self) -> None:
        self._open_path(self.last_log_file, "Log File")


def main() -> int:
    if not getattr(sys, "frozen", False) and not CRITIQUE_SCRIPT.exists():
        print(f"Missing script: {CRITIQUE_SCRIPT}", file=sys.stderr)
        return 1
    app = CritiqueGUI()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
