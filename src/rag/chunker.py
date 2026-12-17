import ast
from dataclasses import dataclass, asdict
from pathlib import Path

DEFAULT_MAX_CHARS = 2200
DEFAULT_OVERLAP_LINES = 5


@dataclass
class CodeChunk:
    text: str
    repo_name: str
    file_path: str
    module_name: str
    chunk_type: str
    start_line: int
    end_line: int
    function_name: str = ""
    class_name: str = ""

    def to_metadata(self) -> dict[str, str | int]:
        return {
            "repo_name": self.repo_name,
            "file_path": self.file_path,
            "module_name": self.module_name,
            "chunk_type": self.chunk_type,
            "function_name": self.function_name,
            "class_name": self.class_name,
            "start_line": self.start_line,
            "end_line": self.end_line,
        }


def _to_module_name(rel_path: Path) -> str:
    if rel_path.suffix != ".py":
        return str(rel_path).replace("\\", "/")
    module = str(rel_path.with_suffix("")).replace("\\", ".").replace("/", ".")
    if module.endswith(".__init__"):
        module = module[:-9]
    return module


def _split_large_block(
    lines: list[str],
    base_start_line: int,
    repo_name: str,
    file_path: str,
    module_name: str,
    chunk_type: str,
    function_name: str = "",
    class_name: str = "",
    max_chars: int = DEFAULT_MAX_CHARS,
    overlap_lines: int = DEFAULT_OVERLAP_LINES,
) -> list[CodeChunk]:
    """Split a large block of lines into bounded chunks while preserving line numbers."""
    full_text = "\n".join(lines)
    if len(full_text) <= max_chars:
        return [
            CodeChunk(
                text=full_text,
                repo_name=repo_name,
                file_path=file_path,
                module_name=module_name,
                chunk_type=chunk_type,
                start_line=base_start_line,
                end_line=base_start_line + len(lines) - 1,
                function_name=function_name,
                class_name=class_name,
            )
        ]

    chunks: list[CodeChunk] = []
    idx = 0
    total = len(lines)

    while idx < total:
        current_lines: list[str] = []
        current_len = 0
        start_idx = idx

        while idx < total:
            line = lines[idx]
            added = len(line) + 1
            if current_lines and current_len + added > max_chars:
                break
            current_lines.append(line)
            current_len += added
            idx += 1

        chunks.append(
            CodeChunk(
                text="\n".join(current_lines),
                repo_name=repo_name,
                file_path=file_path,
                module_name=module_name,
                chunk_type=chunk_type,
                start_line=base_start_line + start_idx,
                end_line=base_start_line + idx - 1,
                function_name=function_name,
                class_name=class_name,
            )
        )

        if idx < total and overlap_lines > 0:
            idx = max(start_idx + 1, idx - overlap_lines)

    return chunks


