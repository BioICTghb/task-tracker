import os
from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))


def _abs(path):
    """Anchor relative paths to the project dir so cwd never matters."""
    return path if os.path.isabs(path) else os.path.join(BASE_DIR, path)


class Config:
    SQLITE_PATH = _abs(os.getenv("SQLITE_PATH", "dev.db"))

    SECRET_KEY = os.getenv("SECRET_KEY", "dev-secret-change-me")
    DEBUG = os.getenv("FLASK_DEBUG", "0") == "1"

    # Folder where /uploads/YYYY/MM/DD/ trees are created
    UPLOAD_ROOT = _abs(os.getenv("UPLOAD_ROOT", "uploads"))

    # Max upload size (16 MB) — phone photos are well under this
    MAX_CONTENT_LENGTH = 16 * 1024 * 1024
