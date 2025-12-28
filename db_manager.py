import shutil
import logging
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from fastapi import APIRouter, HTTPException, Depends, File, UploadFile, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from config import settings, DB_DIR
from auth import get_api_key

logger = logging.getLogger(__name__)

router = APIRouter()

@router.get("/manager", response_class=HTMLResponse, include_in_schema=False)
async def db_manager_ui(request: Request):
    """Simple UI to manage databases"""
    # List files in databases dir only
    db_files = [f.name for f in DB_DIR.glob("*.sqlite")] + [f.name for f in DB_DIR.glob("*.db")]
    
    # Check which one is currently active
    current_path = Path(settings.db_path)
    current_name = current_path.name

    files_html = ""
    for f in db_files:
        is_active = (f == current_name)
        active_class = "bg-blue-900 border-blue-400" if is_active else "bg-gray-800 border-gray-600 hover:bg-gray-700"
        btn_text = "Active" if is_active else "Switch"
        btn_class = "bg-green-700 text-white cursor-default" if is_active else "bg-blue-600 text-white hover:bg-blue-700 cursor-pointer"
        disabled = "disabled" if is_active else ""
        
        files_html += f"""
        <div class="flex items-center justify-between p-4 mb-2 border rounded {active_class}">
            <div class="flex items-center">
                <span class="text-lg mr-2">DB</span>
                <span class="font-medium text-gray-100">{f}</span>
            </div>
            <form action="/switch-db" method="post" class="m-0">
                <input type="hidden" name="filename" value="{f}">
                <button type="submit" {disabled} class="px-4 py-2 rounded text-sm font-bold {btn_class}" onclick="this.form.api_key.value = localStorage.getItem('api_key')">
                    {btn_text}
                </button>
            </form>
        </div>
        """

    return f"""
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>SQLite Database Manager</title>
        <script src="https://cdn.tailwindcss.com"></script>
        <script>
            tailwind.config = {{
                darkMode: 'class'
            }}
        </script>
    </head>
    <body class="bg-gray-900 text-gray-100 min-h-screen p-8">
        <div class="max-w-2xl mx-auto bg-gray-800 rounded-lg shadow-xl p-6 border border-gray-700">
            <h1 class="text-3xl font-bold mb-6 text-gray-100 flex items-center">
                <span class="mr-3">Database Manager</span>
            </h1>
            
            <div class="mb-8">
                <h2 class="text-xl font-semibold mb-4 text-gray-200">Upload New Database</h2>
                <form action="/upload-db" method="post" enctype="multipart/form-data" class="border-2 border-dashed border-gray-600 rounded-lg p-8 text-center hover:bg-gray-750 transition-colors" id="uploadForm">
                    <input type="file" name="file" id="fileInput" class="hidden" accept=".sqlite,.db" multiple onchange="showUploadButton()">
                    <input type="hidden" name="api_key" id="upload_api_key">
                    
                    <label for="fileInput" class="cursor-pointer flex flex-col items-center">
                        <span class="text-5xl mb-3">::</span>
                        <span class="text-blue-400 font-medium hover:underline">Click to select</span>
                        <span class="text-gray-400 text-sm mt-1">or drag and drop .sqlite / .db files here (multiple supported)</span>
                    </label>
                    <div id="fileName" class="mt-4 font-mono text-gray-300"></div>
                    <button type="submit" id="uploadBtn" class="hidden mt-4 px-6 py-2 bg-green-700 text-white rounded hover:bg-green-600 font-bold shadow">
                        Upload and Switch
                    </button>
                </form>
            </div>

            <div>
                <h2 class="text-xl font-semibold mb-4 text-gray-200">Available Databases</h2>
                <div class="space-y-2">
                    {files_html}
                </div>
            </div>
        </div>

        <script>
            // Handle upload form submission
            document.getElementById('uploadForm').addEventListener('submit', function(e) {{
                document.getElementById('upload_api_key').value = localStorage.getItem('api_key');
            }});

            // Drag and drop functionality
            const dropArea = document.getElementById('uploadForm');
            const fileInput = document.getElementById('fileInput');

            ['dragenter', 'dragover', 'dragleave', 'drop'].forEach(eventName => {{
                dropArea.addEventListener(eventName, preventDefaults, false);
                document.body.addEventListener(eventName, preventDefaults, false);
            }});

            function preventDefaults(e) {{
                e.preventDefault();
                e.stopPropagation();
            }}

            ['dragenter', 'dragover'].forEach(eventName => {{
                dropArea.addEventListener(eventName, highlight, false);
            }});

            ['dragleave', 'drop'].forEach(eventName => {{
                dropArea.addEventListener(eventName, unhighlight, false);
            }});

            function highlight(e) {{
                dropArea.classList.add('border-blue-500', 'bg-gray-700');
            }}

            function unhighlight(e) {{
                dropArea.classList.remove('border-blue-500', 'bg-gray-700');
            }}

            dropArea.addEventListener('drop', handleDrop, false);

            function handleDrop(e) {{
                const dt = e.dataTransfer;
                const files = dt.files;

                if (files.length > 0) {{
                    fileInput.files = files;
                    showUploadButton();
                }}
            }}

            function showUploadButton() {{
                const files = fileInput.files;
                if (files.length > 0) {{
                    if (files.length === 1) {{
                        document.getElementById('fileName').textContent = files[0].name;
                    }} else {{
                        document.getElementById('fileName').textContent = `${{files.length}} files selected: ${{Array.from(files).map(f => f.name).join(', ')}}`;
                    }}
                    document.getElementById('uploadBtn').classList.remove('hidden');
                }}
            }}
        </script>
    </body>
    </html>
    """

