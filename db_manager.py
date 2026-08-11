import shutil
import logging
import sqlite3
from typing import List
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from fastapi import APIRouter, HTTPException, File, UploadFile, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from config import settings, DB_DIR

logger = logging.getLogger(__name__)

router = APIRouter()

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


def _list_databases() -> List[dict]:
    """Collect available database files and mark the active one."""
    db_files = []

    for ext in ["*.sqlite", "*.db"]:
        db_files.extend([f.name for f in DB_DIR.glob(ext)])

    android_dir = DB_DIR / "android"
    if android_dir.exists():
        for f in android_dir.iterdir():
            if f.is_file() and not f.name.endswith("-journal") and not f.name.endswith("-wal"):
                db_files.append(f"android/{f.name}")

    ios_dir = DB_DIR / "ios"
    if ios_dir.exists():
        for ext in ["*.sqlite", "*.db"]:
            for f in ios_dir.glob(ext):
                db_files.append(f"ios/{f.name}")

    db_files = sorted(set(db_files))

    current_path = Path(settings.db_path)
    current_name = current_path.name
    try:
        rel_path = current_path.relative_to(DB_DIR)
        current_relative = str(rel_path).replace("\\", "/")
    except ValueError:
        current_relative = current_name

    databases = []
    for name in db_files:
        if name.startswith("android/"):
            platform = "android"
        elif name.startswith("ios/"):
            platform = "ios"
        else:
            platform = None

        databases.append({
            "name": name,
            "is_active": name == current_relative or name == current_name,
            "platform": platform,
        })

    return databases


@router.get("/manager", include_in_schema=False)
async def db_manager_ui(request: Request):
    """Simple UI to manage databases"""
    return templates.TemplateResponse(
        request,
        "manager.html",
        {"databases": _list_databases()},
    )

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
    # Check if file exists in DB_DIR (could be in subdirectory like android/xxx)
    target_path = DB_DIR / filename
    if target_path.exists():
        settings.db_path = str(target_path)
    elif Path(filename).exists(): # Check if absolute path
        settings.db_path = filename
    else:
        raise HTTPException(status_code=404, detail=f"Database file not found: {filename}")
        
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

# --- Merging Logic ---

def init_merged_db(db_path: Path):
    if db_path.exists():
        db_path.unlink()
    
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    
    # Unified Media Table
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS unified_media (
        dedup_key TEXT PRIMARY KEY,
        filename TEXT,
        filepath TEXT,
        remote_url TEXT,
        content_uri TEXT,
        capture_timestamp INTEGER,
        exif_timestamp INTEGER,
        video_duration INTEGER,
        mime_type TEXT,
        width INTEGER,
        height INTEGER,
        latitude REAL,
        longitude REAL,
        is_favorite INTEGER DEFAULT 0,
        is_deleted INTEGER DEFAULT 0,
        media_store_id INTEGER,
        fingerprint TEXT,
        is_animated INTEGER DEFAULT 0,
        is_microvideo INTEGER DEFAULT 0,
        source_db TEXT,
        media_key TEXT
    )
    ''')
    
    # Albums Table
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS albums (
        media_key TEXT PRIMARY KEY,
        title TEXT,
        total_item_count INTEGER,
        start_time_ms INTEGER,
        end_time_ms INTEGER,
        source_db TEXT
    )
    ''')
    
    conn.commit()
    return conn

