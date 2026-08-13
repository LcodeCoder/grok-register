"""Parse register machine accounts_cli.txt lines."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass
class AccountLine:
    email: str
    password: str
    sso: str
    raw: str
    line_no: int


def parse_accounts_file(path: str | Path) -> list[AccountLine]:
    path = Path(path)
    out: list[AccountLine] = []
    if not path.is_file():
        return out
    for i, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split("----")
        if len(parts) < 2:
            continue
        email = parts[0].strip()
        password = parts[1].strip()
        sso = parts[2].strip() if len(parts) > 2 else ""
        if not email or not password:
            continue
        out.append(AccountLine(email=email, password=password, sso=sso, raw=s, line_no=i))
    return out


def iter_account_files(root: str | Path | None = None) -> list[Path]:
    """accounts_cli.txt + accounts_*.txt under the register-machine root."""
    base = Path(root).expanduser().resolve() if root else Path(__file__).resolve().parent.parent
    files: list[Path] = []
    try:
        for path in base.iterdir():
            if not path.is_file() or path.suffix.lower() != ".txt":
                continue
            if path.name == "accounts_cli.txt" or path.name.startswith("accounts_"):
                files.append(path)
    except OSError:
        return []

    def _mtime_key(path: Path) -> tuple[float, str]:
        try:
            return (path.stat().st_mtime, path.name)
        except OSError:
            return (0.0, path.name)

    files.sort(key=_mtime_key)
    return files


def load_registered_accounts(root: str | Path | None = None) -> list[AccountLine]:
    """Merge accounts_cli.txt + accounts_*.txt. Latest mtime wins per email."""
    by_email: dict[str, AccountLine] = {}
    for path in iter_account_files(root):
        for acc in parse_accounts_file(path):
            by_email[acc.email.lower()] = acc
    return list(reversed(by_email.values()))


def _line_email(line: str) -> str:
    s = line.strip()
    if not s or s.startswith("#"):
        return ""
    return s.split("----", 1)[0].strip().lower()


def remove_registered_account(root: str | Path | None, email: str) -> dict:
    """Strip email from every accounts ledger file. Returns {email, files, lines}."""
    target = (email or "").strip().lower()
    result = {"email": (email or "").strip(), "files": [], "lines": 0}
    if not target:
        return result
    for path in iter_account_files(root):
        raw = path.read_text(encoding="utf-8", errors="replace")
        newline = "\r\n" if "\r\n" in raw else "\n"
        kept: list[str] = []
        removed = 0
        for line in raw.splitlines():
            if _line_email(line) == target:
                removed += 1
                continue
            kept.append(line)
        if not removed:
            continue
        text = newline.join(kept)
        if text:
            text += newline
        path.write_text(text, encoding="utf-8")
        result["files"].append(str(path))
        result["lines"] += removed
    return result


def existing_cpa_emails(auth_dir: str | Path) -> set[str]:
    """Emails already present as xai-*.json in auth_dir."""
    auth_dir = Path(auth_dir)
    found: set[str] = set()
    if not auth_dir.is_dir():
        return found
    for p in auth_dir.glob("xai-*.json"):
        name = p.name[len("xai-") : -len(".json")]
        if name:
            found.add(name.lower())
        try:
            import json

            d = json.loads(p.read_text(encoding="utf-8"))
            em = str(d.get("email") or "").strip().lower()
            if em:
                found.add(em)
        except Exception:
            continue
    return found
