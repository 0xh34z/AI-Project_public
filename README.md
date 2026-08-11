# SQLite DB Tools

REST API for querying SQLite databases (including iOS/Android photo databases) via FastAPI. Includes an interactive OpenAPI UI and a simple web manager for uploading and switching databases.

## Requirements

- Python 3.10+ recommended
- A SQLite database file (optional at first start, you can upload one later via the manager)

## Setup with a virtual environment

### 1. Clone / open the project

```bash
cd AI-Project_public
```

### 2. Create and activate a venv

**Windows (PowerShell):**

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

**Windows (Command Prompt):**

```cmd
python -m venv .venv
.\.venv\Scripts\activate.bat
```

**macOS / Linux:**

```bash
python3 -m venv .venv
source .venv/bin/activate
```

Your prompt should show `(.venv)` when the environment is active.

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Configure environment

Edit `.env` in the project root. At minimum, set a stable API key:

```env
# API Security
API_KEY=change this to whatever you think is secure.
```

If `API_KEY` is missing, the server generates a temporary key at startup (logged to the console). Set it in `.env` so it persists across restarts.

Optional: set `DB_PATH` to point at a SQLite file (default is `Photos.sqlite` in the project root). Uploaded databases live under `databases/`.

## Run the server

With the venv activated:

```bash
uvicorn server:app --host 0.0.0.0 --port 80 --reload
```

Or rely on settings from `.env` / `config.py` and still start via uvicorn as above (host/port flags override defaults).

### Useful URLs

| URL | Purpose |
|-----|---------|
| http://localhost/docs | Interactive API docs |
| http://localhost/manager | Upload / select databases |

### Authenticating API calls

Protected endpoints expect one of:

- `Authorization: Bearer <API_KEY>`
- `X-API-Key: <API_KEY>`
- `?api_key=<API_KEY>` query parameter