def process_merge_db(source_db_path: Path, target_conn: sqlite3.Connection):
    try:
        source_conn = sqlite3.connect(source_db_path)
        source_conn.row_factory = sqlite3.Row
        cursor = source_conn.cursor()
        
        # 1. Process Local Media
        try:
            # Try to attach media_store_extras if it exists in the same folder
            mse_path = source_db_path.parent / 'media_store_extras'
            has_mse = False
            
            # Check if media_store_extras exists and we are likely processing a main db
            # We relax the check for 'gphotos-1.db' since users might rename files
            if mse_path.exists(): 
                try:
                    cursor.execute(f"ATTACH DATABASE '{mse_path}' AS mse")
                    has_mse = True
                except Exception as e:
                    logger.warning(f"Could not attach media_store_extras to {source_db_path.name}: {e}")

            if has_mse:
                query = '''
                    SELECT 
                        lm.dedup_key, lm.filename, lm.filepath, lm.content_uri, lm.capture_timestamp, lm.duration, 
                        lm.mime_type, lm.width, lm.height, lm.latitude, lm.longitude, lm.is_favorite, 
                        lm.is_archived, lm.media_store_id,
                        mse.fingerprint, mse.is_animated, mse.is_microvideo, mse.adjusted_exif_date_time
                    FROM local_media lm
                    LEFT JOIN mse.media_store_extension mse ON lm.media_store_id = mse.id
                '''
            else:
                # Basic query if no MSE
                query = '''
                    SELECT 
                        dedup_key, filename, filepath, content_uri, capture_timestamp, duration, 
                        mime_type, width, height, latitude, longitude, is_favorite, 
                        is_archived, media_store_id,
                        NULL as fingerprint, 0 as is_animated, 0 as is_microvideo, NULL as adjusted_exif_date_time
                    FROM local_media
                '''

            cursor.execute(query)
            
            local_rows = cursor.fetchall()
            
            for row in local_rows:
                if not row['dedup_key']: continue
                
                target_conn.execute('''
                    INSERT INTO unified_media (
                        dedup_key, filename, filepath, content_uri, capture_timestamp, 
                        video_duration, mime_type, width, height, latitude, longitude, 
                        is_favorite, media_store_id, fingerprint, is_animated, is_microvideo,
                        exif_timestamp, source_db
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(dedup_key) DO UPDATE SET
                        filepath=excluded.filepath,
                        content_uri=excluded.content_uri,
                        media_store_id=excluded.media_store_id,
                        fingerprint=excluded.fingerprint,
                        exif_timestamp=excluded.exif_timestamp,
                        filename=coalesce(unified_media.filename, excluded.filename)
                ''', (
                    row['dedup_key'], row['filename'], row['filepath'], row['content_uri'],
                    row['capture_timestamp'], row['duration'], row['mime_type'],
                    row['width'], row['height'], row['latitude'], row['longitude'],
                    row['is_favorite'], row['media_store_id'], row['fingerprint'],
                    row['is_animated'], row['is_microvideo'], row['adjusted_exif_date_time'],
                    source_db_path.name
                ))
        except Exception as e:
            # Expected if table doesn't exist (e.g. not a gphotos db)
            pass

        # 2. Process Remote Media (Cloud)
        try:
            cursor.execute('''
                SELECT 
                    dedup_key, filename, remote_url, media_key, capture_timestamp, duration,
                    mime_type, width, height, latitude, longitude, is_favorite,
                    is_archived, is_hidden
                FROM remote_media
            ''')
            
            remote_rows = cursor.fetchall()
            
            for row in remote_rows:
                if not row['dedup_key']: continue

                target_conn.execute('''
                    INSERT INTO unified_media (
                        dedup_key, filename, remote_url, media_key, capture_timestamp, 
                        video_duration, mime_type, width, height, latitude, longitude, 
                        is_favorite, source_db
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(dedup_key) DO UPDATE SET
                        remote_url=excluded.remote_url,
                        media_key=excluded.media_key,
                        filename=coalesce(unified_media.filename, excluded.filename)
                ''', (
                    row['dedup_key'], row['filename'], row['remote_url'], row['media_key'],
                    row['capture_timestamp'], row['duration'], row['mime_type'],
                    row['width'], row['height'], row['latitude'], row['longitude'],
                    row['is_favorite'], source_db_path.name
                ))
        except Exception:
             pass

        # 3. Process Albums (Envelopes)
        try:
            cursor.execute('''
                SELECT 
                    media_key, title, total_item_count, start_time_ms, end_time_ms
                FROM envelopes
                WHERE title IS NOT NULL
            ''')
            
            album_rows = cursor.fetchall()
            
            for row in album_rows:
                target_conn.execute('''
                    INSERT OR IGNORE INTO albums (
                        media_key, title, total_item_count, start_time_ms, end_time_ms, source_db
                    ) VALUES (?, ?, ?, ?, ?, ?)
                ''', (
                    row['media_key'], row['title'], row['total_item_count'], 
                    row['start_time_ms'], row['end_time_ms'], source_db_path.name
                ))
        except Exception:
             pass
             
        source_conn.close()
        target_conn.commit()

    except Exception as e:
        logger.error(f"Failed to process {source_db_path}: {e}")