def chunk_python_file(
    file_path: Path,
    project_root: Path,
    repo_name: str,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> list[CodeChunk]:
    """Chunk a Python file by AST definitions (functions, classes, methods, module code)."""
    rel_path = file_path.relative_to(project_root)
    rel_str = str(rel_path).replace("\\", "/")
    module_name = _to_module_name(rel_path)

    source = file_path.read_text(encoding="utf-8")
    lines = source.splitlines()
    if not lines:
        return []

    try:
        tree = ast.parse(source, filename=str(file_path))
    except SyntaxError:
        return _split_large_block(
            lines=lines,
            base_start_line=1,
            repo_name=repo_name,
            file_path=rel_str,
            module_name=module_name,
            chunk_type="module",
            max_chars=max_chars,
        )

    chunks: list[CodeChunk] = []
    covered_lines: set[int] = set()

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            start = node.lineno
            end = node.end_lineno or node.lineno
            covered_lines.update(range(start, end + 1))
            block_lines = lines[start - 1 : end]
            chunks.extend(
                _split_large_block(
                    lines=block_lines,
                    base_start_line=start,
                    repo_name=repo_name,
                    file_path=rel_str,
                    module_name=module_name,
                    chunk_type="function",
                    function_name=node.name,
                    max_chars=max_chars,
                )
            )
        elif isinstance(node, ast.ClassDef):
            class_start = node.lineno
            class_end = node.end_lineno or node.lineno
            covered_lines.update(range(class_start, class_end + 1))

            methods = [
                child
                for child in node.body
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
            ]

            if not methods or sum(len(l) + 1 for l in lines[class_start - 1 : class_end]) <= max_chars:
                chunks.extend(
                    _split_large_block(
                        lines=lines[class_start - 1 : class_end],
                        base_start_line=class_start,
                        repo_name=repo_name,
                        file_path=rel_str,
                        module_name=module_name,
                        chunk_type="class",
                        class_name=node.name,
                        max_chars=max_chars,
                    )
                )
            else:
                first_method_start = methods[0].lineno
                if first_method_start > class_start:
                    header_lines = lines[class_start - 1 : first_method_start - 1]
                    if any(line.strip() for line in header_lines):
                        chunks.extend(
                            _split_large_block(
                                lines=header_lines,
                                base_start_line=class_start,
                                repo_name=repo_name,
                                file_path=rel_str,
                                module_name=module_name,
                                chunk_type="class",
                                class_name=node.name,
                                max_chars=max_chars,
                            )
                        )
                for method in methods:
                    m_start = method.lineno
                    m_end = method.end_lineno or method.lineno
                    chunks.extend(
                        _split_large_block(
                            lines=lines[m_start - 1 : m_end],
                            base_start_line=m_start,
                            repo_name=repo_name,
                            file_path=rel_str,
                            module_name=module_name,
                            chunk_type="method",
                            function_name=method.name,
                            class_name=node.name,
                            max_chars=max_chars,
                        )
                    )

    # Collect top-level module statements (imports, constants, entrypoint blocks)
    module_line_indices = [
        i for i in range(1, len(lines) + 1) if i not in covered_lines and lines[i - 1].strip()
    ]
    if module_line_indices:
        # Group contiguous non-covered regions
        groups: list[tuple[int, int]] = []
        g_start = module_line_indices[0]
        g_prev = module_line_indices[0]
        for line_no in module_line_indices[1:]:
            if line_no - g_prev <= 3:
                g_prev = line_no
            else:
                groups.append((g_start, g_prev))
                g_start = line_no
                g_prev = line_no
        groups.append((g_start, g_prev))

        for g_start, g_end in groups:
            chunks.extend(
                _split_large_block(
                    lines=lines[g_start - 1 : g_end],
                    base_start_line=g_start,
                    repo_name=repo_name,
                    file_path=rel_str,
                    module_name=module_name,
                    chunk_type="module",
                    max_chars=max_chars,
                )
            )

    return chunks


def chunk_text_or_doc_file(
    file_path: Path,
    project_root: Path,
    repo_name: str,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> list[CodeChunk]:
    """Chunk markdown, text, or configuration files by sections/lines."""
    rel_path = file_path.relative_to(project_root)
    rel_str = str(rel_path).replace("\\", "/")
    module_name = _to_module_name(rel_path)

    content = file_path.read_text(encoding="utf-8")
    lines = content.splitlines()
    if not lines:
        return []

    if file_path.suffix.lower() == ".md":
        sections: list[tuple[int, list[str]]] = []
        current_start = 1
        current_lines: list[str] = []

        for idx, line in enumerate(lines, start=1):
            if line.lstrip().startswith("#") and current_lines:
                sections.append((current_start, current_lines))
                current_start = idx
                current_lines = [line]
            else:
                current_lines.append(line)

        if current_lines:
            sections.append((current_start, current_lines))

        chunks: list[CodeChunk] = []
        for start_line, sec_lines in sections:
            if not any(l.strip() for l in sec_lines):
                continue
            chunks.extend(
                _split_large_block(
                    lines=sec_lines,
                    base_start_line=start_line,
                    repo_name=repo_name,
                    file_path=rel_str,
                    module_name=module_name,
                    chunk_type="documentation",
                    max_chars=max_chars,
                )
            )
        return chunks

    return _split_large_block(
        lines=lines,
        base_start_line=1,
        repo_name=repo_name,
        file_path=rel_str,
        module_name=module_name,
        chunk_type="config",
        max_chars=max_chars,
    )


def chunk_repository(
    files: list[Path],
    project_root: Path,
    repo_name: str,
) -> list[CodeChunk]:
    """Chunk all filtered files in a repository."""
    all_chunks: list[CodeChunk] = []
    for file_path in files:
        if file_path.suffix.lower() == ".py":
            all_chunks.extend(chunk_python_file(file_path, project_root, repo_name))
        else:
            all_chunks.extend(chunk_text_or_doc_file(file_path, project_root, repo_name))
    return all_chunks
