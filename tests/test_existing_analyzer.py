import io
import zipfile
from pathlib import Path
from unittest.mock import patch

from src.analyzer.analyze_project import analyze_project
from src.analyzer.architecture_analysis import (
    analyze_dependencies,
    find_circular_dependencies,
    find_high_connectivity_modules,
)
from src.analyzer.architecture_issues import (
    detect_architecture_issues,
    summarize_architecture_issues,
)
from src.analyzer.ast_parser import extract_definitions, extract_imports, parse_python_file
from src.analyzer.call_graph import build_call_graph
from src.analyzer.dead_code import find_potentially_unreferenced_functions
from src.analyzer.dependency_graph import build_dependency_graph
from src.analyzer.impact_analysis import explain_impact
from src.analyzer.repository_scanner import find_python_files

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_scanner_and_ast_parser():
    files = find_python_files(str(REPO_ROOT / "src"))
    assert len(files) >= 13

    scanner_file = REPO_ROOT / "src" / "analyzer" / "repository_scanner.py"
    tree = parse_python_file(scanner_file)
    imports = extract_imports(tree)
    defs = extract_definitions(tree)

    assert ("pathlib", 0) in imports
    assert "find_python_files" in defs["functions"]


def test_dependency_call_dead_code_and_impact_analysis():
    files = find_python_files(str(REPO_ROOT / "src"))
    # Simulate root at REPO_ROOT so module names match src.analyzer.*
    src_files = [f for f in files]

    dep_graph = build_dependency_graph(src_files, REPO_ROOT)
    assert "src.analyzer.analyze_project" in dep_graph.nodes
    assert "src.analyzer.repository_scanner" in dep_graph.nodes

    dep_analysis = analyze_dependencies(dep_graph)
    high_conn = find_high_connectivity_modules(dep_analysis)
    cycles = find_circular_dependencies(dep_graph)
    issues = detect_architecture_issues(dep_graph, dep_analysis, cycles, high_conn)
    summary = summarize_architecture_issues(issues)

    assert summary["total"] == len(issues)

    call_graph = build_call_graph(src_files, REPO_ROOT)
    assert "src.analyzer.repository_scanner.find_python_files" in call_graph.nodes

    entry_points = {
        "src.analyzer.analyze_project.analyze_project",
        "src.analyzer.architecture_report.generate_architecture_report",
    }
    unreferenced = find_potentially_unreferenced_functions(call_graph, entry_points=entry_points)
    assert isinstance(unreferenced, list)

    impact = explain_impact(
        dep_graph,
        "src.analyzer.repository_scanner",
        call_graph,
        "src.analyzer.repository_scanner.find_python_files",
    )
    assert impact["summary"]["direct_count"] >= 1
    assert any(item["module"] == "src.analyzer.analyze_project" for item in impact["direct"])


def test_analyze_project_from_extracted_zip(tmp_path):
    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w") as zf:
        for py_file in (REPO_ROOT / "src").rglob("*.py"):
            zf.write(py_file, arcname=str(py_file.relative_to(REPO_ROOT)))
    zip_buffer.seek(0)

    extract_dir = tmp_path / "extracted_repo"
    with zipfile.ZipFile(zip_buffer) as zf:
        zf.extractall(extract_dir)

    with patch(
        "src.analyzer.analyze_project.generate_architecture_report",
        return_value="Mocked architecture report",
    ):
        results = analyze_project(
            str(extract_dir),
            changed_module="src.analyzer.repository_scanner",
            changed_function="src.analyzer.repository_scanner.find_python_files",
        )

    assert len(results["files"]) >= 13
    assert Path(results["dependency_graph_path"]).exists()
    assert Path(results["call_graph_path"]).exists()
    assert results["impact_analysis"]["summary"]["total_affected"] >= 1
    assert results["architecture_report"] == "Mocked architecture report"
