"""Public repository verification: source hygiene, syntax, and required documentation."""
from __future__ import annotations
import argparse, ast, json, re, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = re.compile(r"(?:C:/Users|C:\\Users|E:/CAD_Workflow|E:\\CAD_Workflow|BEGIN .*PRIVATE|api[_-]?key|password\s*=)", re.I)

def git(*args: str) -> str:
    return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True, encoding="utf-8").strip()

def verify() -> dict:
    required = ["README.md", "LICENSE", "NOTICE", "CONTRIBUTING.md", "SECURITY.md", "requirements.txt", "tools/server.py"]
    missing = [p for p in required if not (ROOT / p).is_file()]
    if missing:
        raise ValueError("missing required public files: " + ", ".join(missing))
    bad_content = []
    syntax_errors = []
    files = 0
    for p in ROOT.rglob("*"):
        if not p.is_file() or ".git" in p.parts:
            continue
        files += 1
        try:
            text = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if p.name != "verify.py" and FORBIDDEN.search(text):
            bad_content.append(p.relative_to(ROOT).as_posix())
        if p.suffix == ".py":
            try:
                ast.parse(text, filename=str(p))
            except SyntaxError as exc:
                syntax_errors.append(f"{p.relative_to(ROOT)}: {exc}")
    if bad_content:
        raise ValueError("forbidden sensitive path/content: " + ", ".join(bad_content[:10]))
    if syntax_errors:
        raise ValueError("syntax errors: " + "; ".join(syntax_errors[:10]))
    return {
        "verified": True,
        "files": files,
        "python_files_checked": sum(1 for p in ROOT.rglob("*.py") if ".git" not in p.parts),
        "cad_contacted": False,
        "public_hygiene": True,
        "head": git("rev-parse", "HEAD") if (ROOT / ".git").exists() and (ROOT / ".git/HEAD").is_file() and (ROOT / ".git/refs/heads/main").exists() else None,
    }

if __name__ == "__main__":
    try:
        print(json.dumps(verify(), ensure_ascii=False, indent=2))
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print("Verification failed:", exc, file=sys.stderr)
        raise SystemExit(1)

