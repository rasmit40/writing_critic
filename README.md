# Writing Critic

Starter Python project for AI-assisted novel chapter critique with lore-aware context.

## Project Structure

```text
writing_critic/
|-- critique_chapter.py
|-- critique_schema.json
|-- chapter_summary_schema.json
|-- requirements.txt
|-- .env.example
|-- lore/
|   |-- exported_lore/
|   `-- worldbuilding/
|-- manuscript/
|   |-- exported_manuscript/
|   |-- chapters/
|   |-- summaries/
|   `-- notes/
|-- manuscripts/
|   `-- <manuscript_name>/
|       |-- chapters/
|       |-- summaries/
|       `-- notes/
`-- reports/
    `-- <manuscript_name>/   (created automatically for non-main profiles)
```

## Canon Data Sources

- Keep your real lore data in `lore/exported_lore/`
- Keep your real manuscript exports in `manuscript/exported_manuscript/`

The script can critique any chapter markdown file path you pass in.

## Populate Working Folders From Exports

Run this once after new exports are added:

```powershell
python populate_from_exports.py
```

This will:

- Expand `lore/exported_lore/*` into organized markdown under `lore/characters`, `lore/worldbuilding/*`, and `lore/magic_system`
- Split the newest `.docx` in `manuscript/exported_manuscript/` into `manuscript/chapters/chapter_*.md`

## Setup

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

For executable builds, also install:

```powershell
pip install pyinstaller
```

### Codex Login (Primary Path)

This project now defaults to Codex CLI using your ChatGPT sign-in.

```powershell
codex login
```

In the login flow, choose **Sign in with ChatGPT**.

If CLI login state is not detected even though VS Code is logged in, set Codex home explicitly in PowerShell:

```powershell
$env:CODEX_HOME="$env:USERPROFILE\.codex"
codex login status
```

## Usage (Default: Codex Provider)

From project root:

```powershell
python critique_chapter.py chapter_12.md
```

You can also pass a path:

```powershell
python critique_chapter.py manuscript/chapters/chapter_12.md
python critique_chapter.py "manuscript/exported_manuscript/your_chapter.md"
```

Optional flags:

```powershell
python critique_chapter.py chapter_12.md --provider codex --max-context-chapters 2 --temperature 0.3
python critique_chapter.py chapter_12.md --provider codex --model gpt-5.3-codex
python critique_chapter.py chapter_12.md --provider codex --codex-timeout-sec 900
python critique_chapter.py chapter_12.md --provider codex --refresh-summaries
python critique_chapter.py chapter_12.md --dry-run
```

## GUI Usage

You can run a local desktop UI to select a chapter, run critique, and read the generated report in-app:

```powershell
python critique_gui.py
```

## Build Executable (Windows)

Build both `critique_gui.exe` and `critique_chapter.exe`:

```powershell
.\build_exe.ps1
```

If needed, pass a specific Python executable:

```powershell
.\build_exe.ps1 -PythonExe "$env:CONDA_PREFIX\python.exe"
```

Output:

- `dist/writing_critic/critique_gui.exe`
- `dist/writing_critic/critique_chapter.exe`

Notes:

- Run from your project root so the app finds `lore/`, `manuscript/`, and schemas.
- You can force a base directory with:
  - `setx WRITING_CRITIC_BASE_DIR "C:\path\to\writing_critic"`

## GitHub Privacy-Safe Push

This repo is configured so local writing data and runtime artifacts are ignored:

- `lore/**`
- `manuscript/**`
- `manuscripts/**`
- `reports/**`
- `.tmp/`
- `.env`

Only project code/docs/config should be committed by default.

Recommended pre-push check:

```powershell
git status --short
git add .
git status --short
```

If any personal files appear staged, unstage them before commit:

```powershell
git restore --staged <path>
```

GUI features:

- Manuscript profile picker (`main` + any `manuscripts/<name>/` folder with `chapters/`)
- Chapter picker (dropdown + file browse)
- Provider selection (`codex` or `openai`)
- Optional model override, temperature, and context settings
- Codex timeout control (seconds) for longer chapters
- Live run output pane
- In-app report viewer for the generated Markdown critique
- Previous reports dropdown to review older critiques
- Buttons to open the last Markdown report and run log file

### Multiple Manuscripts

To add a second manuscript profile:

```text
manuscripts/
  my_other_book/
    chapters/
    summaries/
    notes/
```

Then open the GUI and choose `my_other_book` from the Manuscript dropdown.

By default:

- `main` profile uses `manuscript/` and `reports/`
- non-main profiles use `manuscripts/<name>/` and `reports/<name>/`
- lore resolves in this order:
  - `manuscripts/<name>/lore`
  - `manuscripts/<name>/../lore` (when using nested manuscript layouts)
  - `lore/` (global fallback)

## Distant Chapter Summaries

During critique, the script now:

- Includes full text for neighbor chapters (`-2` to `+2` by default)
- Generates/uses cached summaries for all other chapters in `manuscript/summaries/`
- Adds those distant summaries to prompt context for continuity
- Writes a run log to `reports/logs/`

## Optional OpenAI API Provider

The API-key path is still available explicitly:

```powershell
Copy-Item .env.example .env
```

Set values in `.env`:

```env
OPENAI_API_KEY=your_api_key_here
OPENAI_MODEL=gpt-4o-mini
```

Run with OpenAI provider:

```powershell
python critique_chapter.py chapter_12.md --provider openai
```

## Custom Roots (CLI)

For advanced/multi-manuscript automation, you can override roots directly:

```powershell
python critique_chapter.py chapter_12.md --provider codex `
  --manuscript-root manuscripts/my_other_book `
  --lore-root lore `
  --reports-root reports/my_other_book
```

## Direct Codex Exec (Manual Alternative)

If you want to run Codex without the Python wrapper:

```powershell
codex exec --skip-git-repo-check --output-schema critique_schema.json --output-last-message reports\chapter_12_raw_critique.json "Critique manuscript/chapter_12.md using lore/**/*.md and nearby manuscript context. Return only JSON matching the schema."
```

This writes the final agent message to `reports/chapter_12_raw_critique.json`.

## Output

The Python script writes two files in `reports/`:

- Timestamped JSON (`*_critique_YYYYMMDD_HHMMSS.json`)
- Timestamped Markdown (`*_critique_YYYYMMDD_HHMMSS.md`)

Report sections:

- Overall score and assessment
- Strengths with evidence
- Prioritized issues and suggested fixes
- Continuity checks against lore
- Line-level revision suggestions
- Revision plan
