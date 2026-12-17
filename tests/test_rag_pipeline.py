from pathlib import Path
from unittest.mock import patch

from src.rag.chunker import chunk_repository
from src.rag.file_filter import filter_repository_files
from src.rag.rag_pipeline import ask_codebase, compute_repo_id, index_repository
from src.rag.vector_store import query_chunks

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_file_filter_excludes_secrets_and_binaries(tmp_path):
    (tmp_path / "app.py").write_text("def hello():\n    return 'hi'\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("streamlit\n", encoding="utf-8")
    (tmp_path / ".env").write_text("GROQ_API_KEY=secret123\n", encoding="utf-8")
    (tmp_path / "secrets.json").write_text('{"token": "abc"}', encoding="utf-8")
    (tmp_path / "private.key").write_text("PRIVATE KEY", encoding="utf-8")
    (tmp_path / "image.bin").write_bytes(b"\x00\x01\x02\x03")
    venv_dir = tmp_path / ".venv"
    venv_dir.mkdir()
    (venv_dir / "ignored.py").write_text("x = 1\n", encoding="utf-8")

    included, skipped = filter_repository_files(str(tmp_path))
    included_names = {p.name for p in included}

    assert included_names == {"app.py", "README.md", "requirements.txt"}
    assert ".env" in skipped
    assert "secrets.json" in skipped
    assert "private.key" in skipped


def test_ast_chunking_preserves_metadata():
    files = [
        REPO_ROOT / "src" / "analyzer" / "repository_scanner.py",
        REPO_ROOT / "README.md",
    ]
    chunks = chunk_repository(files, REPO_ROOT, "CodeArchitectAI")

    func_chunks = [c for c in chunks if c.function_name == "find_python_files"]
    assert len(func_chunks) == 1
    chunk = func_chunks[0]
    assert chunk.chunk_type == "function"
    assert chunk.file_path == "src/analyzer/repository_scanner.py"
    assert chunk.module_name == "src.analyzer.repository_scanner"
    assert chunk.start_line >= 1
    assert chunk.end_line >= chunk.start_line


def test_rag_indexing_retrieval_and_isolation(tmp_path):
    chroma_dir = str(tmp_path / "chroma_test")

    # Build a clean copy of CodeArchitectAI src + README.md for indexing
    repo_a = tmp_path / "repo_a"
    (repo_a / "src" / "analyzer").mkdir(parents=True)
    for py_file in (REPO_ROOT / "src").rglob("*.py"):
        rel = py_file.relative_to(REPO_ROOT)
        target = repo_a / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(py_file.read_text(encoding="utf-8"), encoding="utf-8")
    (repo_a / "README.md").write_text(
        (REPO_ROOT / "README.md").read_text(encoding="utf-8"), encoding="utf-8"
    )

    # Create a second completely distinct repository B
    repo_b = tmp_path / "repo_b"
    repo_b.mkdir()
    (repo_b / "billing_engine.py").write_text(
        "def calculate_quantum_invoice(amount: float) -> float:\n"
        "    return amount * 1.18\n",
        encoding="utf-8",
    )

    summary_a = index_repository(str(repo_a), repo_name="CodeArchitectAI", persist_dir=chroma_dir)
    summary_b = index_repository(str(repo_b), repo_name="BillingApp", persist_dir=chroma_dir)

    assert summary_a["files_indexed"] >= 13
    assert summary_a["chunks_indexed"] > 10
    assert summary_b["files_indexed"] == 1

    # Query Repo A for Python file scanning
    hits_scan = query_chunks(
        summary_a["repo_id"],
        "Which function scans Python files?",
        top_k=5,
        persist_dir=chroma_dir,
    )
    assert any("repository_scanner.py" in h["metadata"]["file_path"] for h in hits_scan)
    
    # Query Repo A using an explicitly mentioned source file path
    hits_app = query_chunks(
        summary_a["repo_id"],
        "What is the responsibility of src/app.py? Explain its main functions and how it connects to the analyzer and RAG modules. Cite the source lines.",
        top_k=5,
        persist_dir=chroma_dir,
    )
    assert any(h["metadata"]["file_path"] == "src/app.py" for h in hits_app)
    
    # Verify explicit multi-file queries retrieve every requested module
    requested_paths = {
        "src/rag/file_filter.py",
        "src/rag/chunker.py",
        "src/rag/vector_store.py",
        "src/rag/rag_pipeline.py",
        "src/analyzer/llm_client.py",
    }

    hits_workflow = query_chunks(
        summary_a["repo_id"],
        (
            "Trace the RAG workflow in "
            "src/rag/file_filter.py, "
            "src/rag/chunker.py, "
            "src/rag/vector_store.py, "
            "src/rag/rag_pipeline.py, and "
            "src/analyzer/llm_client.py."
        ),
        top_k=6,
        persist_dir=chroma_dir,
    )

    retrieved_paths = {
        hit["metadata"]["file_path"] for hit in hits_workflow
    }

    assert requested_paths.issubset(retrieved_paths), (
        f"Missing requested files: {requested_paths - retrieved_paths}"
    )
    
    # Query Repo A for dependency graph creation
    hits_dep = query_chunks(
        summary_a["repo_id"],
        "Explain how build_dependency_graph creates the dependency graph",
        top_k=6,
        persist_dir=chroma_dir,
    )
    assert any("dependency_graph.py" in h["metadata"]["file_path"] for h in hits_dep)

    # Verify Repo A does NOT retrieve Repo B's billing_engine.py
    hits_isolation = query_chunks(
        summary_a["repo_id"],
        "calculate_quantum_invoice",
        top_k=5,
        persist_dir=chroma_dir,
    )
    assert all("billing_engine.py" not in h["metadata"]["file_path"] for h in hits_isolation)

    # Verify insufficient context on an unindexed repo returns honest fallback without LLM call
    empty_repo_id = compute_repo_id(str(tmp_path / "nonexistent"), "Empty")
    res_empty = ask_codebase(empty_repo_id, "What does this do?", persist_dir=chroma_dir)
    assert res_empty["insufficient_context"] is True
    assert res_empty["sources"] == []

    # Verify grounded LLM call receives retrieved source paths and returns sources
    with patch(
        "src.rag.rag_pipeline.generate_rag_response",
        return_value="find_python_files in src/analyzer/repository_scanner.py scans Python files.",
    ) as mock_llm:
        res_ask = ask_codebase(
            summary_a["repo_id"],
            "Which function scans Python files?",
            persist_dir=chroma_dir,
        )
        assert res_ask["insufficient_context"] is False
        assert len(res_ask["sources"]) >= 1
        assert "src/analyzer/repository_scanner.py" in mock_llm.call_args[0][0][-1]["content"]


def test_format_context_strips_synthetic_header_and_preserves_line_numbers():
    from src.rag.rag_pipeline import _format_context

    hits = [
        {
            "text": (
                "File: src/demo.py | Type: function | Symbol: greet\n"
                "def greet(name):\n"
                "    return f'hi {name}'"
            ),
            "metadata": {
                "file_path": "src/demo.py",
                "module_name": "src.demo",
                "chunk_type": "function",
                "function_name": "greet",
                "class_name": "",
                "start_line": 10,
                "end_line": 11,
            },
            "distance": 0.1,
            "match_type": "symbol",
        }
    ]

    formatted = _format_context(hits)
    assert "L10: def greet(name):" in formatted
    assert "L11:     return f'hi {name}'" in formatted
    assert "L10: File: src/demo.py" not in formatted


def test_workflow_targets_avoid_generic_false_positives():
    from src.rag.vector_store import _get_workflow_targets

    assert _get_workflow_targets("What is the answer to this question about src/app.py?") == []
    targets = _get_workflow_targets("Trace how chunking and ChromaDB indexing work")
    assert ("src/rag/chunker.py", "chunk_repository") in targets
    assert ("src/rag/rag_pipeline.py", "index_repository") in targets


def test_reindex_removes_stale_chunks(tmp_path):
    chroma_dir = str(tmp_path / "chroma_stale")
    repo = tmp_path / "repo"
    repo.mkdir()
    old_file = repo / "old_module.py"
    old_file.write_text("def legacy_alpha_fn():\n    return 42\n", encoding="utf-8")

    first = index_repository(str(repo), repo_name="StaleTest", persist_dir=chroma_dir)
    assert first["files_indexed"] == 1

    old_file.unlink()
    (repo / "new_module.py").write_text("def modern_beta_fn():\n    return 99\n", encoding="utf-8")

    second = index_repository(
        str(repo),
        repo_id=first["repo_id"],
        repo_name="StaleTest",
        persist_dir=chroma_dir,
    )
    assert second["files_indexed"] == 1

    hits = query_chunks(first["repo_id"], "legacy_alpha_fn", top_k=5, persist_dir=chroma_dir)
    assert all("old_module.py" not in h["metadata"]["file_path"] for h in hits)
