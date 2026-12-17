import hashlib
from pathlib import Path

from src.analyzer.llm_client import generate_rag_response
from src.rag.chunker import chunk_repository
from src.rag.file_filter import filter_repository_files
from src.rag.vector_store import index_chunks, query_chunks

MAX_DISTANCE_THRESHOLD = 0.85
MAX_CONTEXT_CHARS = 12000  # ~3,000 tokens; leaves room for prompt + history + 900 output tokens


def compute_repo_id(repo_path: str, label: str | None = None) -> str:
    """Generate a stable identifier for a repository."""
    resolved = str(Path(repo_path).resolve())
    seed = f"{label or ''}:{resolved}"
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]


def index_repository(
    repo_path: str,
    repo_id: str | None = None,
    repo_name: str | None = None,
    persist_dir: str | None = None,
) -> dict:
    """Filter, chunk, and index a repository into ChromaDB."""
    root = Path(repo_path).resolve()
    effective_name = repo_name or root.name
    effective_id = repo_id or compute_repo_id(str(root), effective_name)

    included_files, skipped_files = filter_repository_files(str(root))
    chunks = chunk_repository(included_files, root, effective_name)
    stored_count = index_chunks(
        repo_id=effective_id,
        chunks=chunks,
        persist_dir=persist_dir,
        reset=True,
    )

    return {
        "repo_id": effective_id,
        "repo_name": effective_name,
        "files_indexed": len(included_files),
        "chunks_indexed": stored_count,
        "skipped_files": skipped_files,
    }


def _strip_synthetic_header(text: str) -> str:
    """Strip the 'File: ... | Type: ... | Symbol: ...' header line prepended during indexing."""
    lines = text.splitlines()
    if lines and lines[0].startswith("File: ") and " | Type: " in lines[0] and " | Symbol: " in lines[0]:
        return "\n".join(lines[1:])
    return text


