import os
import re
import subprocess
import shutil
from pathlib import Path
from typing import Optional

SKIP_DIRS = {
    ".git", "node_modules", "__pycache__", ".pytest_cache", "dist", "build",
    ".next", ".nuxt", "vendor", "venv", ".venv", "env", ".env",
    "coverage", ".coverage", "target", "out", ".idea", ".vscode",
    "bower_components", ".sass-cache", "tmp", "temp", "logs",
}

SKIP_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".webp", ".bmp",
    ".mp4", ".mp3", ".wav", ".avi", ".mov",
    ".zip", ".tar", ".gz", ".rar", ".7z",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx",
    ".pyc", ".pyo", ".class", ".o", ".so", ".dylib", ".dll", ".exe",
    ".lock",  # skip lockfiles — too verbose
    ".min.js", ".min.css",
    ".map",
}

MAX_FILE_BYTES = 500_000  # 500KB per file
REPO_BASE = Path(__file__).parent.parent / "tmp_repos"


def _parse_github_url(url: str) -> tuple[str, str]:
    url = url.rstrip("/")
    # strip .git suffix if present
    if url.endswith(".git"):
        url = url[:-4]
    match = re.search(r"github\.com/([^/]+)/([^/]+)", url)
    if not match:
        raise ValueError(f"Cannot parse GitHub URL: {url}")
    return match.group(1), match.group(2)


def clone_repo(github_url: str, session_id: str) -> Path:
    owner, repo = _parse_github_url(github_url)
    dest = REPO_BASE / session_id
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)

    clone_url = f"https://github.com/{owner}/{repo}.git"
    result = subprocess.run(
        ["git", "clone", "--depth=1", "--single-branch", clone_url, str(dest)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if result.returncode != 0:
        raise RuntimeError(f"git clone failed: {result.stderr.strip()}")
    return dest


def cleanup_repo(session_id: str) -> None:
    dest = REPO_BASE / session_id
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)


def _is_text_file(path: Path) -> bool:
    if path.suffix.lower() in SKIP_EXTENSIONS:
        return False
    # double-suffix check (.min.js, etc)
    suffixes = "".join(path.suffixes).lower()
    if any(suffixes.endswith(ext) for ext in SKIP_EXTENSIONS):
        return False
    if path.stat().st_size > MAX_FILE_BYTES:
        return False
    try:
        with open(path, "rb") as f:
            chunk = f.read(8192)
        chunk.decode("utf-8")
        return True
    except (UnicodeDecodeError, OSError):
        return False


def get_file_tree(repo_path: Path, max_depth: int = 4, subpath: str = "") -> str:
    root = repo_path / subpath if subpath else repo_path
    if not root.exists():
        return f"Path not found: {subpath}"

    lines: list[str] = []

    def _walk(path: Path, depth: int, prefix: str) -> None:
        if depth > max_depth:
            return
        try:
            entries = sorted(path.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))
        except PermissionError:
            return
        for i, entry in enumerate(entries):
            if entry.name in SKIP_DIRS:
                continue
            is_last = i == len(entries) - 1
            connector = "└── " if is_last else "├── "
            lines.append(f"{prefix}{connector}{entry.name}")
            if entry.is_dir():
                extension = "    " if is_last else "│   "
                _walk(entry, depth + 1, prefix + extension)

    rel = subpath or "."
    lines.append(rel)
    _walk(root, 1, "")
    return "\n".join(lines)


