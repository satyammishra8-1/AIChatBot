"""Parse PDF study material and index page-level chunks into ChromaDB."""

from __future__ import annotations

import re
from pathlib import Path

from database import CURRICULUM, seed_chroma_if_empty, syllabus_collection


_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_+-]*", re.IGNORECASE)
_STOP_WORDS = {
    "the", "and", "for", "with", "from", "into", "that", "this", "are",
    "was", "were", "will", "can", "you", "your", "its", "their", "which",
    "what", "when", "where", "how", "not", "than", "then", "have", "has",
    "been", "being", "also", "such", "using", "used", "use", "each", "all",
}


def _keywords(text: str) -> set[str]:
    return {
        token.lower()
        for token in _TOKEN_RE.findall(text)
        if len(token) > 2 and token.lower() not in _STOP_WORDS
    }


def _classify_chunk(chunk: str, default_node_id: str | None) -> str:
    if default_node_id in CURRICULUM:
        return default_node_id

    chunk_terms = _keywords(chunk)
    best_node = next(iter(CURRICULUM))
    best_score = -1
    for node_id, info in CURRICULUM.items():
        title_terms = _keywords(info["title"])
        summary_terms = _keywords(info["concept_summary"])
        score = (3 * len(chunk_terms & title_terms)) + len(chunk_terms & summary_terms)
        if node_id.lower() in chunk.lower():
            score += 8
        if score > best_score:
            best_node, best_score = node_id, score
    return best_node


def _split_markdown(text: str, chunk_size: int = 800, overlap: int = 120) -> list[str]:
    """Split near Markdown line/paragraph boundaries without rewriting formulas."""
    text = text.strip()
    if not text:
        return []
    chunks: list[str] = []
    start = 0
    text_length = len(text)

    while start < text_length:
        end = min(start + chunk_size, text_length)
        if end < text_length:
            floor = start + (chunk_size // 2)
            line_break = text.rfind("\n", floor, end)
            if line_break >= floor:
                end = line_break + 1
            else:
                whitespace = max(text.rfind(" ", floor, end), text.rfind("\t", floor, end))
                if whitespace >= floor:
                    end = whitespace + 1

        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= text_length:
            break

        next_start = max(start + 1, end - overlap)
        # Avoid beginning the next chunk in the middle of a Markdown line/formula.
        next_line = text.find("\n", next_start, min(end, next_start + 40))
        if next_line >= 0:
            next_start = next_line + 1
        start = next_start

    return chunks


def ingest_pdf(
    file_path: str,
    source_type: str = "notes",
    default_node_id: str | None = None,
) -> dict:
    """Extract a PDF into overlapping page chunks and upsert them into ChromaDB."""
    path = Path(file_path)
    if path.suffix.lower() != ".pdf":
        raise ValueError("Only PDF files can be ingested")
    if not path.is_file():
        raise FileNotFoundError(path)
    if syllabus_collection is None:
        raise RuntimeError("ChromaDB is unavailable; PDF chunks were not indexed")

    # Keep the baseline curriculum documents when the collection is first used.
    seed_chroma_if_empty()

    import pymupdf4llm

    page_chunks = pymupdf4llm.to_markdown(str(path), page_chunks=True)
    ids: list[str] = []
    documents: list[str] = []
    metadatas: list[dict] = []
    assigned_nodes: list[str] = []

    for page_index, page_chunk in enumerate(page_chunks, start=1):
        if isinstance(page_chunk, dict):
            page_text = page_chunk.get("text", "") or ""
            page_metadata = page_chunk.get("metadata") or {}
            page_number = int(page_metadata.get("page") or page_index)
        else:
            page_text = str(page_chunk or "")
            page_number = page_index

        for chunk_index, chunk in enumerate(_split_markdown(page_text)):
            node_id = _classify_chunk(chunk, default_node_id)
            ids.append(f"{path.stem}_p{page_number}_c{chunk_index}")
            documents.append(chunk)
            metadatas.append(
                {
                    "node_id": node_id,
                    "module": CURRICULUM[node_id]["module"],
                    "source": path.name,
                    "source_type": source_type,
                    "page": page_number,
                }
            )
            assigned_nodes.append(node_id)

    if ids:
        syllabus_collection.upsert(ids=ids, documents=documents, metadatas=metadatas)

    return {
        "filename": path.name,
        "chunks_indexed": len(ids),
        "nodes_covered": sorted(set(assigned_nodes)),
    }


def ingest_notes_directory(notes_dir: str | Path | None = None) -> list[dict]:
    directory = Path(notes_dir) if notes_dir else Path(__file__).resolve().parent / "notes"
    directory.mkdir(parents=True, exist_ok=True)
    return [ingest_pdf(str(pdf_path)) for pdf_path in sorted(directory.glob("*.pdf"))]


if __name__ == "__main__":
    summaries = ingest_notes_directory()
    if not summaries:
        print("No PDFs found in backend/notes/.")
    for summary in summaries:
        print(summary)
