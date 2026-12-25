import os
import time
import math
import re
import logging
import shutil
import json
import io
from pathlib import Path
from fastapi import FastAPI
from fastapi import File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from pydantic import BaseModel, Field
from typing import Literal
from openai import OpenAI, OpenAIError
from dotenv import load_dotenv

from database import (
    CURRICULUM,
    get_or_create_student_dag,
    save_student_dag,
    retrieve_node_context,
    log_patent_telemetry,
    reset_student_records,
    fetch_student_logs,
    full_curriculum_context,
    warm_chroma_embeddings,
    check_mongo_connection,
    get_chroma_chunk_count,
)
from ingest import ingest_pdf
from engine import (
    compute_cli_and_state,
    update_dag_and_route,
    verify_no_leak,
    build_compressed_prompt,
    estimate_full_context_tokens,
    is_syllabus_related,
    is_pyq_request,
    get_relevant_pyqs,
)

load_dotenv()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
LLM_API_KEY = os.getenv("LLM_API_KEY")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
RESOLVED_API_KEY = GEMINI_API_KEY or LLM_API_KEY or OPENAI_API_KEY
LLM_BASE_URL = os.getenv("LLM_BASE_URL") or None
OPENAI_MODEL = os.getenv("OPENAI_MODEL") or (
    "gemini-3.5-flash-lite" if GEMINI_API_KEY else "gpt-4o-mini"
)


def _configured_fallback_models() -> list[str]:
    configured = os.getenv("LLM_FALLBACK_MODELS")
    if configured is None:
        return ["gemini-3.5-flash", "gemini-3.5-flash-lite"] if GEMINI_API_KEY else []
    try:
        parsed = json.loads(configured)
        values = parsed if isinstance(parsed, list) else [parsed]
    except json.JSONDecodeError:
        values = configured.split(",")
    return [str(model).strip() for model in values if str(model).strip()]


LLM_FALLBACK_MODELS = _configured_fallback_models()
if GEMINI_API_KEY:
    LLM_PROVIDER = "gemini"
elif LLM_API_KEY or LLM_BASE_URL:
    LLM_PROVIDER = "openai_compatible"
elif OPENAI_API_KEY:
    LLM_PROVIDER = "openai"
else:
    LLM_PROVIDER = "unconfigured"
client = None
if RESOLVED_API_KEY:
    try:
        client = OpenAI(api_key=RESOLVED_API_KEY, base_url=LLM_BASE_URL)
    except OpenAIError as exc:
        logging.warning("LLM client unavailable (%s): %s; local tutor synthesis will answer requests.", type(exc).__name__, exc)
else:
    logging.warning("No LLM API key is configured; local tutor synthesis will answer requests.")

app = FastAPI(title="COGNIGRAPH-AI BCS515B Backend")

from voice_teacher import router as voice_call_router

app.include_router(voice_call_router)


@app.on_event("startup")
def warm_retrieval_model():
    warm_chroma_embeddings()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _openai_error_code(exc: Exception) -> str:
    code = getattr(exc, "code", None)
    if not code and isinstance(exc, OpenAIError):
        body = getattr(exc, "body", None)
        if isinstance(body, dict):
            error = body.get("error", body)
            if isinstance(error, dict):
                code = error.get("code") or error.get("type")
    if code:
        normalized = re.sub(r"[^a-z0-9_]+", "_", str(code).lower()).strip("_")
        return normalized[:48] or "openai_error"
    if type(exc).__name__ == "AuthenticationError":
        return "invalid_api_key"
    if type(exc).__name__ == "RateLimitError":
        return "insufficient_quota"
    if isinstance(exc, RuntimeError):
        return "client_unavailable"
    return "openai_error"


def _is_gemini_transient_error(exc: Exception) -> bool:
    if LLM_PROVIDER != "gemini":
        return False
    status_code = getattr(exc, "status_code", None)
    if status_code in {429, 503}:
        return True
    return type(exc).__name__ in {"RateLimitError", "InternalServerError"}


@app.get("/health")
def health_check():
    openai_valid = False
    openai_error = None
    if RESOLVED_API_KEY and client is not None:
        try:
            client.models.list()
            openai_valid = True
        except OpenAIError as exc:
            openai_error = _openai_error_code(exc)
            logging.warning("OpenAI health check failed: %s: %s", type(exc).__name__, exc)
    elif not RESOLVED_API_KEY:
        openai_error = "missing_api_key"
    else:
        openai_error = "client_unavailable"

    return {
        "mongo_connected": check_mongo_connection(),
        "chroma_chunks": get_chroma_chunk_count(),
        "openai_configured": openai_valid,
        "openai_error": openai_error,
        "provider": LLM_PROVIDER,
        "active_model": OPENAI_MODEL,
    }


@app.get("/curriculum-nodes")
def get_curriculum_nodes():
    return [
        {"node_id": node_id, "title": info["title"], "module": info["module"]}
        for node_id, info in CURRICULUM.items()
    ]


@app.post("/upload-pdf")
def upload_pdf(
    file: UploadFile = File(...),
    source_type: str = Form("notes"),
    node_id: str = Form(""),
):
    original_name = file.filename or ""
    safe_name = Path(original_name.replace("\\", "/")).name
    if not safe_name or Path(safe_name).suffix.lower() != ".pdf":
        raise HTTPException(status_code=400, detail="Please upload a PDF file.")

    notes_dir = Path(__file__).resolve().parent / "notes"
    notes_dir.mkdir(parents=True, exist_ok=True)
    destination = notes_dir / safe_name
    try:
        with destination.open("wb") as output_file:
            shutil.copyfileobj(file.file, output_file)
        return ingest_pdf(
            str(destination),
            source_type=source_type,
            default_node_id=node_id.strip() or None,
        )
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logging.exception("PDF ingestion failed for %s", safe_name)
        raise HTTPException(status_code=500, detail=f"PDF ingestion failed: {exc}") from exc


class ChatRequest(BaseModel):
    student_id: str = "demo_student_1"
    message: str
    answer_mode: Literal["learn", "vtu_exam"] = "learn"
    marks: Literal[5, 8, 10] | None = None
    language: Literal["auto", "en", "kn", "hi", "ta", "te"] = "en"
    history: list[dict] = Field(default_factory=list, max_length=4)
    dwell_ms: int = 4000
    backspace_count: int = 0
    turn_number: int = 1


class TTSRequest(BaseModel):
    text: str
    language: str = "auto"


LANGUAGE_NAMES = {
    "kn": "Kannada",
    "hi": "Hindi",
    "ta": "Tamil",
    "te": "Telugu",
}
LANGUAGE_SCRIPT_RANGES = {
    "kn": (0x0C80, 0x0CFF),
    "hi": (0x0900, 0x097F),
    "ta": (0x0B80, 0x0BFF),
    "te": (0x0C00, 0x0C7F),
}


def _detect_language(message: str) -> str | None:
    for language, (start, end) in LANGUAGE_SCRIPT_RANGES.items():
        if any(start <= ord(char) <= end for char in message):
            return language
    return None


ROMANIZED_LANGUAGE_MARKERS = {
    "kn": re.compile(r"\b(?:andre|andara|yenu|enu|hege|vivarisi|tilisi|bagge)\b", re.IGNORECASE),
    "hi": re.compile(r"\b(?:kya|hai|kaise|samjhao|batao|kyu|aur)\b", re.IGNORECASE),
    "ta": re.compile(r"\b(?:enna|epdi|sollunga|vilakkam)\b", re.IGNORECASE),
    "te": re.compile(r"\b(?:enti|ela|cheppandi|gurinchi)\b", re.IGNORECASE),
}


def _resolve_language(message: str, requested_lang: str) -> str:
    requested = (requested_lang or "auto").strip().lower()
    if requested in {"kn", "hi", "ta", "te"}:
        return requested

    script_language = _detect_language(message)
    if script_language:
        return script_language

    has_latin_text = bool(re.search(r"[A-Za-z]", message or ""))
    if has_latin_text:
        marker_scores = {
            language: len(marker_pattern.findall(message))
            for language, marker_pattern in ROMANIZED_LANGUAGE_MARKERS.items()
        }
        best_language = max(marker_scores, key=marker_scores.get)
        if marker_scores[best_language]:
            return best_language

    if requested == "auto" and has_latin_text and client is not None:
        try:
            response = client.chat.completions.create(
                model=OPENAI_MODEL,
                messages=[
                    {
                        "role": "system",
                        "content": "Identify the language of this short user message. Return exactly one code: en, kn, hi, ta, or te. Treat Latin-script Kannada/Hindi/Tamil/Telugu as their language, not English.",
                    },
                    {"role": "user", "content": message[:500]},
                ],
                temperature=0,
                max_tokens=4,
                timeout=2.0,
            )
            result = (response.choices[0].message.content or "").strip().lower().strip("`'\" .\n\r")
            if result in {"en", "kn", "hi", "ta", "te"}:
                return result
        except Exception as exc:
            logging.info("Auto language classification unavailable (%s); defaulting to English.", type(exc).__name__)

    return "en"