def read_file(repo_path: Path, file_path: str, start_line: Optional[int] = None, end_line: Optional[int] = None) -> str:
    # Prevent path traversal
    target = (repo_path / file_path).resolve()
    if not str(target).startswith(str(repo_path.resolve())):
        raise ValueError("Path traversal attempt blocked")
    if not target.exists():
        return f"File not found: {file_path}"
    if not target.is_file():
        return f"Not a file: {file_path}"
    if not _is_text_file(target):
        return f"Binary or oversized file, cannot display: {file_path}"

    try:
        content = target.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return f"Cannot read file: {e}"

    lines = content.splitlines()
    total = len(lines)

    if start_line is not None or end_line is not None:
        s = max(1, start_line or 1)
        e = min(total, end_line or total)
        selected = lines[s - 1: e]
        numbered = [f"{s + i:>4} | {line}" for i, line in enumerate(selected)]
        header = f"// {file_path} lines {s}-{e} of {total}\n"
        return header + "\n".join(numbered)
    else:
        # Cap at 400 lines for full reads
        cap = 400
        if total > cap:
            numbered = [f"{i+1:>4} | {line}" for i, line in enumerate(lines[:cap])]
            return f"// {file_path} (showing lines 1-{cap} of {total})\n" + "\n".join(numbered) + f"\n// ... {total - cap} more lines (use start_line/end_line to read more)"
        numbered = [f"{i+1:>4} | {line}" for i, line in enumerate(lines)]
        return f"// {file_path} ({total} lines)\n" + "\n".join(numbered)


def search_code(repo_path: Path, pattern: str, file_pattern: Optional[str] = None, case_sensitive: bool = False) -> str:
    args = ["grep", "-rn", "--include=*" if not file_pattern else f"--include={file_pattern}"]
    if not case_sensitive:
        args.append("-i")
    args += ["--", pattern, str(repo_path)]

    # Exclude skip dirs
    for d in SKIP_DIRS:
        args += [f"--exclude-dir={d}"]
    args += ["--exclude=*.min.js", "--exclude=*.min.css", "--exclude=*.map", "--exclude=*.lock"]

    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=30)
        output = result.stdout.strip()
    except subprocess.TimeoutExpired:
        return "Search timed out."
    except FileNotFoundError:
        return "grep not available."

    if not output:
        return f"No matches found for: {pattern}"

    lines = output.splitlines()
    # Make paths relative
    repo_str = str(repo_path) + "/"
    lines = [l.replace(repo_str, "") for l in lines]

    if len(lines) > 60:
        return "\n".join(lines[:60]) + f"\n... ({len(lines) - 60} more matches, refine your search)"
    return "\n".join(lines)


def detect_stack(repo_path: Path) -> list[str]:
    stack = []
    checks = [
        ("package.json", "Node.js/JavaScript"),
        ("tsconfig.json", "TypeScript"),
        ("requirements.txt", "Python"),
        ("pyproject.toml", "Python"),
        ("setup.py", "Python"),
        ("go.mod", "Go"),
        ("Cargo.toml", "Rust"),
        ("pom.xml", "Java/Maven"),
        ("build.gradle", "Java/Gradle"),
        ("Gemfile", "Ruby"),
        ("composer.json", "PHP"),
        ("mix.exs", "Elixir"),
        ("*.csproj", "C#/.NET"),
        ("Dockerfile", "Docker"),
        ("docker-compose.yml", "Docker Compose"),
        ("*.tf", "Terraform"),
    ]
    for filename, label in checks:
        if "*" in filename:
            if list(repo_path.glob(filename)):
                stack.append(label)
        elif (repo_path / filename).exists():
            stack.append(label)

    # Framework hints
    if (repo_path / "next.config.js").exists() or (repo_path / "next.config.ts").exists():
        stack.append("Next.js")
    if (repo_path / "vite.config.ts").exists() or (repo_path / "vite.config.js").exists():
        stack.append("Vite")
    if (repo_path / "manage.py").exists():
        stack.append("Django")
    if list(repo_path.glob("**/fastapi*")) or list(repo_path.glob("**/app.py")):
        pass  # too noisy

    return list(dict.fromkeys(stack))  # deduplicate preserving order


def count_files(repo_path: Path) -> int:
    count = 0
    for root, dirs, files in os.walk(repo_path):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            p = Path(root) / f
            if p.suffix.lower() not in SKIP_EXTENSIONS:
                count += 1
    return count