@router.post("/merge-dbs", include_in_schema=False)
async def merge_databases(
    files: List[UploadFile] = File(...),
    preserve_tables: bool = Form(False)
):
    """Upload multiple Android databases and merge them"""
    try:
        # 1. Create a unique merge directory
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        merge_dir = DB_DIR / f"merge_{timestamp}"
        merge_dir.mkdir(parents=True, exist_ok=True)
        
        # 2. Save all uploaded files
        saved_files = []
        for file in files:
            file_path = merge_dir / file.filename
            with file_path.open("wb") as buffer:
                shutil.copyfileobj(file.file, buffer)
            saved_files.append(file_path)
            
        # 3. Create target merged database
        target_db_name = f"consolidated_{timestamp}.db"
        target_db_path = DB_DIR / target_db_name # Save in root db dir
        
        if preserve_tables:
            # Raw merge path: keep tables intact with prefixes
            raw_merge_with_prefix(saved_files, target_db_path)
        else:
            # Unified path (existing behavior)
            target_conn = init_merged_db(target_db_path)
            
            # 4. Process each saved file
            for db_file in saved_files:
                # Skip journal/wal files or non-db files if needed
                if not db_file.name.endswith('-journal') and not db_file.name.endswith('-wal'):
                    process_merge_db(db_file, target_conn)
                
            target_conn.close()
        
        # 5. Switch to new DB
        settings.db_path = str(target_db_path)
        update_env_file("DB_PATH", str(target_db_path))
        
        return RedirectResponse(url="/manager", status_code=303)
        
    except Exception as e:
        logger.error(f"Merge error: {e}")
        raise HTTPException(status_code=500, detail=f"Merge failed: {str(e)}")

# --- Raw Merge (Preserve Tables) ---

def _safe_prefix_from_filename(path: Path) -> str:
    stem = path.stem
    # sanitize: only letters, numbers and underscores
    cleaned = ''.join(ch if (ch.isalnum() or ch == '_') else '_' for ch in stem)
    if not cleaned:
        cleaned = 'src'
    return cleaned

