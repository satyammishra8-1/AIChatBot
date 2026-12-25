# Contributing Guide — COGNIGRAPH-AI (VTU BCS515B)

Welcome! This guide has everything a new contributor needs to set up, run, test, and safely contribute to the VTU BCS515B AI Tutor project.

---

## 1. Project Overview

* **Backend (`backend/`):** FastAPI server with ChromaDB (RAG over textbooks and VTU PYQ PDFs), MongoDB (with automatic in-memory fallback when offline), DAG mastery routing, Socratic guardrails, and live voice teacher support.
* **Frontend (`cognigraph-ui/`):** React + Vite UI featuring the **Learning vs. VTU Exam** mode toggle, dynamic theme shift, **5M / 8M / 10M** mark-wise selector, DAG graph visualization, and live voice call.
* **Key Features:**
  * **Learning Mode:** Warm, intuitive, plain-English explanations.
  * **VTU Exam Mode:** Structured marking-scheme answers scaled to **5M**, **8M**, or **10M** with curated examiner keywords.
  * **PYQ Lookup:** Curated question bank (`backend/bcs515b_pyq.json`) plus ingested VTU exam papers in `backend/notes/`.
  * **Voice Teacher:** Live voice interaction whose transcripts sync into the normal chat stream.

---

## 2. First-Time Setup

### 1. Clone the repository
git clone <repo-url>
cd AIChatBot

### 2. Create `backend/.env`
Ask the team lead for the API keys. **Never commit or push `.env` to GitHub.**
GEMINI_API_KEY="your_api_key"
LLM_BASE_URL="https://generativelanguage.googleapis.com/v1beta/openai/"
OPENAI_MODEL="gemini-3.5-flash-lite"
MONGO_URI="your_mongodb_uri"

---

## 3. How to Run the Project (Open 2 Terminals)

### Terminal 1 — Backend (FastAPI)
cd backend
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install rapidocr_onnxruntime
python ingest.py
uvicorn main:app --reload --port 8000

* Note: `rapidocr_onnxruntime` is needed if you ingest scanned/image-only PYQ PDFs into `backend/notes/`.
* Note: If MongoDB is unreachable, the backend automatically falls back to in-memory storage so you can still develop and test locally.

### Terminal 2 — Frontend (React / Vite)
cd cognigraph-ui
npm install
npm run dev

Once both terminals are running, open http://localhost:5173 in your browser.

---

## 4. Protected Files & Non-Regression Rules

Before making changes, keep these rules in mind so we don't break core functionality:

* **Do NOT modify without team lead approval:**
  * `backend/bcs515b_dag.json` (DAG curriculum structure)
  * `backend/database.py` (ChromaDB / MongoDB core logic)
  * `backend/voice_teacher.py` & `cognigraph-ui/src/VoiceCall.jsx`
  * `cognigraph-ui/src/DagGraph.jsx`
  * Core functions: `update_dag_and_route`, `is_syllabus_related`, and the `< 0.80` mastery Socratic guardrail.
* **Formatting rule for AI responses:**
  * Use **bold (`**...**`)** and **bullet lists** only so `renderAssistantMarkdown` in `App.jsx` renders replies cleanly (no Markdown tables or raw LaTeX blocks).
* **Adding new PYQ PDFs:**
  * Drop new VTU question papers into `backend/notes/` and run `python ingest.py` inside the activated backend `venv`.

---

## 5. Verification Checklist Before Opening a PR

Run these quick checks before pushing your branch:

1. Backend syntax check:
   python -m compileall -q backend

2. Frontend production build:
   cd cognigraph-ui
   npm run build

3. Quick browser smoke test (http://localhost:5173):
   * **Learning Mode:** Confirm replies stay conversational and intuitive.
   * **VTU Exam Mode:** Confirm the theme shifts and **5M**, **8M**, and **10M** produce distinct lengths, proper mark sections, and clean examiner keywords (no search aliases like `astar` or `a-star`).
   * **PYQ Lookup:** Ask for repeated/important questions (e.g., "What are the important repeated questions for A* search?").
   * **Voice Call:** Confirm voice transcripts still appear in the normal chat stream.

---

## 6. Rules for Pushing Code (Git Workflow)

**Never edit or push directly to `main`.** Always work on your own branch:

1. Get the latest code first:
   git checkout main
   git pull origin main

2. Create your own branch:
   git checkout -b your-name/feature-name

3. Check only your intended files are staged, then commit and push:
   git status
   git add <files-you-changed>
   git commit -m "Short description of what you changed"
   git push -u origin your-name/feature-name

4. Open a Pull Request:
   * Go to GitHub and click "Compare & pull request" to merge your branch into `main`.
