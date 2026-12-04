# Running from Source

## Environment Setup

- Python 3.12.
- [uv](https://docs.astral.sh/uv/) is recommended.
- A Windows development environment.

```bash
git clone https://github.com/BnanZ0/ok-nte.git
cd ok-nte
uv sync
```

## Starting the Application

```bash
# Production entry point
python main.py

# Debug entry point with more detailed logs
python main_debug.py
```

The debug entry point loads plugin sources from project folders under `plugins/`
that contain a `manifest.json`. A source plugin takes precedence over an installed
plugin with the same `file_name`; other installed plugins remain available.
Save your edits and restart `main_debug.py` to use them without packaging or
installing again. The normal `main.py` entry still uses installed plugins.
This does not hot-reload tasks that are already running.

## Tests and Static Checks

The repository uses `unittest`. When a local virtual environment is available, prefer its interpreter:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "*.py" --top-level-directory .
.\.venv\Scripts\python.exe -m py_compile src\flow.py
```

If Ruff is installed, you can run:

```powershell
ruff check .
```

## Building the Documentation Site

Documentation dependencies are separate from application dependencies. After installation, you can generate HTML that can be hosted by any static web server:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-docs.txt
.\.venv\Scripts\python.exe -m mkdocs build --strict
```

The default output directory is `site/`. To preview the site locally:

```powershell
.\.venv\Scripts\python.exe -m mkdocs serve
```