@router.post("/upload-db", include_in_schema=False)
async def upload_db(
    file: list[UploadFile] = File(...)
):
    """Upload one or more database files"""
    try:
        # Get Amsterdam timezone timestamp
        ams_tz = ZoneInfo("Europe/Amsterdam")
        timestamp = datetime.now(ams_tz).strftime("%d-%m-%Y_%H-%M-%S")
        
        uploaded_files = []
        for idx, uploaded_file in enumerate(file, start=1):
            file_stem = Path(uploaded_file.filename).stem
            file_suffix = Path(uploaded_file.filename).suffix
            
            # If multiple files, add bulk counter
            if len(file) > 1:
                timestamped_filename = f"{timestamp}_{file_stem}_bulk{idx}{file_suffix}"
            else:
                timestamped_filename = f"{timestamp}_{file_stem}{file_suffix}"
            
            file_path = DB_DIR / timestamped_filename
            with file_path.open("wb") as buffer:
                shutil.copyfileobj(uploaded_file.file, buffer)
            
            uploaded_files.append(str(file_path))
        
        # Auto switch to the first uploaded file
        if uploaded_files:
            settings.db_path = uploaded_files[0]
            update_env_file("DB_PATH", uploaded_files[0])
        
        return RedirectResponse(url="/manager", status_code=303)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/switch-db", include_in_schema=False)
async def switch_db(
    filename: str = Form(...)
):
    """Switch active database"""
    # Check if file exists in DB_DIR
    target_path = DB_DIR / filename
    if target_path.exists():
        settings.db_path = str(target_path)
    elif Path(filename).exists(): # Check root
        settings.db_path = filename
    else:
        raise HTTPException(status_code=404, detail="Database file not found")
        
    update_env_file("DB_PATH", settings.db_path)
    return RedirectResponse(url="/manager", status_code=303)

def update_env_file(key: str, value: str):
    """Update .env file preserving comments"""
    try:
        env_path = Path(".env")
        if not env_path.exists():
            return
            
        lines = env_path.read_text().splitlines()
        new_lines = []
        found = False
        
        for line in lines:
            if line.strip().startswith(f"{key}="):
                new_lines.append(f"{key}={value}")
                found = True
            else:
                new_lines.append(line)
                
        if not found:
            new_lines.append(f"{key}={value}")
            
        env_path.write_text("\n".join(new_lines))
    except Exception as e:
        logger.error(f"Failed to update .env: {e}")