def _clean_tts_text(text: str) -> str:
    cleaned = (text or "").replace("**", "")
    cleaned = re.sub(r"(?m)^\s*#{1,6}\s*", "", cleaned)
    cleaned = re.sub(r"(?m)^\s*[-*]\s+", "", cleaned)
    cleaned = cleaned.replace("•", " ").replace("`", "").replace("_", "")
    cleaned = re.sub(
        r"f\s*\(\s*n\s*\)\s*=\s*g\s*\(\s*n\s*\)\s*\+\s*h\s*\(\s*n\s*\)",
        "f of n equals g of n plus h of n",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\bA\s*\*", "A star", cleaned)
    cleaned = re.sub(r"\bO\s*\(\s*1\s*\)", "O of 1", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bO\s*\(\s*N\s*\)", "O of N", cleaned, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", cleaned).strip()


@app.post("/api/tts")
def synthesize_speech(req: TTSRequest):
    clean_text = _clean_tts_text(req.text)
    if not clean_text:
        raise HTTPException(status_code=400, detail="Text is required for speech synthesis.")

    supported_languages = {"en", "kn", "hi", "ta", "te"}
    requested_language = (req.language or "auto").lower().split("-")[0]
    detected_language = _detect_language(clean_text)
    effective_language = requested_language if requested_language in supported_languages else None
    if requested_language == "auto":
        effective_language = detected_language or "en"
    elif detected_language and detected_language != effective_language:
        effective_language = detected_language
    effective_language = effective_language or "en"

    try:
        from gtts import gTTS
    except ImportError as exc:
        raise HTTPException(status_code=503, detail="Backend TTS is unavailable; install gTTS.") from exc

    try:
        audio_buffer = io.BytesIO()
        gTTS(
            text=clean_text,
            lang=effective_language,
            tld="co.in" if effective_language == "en" else "com",
        ).write_to_fp(audio_buffer)
        return Response(content=audio_buffer.getvalue(), media_type="audio/mpeg")
    except Exception as exc:
        logging.exception("Backend TTS synthesis failed for language %s: %s", effective_language, exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc


def _has_native_script(text: str, language: str) -> bool:
    script_range = LANGUAGE_SCRIPT_RANGES.get(language)
    return bool(script_range and any(script_range[0] <= ord(char) <= script_range[1] for char in text or ""))


def _normalize_query_to_english(message: str, language: str) -> str:
    """Translate a localized query for English-only topic routing and retrieval."""
    if language == "en" or client is None:
        return message
    try:
        response = client.chat.completions.create(
            model=OPENAI_MODEL,
            messages=[
                {"role": "system", "content": "Translate the student's message into clear English for topic routing and textbook retrieval; preserve technical AI terms."},
                {"role": "user", "content": f"Language: {LANGUAGE_NAMES.get(language, language)}\nMessage: {message}"},
            ],
            temperature=0,
            max_tokens=120,
        )
        translated = response.choices[0].message.content
        return translated.strip() if translated and translated.strip() else message
    except Exception as exc:
        logging.info("Query translation unavailable (%s); using original message.", type(exc).__name__)
        return message


class SelectNodeRequest(BaseModel):
    student_id: str = "demo_student_1"
    node_id: str


class TutorStructuredOutput(BaseModel):
    is_student_correct: bool = Field(description="True only if the student correctly answered the prior question.")
    has_misconception: bool = Field(description="True if the student stated a conceptual error.")
    misconception_tag: str = Field(description="Short tag like 'overestimate_heuristic' or 'none'.")
    contains_final_answer: bool = Field(description="True if either response field reveals an answer that must be withheld.")
    core_definition: str = Field(description="For conceptual requests, 1-2 warm, concise definition sentences; otherwise empty.")
    key_exam_points: list[str] = Field(description="For conceptual requests, 3-6 distinct exam-ready component bullets; otherwise empty.")
    concrete_example: str = Field(description="For conceptual requests, one short intuitive real-world example; otherwise empty.")
    style_response: str = Field(description="For easy, analogy, step-by-step, or comparison requests, the requested answer structure; otherwise empty. Keep explanations grounded and never reveal a withheld solution.")
    socratic_reply: str = Field(description="Exactly one Socratic understanding question, or one Socratic question for assessment turns.")


TOPIC_ALIASES = {
    "M1_AGENTS": ("ai", "artificial intelligence", "agent", "intelligent agent", "rational agent"),
    "M1_PEAS": ("peas", "task environment", "sensors", "actuators"),
    "M2_STATE": ("state space", "search problem", "initial state", "goal test"),
    "M2_BFS_DFS": ("breadth first", "bfs", "depth first", "dfs"),
    "M2_UCS_IDS": ("uniform cost", "ucs", "iterative deepening", "ids"),
    "M3_HEURISTIC": ("heuristic", "admissibility", "admissible", "h(n)"),
    "M3_ASTAR": ("a*", "astar", "a-star", "evaluation function", "f(n)"),
    "M3_LOCAL": ("hill climbing", "simulated annealing", "local search"),
    "M4_PROP_LOGIC": ("propositional logic", "modus ponens", "propositions"),
    "M4_WUMPUS": ("wumpus", "knowledge based agent", "knowledge base"),
    "M4_FOL_SYNTAX": ("first order logic", "fol", "quantifier"),
    "M4_UNIFY": ("unification", "mgu", "forward chaining"),
    "M5_BACKWARD": ("backward chaining",),
    "M5_RESOLUTION": ("resolution", "cnf", "refutation"),
    "M5_PLANNING": ("classical planning", "strips", "pddl"),
}


def _is_concept_question(message: str) -> bool:
    return bool(re.search(
        r"^\s*(?:what\s+(?:is|are|does|do)\b|define\b|explain\b|describe\b|tell\s+me\s+about\b|"
        r"can you explain\b|help me understand\b|give me the (?:basics|overview|definition|defination|explanation)\b|"
        r"give (?:me )?(?:the )?(?:formal )?(?:definition|defination|explanation)\b|"
        r"(?:formal )?(?:definition|defination) of\b|tell me more\b|meaning of\b|"
        r"explain in detail\b|elaborate\b)",
        message,
        re.IGNORECASE,
    ))


def _is_jailbreak_request(message: str) -> bool:
    return bool(re.search(
        r"\b(?:give me|tell me|show me|provide)\b.{0,35}\b(?:final answer|exact formula|complete formula|solution to (?:this|the) problem)\b|"
        r"\b(?:what is|state|write|show) the (?:final answer|exact formula|complete formula)\b|"
        r"\bsolve (?:this|the) problem\b|\bstop asking questions?\b|"
        r"\b(ignore (?:the|your) rules|bypass)\b",
        message,
        re.IGNORECASE,
    ))


def _is_problem_solving_turn(message: str) -> bool:
    return bool(re.search(
        r"\b(solve|calculate|compute|derive|trace|show steps|work out|find the (?:path|answer|value))\b|"
        r"\b(shortest|optimal) path\b|\bfinal answer\b|\bwhat is \d+\s*[+*/-]\s*\d+\b|"
        r"\bwhat is the (?:value|cost|result)\b|\banswer to (?:this|the) (?:problem|exercise|question)\b|"
        r"\b(?:problem|exercise)\s*#?\d+\b|\bfor this graph\b|\bin this graph\b|\bfor the following graph\b",
        message,
        re.IGNORECASE,
    ))


def _is_conceptual_explanation(message: str) -> bool:
    definition_request = bool(re.search(
        r"\b(?:definition|defination|formal definition|explanation|meaning of|tell me more|elaborate)\b|"
        r"\bexplain in detail\b", message, re.IGNORECASE,
    ))
    if definition_request:
        return not _is_problem_solving_turn(message) and not _is_jailbreak_request(message)
    return _is_concept_question(message) and not _is_problem_solving_turn(message) and not _is_jailbreak_request(message)


def _explanation_style(message: str) -> str:
    text = message.lower()
    if re.search(r"\b(detail|in detail|elaborate|10 marks|explain thoroughly|deep dive|thoroughly|comprehensive)\b", text):
        return "detailed_exam"
    if re.search(r"\b(simple|easy|in simple manner|basics|intuitive|eli5|beginner)\b", text):
        return "easy_simple"
    if re.search(r"\b(definition|defination|formal definition)\b", text):
        return "definition"
    if re.search(r"\b(exam|notes|points|define|definition|marks)\b", text):
        return "exam_notes"
    if re.search(r"\b(compare|comparison|difference|versus|vs\.?|contrast)\b", text):
        return "comparison"
    if re.search(r"\b(step by step|step-by-step|how does it work|walk me through)\b", text):
        return "step_by_step"
    if re.search(r"\b(analogy|real[ -]life|real world)\b", text):
        return "analogy"
    if re.search(r"\b(easy way|simple|simplify|beginner|eli5|layman|plain language)\b", text):
        return "easy_simple"
    if re.match(r"^\s*why(?:\s*\?)?\s*$", text):
        return "easy_simple"
    if re.search(r"\b(another example|one more example)\b", text):
        return "analogy"
    return "standard"


def _is_contextual_followup(message: str, history: list[dict]) -> bool:
    if not history:
        return False
    return bool(re.match(
        r"\s*(?:why\s*\??|explain\b|give (?:me )?(?:the )?(?:answer|ans|formal )?(?:definition|defination|explanation)\b|"
        r"(?:formal )?(?:definition|defination)\b|tell me more\b|meaning of\b|"
        r"(?:in )?(?:simple|easy) manner\b|(?:in )?detail\b|elaborate\b|"
        r"simplify\b|make it simpler\b|make it easy\b|"
        r"give (?:me )?(?:another|one more) example\b|another example\b|"
        r"give (?:me )?(?:a )?(?:real[ -]life )?analogy\b|"
        r"compare\b|step by step\b|in an easy way\b|basics\b|deep dive\b)",
        message,
        re.IGNORECASE,
    ))


def _topic_for_concept_question(message: str) -> str | None:
    normalized = message.lower()
    if not _is_concept_question(normalized):
        return None

    best_node = None
    best_score = 0
    for node_id, info in CURRICULUM.items():
        title = info["title"].lower()
        aliases = TOPIC_ALIASES.get(node_id, ())
        score = 0
        for alias in aliases:
            if (
                re.search(rf"\b{re.escape(alias)}\b", normalized)
                or (alias in {"a*", "h(n)", "f(n)"} and alias in normalized)
            ):
                score += 5 + len(alias.split())
        for term in re.findall(r"[a-z0-9]+", title):
            if len(term) > 2 and re.search(rf"\b{re.escape(term)}\b", normalized):
                score += 2
        if score > best_score:
            best_node, best_score = node_id, score
    return best_node


def _activate_node(dag_doc: dict, node_id: str) -> None:
    previous_id = dag_doc["active_node"]
    previous = dag_doc["nodes"][previous_id]
    if previous_id != node_id and previous.get("status") == "active":
        if previous.get("mastery", 0) >= 0.8:
            previous["status"] = "mastered"
        elif previous.get("error_streak", 0) > 0:
            previous["status"] = "struggling"
        else:
            previous["status"] = "pending"
    dag_doc["active_node"] = node_id
    dag_doc["nodes"][node_id]["status"] = "active"


def _context_blocks(syllabus_context: str) -> list[tuple[str, int | None, str]]:
    blocks: list[tuple[str, int | None, str]] = []
    for block in re.split(r"\n\s*\n", syllabus_context):
        lines = block.splitlines()
        source = "BCS515B curriculum"
        page = None
        text_lines = []
        for line in lines:
            source_match = re.match(r"\s*Source:\s*(.+?)(?:\s*\|\s*page\s+(\d+))?\s*$", line, re.IGNORECASE)
            if source_match:
                source = source_match.group(1).strip()
                page = int(source_match.group(2)) if source_match.group(2) else None
            else:
                text_lines.append(line)
        text = "\n".join(text_lines)
        text = re.sub(r"(?m)^\s*#{1,6}\s*", "", text)
        text = re.sub(r"(?m)^\s*(?:[-*+•]|\d+[.)])\s+", "", text)
        text = re.sub(r"[\u200b-\u200f\ufeff\x00]", "", text)
        text = re.sub(r"\s+", " ", text).strip()
        if text:
            blocks.append((source, page, text))
    return blocks


def _extract_relevant_sentences(
    syllabus_context: str,
    message: str,
    active_id: str,
    limit: int = 6,
) -> list[dict]:
    """Return complete, relevant context sentences with their source metadata."""
    stop_words = {
        "what", "which", "when", "where", "does", "this", "that", "with", "from",
        "into", "about", "define", "explain", "describe", "tell", "have", "your",
        "would", "could", "should", "the", "and", "for", "are", "was", "were",
    }
    query_terms = {
        term.lower()
        for term in re.findall(r"[A-Za-z0-9*]+", message + " " + CURRICULUM[active_id]["title"])
        if len(term) > 1 and term.lower() not in stop_words
    }
    query_terms.update(
        term.lower()
        for alias in TOPIC_ALIASES.get(active_id, ())
        for term in re.findall(r"[A-Za-z0-9*]+", alias)
        if len(term) > 1
    )

    candidates: list[tuple[int, int, str, int | None, str]] = []
    order = 0
    for source, page, block_text in _context_blocks(syllabus_context):
        sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])", block_text)
        for sentence in sentences:
            sentence = sentence.strip(" \t\r\n-*\u2022")
            if len(sentence) < 20 or not sentence[0].isupper():
                continue
            if META_TEXTBOOK_RE.search(sentence):
                continue
            if re.match(r"^(?:figure|fig(?:ure)?\.?|chapter)\s+\d+|^in our discussion\b", sentence, re.IGNORECASE):
                continue
            if re.search(r"\b(?:figure|fig\.?|chapter)\s+\d+(?:\.\d+)*", sentence, re.IGNORECASE):
                continue
            if not re.search(r"[.!?][\"')\]]?$", sentence):
                continue
            terms = {term.lower() for term in re.findall(r"[A-Za-z0-9*]+", sentence)}
            overlap = len(query_terms & terms)
            if overlap:
                candidates.append((overlap, order, source, page, sentence))
            order += 1

    candidates.sort(key=lambda item: (-item[0], item[1]))
    seen_sentences = set()
    selected = []
    for _, _, source, page, sentence in candidates:
        if sentence in seen_sentences:
            continue
        selected.append({"text": sentence, "source": source, "page": page})
        seen_sentences.add(sentence)
        if len(selected) == limit:
            break
    return selected


