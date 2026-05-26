import sqlite3
import os
import json
from datetime import datetime
from typing import List, Dict, Any, Optional

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "douyin_web.db")

def get_db_connection():
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    """
    Initializes the database tables:
    - accounts: stores Douyin account details, cookies, and proxy configuration.
    - publish_tasks: stores the bulk publishing tasks.
    - publish_jobs: tracks the individual publishing jobs for each account in a task.
    """
    conn = get_db_connection()
    cursor = conn.cursor()
    
    # Create accounts table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS accounts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        nickname TEXT,
        avatar TEXT,
        sec_uid TEXT UNIQUE,
        cookies TEXT,
        proxy TEXT,
        status TEXT DEFAULT 'active',
        created_at TEXT,
        updated_at TEXT
    )
    """)
    
    # Create publish_tasks table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS publish_tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        video_name TEXT,
        title TEXT,
        accounts_count INTEGER,
        status TEXT DEFAULT 'pending',
        logs TEXT DEFAULT '',
        settings TEXT DEFAULT '{}',
        created_at TEXT,
        updated_at TEXT
    )
    """)
    
    # Create publish_jobs table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS publish_jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id INTEGER,
        account_id INTEGER,
        account_name TEXT,
        status TEXT DEFAULT 'pending',
        current_step TEXT DEFAULT 'pending',
        error_msg TEXT,
        updated_at TEXT,
        FOREIGN KEY (task_id) REFERENCES publish_tasks (id) ON DELETE CASCADE,
        FOREIGN KEY (account_id) REFERENCES accounts (id) ON DELETE SET NULL
    )
    """)
    
    # Try adding current_step column if it's an existing database without this column
    try:
        cursor.execute("ALTER TABLE publish_jobs ADD COLUMN current_step TEXT DEFAULT 'pending'")
    except sqlite3.OperationalError:
        pass  # Column already exists

    # Try adding settings column if it's an existing database without this column
    try:
        cursor.execute("ALTER TABLE publish_tasks ADD COLUMN settings TEXT DEFAULT '{}'")
    except sqlite3.OperationalError:
        pass  # Column already exists

    # Create system_config table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS system_config (
        key TEXT PRIMARY KEY,
        value TEXT
    )
    """)
        
    conn.commit()
    conn.close()

# --- ACCOUNT CRUD OPERATIONS ---

def add_or_update_account(nickname: str, avatar: str, sec_uid: str, cookies: List[Dict[str, Any]], proxy: Optional[Dict[str, Any]] = None, status: str = "active") -> int:
    conn = get_db_connection()
    cursor = conn.cursor()
    now = datetime.now().isoformat()
    cookies_json = json.dumps(cookies, ensure_ascii=False)
    proxy_json = json.dumps(proxy, ensure_ascii=False) if proxy else None
    
    try:
        # Try inserting, if it exists (by sec_uid), update it
        cursor.execute("""
        INSERT INTO accounts (nickname, avatar, sec_uid, cookies, proxy, status, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(sec_uid) DO UPDATE SET
            nickname=excluded.nickname,
            avatar=excluded.avatar,
            cookies=excluded.cookies,
            proxy=COALESCE(excluded.proxy, accounts.proxy),
            status=excluded.status,
            updated_at=excluded.updated_at
        """, (nickname, avatar, sec_uid, cookies_json, proxy_json, status, now, now))
        
        # Get the ID of the inserted/updated record
        cursor.execute("SELECT id FROM accounts WHERE sec_uid = ?", (sec_uid,))
        account_id = cursor.fetchone()[0]
        conn.commit()
        return account_id
    finally:
        conn.close()

def get_accounts() -> List[Dict[str, Any]]:
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT * FROM accounts ORDER BY updated_at DESC")
        rows = cursor.fetchall()
        accounts = []
        for r in rows:
            acc = dict(r)
            acc["cookies"] = json.loads(acc["cookies"]) if acc["cookies"] else []
            acc["proxy"] = json.loads(acc["proxy"]) if acc["proxy"] else None
            accounts.append(acc)
        return accounts
    finally:
        conn.close()

def get_account(account_id: int) -> Optional[Dict[str, Any]]:
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT * FROM accounts WHERE id = ?", (account_id,))
        row = cursor.fetchone()
        if row:
            acc = dict(row)
            acc["cookies"] = json.loads(acc["cookies"]) if acc["cookies"] else []
            acc["proxy"] = json.loads(acc["proxy"]) if acc["proxy"] else None
            return acc
        return None
    finally:
        conn.close()

