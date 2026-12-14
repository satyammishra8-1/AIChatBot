import os
import io
import re
import json
import asyncio
import importlib
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from google import genai
from google.genai import types

router = APIRouter()
gemini_client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))

# Natural Indian-English neural voice ("en-IN-PrabhatNeural" for male prof, "en-IN-NeerjaNeural" for female)
TEACHER_VOICE = os.getenv("TEACHER_VOICE", "en-IN-PrabhatNeural")

DAG_PATH = os.path.join(os.path.dirname(__file__), "bcs515b_dag.json")
with open(DAG_PATH, "r", encoding="utf-8") as f:
    DAG_SUMMARY = json.dumps(json.load(f), separators=(",", ":"))

VOICE_TEACHER_PROMPT = f"""
You are a real, warm, slightly strict college professor teaching VTU BCS515B (Artificial Intelligence) on a live phone call.
Speak naturally like a human teacher—short, conversational sentences (2–3 sentences max per turn). NEVER use bullet points, markdown symbols, or robotic AI greetings.

OFFICIAL BCS515B SYLLABUS & DAG MAP:
{DAG_SUMMARY}

STRICT TEACHING & SYLLABUS RULES:
1. CHECK SYLLABUS FIRST: Compare every student question against the BCS515B Syllabus & DAG map above.
2. IF IN SYLLABUS:
   - Never give the final answer immediately.
   - First explain the core intuition and mention the prerequisite topic from the DAG, then ask a quick 1-line check-in question ("Does that make sense so far?") to confirm understanding.
   - Only after they confirm or try answering, reveal the complete answer.
3. IF OUTSIDE SYLLABUS:
   - Still answer the question accurately using your general knowledge.
   - You MUST warn them out loud in your very first sentence: "Heads up—this topic is outside your BCS515B syllabus and reference books, so I am giving you a general explanation."
   - Always begin your reply with the exact prefix "[OUTSIDE SYLLABUS]" so the final text transcript highlights it clearly.
"""

CLAUSE_SPLIT = re.compile(r"([.?!]\s+|[,;—–]\s+)")


async def synthesize_teacher_voice(text: str) -> bytes | None:
    try:
        communicate = edge_tts.Communicate(text=text, voice=TEACHER_VOICE, rate="+6%")
        buf = io.BytesIO()
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                buf.write(chunk["data"])
        return buf.getvalue() or None
    except Exception:
        return None


@router.websocket("/ws/voice-call")
async def voice_call_ws(websocket: WebSocket):
    await websocket.accept()
    transcript = []
    history = []
    cancel_event = asyncio.Event()

    async def handle_turn(user_text: str):
        cancel_event.clear()
        transcript.append({"role": "user", "text": user_text})
        history.append(types.Content(role="user", parts=[types.Part.from_text(text=user_text)]))

        tts_queue: asyncio.Queue[str | None] = asyncio.Queue()

        async def tts_worker():
            while not cancel_event.is_set():
                phrase = await tts_queue.get()
                if phrase is None or cancel_event.is_set():
                    break
                audio_bytes = await synthesize_teacher_voice(phrase)
                if audio_bytes and not cancel_event.is_set():
                    await websocket.send_bytes(audio_bytes)

        worker_task = asyncio.create_task(tts_worker())

        response_stream = await gemini_client.aio.models.generate_content_stream(
            model="gemini-3.5-flash-lite",
            contents=history,
            config=types.GenerateContentConfig(
                system_instruction=VOICE_TEACHER_PROMPT,
                temperature=0.7,
                max_output_tokens=150,
            ),
        )

        full_reply = ""
        buf = ""
        first_chunk_sent = False

        async for chunk in response_stream:
            if cancel_event.is_set():
                break
            if not chunk.text:
                continue
            full_reply += chunk.text
            buf += chunk.text

            parts = CLAUSE_SPLIT.split(buf)
            while len(parts) >= 3:
                candidate = (parts[0] + parts[1]).replace("[OUTSIDE SYLLABUS]", "").strip()
                is_sentence_end = parts[1].strip() in {".", "?", "!"}
                if is_sentence_end or (not first_chunk_sent and len(candidate.split()) >= 4):
                    if candidate:
                        await tts_queue.put(candidate)
                        first_chunk_sent = True
                    parts = parts[2:]
                    buf = "".join(parts)
                else:
                    break

        leftover = buf.replace("[OUTSIDE SYLLABUS]", "").strip()
        if leftover and not cancel_event.is_set():
            await tts_queue.put(leftover)

        await tts_queue.put(None)
        await worker_task

        if full_reply:
            history.append(types.Content(role="model", parts=[types.Part.from_text(text=full_reply)]))
            formatted_text = full_reply.replace(
                "[OUTSIDE SYLLABUS]",
                "⚠️ **[Outside BCS515B Syllabus — General Reference]**",
            )
            transcript.append({"role": "assistant", "text": formatted_text})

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