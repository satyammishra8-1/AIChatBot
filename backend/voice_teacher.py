import os
import io
import asyncio
import importlib

import httpx
from dotenv import load_dotenv
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from openai import AsyncOpenAI

from database import CURRICULUM, retrieve_node_context
from engine import is_syllabus_related

load_dotenv(override=True)

try:
    edge_tts = importlib.import_module("edge_tts")
except ImportError:
    edge_tts = None

router = APIRouter()
TEACHER_VOICE = os.getenv("TEACHER_VOICE", "en-IN-PrabhatNeural")

RESOLVED_API_KEY = (
    os.getenv("GEMINI_API_KEY")
    or os.getenv("LLM_API_KEY")
    or os.getenv("OPENAI_API_KEY")
)
LLM_BASE_URL = os.getenv("LLM_BASE_URL") or (
    "https://generativelanguage.googleapis.com/v1beta/openai/"
    if os.getenv("GEMINI_API_KEY")
    else None
)
VOICE_MODEL = os.getenv("OPENAI_MODEL") or (
    "gemini-2.5-flash" if os.getenv("GEMINI_API_KEY") else "gpt-4o-mini"
)

llm_client = (
    AsyncOpenAI(api_key=RESOLVED_API_KEY, base_url=LLM_BASE_URL, timeout=4.5)
    if RESOLVED_API_KEY
    else None
)

TOPIC_LIST = ", ".join(f"{nid}: {meta['title']}" for nid, meta in CURRICULUM.items())

VOICE_TEACHER_PROMPT = f"""
You are a warm, clear college professor teaching VTU BCS515B (Artificial Intelligence) on a live voice call.
Reply in 2 short, natural spoken sentences (maximum 35 words). Never use bullet points, markdown, or asterisks.

BCS515B SYLLABUS TOPICS: {TOPIC_LIST}

RULES:
1. If the topic is in BCS515B: explain the core idea simply and end with one short check-in question ("Does that make sense?").
2. If the topic is outside BCS515B: start with "[OUTSIDE SYLLABUS] Heads up, this is outside your BCS515B syllabus, " and give a brief 2-sentence answer.
"""


def _match_curriculum_node(user_text: str) -> str:
    q = user_text.lower()
    best_id = "M3_ASTAR"
    best_score = 0
    for nid, meta in CURRICULUM.items():
        title_words = [w for w in meta["title"].lower().split() if len(w) > 2]
        score = sum(1 for w in title_words if w in q)
        if score > best_score:
            best_score = score
            best_id = nid
    return best_id


def syllabus_grounded_fallback(user_text: str) -> str:
    q = user_text.lower().strip()
    if "artificial intelligence" in q or q in {"what is ai", "define ai"}:
        return (
            "Artificial Intelligence is the study of building rational agents that perceive their environment and act to achieve goals. "
            "In BCS515B, we begin with intelligent agents and problem-solving search—does that make sense?"
        )

    node_id = _match_curriculum_node(user_text)
    if not is_syllabus_related(user_text, node_id):
        return (
            "[OUTSIDE SYLLABUS] Heads up, this topic is outside your BCS515B syllabus. "
            "Let us bring it back to your VTU Artificial Intelligence modules—which topic would you like to revise?"
        )

    ctx = retrieve_node_context(node_id, user_text)
    raw_text = (ctx.get("text") or "").replace("\n", " ").strip()
    sentences = [s.strip() for s in raw_text.split(".") if len(s.strip()) > 25]
    if sentences:
        summary = ". ".join(sentences[:2]) + "."
        return f"{summary} Does that make sense so far?"

    title = CURRICULUM[node_id]["title"]
    return f"In BCS515B, {title} focuses on choosing optimal actions using structured representations. Which part would you like to explore?"


async def generate_teacher_reply(recent_messages: list[dict]) -> str:
    if llm_client is not None:
        models_to_try = [VOICE_MODEL]
        if os.getenv("GEMINI_API_KEY"):
            for m in ("gemini-2.5-flash", "gemini-2.0-flash"):
                if m not in models_to_try:
                    models_to_try.append(m)

        for model_name in models_to_try:
            try:
                res = await llm_client.chat.completions.create(
                    model=model_name,
                    messages=[{"role": "system", "content": VOICE_TEACHER_PROMPT}, *recent_messages],
                    temperature=0.6,
                    max_tokens=95,
                )
                reply = (res.choices[0].message.content or "").strip()
                if reply:
                    return reply
            except Exception:
                continue

    return syllabus_grounded_fallback(recent_messages[-1]["content"])


async def synthesize_full_reply(text: str) -> bytes | None:
    load_dotenv(override=True)
    colab_url = (os.getenv("COLAB_TTS_URL") or "").strip().strip('"').strip("'").rstrip("/")
    if colab_url:
        try:
            async with httpx.AsyncClient(timeout=25.0, follow_redirects=True) as client:
                res = await client.post(
                    f"{colab_url}/tts",
                    json={"text": text, "language": "en"},
                )
                content_type = res.headers.get("content-type", "")
                print(f"[voice_teacher] Colab TTS status={res.status_code} type={content_type} bytes={len(res.content)}")
                if res.status_code == 200 and "audio" in content_type and res.content:
                    return res.content
        except Exception as exc:
            print("[voice_teacher] Colab TTS offline, using fallback:", repr(exc))

    if edge_tts is not None:
        try:
            communicate = edge_tts.Communicate(text=text, voice=TEACHER_VOICE, rate="+2%")
            buf = io.BytesIO()
            async for chunk in communicate.stream():
                if chunk["type"] == "audio":
                    buf.write(chunk["data"])
            return buf.getvalue() or None
        except Exception:
            pass
    return None


@router.websocket("/ws/voice-call")
async def voice_call_ws(websocket: WebSocket):
    await websocket.accept()
    transcript = []
    history: list[dict] = []
    cancel_event = asyncio.Event()

    async def handle_turn(user_text: str):
        cancel_event.clear()
        transcript.append({"role": "user", "text": user_text})
        history.append({"role": "user", "content": user_text})
        recent_messages = history[-4:]

        full_reply = await generate_teacher_reply(recent_messages)
        if not full_reply or cancel_event.is_set():
            return

        history.append({"role": "assistant", "content": full_reply})
        clean_spoken = full_reply.replace("[OUTSIDE SYLLABUS]", "").replace("*", "").strip()
        formatted_text = full_reply.replace(
            "[OUTSIDE SYLLABUS]",
            "⚠️ **[Outside BCS515B Syllabus — General Reference]**",
        )
        transcript.append({"role": "assistant", "text": formatted_text})

        audio_bytes = await synthesize_full_reply(clean_spoken)
        if cancel_event.is_set():
            return

        if audio_bytes:
            await websocket.send_bytes(audio_bytes)
        else:
            await websocket.send_json({"type": "reply", "text": clean_spoken})

    active_task = None
    try:
        while True:
            msg = await websocket.receive_json()
            if msg["type"] == "speech":
                cancel_event.set()
                if active_task and not active_task.done():
                    active_task.cancel()
                active_task = asyncio.create_task(handle_turn(msg["text"]))
            elif msg["type"] == "interrupt":
                cancel_event.set()
            elif msg["type"] == "end_call":
                cancel_event.set()
                await websocket.send_json({"type": "final_transcript", "transcript": transcript})
                break
    except WebSocketDisconnect:
        cancel_event.set()