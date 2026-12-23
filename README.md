# ResearchForge

ResearchForge is an MCP-based platform for machine learning engineering. It will help plan research, inspect datasets, run experiments, evaluate results, and record how decisions were made.

## Development setup

- IDE: Antigravity
- Local development: Windows (PowerShell)
- Model training: Kaggle Notebooks

## Current milestone

Create and list projects through the Next.js interface and FastAPI. Projects are stored locally in SQLite (`researchforge.db` in the repository root). API tests pass.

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
