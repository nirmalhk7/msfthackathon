"""Runtime configuration. The team token is never stored in the repository."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE_URL = "https://space-race.durableintel.com"
WS_URL = "wss://space-race.durableintel.com/ws/company/stream"
VAR = Path(os.environ.get("SPACERACE_VAR", ROOT / "var"))
DB_PATH = VAR / "ground.sqlite3"
TOKEN_FILE = Path.home() / ".config" / "spacerace" / "token"


def token() -> str:
    """Read from SPACERACE_API_TOKEN, else ~/.config/spacerace/token."""
    value = os.environ.get("SPACERACE_API_TOKEN")
    if not value and TOKEN_FILE.exists():
        value = TOKEN_FILE.read_text()
    if not value or not value.strip():
        raise SystemExit(f"Set SPACERACE_API_TOKEN or write the token to {TOKEN_FILE}")
    return value.strip()