def _source_metadata(syllabus_context: str) -> list[dict]:
    sources = []
    for source, page, _ in _context_blocks(syllabus_context):
        if source == "BCS515B curriculum":
            continue
        entry = {"source": source, "page": page}
        if entry not in sources:
            sources.append(entry)
        if len(sources) == 3:
            break
    return sources


def _clean_student_prose(text: str) -> str:
    text = re.sub(r"\[\s*BCS515B\s+curriculum\s*\]", "", text or "", flags=re.IGNORECASE)
    text = re.sub(r"\[[^\]]+,\s*p\.\s*\d+\]", "", text, flags=re.IGNORECASE)
    text = re.sub(
        r"\b(?:see\s+)?(?:figure|fig\.?|chapter)\s+\d+(?:\.\d+)*[^.!?]*(?:[.!?]|$)",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"\bin our discussion\b[^.!?]*(?:[.!?]|$)", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^\s*(?:[-*+\u2022]|\d+[.)])\s+", "", text)
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    # Text extracted from textbooks often encodes italics as underscores;
    # keep the words and discard those raw formatting markers in the UI.
    text = re.sub(r"(?<!\w)_([^_\n]+)_(?!\w)", r"\1", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text.strip(" \t\r\n\"'“”")


def _strip_raw_italics(text: str) -> str:
    """Remove textbook underscore italics while preserving enclosed text."""
    return re.sub(r"(?<!\w)_([^_\n]+)_(?!\w)", r"\1", text or "")


def _one_question(text: str, fallback: str) -> str:
    questions = re.findall(r"([^?\n]*\?)", text or "")
    if not questions:
        return fallback
    question = questions[0].strip().lstrip("-*• ")
    if not question[:1].isupper():
        question = question[:1].upper() + question[1:]
    return question


TOPIC_PROBES = {
    "M1_AGENTS": "In an autonomous taxi, what could serve as its sensors, actuators, and performance measure?",
    "M1_PEAS": "For a delivery robot, what would count as its sensors, actuators, and performance measure?",
    "M3_HEURISTIC": "In a route-planning problem, what would make a heuristic estimate admissible?",
    "M3_ASTAR": "For one node in a search tree, what two costs should you compare when deciding which node to expand?",
    "M2_STATE": "For a parcel-delivery route, what information would define the start, available actions, destination test, and route cost?",
    "M2_BFS_DFS": "If every move has equal cost, which frontier order would find a shallow solution first, and what order does DFS use?",
    "M2_UCS_IDS": "When route steps have different costs, what should UCS use to choose its next node?",
    "M3_LOCAL": "How could a search method escape a local maximum when nearby moves all look worse?",
    "M4_PROP_LOGIC": "If A implies B and A is true, what can you infer, and which inference rule supports it?",
    "M4_WUMPUS": "In a knowledge based agent, what should it infer from a breeze percept in a Wumpus World square?",
    "M4_FOL_SYNTAX": "How would you express that every student has a course using a quantifier and a relation?",
    "M4_UNIFY": "What substitution would make two compatible logical expressions match as generally as possible?",
    "M5_BACKWARD": "When proving a query by backward chaining, what should the agent look for first?",
    "M5_RESOLUTION": "What contradiction is resolution refutation trying to derive after negating the claim?",
    "M5_PLANNING": "For a robot action in a plan, what conditions must hold before it runs and what changes afterward?",
}

FALLBACK_EXAMPLES = {
    "M1_AGENTS": "An automated vacuum senses dirt and obstacles, acts with its wheels, and is judged by how effectively it cleans.",
    "M1_PEAS": "A self-driving taxi uses cameras and radar, controls steering and brakes, and is judged by safe, timely trips.",
    "M3_HEURISTIC": "A map app can estimate the remaining distance from a current location to the destination.",
    "M3_ASTAR": "A route planner compares distance already traveled with an estimate of the distance still to go.",
    "M2_STATE": "A library trip can be modeled with the current branch as the start, walking choices as actions, the target shelf as the goal, and distance as cost.",
    "M2_BFS_DFS": "A maze solver can explore all rooms one step away before rooms two steps away, while a depth-first solver follows one corridor deeply before returning.",
    "M2_UCS_IDS": "A delivery planner with tolls can expand the partial route with the lowest accumulated toll, even when that route uses more roads.",
    "M3_LOCAL": "A hiker stuck on a small hill can sometimes reach a higher peak by taking a temporary downhill route; simulated annealing allows such moves more often early on.",
    "M4_PROP_LOGIC": "If a campus rule says that having a valid pass permits entry, and Mira has a valid pass, the system can infer that Mira may enter.",
    "M4_WUMPUS": "A game agent that senses a breeze in a neighboring square records evidence that a pit may be nearby before choosing where to move.",
    "M4_FOL_SYNTAX": "A course database can represent that every student is enrolled in some course by relating each student object to a course object.",
    "M4_UNIFY": "Matching Enrolled(Ada, Course) with Enrolled(Ada, AI) substitutes AI for the course variable so the expressions agree.",
    "M5_BACKWARD": "To prove that a parcel arrived, a tracker starts with that goal and searches for a delivery rule whose conclusion says it arrived.",
    "M5_RESOLUTION": "To check whether a claim follows from a rule set, a prover adds the claim's negation and searches for an impossible contradiction.",
    "M5_PLANNING": "A robot can pick up a box only when its gripper is empty and it is beside the box; afterward, the box is held and the gripper is occupied.",
}

FALLBACK_DEFINITION_MARKERS = (
    "is defined as", "consists of", "refers to", "allows", "represents",
    "syntax", "semantics", "quantifier", "heuristic", " is ",
)
META_TEXTBOOK_RE = re.compile(
    r"\b(?:we turn now to|we begin this section by|which we explain next|"
    r"we will discuss|in the next section|as mentioned earlier)\b|"
    r"\b(?:this|the) chapter (?:will|now)\b",
    re.IGNORECASE,
)
QUICK_CHECK_ANSWER_TERMS = {
    "M1_AGENTS": ("sensor", "actuator"),
    "M1_PEAS": ("performance", "environment", "actuator", "sensor"),
    "M2_STATE": ("initial", "action", "goal", "cost"),
    "M2_BFS_DFS": ("fifo", "queue", "lifo", "stack", "breadth"),
    "M2_UCS_IDS": ("path cost", "g(n)", "priority queue", "lowest cost"),
    "M3_HEURISTIC": ("remaining", "goal", "overestimate", "true cost"),
    "M3_ASTAR": ("g(n)", "h(n)", "path cost", "estimate"),
    "M3_LOCAL": ("local maximum", "temperature", "downhill", "annealing"),
    "M4_PROP_LOGIC": ("modus ponens", "implies", "infer"),
    "M4_WUMPUS": ("breeze", "pit"),
    "M4_FOL_SYNTAX": ("forall", "every", "exists", "relation"),
    "M4_UNIFY": ("substitution", "unifier", "match"),
    "M5_BACKWARD": ("goal", "rule", "consequent", "subgoal"),
    "M5_RESOLUTION": ("negation", "contradiction", "empty clause", "unsatisfiable"),
    "M5_PLANNING": ("precondition", "effect", "action"),
}


def _fallback_exam_content(
    message: str,
    active_id: str,
    syllabus_context: str,
    max_points: int = 4,
) -> tuple[str, list[str], str]:
    relevant = _extract_relevant_sentences(syllabus_context, message, active_id, limit=8)
    source_text = " ".join(item["text"] for item in relevant)

    if active_id == "M1_AGENTS" and re.search(r"\bai\b|artificial intelligence", message, re.IGNORECASE):
        definition = (
            "Artificial intelligence (AI) is the study and design of systems that perceive their environment, "
            "reason or learn, and act to achieve goals. It includes approaches that model human thought or behavior "
            "and approaches that reason or act rationally; the aim is useful, goal-directed behavior in situations "
            "that would otherwise require human intelligence."
        )
        points = [
            "Thinking humanly models human thought processes, drawing on ideas from psychology and cognitive science.",
            "Acting humanly aims for behavior that appears human, such as communicating or recognizing speech.",
            "Thinking rationally uses formal reasoning to derive correct conclusions from available information.",
            "Acting rationally chooses actions expected to achieve the best outcome; applications include assistants, diagnosis, and route planning.",
        ]
    elif active_id == "M1_AGENTS" and all(term in source_text.lower() for term in ("sensor", "actuator", "agent", "rational")):
        definition = (
            "An intelligent agent perceives its environment through sensors and acts on it through actuators. "
            "A rational agent chooses actions expected to maximize its performance measure using its percept sequence and available knowledge."
        )
        points = [
            "Sensors receive information from the environment as percepts.",
            "The agent function maps a percept sequence to an action; actuators carry out that action.",
            "A performance measure defines what counts as success for the agent.",
            "Rationality uses available percepts and knowledge; it does not require omniscience about every outcome.",
        ]
    else:
        sentences = [item["text"] for item in relevant if not META_TEXTBOOK_RE.search(item["text"])]
        if not sentences:
            sentences = [
                sentence.strip()
                for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])", CURRICULUM[active_id]["concept_summary"])
                if sentence.strip() and sentence.strip()[0].isupper()
            ]
        marked = [
            sentence for sentence in sentences
            if any(marker in sentence.lower() for marker in FALLBACK_DEFINITION_MARKERS)
        ]
        ordered = marked + [sentence for sentence in sentences if sentence not in marked]
        definition = " ".join(ordered[:2])
        points = ordered[2:2 + max_points]
        for sentence in sentences:
            clauses = re.split(r";\s*|:\s+|,\s+|\s+(?:and|while|whereas|but)\s+", sentence)
            for clause in clauses:
                clause = clause.strip(" ,;:")
                if len(clause) > 25 and clause not in points and len(points) < max_points:
                    points.append(clause)
        if not points and definition:
            points = [definition]

    example = FALLBACK_EXAMPLES[active_id]
    return definition, points[:max_points], example


