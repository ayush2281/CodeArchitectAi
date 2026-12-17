import sys
from pathlib import Path
import tempfile
import zipfile

import streamlit as st

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from src.analyzer.analyze_project import analyze_project
from src.rag.rag_pipeline import ask_codebase, compute_repo_id, index_repository


st.set_page_config(
    page_title="CodeArchitect AI",
    page_icon="🏗️",
    layout="wide",
)

st.title("🏗️ CodeArchitect AI")

st.write(
    "AI-powered codebase architecture, change-impact analysis, and RAG codebase Q&A."
)

st.subheader("Repository Selection")

repo_path_input = st.text_input(
    "Repository path",
    placeholder="C:/Users/user/Projects/my-project",
)

uploaded_repo = st.file_uploader(
    "Or upload a repository ZIP",
    type=["zip"],
)

repo_path = ""
repo_label = ""

if uploaded_repo is not None:
    zip_key = f"{uploaded_repo.name}:{uploaded_repo.size}"
    if st.session_state.get("uploaded_zip_key") != zip_key:
        temp_dir = tempfile.mkdtemp()
        with zipfile.ZipFile(uploaded_repo) as zip_file:
            zip_file.extractall(temp_dir)
        st.session_state["uploaded_zip_key"] = zip_key
        st.session_state["uploaded_repo_dir"] = temp_dir
        st.session_state["uploaded_repo_name"] = Path(uploaded_repo.name).stem

    repo_path = st.session_state["uploaded_repo_dir"]
    repo_label = st.session_state["uploaded_repo_name"]

    st.info(
        f"Uploaded repository extracted to: {repo_path}"
    )

elif repo_path_input:
    repo_path = repo_path_input
    repo_label = Path(repo_path_input).name or repo_path_input
    st.info(f"Selected repository: {repo_path}")