def _estimate_tokens(text: str) -> int:
    """Conservative token estimate (~4 characters per token)."""
    return max(1, (len(text) + 3) // 4)


def _format_context(hits: list[dict], max_chars: int = MAX_CONTEXT_CHARS) -> str:
    """Format retrieved chunks with accurate line numbers and two-pass budget allocation."""
    if not hits:
        return ""

    prepared = []
    for idx, hit in enumerate(hits, start=1):
        meta = hit.get("metadata", {})
        file_path = meta.get("file_path", "unknown")
        start_line = meta.get("start_line", "?")
        end_line = meta.get("end_line", "?")
        chunk_type = meta.get("chunk_type", "code")
        class_name = meta.get("class_name", "")
        function_name = meta.get("function_name", "")
        symbol = (
            f"{class_name}.{function_name}"
            if class_name and function_name
            else (function_name or class_name or meta.get("module_name", ""))
        )

        header = (
            f"[{idx}] File: {file_path} | Lines: {start_line}-{end_line} | "
            f"Type: {chunk_type} | Symbol: {symbol}"
        )

        raw_code = _strip_synthetic_header(hit.get("text", ""))
        source_lines = raw_code.splitlines()

        try:
            first_line = int(start_line)
        except (TypeError, ValueError):
            first_line = None

        numbered_lines = [
            f"L{first_line + line_idx}: {line}"
            if first_line is not None
            else f"Line {line_idx + 1}: {line}"
            for line_idx, line in enumerate(source_lines)
        ]
        full_content = "\n".join(numbered_lines)
        prepared.append((header, numbered_lines, full_content))

    # Reserve separator overhead between blocks.
    separator = "\n\n---\n\n"
    sep_overhead = len(separator) * max(0, len(prepared) - 1)
    available_total = max(400, max_chars - sep_overhead)

    # Two-pass allocation: give small chunks their full text first, then share leftover budget.
    headers_len = [len(h) + 1 for h, _, _ in prepared]
    content_lengths = [len(fc) for _, _, fc in prepared]
    allocated = [0] * len(prepared)
    total_header_len = sum(headers_len)
    content_pool = max(200, available_total - total_header_len)

    remaining_indices = set(range(len(prepared)))
    while remaining_indices:
        fair_share = content_pool // len(remaining_indices)
        satisfied = [i for i in remaining_indices if content_lengths[i] <= fair_share]
        if not satisfied:
            for i in remaining_indices:
                allocated[i] = fair_share
            break
        for i in satisfied:
            allocated[i] = content_lengths[i]
            content_pool -= content_lengths[i]
            remaining_indices.remove(i)

    blocks = []
    for (header, numbered_lines, full_content), content_budget in zip(prepared, allocated):
        if len(full_content) <= content_budget or len(numbered_lines) <= 2:
            content = full_content
        else:
            # Preserve contiguous head and tail lines instead of scattered single-line sampling.
            marker = "... [intervening source lines omitted]"
            target = max(80, content_budget - len(marker) - 4)
            head_budget = int(target * 0.7)
            tail_budget = target - head_budget

            head_lines = []
            head_used = 0
            for line in numbered_lines:
                if head_lines and head_used + len(line) + 1 > head_budget:
                    break
                head_lines.append(line)
                head_used += len(line) + 1

            tail_lines = []
            tail_used = 0
            for line in reversed(numbered_lines[len(head_lines):]):
                if tail_lines and tail_used + len(line) + 1 > tail_budget:
                    break
                tail_lines.append(line)
                tail_used += len(line) + 1
            tail_lines.reverse()

            omitted_count = len(numbered_lines) - len(head_lines) - len(tail_lines)
            if omitted_count > 0:
                content = "\n".join(head_lines + [f"... [{omitted_count} source lines omitted]"] + tail_lines)
            else:
                content = full_content

        blocks.append(f"{header}\n{content}")

    return separator.join(blocks)


def ask_codebase(
    repo_id: str,
    question: str,
    chat_history: list[dict[str, str]] | None = None,
    top_k: int = 10,
    persist_dir: str | None = None,
) -> dict:
    """Retrieve relevant code chunks and answer a question using the existing Groq/Qwen client."""
    hits = query_chunks(
        repo_id=repo_id,
        query=question,
        top_k=top_k,
        persist_dir=persist_dir,
    )

    relevant_hits = [
        hit
        for hit in hits
        if hit.get("match_type") in {"workflow", "file", "symbol"}
        or (hit.get("distance") is not None and hit["distance"] <= MAX_DISTANCE_THRESHOLD)
    ]

    if not relevant_hits:
        return {
            "answer": (
                "I could not find relevant code or documentation in the indexed repository "
                "to answer that question confidently. Try rephrasing your question or "
                "checking that the repository has been indexed."
            ),
            "sources": [],
            "insufficient_context": True,
        }

    context_text = _format_context(relevant_hits)

    system_prompt = (
        "You are CodeArchitect AI's codebase assistant. Answer the user's question "
        "strictly using the retrieved code and documentation snippets provided below.\n"
        "Rules:\n"
        "1. Base every claim on the retrieved context. Do not invent files, functions, classes, or behavior.\n"
        "2. Cite only source line numbers explicitly shown in the retrieved context. "
        "Do not claim that an excerpt contains the complete function if lines are omitted.\n"
        "3. Clearly distinguish confirmed code behavior from any inference.\n"
        "4. Some retrieved functions may be shortened excerpts. If omitted lines "
        "are necessary to explain a behavior, state that the available excerpt "
        "does not show those implementation details.\n"
        "5. Explain the answer in clear, simple language.\n"
        "6. Never assume what omitted code does; clearly state when evidence is insufficient.\n"
    )

    messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]

    # Keep only recent conversation context, preserving the beginning of each turn.
    if chat_history:
        for turn in chat_history[-2:]:
            role = turn.get("role")
            content = turn.get("content")
            if role in {"user", "assistant"} and content:
                messages.append({
                    "role": role,
                    "content": content[:1000],
                })

    messages.append(
        {
            "role": "user",
            "content": (
                f"Retrieved codebase context:\n\n{context_text}\n\n"
                f"Question: {question}"
            ),
        }
    )

    answer = generate_rag_response(messages, max_tokens=900)

    sources = []
    seen = set()
    for hit in relevant_hits:
        meta = hit.get("metadata", {})
        key = (
            meta.get("file_path", ""),
            meta.get("start_line", 0),
            meta.get("end_line", 0),
        )
        if key not in seen:
            seen.add(key)
            distance = hit.get("distance")
            sources.append({
                "file_path": meta.get("file_path", ""),
                "module_name": meta.get("module_name", ""),
                "chunk_type": meta.get("chunk_type", ""),
                "function_name": meta.get("function_name", ""),
                "class_name": meta.get("class_name", ""),
                "start_line": meta.get("start_line", 0),
                "end_line": meta.get("end_line", 0),
                "match_type": hit.get("match_type", "semantic"),
                "distance": round(float(distance), 4) if distance is not None else None,
            })

    return {
        "answer": answer,
        "sources": sources,
        "insufficient_context": False,
        "estimated_prompt_tokens": _estimate_tokens(
            "\n".join(m["content"] for m in messages)
        ),
    }