def delete_account(account_id: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
        conn.commit()
    finally:
        conn.close()

def update_account_status(account_id: int, status: str):
    conn = get_db_connection()
    cursor = conn.cursor()
    now = datetime.now().isoformat()
    try:
        cursor.execute("UPDATE accounts SET status = ?, updated_at = ? WHERE id = ?", (status, now, account_id))
        conn.commit()
    finally:
        conn.close()

def update_account_proxy(account_id: int, proxy: Optional[Dict[str, Any]]):
    conn = get_db_connection()
    cursor = conn.cursor()
    now = datetime.now().isoformat()
    proxy_json = json.dumps(proxy, ensure_ascii=False) if proxy else None
    try:
        cursor.execute("UPDATE accounts SET proxy = ?, updated_at = ? WHERE id = ?", (proxy_json, now, account_id))
        conn.commit()
    finally:
        conn.close()

# --- PUBLISH TASK OPERATIONS ---

def create_publish_task(video_name: str, title: str, accounts_count: int, settings: Optional[str] = None) -> int:
    conn = get_db_connection()
    cursor = conn.cursor()
    now = datetime.now().isoformat()
    settings_val = settings if settings else '{}'
    try:
        cursor.execute("""
        INSERT INTO publish_tasks (video_name, title, accounts_count, status, logs, settings, created_at, updated_at)
        VALUES (?, ?, ?, 'pending', '', ?, ?, ?)
        """, (video_name, title, accounts_count, settings_val, now, now))
        task_id = cursor.lastrowid
        conn.commit()
        return task_id
    finally:
        conn.close()

def create_publish_job(task_id: int, account_id: int, account_name: str) -> int:
    conn = get_db_connection()
    cursor = conn.cursor()
    now = datetime.now().isoformat()
    try:
        cursor.execute("""
        INSERT INTO publish_jobs (task_id, account_id, account_name, status, error_msg, updated_at)
        VALUES (?, ?, ?, 'pending', NULL, ?)
        """, (task_id, account_id, account_name, now))
        job_id = cursor.lastrowid
        conn.commit()
        return job_id
    finally:
        conn.close()

def update_publish_job(job_id: int, status: str, error_msg: Optional[str] = None):
    conn = get_db_connection()
    cursor = conn.cursor()
    now = datetime.now().isoformat()
    try:
        cursor.execute("""
        UPDATE publish_jobs 
        SET status = ?, error_msg = ?, updated_at = ?
        WHERE id = ?
        """, (status, error_msg, now, job_id))
        conn.commit()
    finally:
        conn.close()

def update_publish_job_step(job_id: int, step: str, status: Optional[str] = None, error_msg: Optional[str] = None):
    conn = get_db_connection()
    cursor = conn.cursor()
    now = datetime.now().isoformat()
    try:
        if status:
            cursor.execute("""
            UPDATE publish_jobs 
            SET current_step = ?, status = ?, error_msg = ?, updated_at = ?
            WHERE id = ?
            """, (step, status, error_msg, now, job_id))
        else:
            cursor.execute("""
            UPDATE publish_jobs 
            SET current_step = ?, updated_at = ?
            WHERE id = ?
            """, (step, now, job_id))
        conn.commit()
    finally:
        conn.close()

def update_publish_task_status(task_id: int, status: str):
    conn = get_db_connection()
    cursor = conn.cursor()
    now = datetime.now().isoformat()
    try:
        cursor.execute("""
        UPDATE publish_tasks 
        SET status = ?, updated_at = ?
        WHERE id = ?
        """, (status, now, task_id))
        conn.commit()
    finally:
        conn.close()

def add_task_log(task_id: int, log_line: str):
    conn = get_db_connection()
    cursor = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    formatted_log = f"[{now_str}] {log_line}\n"
    try:
        # Append to existing logs
        cursor.execute("""
        UPDATE publish_tasks 
        SET logs = logs || ?, updated_at = ?
        WHERE id = ?
        """, (formatted_log, datetime.now().isoformat(), task_id))
        conn.commit()
    finally:
        conn.close()

def get_publish_tasks() -> List[Dict[str, Any]]:
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT * FROM publish_tasks ORDER BY created_at DESC")
        rows = cursor.fetchall()
        tasks = []
        for r in rows:
            task = dict(r)
            # Fetch jobs for this task
            cursor.execute("SELECT * FROM publish_jobs WHERE task_id = ?", (task["id"],))
            task["jobs"] = [dict(j) for j in cursor.fetchall()]
            tasks.append(task)
        return tasks
    finally:
        conn.close()

def get_publish_task(task_id: int) -> Optional[Dict[str, Any]]:
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT * FROM publish_tasks WHERE id = ?", (task_id,))
        row = cursor.fetchone()
        if row:
            task = dict(row)
            cursor.execute("SELECT * FROM publish_jobs WHERE task_id = ?", (task["id"],))
            task["jobs"] = [dict(j) for j in cursor.fetchall()]
            return task
        return None
    finally:
        conn.close()
def get_system_config(key: str, default: str = "") -> str:
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT value FROM system_config WHERE key = ?", (key,))
        row = cursor.fetchone()
        if row:
            return row[0]
        return default
    finally:
        conn.close()

def set_system_config(key: str, value: str):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("""
        INSERT INTO system_config (key, value)
        VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """, (key, value))
        conn.commit()
    finally:
        conn.close()

# Initialize tables immediately upon import
init_db()
