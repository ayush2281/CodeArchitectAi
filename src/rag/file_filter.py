from pathlib import Path
import os
ALLOWED_EXTENSIONS = {
    ".py",
    ".md",
    ".txt",
    ".json",
    ".yaml",
    ".yml",
}

ALLOWED_FILENAMES = {
    "requirements.txt",
}

EXCLUDED_DIRS = {
    ".git",
    ".venv",
    ".venv-rag",
    "venv",
    "env",
    "__pycache__",
    "node_modules",
    "dist",
    "build",
    ".next",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".chroma_cache",
    ".cache",
    "chroma_db",
    "outputs",
    "github-test-repo",
    "research",
}

SENSITIVE_KEYWORDS = (
    "secret",
    "credential",
    "password",
    "passwd",
    "token",
    "apikey",
    "api_key",
    "private_key",
    "id_rsa",
    "id_ed25519",
)

SENSITIVE_EXTENSIONS = {
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".crt",
    ".cer",
    ".der",
}

MAX_FILE_SIZE_BYTES = 200 * 1024  # 200 KB


def is_excluded_path(path: Path, root: Path) -> bool:
    """Return True if the file path is inside an excluded directory or is sensitive."""
    try:
        rel_parts = path.relative_to(root).parts
    except ValueError:
        rel_parts = path.parts

    for part in rel_parts[:-1]:
        if part in EXCLUDED_DIRS or part.endswith(".egg-info"):
            return True

    name_lower = path.name.lower()

    if name_lower == ".env" or name_lower.startswith(".env."):
        return True

    if path.suffix.lower() in SENSITIVE_EXTENSIONS:
        return True

    if any(keyword in name_lower for keyword in SENSITIVE_KEYWORDS):
        return True

    return False


def is_allowed_file(path: Path) -> bool:
    """Return True if the file extension or name is supported for RAG indexing."""
    name_lower = path.name.lower()
    if name_lower in ALLOWED_FILENAMES:
        return True
    return path.suffix.lower() in ALLOWED_EXTENSIONS


def is_binary_or_oversized(path: Path, max_bytes: int = MAX_FILE_SIZE_BYTES) -> bool:
    """Return True if the file is too large or appears to be binary."""
    try:
        size = path.stat().st_size
        if size == 0 or size > max_bytes:
            return True
        raw = path.read_bytes()
        if b"\x00" in raw:
            return True
        raw.decode("utf-8")
        return False
    except (OSError, UnicodeDecodeError):
        return True


def filter_repository_files(repo_path: str) -> tuple[list[Path], list[str]]:
    """Collect indexable files while pruning excluded directories."""
    root = Path(repo_path).resolve()

    if not root.exists():
        raise FileNotFoundError(f"Repository not found: {root}")

    included: list[Path] = []
    skipped: list[str] = []

    for current_dir, dirnames, filenames in os.walk(root, topdown=True):
        current_path = Path(current_dir)

        # Prune excluded directories before entering them.
        dirnames[:] = sorted(
            dirname
            for dirname in dirnames
            if dirname not in EXCLUDED_DIRS
            and not dirname.endswith(".egg-info")
        )

        for filename in sorted(filenames):
            path = current_path / filename

            if is_excluded_path(path, root):
                skipped.append(str(path.relative_to(root)))
                continue

            if not is_allowed_file(path):
                continue

            if is_binary_or_oversized(path):
                skipped.append(str(path.relative_to(root)))
                continue

            included.append(path)

    return included, skipped
