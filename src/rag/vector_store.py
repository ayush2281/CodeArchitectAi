import hashlib
import os
from pathlib import Path
import re

import chromadb
from chromadb.utils.embedding_functions import DefaultEmbeddingFunction
from chromadb.utils.embedding_functions.onnx_mini_lm_l6_v2 import ONNXMiniLM_L6_V2

from src.rag.chunker import CodeChunk

DEFAULT_PERSIST_DIR = os.environ.get("CHROMA_PERSIST_DIR", "./chroma_db")
ONNXMiniLM_L6_V2.DOWNLOAD_PATH = (
    Path(os.environ.get("CHROMA_CACHE_ROOT", "./.chroma_cache"))
    / "all-MiniLM-L6-v2"
)

_embedding_function: DefaultEmbeddingFunction | None = None


def get_embedding_function() -> DefaultEmbeddingFunction:
    """Return a cached lightweight ONNX embedding function (all-MiniLM-L6-v2)."""
    global _embedding_function
    if _embedding_function is None:
        _embedding_function = DefaultEmbeddingFunction()
    return _embedding_function


def get_collection_name(repo_id: str) -> str:
    """Create a deterministic, Chroma-compatible collection name for a repository."""
    digest = hashlib.sha256(repo_id.encode("utf-8")).hexdigest()[:24]
    return f"repo_{digest}"


def get_chroma_client(persist_dir: str | None = None) -> chromadb.ClientAPI:
    """Return a persistent ChromaDB client."""
    target_dir = Path(
        persist_dir or os.environ.get("CHROMA_PERSIST_DIR", DEFAULT_PERSIST_DIR)
    )
    target_dir.mkdir(parents=True, exist_ok=True)
    return chromadb.PersistentClient(path=str(target_dir))


def index_chunks(
    repo_id: str,
    chunks: list[CodeChunk],
    persist_dir: str | None = None,
    reset: bool = True,
    batch_size: int = 64,
) -> int:
    """Store code chunks and metadata in an isolated ChromaDB collection."""
    client = get_chroma_client(persist_dir)
    collection_name = get_collection_name(repo_id)
    embedding_fn = get_embedding_function()

    if reset:
        try:
            client.delete_collection(name=collection_name)
        except Exception:
            pass

    collection = client.get_or_create_collection(
        name=collection_name,
        embedding_function=embedding_fn,
        metadata={"hnsw:space": "cosine", "repo_id": repo_id},
    )

    if not chunks:
        return 0

    documents = [
        f"File: {chunk.file_path} | Type: {chunk.chunk_type} | "
        f"Symbol: {chunk.class_name + '.' if chunk.class_name else ''}"
        f"{chunk.function_name or chunk.module_name}\n{chunk.text}"
        for chunk in chunks
    ]

    metadatas = [chunk.to_metadata() for chunk in chunks]

    ids = [
        f"{collection_name}_{idx}_{hashlib.md5(doc.encode('utf-8')).hexdigest()[:8]}"
        for idx, doc in enumerate(documents)
    ]

    for start in range(0, len(documents), batch_size):
        end = start + batch_size
        collection.upsert(
            ids=ids[start:end],
            documents=documents[start:end],
            metadatas=metadatas[start:end],
        )

    return len(documents)


def _extract_file_paths(query: str) -> list[str]:
    """Extract explicit source file paths mentioned in a question."""
    matches = re.findall(
        r"(?<![\w.-])(?:[\w.-]+[\\/])+[\w.-]+\.[A-Za-z0-9]+",
        query,
    )

    return list(dict.fromkeys(
        match.replace("\\", "/") for match in matches
    ))


def _extract_symbol_names(query: str) -> list[str]:
    """Extract explicitly mentioned function and class names."""
    backticked = re.findall(r"`([A-Za-z_]\w*)`", query)
    function_calls = re.findall(r"\b([A-Za-z_]\w*)\s*\(", query)

    return list(dict.fromkeys(backticked + function_calls))


def _get_workflow_targets(query: str) -> list[tuple[str, str]]:
    """Identify implementation functions needed for RAG workflow questions."""
    q = query.lower()
    targets = []

    if any(word in q for word in ("file filter", "filter_repository", "exclude", "allowed files")):
        targets.append(("src/rag/file_filter.py", "filter_repository_files"))

    if any(word in q for word in ("chunk", "split files", "code chunks")):
        targets.extend([
            ("src/rag/chunker.py", "chunk_repository"),
            ("src/rag/chunker.py", "chunk_python_file"),
        ])

    if any(word in q for word in ("index_repository", "index_chunks", "indexing", "indexed", "chromadb", "vector db", "vector store")):
        targets.extend([
            ("src/rag/rag_pipeline.py", "index_repository"),
            ("src/rag/vector_store.py", "index_chunks"),
        ])

    if any(word in q for word in ("retriev", "similarity", "vector search", "query_chunks")):
        targets.append(("src/rag/vector_store.py", "query_chunks"))

    if any(word in q for word in ("groq", "llm", "rag pipeline", "rag workflow", "generate_rag_response", "system prompt", "context format")):
        targets.extend([
            ("src/rag/rag_pipeline.py", "_format_context"),
            ("src/rag/rag_pipeline.py", "ask_codebase"),
            ("src/analyzer/llm_client.py", "generate_rag_response"),
        ])

    return list(dict.fromkeys(targets))


