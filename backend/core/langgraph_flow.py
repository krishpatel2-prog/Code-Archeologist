from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock
from typing import Callable

from langgraph.graph import StateGraph, START, END

from backend.core.state import ArcheologistState
from backend.ingestion.file_scanner import scan_repo
from backend.analysis.ast_parser import parse_file
from backend.analysis.dependency_graph import (
    build_dependency_graph,
    analyze_graph,
)
from backend.llm.summarizer import summarize_file
from backend.llm.architecture import detect_architecture
from backend.analysis.impact import analyze_impact
from backend.core.wiki_builder import build_wiki
from backend.memory.vector_store import store_wiki_chunks


MAX_SUMMARIZE_WORKERS = 3

_callbacks_lock = Lock()
_progress_callbacks: dict[str, Callable[..., None]] = {}


def register_progress_callback(job_id: str, callback: Callable[..., None]) -> None:
    with _callbacks_lock:
        _progress_callbacks[job_id] = callback


def clear_progress_callback(job_id: str) -> None:
    with _callbacks_lock:
        _progress_callbacks.pop(job_id, None)


def _emit_progress(
    job_id: str | None,
    *,
    stage: str,
    progress: int,
    files_processed: int | None = None,
    total_files: int | None = None,
) -> None:
    if not job_id:
        return
    with _callbacks_lock:
        callback = _progress_callbacks.get(job_id)
    if callback:
        callback(
            stage=stage,
            progress=progress,
            files_processed=files_processed,
            total_files=total_files,
        )


# ----------------------------
# NODE 1: Initialize
# ----------------------------
def initialize(state: ArcheologistState) -> ArcheologistState:
    job_id = state.get("job_id")
    _emit_progress(job_id, stage="Scanning repository files", progress=12)

    file_tree, python_files = scan_repo(state["repo_path"])

    state["file_summaries"] = {}
    state["file_tree"] = file_tree
    state["python_files"] = python_files
    state["priority_queue"] = python_files.copy()
    state["parsed_files"] = {}
    state["dependency_graph"] = None
    state["hotspots"] = []
    state["leaf_nodes"] = []
    state["cycles"] = []

    _emit_progress(
        job_id,
        stage=f"Found {len(python_files)} Python files",
        progress=18,
        files_processed=0,
        total_files=len(python_files),
    )
    return state


# ----------------------------
# NODE 2: Parse All Files
# ----------------------------
def parse_all_files(state: ArcheologistState) -> ArcheologistState:
    job_id = state.get("job_id")
    python_files = state.get("python_files", [])
    total = len(python_files)

    _emit_progress(
        job_id,
        stage="Parsing source files",
        progress=22,
        files_processed=0,
        total_files=total,
    )

    parsed_files = {}
    for file_path in python_files:
        parsed_files[file_path] = parse_file(file_path)

    state["parsed_files"] = parsed_files
    state["priority_queue"] = []
    return state


# ----------------------------
# NODE 3: Build Graph + Metrics (once)
# ----------------------------
def build_graph(state: ArcheologistState) -> ArcheologistState:
    job_id = state.get("job_id")
    total = len(state.get("python_files", []))

    if not state.get("parsed_files"):
        return state

    _emit_progress(
        job_id,
        stage="Building dependency graph",
        progress=30,
        files_processed=0,
        total_files=total,
    )

    dependency_graph = build_dependency_graph(
        state["parsed_files"],
        state["repo_path"],
    )
    hotspots, leaf_nodes, cycles = analyze_graph(dependency_graph)

    state["dependency_graph"] = dependency_graph
    state["hotspots"] = hotspots
    state["leaf_nodes"] = leaf_nodes
    state["cycles"] = cycles
    return state


# ----------------------------
# NODE 4: Summarize Files (bounded concurrency)
# ----------------------------
def summarize_all_files(state: ArcheologistState) -> ArcheologistState:
    job_id = state.get("job_id")
    parsed_files = state.get("parsed_files", {})
    total = len(parsed_files)
    if total == 0:
        return state

    summaries = {}
    completed = 0
    _emit_progress(
        job_id,
        stage=f"Summarizing files (0/{total})",
        progress=35,
        files_processed=0,
        total_files=total,
    )

    workers = min(MAX_SUMMARIZE_WORKERS, total)
    if workers <= 1:
        for file_path, parsed_data in parsed_files.items():
            summaries[file_path] = summarize_file(file_path, parsed_data)
            completed += 1
            pct = 35 + int((completed / total) * 45)
            _emit_progress(
                job_id,
                stage=f"Summarizing files ({completed}/{total})",
                progress=pct,
                files_processed=completed,
                total_files=total,
            )
    else:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {
                executor.submit(summarize_file, file_path, parsed_data): file_path
                for file_path, parsed_data in parsed_files.items()
            }
            for future in as_completed(futures):
                file_path = futures[future]
                summaries[file_path] = future.result()
                completed += 1
                pct = 35 + int((completed / total) * 45)
                _emit_progress(
                    job_id,
                    stage=f"Summarizing files ({completed}/{total})",
                    progress=pct,
                    files_processed=completed,
                    total_files=total,
                )

    state["file_summaries"] = summaries
    return state


# ----------------------------
# NODE 5: Detect Architecture
# ----------------------------
def analyze_architecture(state: ArcheologistState) -> ArcheologistState:
    job_id = state.get("job_id")
    total = len(state.get("python_files", []))
    _emit_progress(
        job_id,
        stage="Detecting system architecture",
        progress=85,
        files_processed=total,
        total_files=total,
    )

    architecture = detect_architecture(
        state["file_summaries"],
        state["hotspots"],
        state["leaf_nodes"],
        state["cycles"],
        len(state["python_files"]),
    )
    state["architecture_summary"] = architecture
    return state


def run_impact_analysis(state: ArcheologistState) -> ArcheologistState:
    target = state.get("impact_target")

    if not target:
        return state

    result = analyze_impact(
        target,
        state["dependency_graph"],
    )

    state["impact_result"] = result
    return state


# ----------------------------
# NODE 6: Generate Wiki + Vector Index
# ----------------------------
def generate_wiki(state: ArcheologistState) -> ArcheologistState:
    job_id = state.get("job_id")
    total = len(state.get("python_files", []))
    _emit_progress(
        job_id,
        stage="Generating intelligence wiki",
        progress=92,
        files_processed=total,
        total_files=total,
    )

    wiki = build_wiki(state)
    state["wiki"] = wiki

    _emit_progress(
        job_id,
        stage="Indexing wiki for Q&A",
        progress=96,
        files_processed=total,
        total_files=total,
    )

    store_wiki_chunks(
        job_id=job_id or "manual",
        wiki=wiki,
    )

    return state


# ----------------------------
# BUILD GRAPH
# ----------------------------
builder = StateGraph(ArcheologistState)

builder.add_node("initialize", initialize)
builder.add_node("parse_all_files", parse_all_files)
builder.add_node("build_graph", build_graph)
builder.add_node("summarize_all_files", summarize_all_files)
builder.add_node("detect_architecture", analyze_architecture)
builder.add_node("generate_wiki", generate_wiki)

builder.add_edge(START, "initialize")
builder.add_edge("initialize", "parse_all_files")
builder.add_edge("parse_all_files", "build_graph")
builder.add_edge("build_graph", "summarize_all_files")
builder.add_edge("summarize_all_files", "detect_architecture")
builder.add_edge("detect_architecture", "generate_wiki")
builder.add_edge("generate_wiki", END)

graph = builder.compile()