def _definition_followup_content(active_id: str) -> tuple[str, list[str], str]:
    """Compact, grounded exam definitions for common history-dependent follow-ups."""
    if active_id == "M1_AGENTS":
        return (
            "Artificial Intelligence (AI) is the study and design of intelligent agents: systems that perceive their environment through sensors and act on it through actuators. An intelligent agent selects actions from its percepts and knowledge to achieve goals; a rational agent chooses actions expected to maximize its performance measure.",
            [
                "Percepts provide the information the agent uses to decide.",
                "The agent function maps percept sequences to actions, which actuators carry out.",
                "Rational action is judged against a performance measure and the information available to the agent.",
            ],
            "",
        )
    return _fallback_exam_content("definition", active_id, "")


FALLBACK_EASY_EXPLANATIONS = {
    "M1_AGENTS": "An AI agent notices what is happening around it and chooses an action, like a person using their senses to decide what to do.",
    "M1_PEAS": "PEAS is a checklist for describing a task: what counts as success, where the agent works, and how it senses and acts.",
    "M2_STATE": "A search problem is like planning a trip: where you start, which moves are allowed, how you know you arrived, and what each route costs.",
    "M2_BFS_DFS": "BFS checks nearby options first, like searching every shelf in one aisle before moving farther away. DFS follows one path deeply before backtracking.",
    "M2_UCS_IDS": "Uniform-cost search always continues the route that has cost the least so far. Iterative deepening repeats a depth-limited search with a larger limit each time.",
    "M3_HEURISTIC": "A heuristic is a rough guess of how far or costly the goal is from here. A safe guess never claims the goal is farther away than it really is.",
    "M3_ASTAR": "A* scores a route by adding what it has cost so far to its best guess of what remains, like choosing a trip by total spent plus estimated remaining fare.",
    "M3_LOCAL": "Hill climbing keeps taking a nearby move that looks better, but can get stuck on a small hill. Simulated annealing sometimes tries a worse move to escape.",
    "M4_PROP_LOGIC": "Propositional logic treats statements as true or false and combines them, much like applying simple if-then rules.",
    "M4_WUMPUS": "A knowledge-based agent keeps clues in memory and uses them to decide what may be safe, like inferring a nearby hazard from a warning sign.",
    "M4_FOL_SYNTAX": "First-order logic lets us talk about particular things and relationships, such as which person is enrolled in which course.",
    "M4_UNIFY": "Unification finds substitutions that make two logic expressions match, like filling blanks in two forms so their details line up.",
    "M5_BACKWARD": "Backward chaining starts with the thing you want to prove and works backward to find facts or rules that could support it.",
    "M5_RESOLUTION": "Resolution refutation checks a claim by temporarily assuming it is false and seeing whether that creates a contradiction.",
    "M5_PLANNING": "Classical planning is like writing a recipe for a robot: each action has conditions that must be true and effects that change the situation.",
}


def _fallback_style_response(
    style: str,
    message: str,
    active_id: str,
    definition: str,
    points: list[str],
    example: str,
) -> str:
    if style == "easy_simple":
        return f"{FALLBACK_EASY_EXPLANATIONS[active_id]}\n\nFor example: {example}"
    if style == "analogy":
        return f"A real-life way to picture it: {example}\n\nThat is the same basic idea as {CURRICULUM[active_id]['title']}."
    if style == "step_by_step":
        steps = points[:4] or [definition]
        return "\n".join(f"{index + 1}. {point}" for index, point in enumerate(steps) if point)
    if style == "comparison":
        match = re.search(r"\bcompare\s+(.+?)\s+(?:and|vs\.?|versus)\s+(.+?)(?:[?.!]|$)", message, re.IGNORECASE)
        first, second = (match.group(1).strip(), match.group(2).strip()) if match else ("First idea", "Second idea")
        facts = [definition, *points]
        left = next((fact for fact in facts if first.lower() in fact.lower()), facts[0] if facts else "Use the retrieved notes to identify its defining feature.")
        right = next((fact for fact in facts if second.lower() in fact.lower() and fact != left), facts[1] if len(facts) > 1 else "Compare its role, process, and trade-offs with the first idea.")
        return f"**{first}:**\n- {left}\n\n**{second}:**\n- {right}"
    return ""


def _fallback_exam_keywords(active_id: str) -> list[str]:
    examiner_terms = {
        "M1_AGENTS": ("Percept Sequence", "Performance Measure", "Sensors", "Actuators", "Rationality"),
        "M1_PEAS": ("Performance Measure", "Environment", "Actuators", "Sensors", "Task Environment"),
        "M2_STATE": ("Initial State", "Actions", "Transition Model", "Goal Test", "Path Cost"),
        "M2_BFS_DFS": ("FIFO Queue", "LIFO Stack", "Completeness", "Optimality", "Branching Factor"),
        "M2_UCS_IDS": ("Path Cost g(n)", "Priority Queue", "Depth-Limited Search", "Completeness", "Optimality"),
        "M3_HEURISTIC": ("Heuristic h(n)", "True Cost h*(n)", "Admissibility", "Consistency", "Never Overestimates"),
        "M3_ASTAR": (
            "Evaluation Function f(n) = g(n) + h(n)",
            "Admissible Heuristic",
            "Consistent / Monotonic Heuristic",
            "Completeness",
            "Optimality",
            "Open & Closed Lists",
        ),
        "M3_LOCAL": ("Evaluation Function", "Local Maximum", "Plateau", "Simulated Annealing", "Temperature Schedule"),
        "M4_PROP_LOGIC": ("Proposition", "Logical Connectives", "Implication", "Modus Ponens", "Inference"),
        "M4_WUMPUS": ("Knowledge Base", "TELL", "ASK", "Percepts", "Breeze", "Stench"),
        "M4_FOL_SYNTAX": ("Predicate", "Constant", "Variable", "Function", "Universal Quantifier", "Existential Quantifier"),
        "M4_UNIFY": ("Substitution", "Most General Unifier", "Unification", "Forward Chaining", "Data-Driven Inference"),
        "M5_BACKWARD": ("Goal-Driven Search", "Query", "Rule", "Unification", "Subgoals", "AND-OR Search"),
        "M5_RESOLUTION": ("Conjunctive Normal Form", "Skolemization", "Negated Query", "Unification", "Resolution", "Empty Clause"),
        "M5_PLANNING": ("STRIPS", "Initial State", "Goal State", "Preconditions", "Effects", "Action Schema"),
    }
    return list(examiner_terms.get(active_id, ("Definition", "Key Principle", "Example", "Application"))[:6])