def raw_merge_with_prefix(source_files: List[Path], target_db_path: Path):
    """
    Merge multiple databases with table name prefixing.
    Processes files in batches to avoid SQLite's 10-database attachment limit.
    """
    if target_db_path.exists():
        target_db_path.unlink()

    conn = sqlite3.connect(target_db_path)
    conn.execute('PRAGMA foreign_keys = OFF')
    
    try:
        # Process in batches of 9 (leaving 1 for target + safety margin)
        batch_size = 9
        for batch_start in range(0, len(source_files), batch_size):
            batch_end = min(batch_start + batch_size, len(source_files))
            batch_files = source_files[batch_start:batch_end]
            
            logger.info(f"Processing batch {batch_start // batch_size + 1}: files {batch_start}-{batch_end}")
            
            # Attach and process this batch
            attached_aliases = []
            try:
                for idx, src_path in enumerate(batch_files):
                    if not src_path.exists() or src_path.name.endswith('-journal') or src_path.name.endswith('-wal'):
                        continue

                    alias = f'src{idx}'
                    try:
                        conn.execute(f"ATTACH DATABASE ? AS {alias}", (str(src_path),))
                        attached_aliases.append(alias)
                        logger.info(f"Attached {src_path.name} as {alias}")
                    except Exception as e:
                        logger.warning(f"ATTACH failed for {src_path}: {e}")
                        continue

                    prefix = _safe_prefix_from_filename(src_path)

                    # Collect source table names
                    cur = conn.execute(f"SELECT name, sql FROM {alias}.sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
                    source_tables = [(row[0], row[1]) for row in cur.fetchall()]
                    table_name_set = {name for name, _ in source_tables}

                    # Process each table in source
                    for tbl_name, create_sql in source_tables:
                        new_table = f"{prefix}__{tbl_name}"
                        
                        # Check if table already exists in target
                        cursor = conn.execute(f"SELECT name FROM sqlite_master WHERE type='table' AND name='{new_table}'")
                        table_exists = cursor.fetchone() is not None
                        
                        if not table_exists:
                            # Create table if it doesn't exist
                            if not create_sql:
                                try:
                                    conn.execute(f"CREATE TABLE IF NOT EXISTS \"{new_table}\" AS SELECT * FROM {alias}.\"{tbl_name}\" WHERE 0")
                                except Exception as e:
                                    logger.warning(f"CREATE TABLE minimal for {tbl_name} failed: {e}")
                                    continue
                            else:
                                try:
                                    rewritten = _rewrite_create_table_sql(create_sql, tbl_name, new_table, table_name_set, prefix)
                                    conn.execute(rewritten)
                                except Exception as e:
                                    logger.warning(f"CREATE TABLE rewrite for {tbl_name} failed: {e}; trying minimal clone")
                                    try:
                                        conn.execute(f"CREATE TABLE IF NOT EXISTS \"{new_table}\" AS SELECT * FROM {alias}.\"{tbl_name}\" WHERE 0")
                                    except Exception as e2:
                                        logger.warning(f"CREATE TABLE minimal clone failed: {e2}")
                                        continue
                        
                        # Always try to copy data (whether table is new or existing)
                        try:
                            conn.execute(f"INSERT INTO \"{new_table}\" SELECT * FROM {alias}.\"{tbl_name}\"")
                            logger.info(f"Copied data to {new_table}")
                        except Exception as e:
                            logger.warning(f"Data copy for {tbl_name} -> {new_table}: {e}")

                    # Recreate indexes
                    cur = conn.execute(f"SELECT name, tbl_name, sql FROM {alias}.sqlite_master WHERE type='index' AND sql IS NOT NULL")
                    for idx_name, tbl_name, idx_sql in cur.fetchall():
                        try:
                            new_idx_name = f"{prefix}__{idx_name}" if idx_name else None
                            new_tbl = f"{prefix}__{tbl_name}"
                            
                            # Check if index already exists
                            cursor = conn.execute(f"SELECT name FROM sqlite_master WHERE type='index' AND name='{new_idx_name}'")
                            if not cursor.fetchone():
                                rewritten_idx_sql = _rewrite_index_sql(idx_sql, idx_name, new_idx_name, tbl_name, new_tbl)
                                conn.execute(rewritten_idx_sql)
                        except Exception as e:
                            logger.debug(f"INDEX recreate for {idx_name}: {e}")

                    # Recreate triggers
                    cur = conn.execute(f"SELECT name, sql FROM {alias}.sqlite_master WHERE type='trigger' AND sql IS NOT NULL")
                    for trig_name, trig_sql in cur.fetchall():
                        try:
                            new_trig_name = f"{prefix}__{trig_name}" if trig_name else None
                            
                            # Check if trigger already exists
                            cursor = conn.execute(f"SELECT name FROM sqlite_master WHERE type='trigger' AND name='{new_trig_name}'")
                            if not cursor.fetchone():
                                rewritten_trig_sql = _rewrite_trigger_sql(trig_sql, prefix, table_name_set)
                                if new_trig_name and trig_name:
                                    rewritten_trig_sql = rewritten_trig_sql.replace(trig_name, new_trig_name, 1)
                                conn.execute(rewritten_trig_sql)
                        except Exception as e:
                            logger.debug(f"TRIGGER recreate for {trig_name}: {e}")

                conn.commit()
                
            finally:
                # Detach all attached databases
                for alias in attached_aliases:
                    try:
                        conn.execute(f"DETACH DATABASE {alias}")
                    except:
                        pass
    
    finally:
        try:
            conn.execute('PRAGMA foreign_keys = ON')
        except:
            pass
        conn.close()

def _rewrite_create_table_sql(sql: str, old_name: str, new_name: str, table_name_set: set, prefix: str) -> str:
    import re
    s = sql
    # Rename the table after CREATE TABLE
    s = re.sub(r'(?is)^(\s*CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?)((?:"|")?'+re.escape(old_name)+r'(?:"|")?)',
               lambda m: m.group(1) + '"' + new_name + '"', s, count=1)

    # Rewrite REFERENCES to prefixed tables if referenced table is in the same source
    def repl_ref(m):
        tname = m.group(2).strip('"')
        if tname in table_name_set:
            return m.group(1) + '"' + f"{prefix}__{tname}" + '"'
        return m.group(0)

    s = re.sub(r'(?is)(REFERENCES\s+)("?[A-Za-z_][\w$]*"?)', repl_ref, s)
    return s

def _rewrite_index_sql(sql: str, old_idx: str, new_idx: str, old_tbl: str, new_tbl: str) -> str:
    import re
    s = sql
    if old_idx and new_idx:
        s = re.sub(r'(?is)^(\s*CREATE\s+)(UNIQUE\s+)?(INDEX\s+)(?:IF\s+NOT\s+EXISTS\s+)?("?'+re.escape(old_idx)+r'"?)',
                   lambda m: m.group(1) + (m.group(2) or '') + m.group(3) + '"' + new_idx + '"', s, count=1)
    # rewrite ON table
    s = re.sub(r'(?is)(\sON\s+)("?'+re.escape(old_tbl)+r'"?)', lambda m: m.group(1) + '"' + new_tbl + '"', s, count=1)
    return s

def _rewrite_trigger_sql(sql: str, prefix: str, table_name_set: set) -> str:
    import re
    s = sql
    # Rename target tables in trigger header and body
    def repl_tbl(m):
        t = m.group(2).strip('"')
        if t in table_name_set:
            return m.group(1) + '"' + f"{prefix}__{t}" + '"'
        return m.group(0)
    s = re.sub(r'(?is)(\sON\s+)("?[A-Za-z_][\w$]*"?)', repl_tbl, s)
    s = re.sub(r'(?is)(FROM\s+|JOIN\s+|UPDATE\s+|INSERT\s+INTO\s+|DELETE\s+FROM\s+)("?[A-Za-z_][\w$]*"?)', repl_tbl, s)
    return s
