# SQLite OpenAPI Server for OpenWebUI

This is a high-performance, async SQLite database tool server designed to work natively with OpenWebUI. It provides a direct REST API to query and explore SQLite databases.

## Features

- **Async & Fast**: Built with `FastAPI` and `aiosqlite` for non-blocking database operations.
- **Secure**: Protected by API Key authentication (Bearer token, X-API-Key header, or query parameter).
- **Database Manager**: Web UI for uploading and switching databases with drag-and-drop support (including bulk uploads).
- **OpenAPI Compatible**: Fully documented API that can be imported directly into OpenWebUI.
- **Smart Querying**: Helper endpoints for exploring tables, schemas, and running safe queries.
- **Apple Photos Support**: Specialized endpoints for analyzing Apple Photos databases (Core Data timestamps).

## Setup

1.  **Install Dependencies**:
    ```bash
    pip install -r requirements.txt
    ```

2.  **Configuration**:
    You can configure the server using environment variables or a `.env` file.
    
    | Variable | Description | Default |
    | :--- | :--- | :--- |
    | `DB_PATH` | Path to your SQLite database file | `Photos.sqlite` |
    | `API_KEY` | Secret key for authentication | *Auto-generated if empty* |
    | `PORT` | Port to run the server on | `8001` |
    | `HOST` | Host to bind to | `0.0.0.0` |

3.  **Run the Server**:
    
    **Standard Port (8001):**
    ```bash
    uvicorn sqlite_server_openapi:app --host 0.0.0.0 --port 8001 --reload
    ```

    **Web Server Port (80):**
    *Note: Requires Administrator privileges on Windows or `sudo` on Linux/Mac.*
    ```bash
    uvicorn sqlite_server_openapi:app --host 0.0.0.0 --port 80 --reload
    ```
    
    *Note the API Key printed in the console on startup if you didn't provide one.*

## Database Manager UI

A built-in web interface is available to manage and switch databases easily.

1.  Go to `http://localhost:8001/manager` (or `http://localhost/manager` if running on port 80).
2.  **Upload**: 
    - Drag and drop `.sqlite` or `.db` files to upload them
    - **Multiple file support**: Select or drag multiple databases at once for bulk upload
    - Files are automatically prefixed with timestamps (Amsterdam timezone): `DD-MM-YYYY_HH-MM-SS_filename.sqlite`
    - Bulk uploads get sequential numbering: `28-12-2025_14-30-45_photos_bulk1.sqlite`, `photos_bulk2.sqlite`, etc.
3.  **Switch**: Click "Switch" to instantly change the active database.
4.  **Dark Mode**: The manager UI features a clean dark interface for comfortable viewing.

**Note**: The manager UI is publicly accessible without authentication for easy database management.

## Integration with OpenWebUI

1.  **Open OpenWebUI**.
2.  Navigate to **Workspace** -> **Tools**.
3.  Click **"+" (Create Tool)**.
4.  Enter a name (e.g., "SQLite DB").
5.  In the **Toolkit** section (or "Import OpenAPI"), paste the URL to the `openapi.json`:
    `http://<your-server-ip>:8001/openapi.json`
    *(Or copy the JSON content from that URL and paste it in).*
6.  **Important**: You must configure the API Key in OpenWebUI.
    *   **Bearer Token**: Use `Bearer <your-api-key>` in the Authorization header
    *   **X-API-Key Header**: Add `X-API-Key: <your-key>` to request headers
    *   **Query Parameter**: Append `?api_key=<your-key>` to requests (least secure)
    *   When you add the tool, OpenWebUI may prompt for authentication credentials - use your generated API key there

## API Documentation

Interactive documentation is available at:
`http://localhost:8001/docs`