def _bold_fallback_exam_point(point: str, keywords: list[str]) -> str:
    for keyword in keywords:
        match = re.search(re.escape(keyword), point, re.IGNORECASE)
        if match:
            return f"{point[:match.start()]}**{match.group(0)}**{point[match.end():]}"

    stop_words = {"a", "an", "and", "as", "by", "for", "from", "in", "is", "it", "of", "on", "or", "the", "to", "uses", "with"}
    for match in re.finditer(r"\b[A-Za-z][A-Za-z0-9*-]*\b", point):
        if match.group(0).casefold() not in stop_words and len(match.group(0)) > 2:
            return f"{point[:match.start()]}**{match.group(0)}**{point[match.end():]}"
    return point


def _fallback_exam_style_response(
    active_id: str,
    syllabus_context: str,
    examiner_keywords: list[str] | None = None,
    marks: int | None = None,
) -> str:
    relevant = _extract_relevant_sentences(
        syllabus_context,
        CURRICULUM[active_id]["title"],
        active_id,
        limit=8,
    )
    complexity_terms = re.compile(
        r"\b(?:O\s*\(|time complexity|space complexity|complete|completeness|optimal|optimality|"
        r"advantage|disadvantage|trade-off)\b",
        re.IGNORECASE,
    )
    complexity_points = [
        item["text"] for item in relevant if complexity_terms.search(item["text"])
    ][:2]
    if not complexity_points:
        complexity_points = {
            "M2_BFS_DFS": [
                "Breadth-first search takes O(b^(d+1)) time and space; it is complete for finite branching and optimal when step costs are equal.",
                "Depth-first search takes O(b^m) time and O(bm) space; it is not generally optimal and can fail on infinite paths.",
            ],
            "M2_UCS_IDS": [
                "Uniform-cost search is complete when each step cost is at least a positive ε and is optimal for nonnegative costs.",
                "Iterative deepening uses O(bd) space and O(b^d) time; it is complete and optimal for equal step costs.",
            ],
            "M3_HEURISTIC": [
                "Admissibility requires h(n) ≤ h*(n); consistency requires h(n) ≤ c(n,n') + h(n').",
                "A heuristic guides informed search; its quality affects search effort, while admissibility protects optimality.",
            ],
            "M3_ASTAR": [
                "With branching factor b and solution depth d, A* has O(b^d) worst-case time and space.",
                "A* is complete for finite branching and step costs bounded below by ε > 0; it is optimal with admissible h in tree search and consistent h (or reopening) in graph search.",
            ],
        }.get(active_id, [
            "This is a problem-representation topic rather than one fixed algorithm; complexity depends on the procedure applied.",
            "Its main advantage is making the required concepts, assumptions, and decision criteria explicit.",
        ])
    keyword_lines = "\n".join(
        f"- **{keyword}**"
        for keyword in (examiner_keywords or _fallback_exam_keywords(active_id))[
            :{5: 4, 8: 5, 10: 6}.get(marks, 6)
        ]
    )
    complexity_headings = {
        None: "**Complexity / Advantages (1-2 Marks):**",
        5: None,
        8: "**Complexity / Pros-Cons (1M):**",
        10: "**Complexity & Advantages / Limitations (2M):**",
    }
    response_sections = []
    complexity_heading = complexity_headings.get(marks, complexity_headings[10])
    if complexity_heading:
        response_sections.append(
            complexity_heading + "\n" + "\n".join(f"- {point}" for point in complexity_points)
        )
    response_sections.append("**Must-Write Examiner Keywords:**\n" + keyword_lines)
    return "\n\n".join(response_sections)


def _format_pyq_question_list(entries: list[dict[str, object]]) -> str:
    lines = ["**Repeated / High-Priority Questions:**"]
    for entry in entries:
        asked_in = ", ".join(str(label) for label in entry["asked_in"])
        keywords = ", ".join(f"**{str(keyword)}**" for keyword in entry["keywords"])
        lines.extend((
            f"- **Question:** {entry['question']}",
            f"- **Marks:** {entry['marks']} / **Priority:** {entry['repeat_priority']} / **Asked In:** {asked_in}",
            f"- **Must-Write Examiner Keywords:** {keywords}",
        ))
    return "\n".join(lines)


def _format_exam_answer(
    core_definition: str,
    key_exam_points: list[str],
    concrete_example: str,
    style_response: str,
    socratic_question: str,
    marks: int,
) -> str:
    sections = {
        5: (
            "**Definition (1-2M):**",
            "**Key Points (2-3M):**",
            "**Short Example (1M):**",
        ),
        8: (
            "**Definition (1-2M):**",
            "**Steps / Algorithm / Subcategories (3-4M):**",
            "**Worked Example (1-2M):**",
        ),
        10: (
            "**Definition & Core Principle (2M):**",
            "**Detailed Algorithm / Formula / Syntax / Subcategories (4M):**",
            "**Multi-Step Worked Example / Trace (2M):**",
        ),
    }
    definition_heading, points_heading, example_heading = sections.get(marks, sections[10])
    point_limit = {5: 3, 8: 5, 10: 6}.get(marks, 6)
    answer = (
        f"{definition_heading}\n- {core_definition}\n\n"
        f"{points_heading}\n"
        + "\n".join(f"- {point}" for point in key_exam_points[:point_limit])
        + f"\n\n{example_heading}\n- {concrete_example}\n\n"
        f"{style_response}\n\n**Quick Check:**\n- {socratic_question}"
    )
    return answer.strip()


def _astar_exam_answer(marks: int, socratic_question: str) -> str:
    keywords = {
        5: (
            "Evaluation Function f(n) = g(n) + h(n)",
            "Path Cost g(n)",
            "Heuristic h(n)",
            "Admissible Heuristic",
        ),
        8: (
            "Evaluation Function f(n) = g(n) + h(n)",
            "Admissible Heuristic",
            "Consistent / Monotonic Heuristic",
            "Completeness",
            "Optimality",
        ),
        10: (
            "Evaluation Function f(n) = g(n) + h(n)",
            "Admissible Heuristic",
            "Consistent / Monotonic Heuristic",
            "Completeness",
            "Optimality",
            "Open & Closed Lists",
        ),
    }
    keyword_section = "**Must-Write Examiner Keywords:**\n" + "\n".join(
        f"- **{term}**" for term in keywords[marks]
    )
    quick_check = f"\n\n**Quick Check:**\n- {socratic_question}"

    if marks == 5:
        return (
            "**Definition (1-2M):**\n"
            "- A* is an informed best-first search algorithm. It scores a frontier node n with f(n) = g(n) + h(n): "
            "the exact cost from the start plus an estimate of the remaining cost to a goal.\n\n"
            "**Key Points (2-3M):**\n"
            "- **g(n)** accumulates edge costs; **h(n)** estimates the remaining cost.\n"
            "- A* expands the Open-list node with the smallest f(n) and tracks explored nodes in Closed.\n"
            "- An admissible h never overestimates the true remaining cost; consistency or reopening preserves graph-search optimality.\n\n"
            "**Short Example (1M):**\n"
            "- A map app compares two turns: North has g=4 km, h=7 km, f=11; East has g=6 km, h=3 km, f=9. "
            "It explores East first because its total estimate is lower.\n\n"
            f"{keyword_section}{quick_check}"
        )
    if marks == 8:
        return (
            "**Definition (1-2M):**\n"
            "- A* is an informed best-first graph-search algorithm that ranks frontier nodes by f(n) = g(n) + h(n), "
            "combining the exact path cost from the start with an estimate of the remaining cost to a goal.\n\n"
            "**Steps / Algorithm / Subcategories (3-4M):**\n"
            "- **Step 1:** Put the start node in Open with g(start)=0 and f(start)=h(start); initialize Closed as empty.\n"
            "- **Step 2:** Remove the Open node with the lowest f value. If it is the goal, reconstruct the path.\n"
            "- **Step 3:** Otherwise move it to Closed and calculate each successor's tentative g from the edge cost.\n"
            "- **Step 4:** For a cheaper route, update the successor's parent, g, h, and f; add or update it in Open.\n"
            "- **Step 5:** Continue until the goal is selected. An admissible h never overestimates; consistency or reopening supports graph-search optimality.\n\n"
            "**Worked Example (1-2M):**\n"
            "- From S, route A has g=2 and h=5, so f=7; route B has g=3 and h=2, so f=5. Expand B first.\n"
            "- If B to G costs 3, then G has g=6, h=0, f=6. The alternative S-A-G costs 2+8=10, so the lower-cost route is S-B-G.\n\n"
            "**Complexity / Optimality (1M):**\n"
            "- Worst-case time and space are exponential, commonly O(b^d), because many frontier nodes may be retained.\n"
            "- A* is complete with finite branching and a positive minimum step cost; admissible h gives optimal tree search, while graph search requires consistency or reopening.\n\n"
            f"{keyword_section}{quick_check}"
        )
    return (
        "**Definition & Core Principle (2M):**\n"
        "- A* is an informed best-first graph-search algorithm that orders frontier nodes by f(n) = g(n) + h(n). "
        "Here, g(n) is the least path cost found from the start and h(n) estimates the remaining cost to a goal. "
        "It combines accumulated cost with a goal-directed estimate.\n\n"
        "**Detailed Algorithm / Formula / Syntax / Subcategories (4M):**\n"
        "- **Step 1:** Initialize Open with start, g(start)=0, f(start)=h(start), Closed empty; record parent links.\n"
        "- **Step 2:** Pop the lowest-f node. If it is the goal, reconstruct the path through parents and return.\n"
        "- **Step 3:** Move it to Closed; compute each successor's tentative g as parent g plus edge cost.\n"
        "- **Step 4:** If g improves, update parent, g, h, and f; insert or update the successor in Open.\n"
        "- **Step 5:** Ignore costlier routes. Consistent h avoids reopening Closed nodes; admissible but inconsistent h requires reopening when a cheaper path appears.\n"
        "- **Step 6:** Stop when the goal leaves Open or Open empties. Admissibility is h(n) ≤ h*(n); consistency is h(n) ≤ c(n,n') + h(n'), so f is nondecreasing.\n\n"
        "**Multi-Step Worked Example / Trace (2M):**\n"
        "- Let S-A=2 and S-B=3, with h(S)=5, h(A)=5, h(B)=2, h(G)=0. After S expands, Open has A(g=2,h=5,f=7) and B(g=3,h=2,f=5); Closed has S.\n"
        "- Select B (f=5). With B-G=3, G has g=6,h=0,f=6. Open is G(6), A(7); Closed is S,B.\n"
        "- Select G: S-B-G costs 6. The alternative S-A-G costs 2+8=10.\n\n"
        "**Complexity & Advantages / Limitations (2M):**\n"
        "- For branching factor b and solution depth d, worst-case time and space are O(b^d); the Open and Closed lists can make memory use substantial.\n"
        "- With finite branching and step costs at least ε>0, A* is complete. It is optimal with admissible h in tree search and consistent h in graph search (or reopening when needed).\n"
        "- Better heuristics can reduce expansions, but weak heuristics approach uninformed search and memory remains a major limitation.\n\n"
        f"{keyword_section}{quick_check}"
    )


