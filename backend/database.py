import os
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
import chromadb
from pymongo import MongoClient
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env", override=True)
try:
    chroma_client = chromadb.PersistentClient(path="./chroma_bcs515b")
    syllabus_collection = chroma_client.get_or_create_collection(name="bcs515b_notes")
except Exception:
    logging.exception("ChromaDB could not initialize; using curriculum summaries as context")
    chroma_client = None
    syllabus_collection = None

with open("bcs515b_dag.json", "r", encoding="utf-8") as f:
    CURRICULUM = json.load(f)

# Try MongoDB (Atlas or local); fall back to in-memory storage if unavailable.
USE_MONGO = False
_MEM_DAGS = {}
_MEM_LOGS = []

mongo_client = None
try:
    mongo_client = MongoClient(
        os.getenv("MONGO_URI", "mongodb://localhost:27017"),
        serverSelectionTimeoutMS=5000,
    )
    mongo_client.admin.command("ping")
    db = mongo_client["cognigraph_ai"]
    dags_col = db["student_dags"]
    logs_col = db["telemetry_logs"]
    USE_MONGO = True
except Exception as exc:
    logging.exception("MongoDB connection failed; using in-memory fallback: %s", exc)
    dags_col = None
    logs_col = None


def check_mongo_connection() -> bool:
    if not USE_MONGO or mongo_client is None:
        return False
    try:
        mongo_client.admin.command("ping")
        return True
    except Exception:
        return False


def get_chroma_chunk_count() -> int:
    if syllabus_collection is None:
        return 0
    try:
        return int(syllabus_collection.count())
    except Exception:
        return 0


def seed_chroma_if_empty():
    if syllabus_collection is None:
        return
    try:
        if syllabus_collection.count() == 0:
            docs, metas, ids = [], [], []
            for node_id, info in CURRICULUM.items():
                docs.append(f"{info['title']} (Module {info['module']}): {info['concept_summary']}")
                metas.append({"node_id": node_id, "module": info["module"]})
                ids.append(f"seed_{node_id}")
            syllabus_collection.add(documents=docs, metadatas=metas, ids=ids)
    except Exception:
        logging.exception("ChromaDB syllabus seeding failed; using curriculum summaries as context")


def warm_chroma_embeddings():
    """Load Chroma's default embedding function once during backend startup."""
    if syllabus_collection is None:
        return
    try:
        seed_chroma_if_empty()
        if syllabus_collection.count():
            syllabus_collection.query(
                query_texts=["embedding model warmup"],
                n_results=1,
                include=["documents"],
            )
    except Exception:
        logging.exception("ChromaDB embedding warmup failed; first retrieval may initialize the model")


def full_curriculum_context() -> str:
    """Return all indexed curriculum and uploaded context for baseline telemetry."""
    if syllabus_collection is None:
        return "\n\n".join(
            f"{info['title']} (Module {info['module']}): {info['concept_summary']}"
            for info in CURRICULUM.values()
        )
    try:
        seed_chroma_if_empty()
        return "\n\n".join(syllabus_collection.get(include=["documents"]).get("documents", []))
    except Exception:
        logging.exception("Could not read full ChromaDB context for token baseline")
        return "\n\n".join(info["concept_summary"] for info in CURRICULUM.values())


def retrieve_node_context(node_id: str, query: str, top_k: int = 4) -> str:
    try:
        seed_chroma_if_empty()
        if syllabus_collection is not None:
            n_results = min(top_k, max(1, syllabus_collection.count()))
            results = syllabus_collection.query(
                query_texts=[query],
                n_results=n_results,
                where={"node_id": node_id},
                include=["documents", "metadatas", "distances"],
            )
            chunks = results.get("documents", [[]])[0]
            metadata = results.get("metadatas", [[]])[0]
            distances = results.get("distances", [[]])[0]
            node_context = _format_retrieved_chunks(chunks, metadata)

            # Dynamic topics may not map cleanly to the BCS515B node filter.
            # If the best node-filtered match is weak, try uploaded notes/textbooks
            # across all topics, using the stored source metadata to exclude seed docs.
            low_relevance = not chunks or (distances and min(distances) > 1.5)
            if low_relevance:
                uploaded = syllabus_collection.query(
                    query_texts=[query],
                    n_results=n_results,
                    where={"source_type": {"$in": ["notes", "textbook"]}},
                    include=["documents", "metadatas", "distances"],
                )
                uploaded_chunks = uploaded.get("documents", [[]])[0]
                uploaded_metadata = uploaded.get("metadatas", [[]])[0]
                uploaded_distances = uploaded.get("distances", [[]])[0]
                if uploaded_chunks and (
                    not uploaded_distances or min(uploaded_distances) <= 1.5
                ):
                    return _format_retrieved_chunks(uploaded_chunks, uploaded_metadata)

            if node_context:
                return node_context
    except Exception:
        logging.exception("ChromaDB syllabus query failed; using curriculum summary for %s", node_id)
    return CURRICULUM[node_id]["concept_summary"]


def _format_retrieved_chunks(chunks: list, metadatas: list) -> str:
    formatted = []
    for index, chunk in enumerate(chunks):
        metadata = metadatas[index] if index < len(metadatas) else {}
        source = metadata.get("source")
        if source:
            page = metadata.get("page")
            citation = f"Source: {source}" + (f" | page {page}" if page else "")
            formatted.append(f"{citation}\n{chunk}")
        else:
            formatted.append(chunk)
    return "\n\n".join(formatted)


def get_or_create_student_dag(student_id: str) -> dict:
    if USE_MONGO:
        record = dags_col.find_one({"student_id": student_id}, {"_id": 0})
        if record:
            return record
    elif student_id in _MEM_DAGS:
        return _MEM_DAGS[student_id]

    nodes_state = {
        node_id: {
            "title": info["title"],
            "module": info["module"],
            "prereqs": info["prereqs"],
            "mastery": 0.20,
            "error_streak": 0,
            "status": "active" if node_id == "M3_ASTAR" else "pending",
        }
        for node_id, info in CURRICULUM.items()
    }
    record = {
        "student_id": student_id,
        "active_node": "M3_ASTAR",
        "nodes": nodes_state,
    }
    if USE_MONGO:
        dags_col.insert_one(record.copy())
    else:
        _MEM_DAGS[student_id] = record
    return record


def save_student_dag(student_id: str, dag_doc: dict):
    if USE_MONGO:
        dags_col.update_one({"student_id": student_id}, {"$set": dag_doc}, upsert=True)
    else:
        _MEM_DAGS[student_id] = dag_doc


def log_patent_telemetry(entry: dict):
    entry["timestamp"] = datetime.now(timezone.utc).isoformat()
    if USE_MONGO:
        logs_col.insert_one(entry)
    else:
        _MEM_LOGS.append(entry)


def reset_student_records(student_id: str):
    if USE_MONGO:
        dags_col.delete_one({"student_id": student_id})
        logs_col.delete_many({"student_id": student_id})
    else:
        _MEM_DAGS.pop(student_id, None)
        _MEM_LOGS[:] = [x for x in _MEM_LOGS if x.get("student_id") != student_id]


def fetch_student_logs(student_id: str) -> list:
    if USE_MONGO:
        return list(logs_col.find({"student_id": student_id}, {"_id": 0}))
    return [x for x in _MEM_LOGS if x.get("student_id") == student_id]
