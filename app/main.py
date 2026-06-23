from __future__ import annotations

import hashlib
import hmac
import secrets
import shutil
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated

from fastapi import Cookie, FastAPI, File, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .rag import RagStore


BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
DATA_DIR = BASE_DIR / "data"
APP_DB = DATA_DIR / "app.sqlite3"
LEGACY_INDEX = DATA_DIR / "index.json"
LEGACY_UPLOADS = DATA_DIR / "uploads"
CHAT_LIMIT = 3
QUESTION_LIMIT = 3
SESSION_COOKIE = "rag_session"

app = FastAPI(title="RAG Q&A Studio")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


class RegisterPayload(BaseModel):
    name: str
    email: str
    password: str


class LoginPayload(BaseModel):
    email: str
    password: str


class ChatPayload(BaseModel):
    title: str | None = None


class Question(BaseModel):
    chat_id: str
    question: str


class BillingPayload(BaseModel):
    interval: str = "month"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def db() -> sqlite3.Connection:
    connection = sqlite3.connect(APP_DB)
    connection.row_factory = sqlite3.Row
    return connection


def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with db() as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                plan TEXT NOT NULL DEFAULT 'free',
                premium_interval TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(id)
            );

            CREATE TABLE IF NOT EXISTS chats (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                title TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(id)
            );

            CREATE TABLE IF NOT EXISTS messages (
                id TEXT PRIMARY KEY,
                chat_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                citations_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                FOREIGN KEY(chat_id) REFERENCES chats(id)
            );
            """
        )
        columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(users)").fetchall()
        }
        if "premium_interval" not in columns:
            connection.execute("ALTER TABLE users ADD COLUMN premium_interval TEXT")


@app.on_event("startup")
def startup() -> None:
    init_db()


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.post("/api/auth/register")
def register(payload: RegisterPayload, response: Response) -> dict:
    name = payload.name.strip()
    email = payload.email.strip().lower()
    password = payload.password
    if not name or not email or len(password) < 8:
        raise HTTPException(
            status_code=400,
            detail="Enter a name, email, and a password with at least 8 characters.",
        )

    user_id = str(uuid.uuid4())
    try:
        with db() as connection:
            user_count = connection.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            connection.execute(
                """
                INSERT INTO users (id, name, email, password_hash, plan, premium_interval, created_at)
                VALUES (?, ?, ?, ?, 'free', NULL, ?)
                """,
                (user_id, name, email, hash_password(password), utc_now()),
            )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=409, detail="An account with this email already exists.") from exc

    if user_count == 0:
        import_legacy_workspace(user_id)

    token = create_session(user_id)
    set_session_cookie(response, token)
    return {"user": public_user(get_user(user_id))}


@app.post("/api/auth/login")
def login(payload: LoginPayload, response: Response) -> dict:
    email = payload.email.strip().lower()
    with db() as connection:
        user = connection.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    if not user or not verify_password(payload.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    token = create_session(user["id"])
    set_session_cookie(response, token)
    return {"user": public_user(user)}


@app.post("/api/auth/logout")
def logout(response: Response, rag_session: Annotated[str | None, Cookie()] = None) -> dict:
    if rag_session:
        with db() as connection:
            connection.execute("DELETE FROM sessions WHERE token = ?", (rag_session,))
    response.delete_cookie(SESSION_COOKIE)
    return {"ok": True}


@app.get("/api/me")
def me(rag_session: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None) -> dict:
    return {"user": public_user(require_user(rag_session))}


@app.get("/api/chats")
def chats(rag_session: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None) -> dict:
    current_user = require_user(rag_session)
    with db() as connection:
        rows = connection.execute(
            """
            SELECT c.*,
                   (SELECT COUNT(*) FROM messages m WHERE m.chat_id = c.id) AS message_count
            FROM chats c
            WHERE c.user_id = ?
            ORDER BY c.updated_at DESC
            """,
            (current_user["id"],),
        ).fetchall()
    return {"chats": [chat_payload(row) for row in rows], "limit": chat_limit_for(current_user)}


@app.post("/api/chats")
def create_chat(
    payload: ChatPayload,
    rag_session: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> dict:
    current_user = require_user(rag_session)
    with db() as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM chats WHERE user_id = ?", (current_user["id"],)
        ).fetchone()[0]
        if current_user["plan"] != "premium" and count >= CHAT_LIMIT:
            raise HTTPException(
                status_code=402,
                detail="Free accounts can create up to 3 chats. Upgrade to premium for unlimited chats.",
            )

        chat_id = str(uuid.uuid4())
        title = (payload.title or f"Chat {count + 1}").strip()[:80] or f"Chat {count + 1}"
        now = utc_now()
        connection.execute(
            """
            INSERT INTO chats (id, user_id, title, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (chat_id, current_user["id"], title, now, now),
        )

    chat_dir(current_user["id"], chat_id).mkdir(parents=True, exist_ok=True)
    return {"chat": chat_payload(get_chat(current_user["id"], chat_id))}