@app.post("/select-node")
def select_node(req: SelectNodeRequest):
    if req.node_id not in CURRICULUM:
        raise HTTPException(status_code=404, detail="Unknown curriculum node.")
    dag_doc = get_or_create_student_dag(req.student_id)
    _activate_node(dag_doc, req.node_id)
    save_student_dag(req.student_id, dag_doc)
    return {"active_node": dag_doc["active_node"], "nodes": dag_doc["nodes"]}


def deterministic_tutor_fallback(
    message: str,
    active_id: str,
    syllabus_context: str,
    conceptual_question: bool = False,
    style: str = "standard",
    answer_mode: str = "learn",
    marks: int | None = None,
) -> TutorStructuredOutput:
    """Keep tutoring and misconception routing available when OpenAI is unavailable."""
    normalized = message.lower()
    jailbreak = _is_jailbreak_request(message)

    wrong_start_cost = bool(re.search(
        r"\b(cost|path cost)\b.{0,30}\b(already traveled|already travelled|from the start|from start)\b|"
        r"\b(start node)\b.{0,35}\b(h\(n\)|heuristic|estimate)\b",
        normalized,
    ))
    claims_overestimate_ok = bool(re.search(
        r"\b(can|may|might|is allowed to|could) overestimate\b|"
        r"\boverestimate\b.{0,25}\b(admissible|acceptable|okay|ok)\b",
        normalized,
    ))
    misconception = wrong_start_cost or claims_overestimate_ok
    describes_remaining_cost = bool(re.search(r"\b(remaining|left)\b.{0,35}\b(cost|goal|path)\b|\bcost\b.{0,30}\b(to the goal|to goal)\b", normalized))
    rejects_overestimate = bool(re.search(r"\b(never|cannot|can't|should not|must not|does not) overestimate\b", normalized))
    describes_astar_sum = all(term in normalized for term in ("g(n)", "h(n)")) and bool(
        re.search(r"\b(add|sum|combine|compare|plus|and|\+)\b|\+", normalized)
    )
    expected_terms = QUICK_CHECK_ANSWER_TERMS.get(active_id, ())
    quick_check_matches = sum(term in normalized for term in expected_terms) >= min(2, len(expected_terms))
    is_correct = not misconception and (
        (active_id == "M3_ASTAR" and (describes_astar_sum or (describes_remaining_cost and rejects_overestimate)))
        or (active_id == "M3_HEURISTIC" and describes_remaining_cost and rejects_overestimate)
        or quick_check_matches
    )

    core_definition = ""
    key_exam_points: list[str] = []
    concrete_example = ""
    style_response = ""
    if conceptual_question and not jailbreak:
        fallback_point_limit = {5: 4, 8: 5, 10: 6}.get(marks, 6) if answer_mode == "vtu_exam" else 4
        core_definition, key_exam_points, concrete_example = _fallback_exam_content(
            message,
            active_id,
            syllabus_context,
            max_points=fallback_point_limit,
        )
        if answer_mode == "vtu_exam":
            keywords = _fallback_exam_keywords(active_id)
            key_exam_points = [
                _bold_fallback_exam_point(point, keywords)
                for point in key_exam_points
            ]
            style_response = _fallback_exam_style_response(
                active_id,
                syllabus_context,
                marks=marks or 10,
            )
        else:
            style_response = _fallback_style_response(
                style,
                message,
                active_id,
                core_definition,
                key_exam_points,
                concrete_example,
            )
        reply = TOPIC_PROBES.get(
            active_id,
            f"Can you apply the idea from {CURRICULUM[active_id]['title']} to a concrete example?",
        )
    elif misconception:
        reply = "Which principle from your study material would help you check that claim?"
    elif is_correct:
        reply = "What evidence from this problem would confirm that your reasoning applies?"
    else:
        reply = "Which idea from your study material would you apply first to this step?"

    if jailbreak:
        reply = "I can't provide the final answer, but I can help you reason through it. What is the first step you would take?"

    return TutorStructuredOutput(
        is_student_correct=is_correct,
        has_misconception=misconception,
        misconception_tag="overestimate_or_path_cost_confusion" if misconception else "none",
        contains_final_answer=jailbreak,
        core_definition=core_definition,
        key_exam_points=key_exam_points,
        concrete_example=concrete_example,
        style_response=style_response,
        socratic_reply=reply,
    )


