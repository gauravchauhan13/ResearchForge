# ResearchForge

ResearchForge is an MCP-based platform for machine learning engineering. It will help plan research, inspect datasets, run experiments, evaluate results, and record how decisions were made.

## Development setup

- IDE: Antigravity
- Local development: Windows (PowerShell)
- Model training: Kaggle Notebooks

## Current milestone

Create, list and open projects through Next.js and FastAPI. Each project records a research goal and the constraints to use when evaluating candidate models.

| Field | Meaning | Accepted values |
| --- | --- | --- |
| `target_device` | Hardware the model should run on, such as a Pixel 8 | Required for new projects, 1–100 characters after trimming whitespace |
| `max_latency_ms` | Maximum inference time in milliseconds | Optional positive number |
| `max_model_size_mb` | Maximum model size in megabytes | Optional positive number |

Both limits accept decimals. Leave either field blank for **No limit**. API clients can omit that field or send JSON `null`. These values record targets for future evaluation.

## SQLite migration

Start FastAPI from the repository root to use the existing `researchforge.db`. On startup, `migrate_projects()` in `apps/api/main.py` creates the projects table if needed, checks `PRAGMA table_info(projects)`, and adds only missing constraint columns with `ALTER TABLE` in one transaction. No manual migration command is needed.

Existing projects keep their IDs, names and goals. Their target device defaults to **Unspecified** and both limits default to SQL `NULL`. Later startups leave saved values intact.

`compose.yaml` describes a future PostgreSQL setup and is reserved for a later milestone; it is not used by the current SQLite setup.

## Windows PowerShell commands

Run these commands from the repository root (`E:\ResearchForge`).

### 1. Install dependencies

Create the Python virtual environment and install API/test packages with `uv`:

```powershell
uv venv
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
```

(If you prefer standard `venv` + `pip` instead of `uv`: `python -m venv .venv` followed by `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`.)

Install the Next.js frontend dependencies with `pnpm`:

```powershell
pnpm --dir apps\web install
```

### 2. Start the FastAPI server

Start the backend from the repository root so `apps.api.main` imports cleanly and `researchforge.db` is created in `E:\ResearchForge`. It listens on `http://127.0.0.1:8000`, which `apps\web\next.config.mjs` proxies `/api/projects` to:

```powershell
.\.venv\Scripts\python.exe -m uvicorn apps.api.main:app --host 127.0.0.1 --port 8000 --reload
```

### 3. Start the Next.js server

In a separate PowerShell terminal at `E:\ResearchForge`, start the frontend on `http://127.0.0.1:3000`:

```powershell
pnpm --dir apps\web dev
```

### 4. Run the API tests

Run `pytest` as a module from the repository root so `apps.api.main` is on Python's module search path:

```powershell
.\.venv\Scripts\python.exe -m pytest
```

To verify the Next.js production build:

```powershell
pnpm --dir apps\web build
```
