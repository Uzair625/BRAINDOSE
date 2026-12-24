"""Persistent beta accounts, quotas, and feedback for BRAINDOSE."""
from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import io
import secrets
import sqlite3
import time
import uuid
from pathlib import Path

FEEDBACK_STATUSES = {"New", "Under Review", "Planned", "In Progress", "Resolved"}
FEEDBACK_CATEGORIES = {
    "Bug Report", "Feature Request", "Transcription Accuracy", "Caption Design",
    "Export Problems", "Performance", "User Experience", "General Feedback",
}


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_path, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA journal_mode=WAL")
    return con


def init_store(db_path: Path) -> None:
    with connect(db_path) as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users (
          id TEXT PRIMARY KEY,
          email TEXT UNIQUE NOT NULL,
          password_hash TEXT NOT NULL,
          name TEXT NOT NULL DEFAULT '',
          role TEXT NOT NULL DEFAULT 'user',
          created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions (
          token TEXT PRIMARY KEY,
          user_id TEXT NOT NULL,
          expires_at INTEGER NOT NULL,
          FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS usage (
          user_id TEXT NOT NULL,
          day TEXT NOT NULL,
          transcription_jobs INTEGER NOT NULL DEFAULT 0,
          PRIMARY KEY(user_id, day)
        );
        CREATE TABLE IF NOT EXISTS feedback (
          id TEXT PRIMARY KEY,
          name TEXT NOT NULL DEFAULT '',
          email TEXT NOT NULL DEFAULT '',
          rating INTEGER NOT NULL,
          category TEXT NOT NULL,
          message TEXT NOT NULL,
          screenshot TEXT NOT NULL DEFAULT '',
          can_contact INTEGER NOT NULL DEFAULT 0,
          app_version TEXT NOT NULL DEFAULT 'beta',
          status TEXT NOT NULL DEFAULT 'New',
          admin_notes TEXT NOT NULL DEFAULT '',
          created_at INTEGER NOT NULL
        );
        """)


def password_hash(password: str, salt: bytes | None = None) -> str:
    if len(password) < 8 or len(password) > 128:
        raise ValueError("Password must contain 8–128 characters.")
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 240_000)
    return "pbkdf2_sha256$240000$" + base64.b64encode(salt).decode("ascii") + "$" + base64.b64encode(digest).decode("ascii")


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, rounds, salt64, digest64 = encoded.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        digest = base64.b64decode(digest64)
        candidate = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), base64.b64decode(salt64), int(rounds))
        return hmac.compare_digest(digest, candidate)
    except Exception:
        return False


def register(db_path: Path, email: str, password: str, name: str = "") -> dict:
    email = email.strip().lower()
    if len(email) > 254 or "@" not in email:
        raise ValueError("Enter a valid email address.")
    if len(name) > 100:
        raise ValueError("Name is too long.")
    user_id = uuid.uuid4().hex
    try:
        with connect(db_path) as con:
            con.execute("INSERT INTO users(id,email,password_hash,name,role,created_at) VALUES(?,?,?,?,?,?)",
                        (user_id, email, password_hash(password), name.strip(), "user", int(time.time())))
    except sqlite3.IntegrityError:
        raise ValueError("An account with this email already exists.")
    return {"id": user_id, "email": email, "name": name.strip(), "role": "user"}


def login(db_path: Path, email: str, password: str) -> dict:
    with connect(db_path) as con:
        row = con.execute("SELECT * FROM users WHERE email=?", (email.strip().lower(),)).fetchone()
    if not row or not verify_password(password, row["password_hash"]):
        raise PermissionError("Email or password is incorrect.")
    token = secrets.token_urlsafe(32)
    with connect(db_path) as con:
        con.execute("INSERT INTO sessions(token,user_id,expires_at) VALUES(?,?,?)",
                    (token, row["id"], int(time.time()) + 7 * 24 * 3600))
    return {"token": token, "user": {"id": row["id"], "email": row["email"], "name": row["name"], "role": row["role"]}}


def session_user(db_path: Path, token: str) -> dict | None:
    if not token:
        return None
    with connect(db_path) as con:
        row = con.execute("""
            SELECT u.id,u.email,u.name,u.role,s.expires_at
            FROM sessions s JOIN users u ON u.id=s.user_id
            WHERE s.token=?
        """, (token,)).fetchone()
    if not row or row["expires_at"] < int(time.time()):
        return None
    return {"id": row["id"], "email": row["email"], "name": row["name"], "role": row["role"]}


def revoke_session(db_path: Path, token: str) -> None:
    with connect(db_path) as con:
        con.execute("DELETE FROM sessions WHERE token=?", (token,))


def consume_transcription(db_path: Path, user_id: str, limit: int) -> None:
    day = time.strftime("%Y-%m-%d", time.gmtime())
    with connect(db_path) as con:
        row = con.execute("SELECT transcription_jobs FROM usage WHERE user_id=? AND day=?", (user_id, day)).fetchone()
        used = row["transcription_jobs"] if row else 0
        if used >= limit:
            raise ValueError("Daily transcription limit reached. Try again tomorrow.")
        con.execute("""
            INSERT INTO usage(user_id,day,transcription_jobs) VALUES(?,?,1)
            ON CONFLICT(user_id,day) DO UPDATE SET transcription_jobs=transcription_jobs+1
        """, (user_id, day))


def consume_global_transcription(db_path: Path, limit: int) -> None:
    """Consume the shared daily transcription quota (limit 0 disables the global cap)."""
    if limit <= 0:
        return
    day = time.strftime("%Y-%m-%d", time.gmtime())
    with connect(db_path) as con:
        row = con.execute("SELECT transcription_jobs FROM usage WHERE user_id=? AND day=?",
                          ("__global__", day)).fetchone()
        used = row["transcription_jobs"] if row else 0
        if used >= limit:
            raise ValueError("Global daily transcription quota reached. Try again tomorrow.")
        con.execute("""
            INSERT INTO usage(user_id,day,transcription_jobs) VALUES(?,?,1)
            ON CONFLICT(user_id,day) DO UPDATE SET transcription_jobs=transcription_jobs+1
        """, ("__global__", day))


def submit_feedback(db_path: Path, payload: dict, app_version: str = "beta") -> dict:
    name = str(payload.get("name", "")).strip()[:100]
    email = str(payload.get("email", "")).strip()[:254]
    rating = int(payload.get("rating", 0))
    category = str(payload.get("category", ""))
    message = str(payload.get("message", "")).strip()
    screenshot = str(payload.get("screenshot", ""))
    can_contact = bool(payload.get("canContact", payload.get("can_contact", False)))
    if not 1 <= rating <= 5:
        raise ValueError("Rating must be from 1 to 5.")
    if category not in FEEDBACK_CATEGORIES:
        raise ValueError("Choose a valid feedback category.")
    if not message or len(message) > 5000:
        raise ValueError("Feedback must contain 1–5000 characters.")
    if len(screenshot) > 3_000_000:
        raise ValueError("Screenshot is too large.")
    if screenshot and not screenshot.startswith(("data:image/png;base64,", "data:image/jpeg;base64,", "data:image/webp;base64,")):
        raise ValueError("Screenshot must be a PNG, JPEG or WebP image.")
    feedback_id = uuid.uuid4().hex
    with connect(db_path) as con:
        con.execute("""INSERT INTO feedback
          (id,name,email,rating,category,message,screenshot,can_contact,app_version,status,admin_notes,created_at)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
          (feedback_id, name, email, rating, category, message, screenshot, int(can_contact), app_version, "New", "", int(time.time())))
    return {"id": feedback_id, "status": "New"}


def feedback_summary(db_path: Path) -> dict:
    with connect(db_path) as con:
        rows = con.execute("SELECT * FROM feedback ORDER BY created_at DESC").fetchall()
    public = [{"id": r["id"], "name": r["name"], "email": r["email"], "rating": r["rating"],
               "category": r["category"], "message": r["message"], "can_contact": bool(r["can_contact"]),
               "app_version": r["app_version"], "status": r["status"], "admin_notes": r["admin_notes"],
               "created_at": r["created_at"], "has_screenshot": bool(r["screenshot"])} for r in rows]
    if rows:
        average = round(sum(r["rating"] for r in rows) / len(rows), 2)
    else:
        average = 0.0
    categories = {}
    for row in rows:
        categories[row["category"]] = categories.get(row["category"], 0) + 1
    return {"total": len(rows), "average_rating": average, "category_breakdown": categories,
            "submissions": public}


def update_feedback(db_path: Path, feedback_id: str, status: str, notes: str) -> dict:
    if status not in FEEDBACK_STATUSES:
        raise ValueError("Invalid feedback status.")
    if len(notes) > 5000:
        raise ValueError("Administrator notes are too long.")
    with connect(db_path) as con:
        con.execute("UPDATE feedback SET status=?,admin_notes=? WHERE id=?", (status, notes, feedback_id))
        if con.execute("SELECT changes()").fetchone()[0] != 1:
            raise FileNotFoundError("Feedback not found.")
        row = con.execute("SELECT * FROM feedback WHERE id=?", (feedback_id,)).fetchone()
    return dict(row)


def feedback_csv(db_path: Path) -> str:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["id", "timestamp", "name", "email", "rating", "category", "message", "can_contact", "app_version", "status", "admin_notes"])
    with connect(db_path) as con:
        rows = con.execute("SELECT * FROM feedback ORDER BY created_at DESC").fetchall()
    for row in rows:
        writer.writerow([row["id"], row["created_at"], row["name"], row["email"], row["rating"], row["category"], row["message"], row["can_contact"], row["app_version"], row["status"], row["admin_notes"]])
    return output.getvalue()
