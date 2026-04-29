import os
from pathlib import Path

APP_NAME = "KG-EvoOps"
DB_PATH = os.getenv("KG_EVOOPS_DB", "data/kg_evoops.sqlite3")
SECRET_KEY = os.getenv("KG_EVOOPS_SECRET", "dev-secret-change-me")
TOKEN_EXPIRE_SECONDS = int(os.getenv("KG_EVOOPS_TOKEN_EXPIRE_SECONDS", "86400"))

BASE_DIR = Path(__file__).resolve().parents[2]
STATIC_DIR = BASE_DIR / "app" / "static"
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)
