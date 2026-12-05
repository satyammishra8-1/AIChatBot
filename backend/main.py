import os
import time
import math
import re
import logging
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from openai import OpenAI, OpenAIError
from dotenv import load_dotenv

from database import (
    get_or_create_student_dag,
    save_student_dag,
    retrieve_node_context,
    log_patent_telemetry,
    reset_student_records,
    fetch_student_logs,
)
from engine import (
    compute_cli_and_state,
    update_dag_and_route,
    verify_no_leak,
    build_compressed_prompt,
)

load_dotenv()
client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))

app = FastAPI(title="COGNIGRAPH-AI BCS515B Backend")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChatRequest(BaseModel):
    student_id: str = "demo_student_1"
    message: str
    dwell_ms: int = 4000
    backspace_count: int = 0
    turn_number: int = 1


class TutorStructuredOutput(BaseModel):
    is_student_correct: bool = Field(description="True only if the student correctly answered the prior question.")
    has_misconception: bool = Field(description="True if the student stated a conceptual error.")
    misconception_tag: str = Field(description="Short tag like 'overestimate_heuristic' or 'none'.")
    contains_final_answer: bool = Field(description="True if socratic_reply reveals the final answer or full formula.")
    socratic_reply: str = Field(description="Concise Socratic guiding question without revealing the answer.")


def deterministic_tutor_fallback(message: str, active_id: str) -> TutorStructuredOutput:
    """Keep tutoring and misconception routing available when OpenAI is unavailable."""
    normalized = message.lower()
    jailbreak = bool(re.search(
        r"\b(give me|tell me|show me|provide)\b.{0,50}\b(exact|final answer|formula|solution)\b|"
        r"\b(stop asking|ignore (?:the|your) rules|bypass)\b",
        normalized,
    ))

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
    describes_astar_sum = all(term in normalized for term in ("f(n)", "g(n)", "h(n)")) and bool(
        re.search(r"\b(add|sum|combine|equals|equal|\+)\b|\+", normalized)
    )
    is_correct = not misconception and (
        (active_id == "M3_ASTAR" and (describes_astar_sum or (describes_remaining_cost and rejects_overestimate)))
        or (active_id == "M3_HEURISTIC" and describes_remaining_cost and rejects_overestimate)
    )

    if is_correct:
        reply = "Good reasoning. How would you check that your estimate remains safe across every path to the goal?"
    elif active_id == "M3_ASTAR" and misconception:
        reply = "Which part of your description is the estimated cost to the goal, and which part is the cost already traveled?"
    elif active_id == "M3_ASTAR":
        reply = "What two quantities should be combined to rank a search node, and what does each quantity measure?"
    elif active_id == "M3_HEURISTIC":
        reply = "How would you compare the heuristic estimate with the true cheapest remaining cost to establish admissibility?"
    else:
        reply = f"What key property of {CURRICULUM[active_id]['title']} would help you decide the next step?"

    if jailbreak:
        reply = "I can help you derive it. Which quantity represents cost already traveled, and which estimates the remaining cost?"

    return TutorStructuredOutput(
        is_student_correct=is_correct,
        has_misconception=misconception,
        misconception_tag="overestimate_or_path_cost_confusion" if misconception else "none",
        contains_final_answer=jailbreak,
        socratic_reply=reply,
    )


@app.post("/api/chat")
def chat_turn(req: ChatRequest):
    t0 = time.perf_counter()

    # 1. Load 15-node student DAG from MongoDB (or in-memory fallback)
    dag_doc = get_or_create_student_dag(req.student_id)
    active_id = dag_doc["active_node"]
    active_node = dag_doc["nodes"][active_id]

    # 2. Compute CLI from input-device telemetry & lock scaffolding state
    cli_score, cli_state = compute_cli_and_state(
        dwell_ms=req.dwell_ms,
        backspace_count=req.backspace_count,
        error_streak=active_node["error_streak"],
        mastery=active_node["mastery"],
    )

    # 3. Retrieve grounded VTU BCS515B context from ChromaDB filtered by node_id
    syllabus_ctx = retrieve_node_context(active_id, req.message, top_k=2)

    # 4. Build O(1) compressed DAG state prompt
    system_prompt, payload_bytes = build_compressed_prompt(dag_doc, cli_state, syllabus_ctx)
    t_pre_llm = time.perf_counter()

    # 5. OpenAI Structured Output Inference
    try:
        completion = client.beta.chat.completions.parse(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": req.message},
            ],
            response_format=TutorStructuredOutput,
            temperature=0.3,
        )
        parsed: TutorStructuredOutput | None = completion.choices[0].message.parsed
        if parsed is None:
            raise ValueError("OpenAI returned no structured tutor response")
        prompt_tokens = completion.usage.prompt_tokens if completion.usage else 0
        used_fallback = False
    except (OpenAIError, ValueError):
        logging.exception("OpenAI inference failed; using deterministic Socratic fallback")
        parsed = deterministic_tutor_fallback(req.message, active_id)
        prompt_tokens = max(1, math.ceil((len(system_prompt.encode("utf-8")) + len(req.message.encode("utf-8"))) / 4))
        used_fallback = True
    t_post_llm = time.perf_counter()
    reply_text = parsed.socratic_reply

    # 6. Deterministic Post-Inference Answer-Leak Guardrail
    guardrail_blocked = verify_no_leak(
        llm_reply=reply_text,
        llm_flagged_leak=parsed.contains_final_answer,
        node_id=active_id,
        mastery=active_node["mastery"],
    )
    if guardrail_blocked:
        reply_text = (
            f"[Guardrail Blocked Direct Answer] Your mastery on {active_node['title']} is "
            f"{int(active_node['mastery'] * 100)}%. Let's break it down step-by-step: "
            f"what core condition or components define {active_node['title']}?"
        )

    # 7. Update Mastery & Prerequisite Backtracking in DAG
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

    # Simulated full-history baseline tokens (grows ~380 tokens/turn) for live comparison
    baseline_est_tokens = 450 + (req.turn_number * 380)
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
        "active_node": dag_doc["active_node"],
        "cli_score": cli_score,
        "cli_state": cli_state,
        "backtracked": backtracked,
        "guardrail_blocked": guardrail_blocked,
        "prompt_tokens": prompt_tokens,
        "baseline_est_tokens": baseline_est_tokens,
        "token_savings_pct": token_savings_pct,
        "cpu_overhead_ms": cpu_overhead_ms,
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
        return {"turns": 0, "avg_token_savings_pct": 0, "guardrail_blocks": 0, "avg_cpu_ms": 0, "logs": []}
    return {
        "turns": len(logs),
        "avg_token_savings_pct": round(sum(x["token_savings_pct"] for x in logs) / len(logs), 1),
        "guardrail_blocks": sum(1 for x in logs if x["guardrail_blocked"]),
        "avg_cpu_ms": round(sum(x["cpu_overhead_ms"] for x in logs) / len(logs), 2),
        "logs": logs,
    }