def query_chunks(
    repo_id: str,
    query: str,
    top_k: int = 6,
    persist_dir: str | None = None,
) -> list[dict]:
    """Retrieve chunks using workflow, symbol, file-path, and semantic matching."""
    if top_k <= 0:
        return []

    client = get_chroma_client(persist_dir)
    collection_name = get_collection_name(repo_id)
    embedding_fn = get_embedding_function()

    try:
        collection = client.get_collection(
            name=collection_name,
            embedding_function=embedding_fn,
        )
    except Exception:
        return []

    count = collection.count()
    if count == 0:
        return []

    def make_hits(results: dict, match_type: str) -> list[dict]:
        documents = (results.get("documents") or [[]])[0]
        metadatas = (results.get("metadatas") or [[]])[0]
        distances = (results.get("distances") or [[]])[0]

        return [
            {
                "text": doc,
                "metadata": meta or {},
                "distance": float(dist) if dist is not None else 1.0,
                "match_type": match_type,
            }
            for doc, meta, dist in zip(documents, metadatas, distances)
        ]

    # 1. Retrieve all chunks for each matched workflow target.
    workflow_groups = []
    for file_path, function_name in _get_workflow_targets(query):
        try:
            results = collection.get(
                where={
                    "$and": [
                        {"file_path": file_path},
                        {"function_name": function_name},
                    ]
                },
                include=["documents", "metadatas"],
            )

            documents = results.get("documents") or []
            metadatas = results.get("metadatas") or []

            hits = [
                {
                    "text": doc,
                    "metadata": meta or {},
                    "distance": None,
                    "match_type": "workflow",
                }
                for doc, meta in zip(documents, metadatas)
            ]

            # Keep chunks in source-code order.
            hits.sort(key=lambda hit: hit["metadata"].get("start_line", 0))

            if hits:
                workflow_groups.append(hits)

        except Exception:
            continue

    # 2. Retrieve explicit symbol matches.
    symbol_hits = []
    for symbol in _extract_symbol_names(query):
        for field in ("function_name", "class_name"):
            try:
                results = collection.query(
                    query_texts=[query],
                    n_results=min(top_k, count),
                    where={field: symbol},
                    include=["documents", "metadatas", "distances"],
                )
                symbol_hits.extend(make_hits(results, "symbol"))
            except Exception:
                continue

    # 3. Retrieve explicitly mentioned file paths.
    exact_hits = []
    file_paths = _extract_file_paths(query)
    if file_paths:
        per_file_k = max(1, top_k // len(file_paths))
        for file_path in file_paths:
            normalized = re.sub(r"^\./", "", file_path)
            try:
                results = collection.query(
                    query_texts=[query],
                    n_results=min(per_file_k, count),
                    where={"file_path": normalized},
                    include=["documents", "metadatas", "distances"],
                )
                exact_hits.extend(make_hits(results, "file"))
            except Exception:
                continue

    # 4. Retrieve semantic matches.
    try:
        results = collection.query(
            query_texts=[query],
            n_results=min(top_k, count),
            include=["documents", "metadatas", "distances"],
        )
        semantic_hits = make_hits(results, "semantic")
    except Exception:
        semantic_hits = []

    # 5. Merge and deduplicate while preserving workflow targets and explicit files.
    merged_hits = []
    seen = set()

    def add_hit(hit: dict) -> bool:
        meta = hit["metadata"]
        key = (
            meta.get("file_path", ""),
            meta.get("start_line", 0),
            meta.get("end_line", 0),
        )
        if key in seen:
            return False
        seen.add(key)
        merged_hits.append(hit)
        return True

    # Preserve every chunk from matched workflow targets.
    for group in workflow_groups:
        for hit in group:
            add_hit(hit)

    # Preserve explicitly mentioned files (one or more chunks per requested file).
    for hit in exact_hits:
        add_hit(hit)

    # Add symbol and semantic matches up to top_k additional chunks.
    additional_hits = symbol_hits + semantic_hits
    added = 0
    for hit in additional_hits:
        if added >= top_k:
            break
        if add_hit(hit):
            added += 1

    return merged_hits