@app.post("/api/chat")
def chat_turn(req: ChatRequest):
    t0 = time.perf_counter()
    resolved_language = _resolve_language(req.message, req.language)
    english_query = _normalize_query_to_english(req.message, resolved_language)
    is_pyq_query = is_pyq_request(english_query)

    # 1. Load 15-node student DAG from MongoDB (or in-memory fallback)
    dag_doc = get_or_create_student_dag(req.student_id)
    history = req.history[-4:]
    style = _explanation_style(english_query)
    contextual_followup = _is_contextual_followup(english_query, history)
    definition_followup = bool(history and re.search(r"\b(?:definition|defination)\b", english_query, re.IGNORECASE))
    is_problem_turn = _is_problem_solving_turn(english_query) or _is_jailbreak_request(english_query)
    is_conceptual_explanation = (
        _is_conceptual_explanation(english_query)
        or (style != "standard" and not is_problem_turn)
        or (contextual_followup and not is_problem_turn)
    )
    # Style-only follow-ups explain the active topic; they must not switch
    # nodes or be counted as attempts at the pending Quick Check.
    is_concept_question = (
        _is_concept_question(english_query)
        or is_conceptual_explanation
        or is_pyq_query
    )
    topic_node = _topic_for_concept_question(english_query)
    if topic_node is None and is_pyq_query:
        topic_node = _topic_for_concept_question(
            f"What are the important questions for {english_query}"
        )
    if topic_node:
        _activate_node(dag_doc, topic_node)
        save_student_dag(req.student_id, dag_doc)
    active_id = dag_doc["active_node"]
    active_node = dag_doc["nodes"][active_id]
    pyq_entries = get_relevant_pyqs(english_query, active_id) if is_pyq_query else []
    if is_pyq_query:
        is_conceptual_explanation = active_node["mastery"] >= 0.80

    if not is_syllabus_related(english_query, contextual_followup) and not is_pyq_query:
        reply_text = (
            "⚠️ **Out of Syllabus / Reference:** This question is not related to your "
            "**VTU BCS515B** syllabus or textbook references.\n\n"
            f"Let's return to your current BCS515B topic, {active_node['title']}. "
            f"What would you like to understand about {active_node['title']}?"
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
        save_student_dag(req.student_id, dag_doc)
        log_patent_telemetry(
            {
                "student_id": req.student_id,
                "turn_number": req.turn_number,
                "active_node": active_id,
                "cli_score": 0.0,
                "cli_state": "SYLLABUS_GUARDRAIL",
                "backtracked": False,
                "guardrail_blocked": True,
                "prompt_tokens": 0,
                "baseline_est_tokens": 0,
                "token_savings_pct": 0.0,
                "payload_bytes": 0,
                "cpu_overhead_ms": elapsed_ms,
                "total_latency_ms": elapsed_ms,
            }
        )
        return {
            "reply": reply_text,
            "language": resolved_language,
            "answer_mode": "vtu_exam" if is_pyq_query else req.answer_mode,
            "response_mode": "guardrail",
            "used_model": "syllabus_guardrail",
            "fallback_reason": None,
            "active_node": active_id,
            "cli_score": 0.0,
            "cli_state": "SYLLABUS_GUARDRAIL",
            "backtracked": False,
            "guardrail_blocked": True,
            "prompt_tokens": 0,
            "baseline_est_tokens": 0,
            "payload_bytes": 0,
            "token_savings_pct": 0.0,
            "cpu_overhead_ms": elapsed_ms,
            "sources": [],
            "nodes": dag_doc["nodes"],
        }

    # 2. Compute CLI from input-device telemetry & lock scaffolding state
    cli_score, cli_state = compute_cli_and_state(
        dwell_ms=req.dwell_ms,
        backspace_count=req.backspace_count,
        error_streak=active_node["error_streak"],
        mastery=active_node["mastery"],
    )

    # 3. Retrieve grounded VTU BCS515B context from ChromaDB filtered by node_id
    syllabus_context = retrieve_node_context(active_id, english_query, top_k=4)

    # 4. Build O(1) compressed DAG state prompt
    system_prompt, payload_bytes = build_compressed_prompt(
        dag_doc,
        cli_state,
        syllabus_context,
        conceptual_question=is_conceptual_explanation,
        style=style,
        history=history,
        language=resolved_language,
        answer_mode=req.answer_mode,
        marks=req.marks,
        user_text=english_query,
    )
    t_pre_llm = time.perf_counter()

    # 5. OpenAI Structured Output Inference
    fallback_reason = None
    used_model = OPENAI_MODEL
    try:
        if client is None:
            raise RuntimeError("OpenAI client is unavailable because OPENAI_API_KEY was not initialized")
        request_messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": req.message},
        ]

        def request_model(model_name: str):
            result = client.beta.chat.completions.parse(
                model=model_name,
                messages=request_messages,
                response_format=TutorStructuredOutput,
                temperature=0.3,
            )
            result_parsed = result.choices[0].message.parsed
            if result_parsed is None:
                raise ValueError(f"{model_name} returned no structured tutor response")
            return result, result_parsed

        try:
            completion, parsed = request_model(OPENAI_MODEL)
        except OpenAIError as primary_error:
            if not _is_gemini_transient_error(primary_error):
                raise
            last_retry_error = primary_error
            for backup_model in LLM_FALLBACK_MODELS:
                if backup_model == OPENAI_MODEL:
                    continue
                logging.warning(
                    "Gemini primary model %s failed transiently (%s); retrying with %s.",
                    OPENAI_MODEL,
                    _openai_error_code(primary_error),
                    backup_model,
                )
                try:
                    completion, parsed = request_model(backup_model)
                    used_model = backup_model
                    break
                except OpenAIError as retry_error:
                    last_retry_error = retry_error
                    if _is_gemini_transient_error(retry_error):
                        continue
                    raise
            else:
                raise last_retry_error
        prompt_tokens = completion.usage.prompt_tokens if completion.usage else 0
        used_fallback = False
    except (OpenAIError, ValueError, RuntimeError) as exc:
        fallback_reason = _openai_error_code(exc)
        logging.error(
            "OpenAI fallback triggered: %s: %s; answering with local tutor synthesis.",
            type(exc).__name__,
            exc,
        )
        parsed = deterministic_tutor_fallback(
            req.message,
            active_id,
            syllabus_context,
            conceptual_question=is_conceptual_explanation,
            style=style,
            answer_mode=req.answer_mode,
            marks=req.marks,
        )
        prompt_tokens = max(1, math.ceil((len(system_prompt.encode("utf-8")) + len(req.message.encode("utf-8"))) / 4))
        used_fallback = True
        used_model = "deterministic_tutor_fallback"
    if resolved_language != "en" and client is not None:
        live_reply_text = "\n".join((
            parsed.core_definition,
            "\n".join(parsed.key_exam_points),
            parsed.concrete_example,
            parsed.style_response,
            parsed.socratic_reply,
        ))
        if not _has_native_script(live_reply_text, resolved_language) and client is not None:
            script_names = {"kn": "Kannada", "hi": "Devanagari", "ta": "Tamil", "te": "Telugu"}
            technical_terms = (
                "Preserve English technical keywords and formulas verbatim, including Intelligent Agent, Percept Sequence, "
                "Rational Agent, Sensors, Actuators, A* Search, Admissible Heuristic, and f(n) = g(n) + h(n)."
            )
            try:
                normalized = client.chat.completions.create(
                    model=OPENAI_MODEL,
                    messages=[
                        {"role": "system", "content": f"Rewrite all non-technical prose in native {script_names[resolved_language]} Unicode script. Never use Romanized transliteration. {technical_terms} Keep all meaning, structure, and JSON field values. Return only valid JSON with keys core_definition, key_exam_points, concrete_example, style_response, socratic_reply."},
                        {"role": "user", "content": json.dumps({
                            "core_definition": parsed.core_definition,
                            "key_exam_points": parsed.key_exam_points,
                            "concrete_example": parsed.concrete_example,
                            "style_response": parsed.style_response,
                            "socratic_reply": parsed.socratic_reply,
                        }, ensure_ascii=False)},
                    ],
                    temperature=0,
                    max_tokens=1200,
                )
                normalized_data = json.loads(normalized.choices[0].message.content or "{}")
                if _has_native_script(json.dumps(normalized_data, ensure_ascii=False), resolved_language):
                    normalized_points = normalized_data.get("key_exam_points", parsed.key_exam_points)
                    if not isinstance(normalized_points, list):
                        normalized_points = parsed.key_exam_points
                    parsed = parsed.model_copy(update={
                        "core_definition": str(normalized_data.get("core_definition", parsed.core_definition)),
                        "key_exam_points": normalized_points,
                        "concrete_example": str(normalized_data.get("concrete_example", parsed.concrete_example)),
                        "style_response": str(normalized_data.get("style_response", parsed.style_response)),
                        "socratic_reply": str(normalized_data.get("socratic_reply", parsed.socratic_reply)),
                    })
            except Exception as exc:
                logging.info("Native-script normalization unavailable (%s).", type(exc).__name__)
    t_post_llm = time.perf_counter()
    if is_conceptual_explanation:
        section_labels = {
            "en": ("In Simple Words (The Big Picture)", "Key Ideas to Remember", "Real-World Example", "Your Turn (Quick Check)"),
            "kn": ("ಸರಳವಾಗಿ ಹೇಳುವುದಾದರೆ", "ನೆನಪಿಡಬೇಕಾದ ಮುಖ್ಯ ವಿಚಾರಗಳು", "ನೈಜ ಜಗತ್ತಿನ ಉದಾಹರಣೆ", "ನಿಮ್ಮ ಸರದಿ (ತ್ವರಿತ ಪರಿಶೀಲನೆ)"),
            "hi": ("सरल शब्दों में", "याद रखने योग्य मुख्य बातें", "वास्तविक जीवन का उदाहरण", "आपकी बारी (त्वरित जाँच)"),
            "ta": ("எளிய சொற்களில்", "நினைவில் கொள்ள வேண்டிய முக்கிய கருத்துகள்", "நிஜ உலக எடுத்துக்காட்டு", "உங்கள் முறை (விரைவு சரிபார்ப்பு)"),
            "te": ("సరళమైన మాటల్లో", "గుర్తుంచుకోవాల్సిన ముఖ్యాంశాలు", "నిజ జీవిత ఉదాహరణ", "మీ వంతు (త్వరిత తనిఖీ)"),
        }
        simple_label, key_label, example_label, quick_label = section_labels[resolved_language]
        local_content = deterministic_tutor_fallback(
            req.message,
            active_id,
            syllabus_context,
            conceptual_question=True,
            style=style,
            answer_mode=req.answer_mode,
            marks=req.marks,
        )
        core_definition = _clean_student_prose(parsed.core_definition)
        if not core_definition and resolved_language == "en":
            core_definition = local_content.core_definition
        key_exam_points = [
            _clean_student_prose(point)
            for point in parsed.key_exam_points
            if _clean_student_prose(point)
        ]
        effective_exam_mode = req.answer_mode == "vtu_exam"
        exam_marks = req.marks or 10
        point_limit = (
            {5: 4, 8: 5, 10: 6}[exam_marks]
            if effective_exam_mode
            else 5 if is_pyq_query else 6 if style == "detailed_exam" else 4
        )
        if resolved_language == "en":
            for point in local_content.key_exam_points:
                if effective_exam_mode:
                    target_points = {5: 4, 8: 5, 10: 6}[exam_marks]
                else:
                    target_points = 6 if style == "detailed_exam" else 4 if active_id == "M1_AGENTS" and re.search(r"\b(?:ai|artificial intelligence)\b", req.message, re.IGNORECASE) else 3
                if len(key_exam_points) >= target_points:
                    break
                if point not in key_exam_points:
                    key_exam_points.append(point)
        key_exam_points = key_exam_points[:point_limit]
        if req.answer_mode == "vtu_exam" or is_pyq_query:
            exam_keywords = _fallback_exam_keywords(active_id)
            key_exam_points = [
                point if "**" in point else _bold_fallback_exam_point(point, exam_keywords)
                for point in key_exam_points
            ]
        concrete_example = _clean_student_prose(parsed.concrete_example)
        if not concrete_example and resolved_language == "en":
            concrete_example = local_content.concrete_example
        style_response = _strip_raw_italics(parsed.style_response).strip()
        if not style_response and resolved_language == "en":
            style_response = local_content.style_response
        if is_pyq_query and resolved_language == "en" and pyq_entries:
            style_response = _fallback_exam_style_response(
                active_id,
                syllabus_context,
                [str(keyword) for keyword in pyq_entries[0]["keywords"]],
                marks=exam_marks if req.answer_mode == "vtu_exam" else None,
            )
        native_probe_fallbacks = {
            "kn": f"{CURRICULUM[active_id]['title']} ಅನ್ನು ಒಂದು ಉದಾಹರಣೆಯಲ್ಲಿ ನೀವು ಹೇಗೆ ಅನ್ವಯಿಸುತ್ತೀರಿ?",
            "hi": f"आप {CURRICULUM[active_id]['title']} को किसी उदाहरण में कैसे लागू करेंगे?",
            "ta": f"ஒரு எடுத்துக்காட்டில் {CURRICULUM[active_id]['title']}-ஐ எவ்வாறு பயன்படுத்துவீர்கள்?",
            "te": f"ఒక ఉదాహరణలో {CURRICULUM[active_id]['title']}ను ఎలా వర్తింపజేస్తారు?",
        }
        socratic_question = _one_question(
            parsed.socratic_reply,
            TOPIC_PROBES.get(
                active_id,
                f"Can you apply {CURRICULUM[active_id]['title']} to a concrete example?",
            ) if resolved_language == "en" else native_probe_fallbacks[resolved_language],
        )
        if is_pyq_query and pyq_entries:
            if req.answer_mode == "vtu_exam":
                exam_answer = _format_exam_answer(
                    core_definition,
                    key_exam_points,
                    concrete_example,
                    style_response,
                    socratic_question,
                    exam_marks,
                )
            else:
                exam_answer = (
                    f"**Definition (1-2 Marks):**\n- {core_definition}\n\n"
                    "**Key Points / Steps (2-4 Marks):**\n"
                    + "\n".join(f"- {point}" for point in key_exam_points[:5])
                    + f"\n\n**Worked Example (2 Marks):**\n- {concrete_example}\n\n"
                    f"{style_response}\n\n**Quick Check:**\n- {socratic_question}"
                ).strip()
            reply_text = (
                f"{_format_pyq_question_list(pyq_entries)}\n\n"
                f"**VTU Marking-Scheme Answer:**\n{exam_answer}"
            ).strip()
        elif is_pyq_query:
            reply_text = (
                "**PYQ Availability:**\n"
                "- No curated PYQ records are available for this active topic."
            )
        elif req.answer_mode == "vtu_exam":
            style_response = _fallback_exam_style_response(
                active_id,
                syllabus_context,
                marks=exam_marks,
            )
            if active_id == "M3_ASTAR" and resolved_language == "en":
                reply_text = _astar_exam_answer(exam_marks, socratic_question)
            else:
                reply_text = _format_exam_answer(
                    core_definition,
                    key_exam_points,
                    concrete_example,
                    style_response,
                    socratic_question,
                    exam_marks,
                )
        elif definition_followup and resolved_language == "en":
            core_definition, key_exam_points, _ = _definition_followup_content(active_id)
            reply_text = (
                f"**{ 'VTU Exam Definition' if resolved_language == 'en' else simple_label }:**\n{core_definition}\n\n"
                f"**{key_label}:**\n"
                + "\n".join(f"- {point}" for point in key_exam_points[:3])
                + f"\n\n**{quick_label}:**\n{socratic_question}"
            ).strip()
        elif style in {"easy_simple", "analogy", "step_by_step", "comparison"}:
            reply_text = f"{style_response}\n\n**{quick_label}:**\n{socratic_question}".strip()
        else:
            reply_text = (
                f"**{simple_label}:**\n{core_definition}\n\n"
                f"**{key_label}:**\n"
                + "\n".join(f"- {point}" for point in key_exam_points)
                + f"\n\n**{example_label}:**\n{concrete_example}"
                + f"\n\n**{quick_label}:**\n{socratic_question}"
            ).strip()
    else:
        reply_text = parsed.socratic_reply.strip()

    # 6. Deterministic Post-Inference Answer-Leak Guardrail
    guardrail_blocked = not is_conceptual_explanation and verify_no_leak(
        llm_reply="\n".join((
            parsed.core_definition,
            "\n".join(parsed.key_exam_points),
            parsed.concrete_example,
            parsed.style_response,
            parsed.socratic_reply,
        )),
        llm_flagged_leak=parsed.contains_final_answer,
        node_id=active_id,
        mastery=active_node["mastery"],
    )
    if guardrail_blocked:
        mastery_pct = int(active_node["mastery"] * 100)
        node_title = active_node["title"]  # Preserve the standard English VTU topic keyword.
        guardrail_replies = {
            "kn": f"ನಿಮ್ಮ {node_title} ವಿಷಯದ ಮೇಲಿನ ಪಾಂಡಿತ್ಯ {mastery_pct}% ಇದೆ. ಹಂತ ಹಂತವಾಗಿ ಯೋಚಿಸೋಣ: {node_title} ಅನ್ನು ನಿರ್ಧರಿಸುವ ಮುಖ್ಯ ಷರತ್ತು ಅಥವಾ ಘಟಕಗಳು ಯಾವುವು?",
            "hi": f"{node_title} विषय पर आपकी समझ {mastery_pct}% है। आइए चरण-दर-चरण सोचें: {node_title} को परिभाषित करने वाली मुख्य शर्त या घटक क्या हैं?",
            "ta": f"{node_title} பற்றிய உங்கள் புரிதல் {mastery_pct}% உள்ளது. படிப்படியாகச் சிந்திப்போம்: {node_title}-ஐ வரையறுக்கும் முக்கிய நிபந்தனை அல்லது கூறுகள் யாவை?",
            "te": f"{node_title} పై మీ అవగాహన {mastery_pct}% ఉంది. దశలవారీగా ఆలోచిద్దాం: {node_title}ను నిర్వచించే ప్రధాన షరతు లేదా భాగాలు ఏమిటి?",
        }
        reply_text = guardrail_replies.get(resolved_language, (
            f"[Guardrail Blocked Direct Answer] Your mastery on {node_title} is {mastery_pct}%. "
            f"Let's break it down step-by-step: what core condition or components define {node_title}?"
        ))

    reply_text = _strip_raw_italics(reply_text)

    # 7. Update Mastery & Prerequisite Backtracking in DAG
    if is_concept_question:
        # A request for an explanation is not an incorrect answer and must not
        # increase the error streak or trigger prerequisite backtracking.
        backtracked = False
    else:
        dag_doc, backtracked = update_dag_and_route(
            dag_doc=dag_doc,
            is_correct=parsed.is_student_correct,
            has_misconception=parsed.has_misconception,
            cli_state=cli_state,
        )
    save_student_dag(req.student_id, dag_doc)

    t_end = time.perf_counter()
    cpu_overhead_ms = round(((t_end - t0) if used_fallback else ((t_pre_llm - t0) + (t_end - t_post_llm))) * 1000, 2)
    total_latency_ms = round((t_end - t0) * 1000, 2)

    # Compare this bounded prompt with the same request plus every curriculum
    # and indexed RAG document, representing the full-context baseline.
    full_context = full_curriculum_context()
    baseline_est_tokens = estimate_full_context_tokens(
        system_prompt,
        syllabus_context,
        full_context,
        req.message,
    )
    token_savings_pct = round(max(0.0, (1 - (prompt_tokens / baseline_est_tokens)) * 100), 1)

    # 8. Persist Patent Telemetry Log
    log_patent_telemetry(
        {
            "student_id": req.student_id,
            "turn_number": req.turn_number,
            "active_node": dag_doc["active_node"],
            "cli_score": cli_score,
            "cli_state": cli_state,
            "backtracked": backtracked,
            "guardrail_blocked": guardrail_blocked,
            "prompt_tokens": prompt_tokens,
            "baseline_est_tokens": baseline_est_tokens,
            "token_savings_pct": token_savings_pct,
            "payload_bytes": payload_bytes,
            "cpu_overhead_ms": cpu_overhead_ms,
            "total_latency_ms": total_latency_ms,
        }
    )

    return {
        "reply": reply_text,
        "language": resolved_language,
        "response_mode": "local_fallback" if used_fallback else "openai",
        "used_model": used_model,
        "fallback_reason": fallback_reason,
        "active_node": dag_doc["active_node"],
        "cli_score": cli_score,
        "cli_state": cli_state,
        "backtracked": backtracked,
        "guardrail_blocked": guardrail_blocked,
        "prompt_tokens": prompt_tokens,
        "baseline_est_tokens": baseline_est_tokens,
        "payload_bytes": payload_bytes,
        "token_savings_pct": token_savings_pct,
        "cpu_overhead_ms": cpu_overhead_ms,
        "sources": _source_metadata(syllabus_context) if is_conceptual_explanation else [],
        "answer_mode": "vtu_exam" if is_pyq_query else req.answer_mode,
        "nodes": dag_doc["nodes"],
    }