if repo_path:
    repo_id = compute_repo_id(repo_path, repo_label)

    tab_analysis, tab_rag = st.tabs(
        [
            "📊 Architecture & Impact Analysis",
            "💬 Codebase AI Chat — Ask Your Codebase",
        ]
    )

    # =========================================================================
    # TAB 1: Existing Static Analysis & Change Impact Analysis
    # =========================================================================
    with tab_analysis:
        st.subheader("Repository Analysis")

        changed_module = st.text_input(
            "Changed module (optional)",
            placeholder="src.analyzer.repository_scanner",
        )

        changed_function = st.text_input(
            "Changed function (optional)",
            placeholder="src.analyzer.repository_scanner.find_python_files",
        )

        entry_points_input = st.text_input(
            "Entry points (optional, comma-separated)",
            placeholder="src.analyzer.analyze_project.analyze_project",
        )

        entry_points = (
            {
                entry_point.strip()
                for entry_point in entry_points_input.split(",")
                if entry_point.strip()
            }
            if entry_points_input
            else None
        )

        if changed_function and "." not in changed_function:
            changed_function = (
                f"{changed_module}.{changed_function}"
                if changed_module
                else changed_function
            )

        if st.button("Analyze Repository"):
            with st.spinner("Analyzing repository..."):
                try:
                    results = analyze_project(
                        repo_path,
                        changed_module=changed_module or None,
                        changed_function=changed_function or None,
                        entry_points=entry_points,
                    )
                    st.session_state["analysis_results"] = results
                    st.session_state["analysis_repo_id"] = repo_id
                    st.success("Analysis completed successfully.")
                except Exception as exc:
                    st.error(f"Analysis failed: {exc}")

        results = (
            st.session_state.get("analysis_results")
            if st.session_state.get("analysis_repo_id") == repo_id
            else None
        )

        if results:
            # ---------------------------------------------------------
            # Project Overview
            # ---------------------------------------------------------
            st.subheader("Project Overview")

            col1, col2, col3 = st.columns(3)
            col1.metric("Python Files", len(results["files"]))
            col2.metric("Modules", len(results["dependency_graph_nodes"]))
            col3.metric("Dependencies", len(results["dependency_graph_edges"]))

            col1, col2, col3 = st.columns(3)
            col1.metric("Functions", len(results["call_graph_nodes"]))
            col2.metric("Call Relationships", len(results["call_graph_edges"]))
            col3.metric(
                "Architecture Issues",
                results["architecture_issue_summary"]["total"],
            )

            # ---------------------------------------------------------
            # Architecture Report
            # ---------------------------------------------------------
            st.subheader("Architecture Report")

            with st.container(border=True):
                st.markdown(results["architecture_report"])

            # ---------------------------------------------------------
            # Dependency Graph
            # ---------------------------------------------------------
            st.subheader("Dependency Graph")

            graph_path = Path(results["dependency_graph_path"])

            if graph_path.exists():
                st.components.v1.html(
                    graph_path.read_text(encoding="utf-8"),
                    height=700,
                    scrolling=True,
                )
            else:
                st.warning("Dependency graph was not generated.")

            # ---------------------------------------------------------
            # Call Graph
            # ---------------------------------------------------------
            st.subheader("Call Graph")

            st.write(
                f"Call graph contains "
                f"{len(results['call_graph_nodes'])} functions and "
                f"{len(results['call_graph_edges'])} call relationships."
            )

            call_graph_path = Path(results["call_graph_path"])

            if call_graph_path.exists():
                st.components.v1.html(
                    call_graph_path.read_text(encoding="utf-8"),
                    height=700,
                    scrolling=True,
                )
            else:
                st.warning("Call graph was not generated.")

            # ---------------------------------------------------------
            # Analysis Summary
            # ---------------------------------------------------------
            st.subheader("Analysis Summary")

            col1, col2, col3, col4 = st.columns(4)
            col1.metric("Python Files", len(results["files"]))
            col2.metric("Modules", results["graph_statistics"]["nodes"])
            col3.metric("Dependencies", results["graph_statistics"]["edges"])
            col4.metric("Call Graph Edges", len(results["call_graph_edges"]))

            # ---------------------------------------------------------
            # Architecture Issues
            # ---------------------------------------------------------
            st.subheader("Architecture Issues")

            if results["architecture_issues"]:
                with st.container(border=True):
                    for issue in results["architecture_issues"]:
                        st.warning(
                            f"**{issue['severity'].upper()} — "
                            f"{issue['type']}**\n\n"
                            f"{issue['message']}"
                        )
            else:
                st.success("No architecture issues detected.")

            # ---------------------------------------------------------
            # Potentially Unreferenced Functions
            # ---------------------------------------------------------
            st.subheader("Potentially Unreferenced Functions")

            if results["unreferenced_functions"]:
                with st.container(border=True):
                    for function in results["unreferenced_functions"]:
                        st.info(
                            f"**{function['classification']}**\n\n"
                            f"`{function['function']}`\n\n"
                            f"{function['reason']}"
                        )
            else:
                st.success("No potentially unreferenced functions detected.")

            # ---------------------------------------------------------
            # Change Impact Analysis
            # ---------------------------------------------------------
            st.subheader("Change Impact Analysis")

            if results["impact_analysis"]:
                impact = results["impact_analysis"]

                if "error" in impact:
                    st.error(impact["error"])
                else:
                    col1, col2, col3 = st.columns(3)
                    col1.metric("Directly Affected", impact["summary"]["direct_count"])
                    col2.metric("Indirectly Affected", impact["summary"]["indirect_count"])
                    col3.metric("Total Affected", impact["summary"]["total_affected"])

                    if impact["direct"]:
                        st.write("**Direct impact:**")
                        for item in impact["direct"]:
                            st.info(f"`{item['module']}`\n\n{item['reason']}")

                    if impact["indirect"]:
                        st.write("**Indirect impact:**")
                        for item in impact["indirect"]:
                            st.info(f"`{item['module']}`\n\n{item['reason']}")

                    if "function_impact" in impact:
                        st.write("**Function impact:**")
                        function_impact = impact["function_impact"]

                        for item in function_impact["direct"]:
                            st.info(f"`{item['function']}`\n\n{item['reason']}")

                        for item in function_impact["indirect"]:
                            st.info(f"`{item['function']}`\n\n{item['reason']}")
            else:
                st.info("No change impact analysis requested.")

    # =========================================================================
    # TAB 2: RAG Codebase Question Answering
    # =========================================================================
    with tab_rag:
        st.subheader("Codebase AI Chat — Ask Your Codebase")
        st.caption(
            f"Active repository: **{repo_label}** | Embeddings: local ONNX (`all-MiniLM-L6-v2`) | "
            f"Vector DB: ChromaDB | Generation: Groq (`qwen/qwen3.8-27b`)"
        )

        rag_indexes = st.session_state.setdefault("rag_indexes", {})
        rag_chats = st.session_state.setdefault("rag_chats", {})
        chat_history = rag_chats.setdefault(repo_id, [])

        col_idx, col_clear = st.columns([2, 1])
        with col_idx:
            if st.button("Index / Re-index Repository", key=f"index_btn_{repo_id}"):
                with st.spinner("Filtering, chunking, and indexing codebase into ChromaDB..."):
                    try:
                        summary = index_repository(
                            repo_path=repo_path,
                            repo_id=repo_id,
                            repo_name=repo_label,
                        )
                        rag_indexes[repo_id] = summary
                        st.success(
                            f"Indexed {summary['files_indexed']} files "
                            f"into {summary['chunks_indexed']} chunks."
                        )
                    except Exception as exc:
                        st.error(f"Indexing failed: {exc}")

        with col_clear:
            if st.button("Clear Chat", key=f"clear_btn_{repo_id}"):
                rag_chats[repo_id] = []
                st.rerun()

        index_info = rag_indexes.get(repo_id)
        if index_info:
            if index_info["files_indexed"] == 0 or index_info["chunks_indexed"] == 0:
                st.warning(
                    f"No indexable source files found in **{index_info['repo_name']}** "
                    f"({index_info['files_indexed']} files, {index_info['chunks_indexed']} chunks)."
                )
            else:
                st.success(
                    f"Ready — **{index_info['repo_name']}** "
                    f"({index_info['files_indexed']} files, {index_info['chunks_indexed']} chunks indexed)."
                )
        else:
            st.info(
                "Click **Index / Re-index Repository** above, or ask a question directly to auto-index."
            )

        for message in chat_history:
            with st.chat_message(message["role"]):
                st.markdown(message["content"])
                if message.get("sources"):
                    with st.expander("Source references"):
                        for src in message["sources"]:
                            symbol = (
                                f"{src['class_name']}.{src['function_name']}"
                                if src.get("class_name") and src.get("function_name")
                                else (src.get("function_name") or src.get("class_name") or src.get("module_name"))
                            )
                            st.markdown(
                                f"- `{src['file_path']}` (lines {src['start_line']}–{src['end_line']}, "
                                f"{src['chunk_type']}: `{symbol}`)"
                            )

        question = st.chat_input(
            "Ask a question about this codebase (e.g., 'What does analyze_project.py do?')"
        )

        if question:
            if repo_id not in rag_indexes:
                with st.spinner("Indexing repository before answering..."):
                    try:
                        rag_indexes[repo_id] = index_repository(
                            repo_path=repo_path,
                            repo_id=repo_id,
                            repo_name=repo_label,
                        )
                    except Exception as exc:
                        st.error(f"Indexing failed: {exc}")
                        st.stop()

            with st.chat_message("user"):
                st.markdown(question)

            with st.chat_message("assistant"):
                with st.spinner("Retrieving relevant code and generating answer..."):
                    try:
                        result = ask_codebase(
                            repo_id=repo_id,
                            question=question,
                            chat_history=chat_history,
                        )
                        answer_text = result["answer"]
                        sources = result["sources"]
                        st.markdown(answer_text)
                        if sources:
                            with st.expander("Source references"):
                                for src in sources:
                                    symbol = (
                                        f"{src['class_name']}.{src['function_name']}"
                                        if src.get("class_name") and src.get("function_name")
                                        else (src.get("function_name") or src.get("class_name") or src.get("module_name"))
                                    )
                                    match_label = src.get("match_type", "semantic")
                                    st.markdown(
                                        f"- `{src['file_path']}` (lines {src['start_line']}–{src['end_line']}, "
                                        f"{src['chunk_type']}: `{symbol}`, match: `{match_label}`)"
                                    )
                        chat_history.append({"role": "user", "content": question})
                        chat_history.append(
                            {
                                "role": "assistant",
                                "content": answer_text,
                                "sources": sources,
                            }
                        )
                    except Exception as exc:
                        st.error(f"Could not generate answer: {exc}")