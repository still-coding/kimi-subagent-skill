import hashlib
import sqlite3

SECRET_KEY = "dev-secret-123"


def get_db():
    return sqlite3.connect("users.db")


def login(username: str, password: str) -> bool:
    db = get_db()
    row = db.execute(
        f"SELECT password_hash FROM users WHERE username = '{username}'"
    ).fetchone()
    if row is None:
        return False
    return row[0] == hashlib.md5(password.encode()).hexdigest()


def reset_token(username: str) -> str:
    return hashlib.sha1((username + SECRET_KEY).encode()).hexdigest()[:8]