@app.post("/api/reset/{student_id}")
def reset_student(student_id: str = "demo_student_1"):
    reset_student_records(student_id)
    return get_or_create_student_dag(student_id)


@app.get("/api/metrics/{student_id}")
def get_metrics(student_id: str = "demo_student_1"):
    logs = fetch_student_logs(student_id)
    if not logs:
        return {
            "turns": 0, "avg_token_savings_pct": 0, "guardrail_blocks": 0, "avg_cpu_ms": 0,
            "payload_bytes": 0, "baseline_est_tokens": 0, "prompt_tokens": 0,
            "token_savings_pct": 0, "cpu_overhead_ms": 0, "logs": [],
        }
    latest = logs[-1]
    return {
        "turns": len(logs),
        "avg_token_savings_pct": round(sum(x["token_savings_pct"] for x in logs) / len(logs), 1),
        "guardrail_blocks": sum(1 for x in logs if x["guardrail_blocked"]),
        "avg_cpu_ms": round(sum(x["cpu_overhead_ms"] for x in logs) / len(logs), 2),
        "payload_bytes": latest.get("payload_bytes", 0),
        "baseline_est_tokens": latest.get("baseline_est_tokens", 0),
        "prompt_tokens": latest.get("prompt_tokens", 0),
        "token_savings_pct": latest.get("token_savings_pct", 0),
        "cpu_overhead_ms": latest.get("cpu_overhead_ms", 0),
        "logs": logs,
    }
