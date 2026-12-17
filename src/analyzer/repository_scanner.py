
from pathlib import Path

EXCLUDED_DIRS = {
    ".venv",
    ".venv-rag",
    "venv",
    "env",
    ".git",
    "__pycache__",
    "node_modules",
    "dist",
    "build",
    ".next",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "chroma_db",
    "outputs",
    "github-test-repo",
    "research",
}


def find_python_files(repo_path: str) -> list[Path]:
    """Find Python files while ignoring generated/dependency directories."""
    root = Path(repo_path)

    if not root.exists():
        raise FileNotFoundError(f"Repository not found: {root}")

    python_files = []

    for path in root.rglob("*.py"):
        if any(part in EXCLUDED_DIRS for part in path.relative_to(root).parts[:-1]):
            continue

        python_files.append(path)

    return python_files
