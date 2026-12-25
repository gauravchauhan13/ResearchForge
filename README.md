# ResearchForge

ResearchForge keeps papers, dataset versions, split assignments and experiment evidence in a private workspace per account. Export a specification and split to any training environment, then import the reported result manually.

Read the [project report](docs/project-report.md) or [download the PDF](output/pdf/ResearchForge-Project-Report.pdf) for the problem statement, architecture, evaluation and RoadGuard case study.

See the [live test report and manual testing questions](docs/live-test-report.md) for verified workflows, expected citations and checks you can repeat.

## Start the existing Windows installation

From the repository root, with the Python and web dependencies installed, run

~~~powershell
.\.venv\Scripts\python.exe start.py
~~~

Open http://127.0.0.1:3000 and sign in. Ctrl+C stops both services. The launcher builds the web app if needed and starts FastAPI before Next.js. Research MCP runs inside the API. The local default is the existing researchforge.db in the repository root. An explicit process DATABASE_URL or POSTGRES_URL selects a different database. The launcher never imports the deployment's .env.local.

For Gemini, put the following settings in the ignored root `.env` and fill in the key from [Google AI Studio](https://aistudio.google.com/apikey). Restart after changes. Process environment settings take precedence.

~~~dotenv
RESEARCH_LLM_URL=https://generativelanguage.googleapis.com/v1beta/openai/chat/completions
RESEARCH_LLM_MODEL=gemini-3.1-flash-lite
RESEARCH_LLM_KEY=
~~~

Only submit documents approved for the provider. Questions, project constraints and excerpts may be sent to Gemini. Check your API project's quota. For hosted deployments set these three variables in the backend environment and redeploy. Local changes do not update hosted services. Retry previously failed requests to create fresh records.

## Start with Docker

Use Docker Compose v2 with Linux containers. From the repository root on a fresh installation, run

~~~sh
docker compose up -d --build --wait
docker compose ps
~~~

Open [localhost:3000](http://localhost:3000), choose **Sign up**, enter a username and confirm a 12-256 character password. **Create account** signs you in to an empty workspace. Returning users choose **Sign in**. Sessions expire after 12 hours.

Registration is open to everyone who can reach the app. Limit access at the proxy for a private installation and rate-limit account requests. New accounts cannot claim existing projects. Administrators can still provision a user with `docker compose exec api python -m apps.api.auth owner`.

**Existing registry?** The new `registry` volume starts empty. It does not automatically import a host database. Back up first and follow the migration notes below **before first startup**.

## Architecture

~~~mermaid
flowchart LR
    B[Browser] --> W[Next.js]
    W -->|same-origin /api| A[FastAPI sessions and project ownership]
    A --> D[(SQLite on /data)]
    A -->|in process| M[Research MCP]
    M -->|read only| D
    A -->|optional excerpts and prompts| L[Configured model provider]
    B -->|split and specification| E[External execution]
    E -->|manual result import| B
    B -->|evidence ZIP| V[Offline validator]
~~~

## Configuration and operations

No variables are required locally. For deployment set these in the host environment or a protected, untracked root `.env` before starting Compose. Recreate the services with the same startup command after changes.

| Variable | Use |
| --- | --- |
| `RESEARCHFORGE_ORIGIN` | Required behind HTTPS. Set the exact public origin, e.g. `https://research.example.org`, without a trailing slash. Enables secure cookies. Defaults to `http://localhost:3000` in Compose. |
| `RESEARCH_LLM_URL`, `RESEARCH_LLM_MODEL` | Optional chat completions endpoint and model for answers and plans. Use an approved HTTPS service reachable from the API container. Project context and PDF excerpts may leave the host. Keyword search works offline. |
| `RESEARCH_LLM_KEY` | Optional provider bearer key. Keep it on the server and out of experiment metadata, exports and logs. Docker administrators can inspect container environment variables. |

- Only the web port binds to host loopback. Put a trusted HTTPS reverse proxy on that host. Forward the browser origin unchanged, disable caching for `/api/`, rate-limit requests, allow 16 MiB bodies and a timeout over 90 seconds. Keep the API, Docker socket, database, backups and stdio tools private. Local tools bypass HTTP authorization.
- Run one API instance with local disk. The [named volume](https://docs.docker.com/engine/storage/volumes/) holds `/data/researchforge.db`, including uploads, sessions and history. Keep original model files separately. `docker compose down` retains data. **Never use `down -v` on a live registry.**
- For backups, stop writes and use SQLite's online backup API. For example, use a fresh destination each time and store the copy outside the repository on encrypted storage.

~~~sh
docker compose exec -T api python -c "import sqlite3 as s; s.connect('file:researchforge.db?mode=ro', uri=True).backup(s.connect('/tmp/registry-backup.db'))"
docker compose cp api:/tmp/registry-backup.db ../registry-backup.db
~~~

To migrate or restore, stop the old services and verify a consistent backup with SQLite `PRAGMA integrity_check`. Use a fresh Compose project and volume. With the backup named `registry-backup.db` in the parent directory, run these commands from PowerShell before starting the services.

~~~powershell
docker compose build
$backup = (Resolve-Path ../registry-backup.db).Path
docker compose run --rm --no-deps -v "${backup}:/source.db:ro" api python -c "import sqlite3 as s; open('researchforge.db','xb').close(); s.connect('file:/source.db?mode=ro',uri=True).backup(s.connect('researchforge.db'))"
docker compose up -d --wait
~~~

The exclusive create refuses to overwrite an existing registry. If copying fails, stop and retry in a fresh volume. Startup applies schema migrations. Verify project counts and historical manifests with the existing account before retiring the old copy. For a legacy registry without accounts, append `--claim-legacy` to the account creation command only if that owner should receive **all** unassigned projects.

## Five-minute demo

1. Create a project with a goal such as “Detect road damage” and a target device. Open it and upload a PDF with selectable text. Search for a phrase and check the filename and page. With a provider configured, ask a question and review the plan's citations and trace.
2. Under **Data & experiments**, upload a small classification ZIP with at least three distinct JPGs per class in folders such as `clear/` and `damaged/`. Inspect counts, create a seeded split and download the split ZIP.
3. Register an experiment against that split. Export the specification, create a manifest, reload and check the saved assignment and revision. Stop here for a demo without a real run.
4. For external runs, mark running when execution begins. Import the matching result once, mark completed, save a new revision and check each artifact against the original file. Download the evidence bundle. Checksums establish byte agreement only. Reported metrics remain external claims.
5. Verify the downloaded ZIP offline with `python -I -S apps/api/validate_evidence.py PATH_TO_ZIP` using Python 3.11+. Sign out and confirm that a second account cannot open the first project's URL.

See the [technical reference](docs/reference.md) for Windows development, tests, retrieval evaluation, upload limits, fixed splits, result schema, MCP tools and evidence formats.