@app.get("/api/chats/{chat_id}")
def get_chat_detail(
    chat_id: str,
    rag_session: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> dict:
    current_user = require_user(rag_session)
    chat = get_chat(current_user["id"], chat_id)
    store = get_store(current_user["id"], chat_id)
    with db() as connection:
        messages = connection.execute(
            "SELECT * FROM messages WHERE chat_id = ? ORDER BY created_at ASC", (chat_id,)
        ).fetchall()
    return {
        "chat": chat_payload(chat),
        "sources": [source.__dict__ for source in store.list_sources()],
        "messages": [message_payload(message) for message in messages],
    }


@app.get("/api/chats/{chat_id}/sources")
def sources(
    chat_id: str,
    rag_session: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> dict:
    current_user = require_user(rag_session)
    ensure_chat(current_user["id"], chat_id)
    store = get_store(current_user["id"], chat_id)
    return {"sources": [source.__dict__ for source in store.list_sources()]}


@app.post("/api/chats/{chat_id}/sources/pdf")
async def upload_pdf(
    chat_id: str,
    file: UploadFile = File(...),
    rag_session: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> dict:
    current_user = require_user(rag_session)
    suffix = Path(file.filename or "").suffix.lower()
    if suffix != ".pdf":
        raise HTTPException(status_code=400, detail="Please upload a PDF file.")
    return await save_and_ingest(current_user["id"], chat_id, file, "pdf")


@app.post("/api/chats/{chat_id}/sources/sqlite")
async def upload_sqlite(
    chat_id: str,
    file: UploadFile = File(...),
    rag_session: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> dict:
    current_user = require_user(rag_session)
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in {".db", ".sqlite", ".sqlite3"}:
        raise HTTPException(status_code=400, detail="Please upload a SQLite database.")
    return await save_and_ingest(current_user["id"], chat_id, file, "sqlite")


@app.post("/api/query")
def query(payload: Question, rag_session: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None) -> dict:
    current_user = require_user(rag_session)
    chat = get_chat(current_user["id"], payload.chat_id)
    question = payload.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Ask a question first.")
    if current_user["plan"] != "premium" and questions_used(current_user["id"]) >= QUESTION_LIMIT:
        raise HTTPException(
            status_code=402,
            detail="Free accounts can ask up to 3 questions. Upgrade to premium for unlimited questions.",
        )

    store = get_store(current_user["id"], payload.chat_id)
    answer = store.answer(question)
    save_message(payload.chat_id, "user", question, [])
    save_message(payload.chat_id, "assistant", answer["answer"], answer["citations"])
    touch_chat(payload.chat_id)

    if chat["title"].startswith("Chat "):
        retitle_chat(payload.chat_id, question[:54])

    answer["user"] = public_user(get_user(current_user["id"]))
    return answer


@app.post("/api/billing/checkout")
def checkout(
    payload: BillingPayload | None = None,
    rag_session: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> dict:
    current_user = require_user(rag_session)
    interval = normalize_billing_interval(payload.interval if payload else "month")
    price = premium_price(interval)
    return {
        "checkout": {
            "plan": "premium",
            "price": price,
            "currency": "USD",
            "interval": interval,
            "summary": f"Premium unlocks unlimited chats and questions for ${price}/{interval}.",
            "action": "/api/billing/activate",
            "user_id": current_user["id"],
        }
    }


@app.post("/api/billing/activate")
def activate_premium(
    payload: BillingPayload | None = None,
    rag_session: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> dict:
    current_user = require_user(rag_session)
    interval = normalize_billing_interval(payload.interval if payload else "month")
    with db() as connection:
        connection.execute(
            "UPDATE users SET plan = 'premium', premium_interval = ? WHERE id = ?",
            (interval, current_user["id"]),
        )
    return {"user": public_user(get_user(current_user["id"]))}


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120_000)
    return f"pbkdf2_sha256${salt}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, salt, digest = stored.split("$", 2)
    except ValueError:
        return False
    if algorithm != "pbkdf2_sha256":
        return False
    candidate = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120_000).hex()
    return hmac.compare_digest(candidate, digest)


def create_session(user_id: str) -> str:
    token = secrets.token_urlsafe(32)
    with db() as connection:
        connection.execute(
            "INSERT INTO sessions (token, user_id, created_at) VALUES (?, ?, ?)",
            (token, user_id, utc_now()),
        )
    return token


def set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        samesite="lax",
        max_age=60 * 60 * 24 * 30,
    )


def require_user(session_token: str | None) -> sqlite3.Row:
    if not session_token:
        raise HTTPException(status_code=401, detail="Please log in first.")
    with db() as connection:
        row = connection.execute(
            """
            SELECT u.*
            FROM sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token = ?
            """,
            (session_token,),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=401, detail="Please log in first.")
    return row


def get_user(user_id: str) -> sqlite3.Row:
    with db() as connection:
        user = connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")
    return user


def public_user(user: sqlite3.Row) -> dict:
    usage = question_usage(user)
    return {
        "id": user["id"],
        "name": user["name"],
        "email": user["email"],
        "plan": user["plan"],
        "premium_interval": user["premium_interval"],
        "chat_limit": chat_limit_for(user),
        "question_limit": question_limit_for(user),
        "questions_used": usage["used"],
        "questions_remaining": usage["remaining"],
    }


def normalize_billing_interval(interval: str) -> str:
    if interval not in {"month", "year"}:
        raise HTTPException(status_code=400, detail="Choose monthly or yearly billing.")
    return interval


def premium_price(interval: str) -> int:
    return 30 if interval == "year" else 10


def chat_limit_for(user: sqlite3.Row) -> int | None:
    return None if user["plan"] == "premium" else CHAT_LIMIT


def question_limit_for(user: sqlite3.Row) -> int | None:
    return None if user["plan"] == "premium" else QUESTION_LIMIT


def questions_used(user_id: str) -> int:
    with db() as connection:
        return connection.execute(
            """
            SELECT COUNT(*)
            FROM messages m
            JOIN chats c ON c.id = m.chat_id
            WHERE c.user_id = ? AND m.role = 'user'
            """,
            (user_id,),
        ).fetchone()[0]


def question_usage(user: sqlite3.Row) -> dict:
    used = questions_used(user["id"])
    limit = question_limit_for(user)
    return {
        "used": used,
        "remaining": None if limit is None else max(0, limit - used),
    }


def chat_payload(row: sqlite3.Row) -> dict:
    payload = {
        "id": row["id"],
        "title": row["title"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
    if "message_count" in row.keys():
        payload["message_count"] = row["message_count"]
    return payload


def message_payload(row: sqlite3.Row) -> dict:
    import json

    return {
        "id": row["id"],
        "role": row["role"],
        "content": row["content"],
        "citations": json.loads(row["citations_json"]),
        "created_at": row["created_at"],
    }


def get_chat(user_id: str, chat_id: str) -> sqlite3.Row:
    with db() as connection:
        chat = connection.execute(
            "SELECT * FROM chats WHERE id = ? AND user_id = ?", (chat_id, user_id)
        ).fetchone()
    if not chat:
        raise HTTPException(status_code=404, detail="Chat not found.")
    return chat


def ensure_chat(user_id: str, chat_id: str) -> None:
    get_chat(user_id, chat_id)


def chat_dir(user_id: str, chat_id: str) -> Path:
    return DATA_DIR / "users" / user_id / "chats" / chat_id


def get_store(user_id: str, chat_id: str) -> RagStore:
    ensure_chat(user_id, chat_id)
    return RagStore(chat_dir(user_id, chat_id))


async def save_and_ingest(user_id: str, chat_id: str, file: UploadFile, kind: str) -> dict:
    chat = get_chat(user_id, chat_id)
    store = get_store(user_id, chat_id)
    filename = Path(file.filename or f"upload-{kind}").name
    destination = store.upload_dir / f"{uuid.uuid4()}-{filename}"
    with destination.open("wb") as handle:
        shutil.copyfileobj(file.file, handle)

    try:
        if kind == "pdf":
            source = store.add_pdf(destination, filename)
        else:
            source = store.add_sqlite(destination, filename)
    except Exception as exc:
        destination.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if chat["title"].startswith("Chat "):
        retitle_chat(chat_id, filename[:54])
    touch_chat(chat_id)
    return {"source": source.__dict__}


def save_message(chat_id: str, role: str, content: str, citations: list[dict]) -> None:
    import json

    with db() as connection:
        connection.execute(
            """
            INSERT INTO messages (id, chat_id, role, content, citations_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (str(uuid.uuid4()), chat_id, role, content, json.dumps(citations), utc_now()),
        )


def touch_chat(chat_id: str) -> None:
    with db() as connection:
        connection.execute("UPDATE chats SET updated_at = ? WHERE id = ?", (utc_now(), chat_id))


def retitle_chat(chat_id: str, title: str) -> None:
    clean_title = title.strip()[:80] or "Untitled chat"
    with db() as connection:
        connection.execute(
            "UPDATE chats SET title = ?, updated_at = ? WHERE id = ?",
            (clean_title, utc_now(), chat_id),
        )


def import_legacy_workspace(user_id: str) -> None:
    if not LEGACY_INDEX.exists():
        return

    chat_id = str(uuid.uuid4())
    now = utc_now()
    with db() as connection:
        connection.execute(
            """
            INSERT INTO chats (id, user_id, title, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (chat_id, user_id, "Imported workspace", now, now),
        )

    destination = chat_dir(user_id, chat_id)
    destination.mkdir(parents=True, exist_ok=True)
    shutil.copy2(LEGACY_INDEX, destination / "index.json")
    if LEGACY_UPLOADS.exists():
        shutil.copytree(LEGACY_UPLOADS, destination / "uploads", dirs_exist_ok=True)
