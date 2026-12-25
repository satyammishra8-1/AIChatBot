# COGNIGRAPH-AI — Adaptive AI Tutor & Exam Preparation Engine (VTU BCS515B)

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-Backend-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-Vite-61DAFB?logo=react&logoColor=black)
![ChromaDB](https://img.shields.io/badge/ChromaDB-Vector_RAG-FF6F00)
![MongoDB](https://img.shields.io/badge/MongoDB-Persistence_%2B_Fallback-47A248?logo=mongodb&logoColor=white)

**COGNIGRAPH-AI** is a full-stack, syllabus-grounded AI tutoring platform engineered for the **VTU 2022 Scheme BCS515B (Artificial Intelligence)** curriculum. Beyond standard Q&A chatbots, it combines a **Directed Acyclic Graph (DAG) mastery engine**, **Socratic pedagogical guardrails**, **OCR-powered RAG over real university exam papers**, **mark-scaled answer generation (`5M` / `8M` / `10M`)**, and a **real-time voice tutoring interface**—built with graceful degradation and strict non-regression architecture.

---

## 🎯 Problem Statement & Engineering Impact

Generic LLM wrappers fail students in university exam prep because they:
1. Hallucinate out-of-syllabus content or give ungraded answers that ignore university marking schemes.
2. Hand out direct answers instead of reinforcing conceptual mastery when a student is struggling.
3. Cannot ingest scanned, image-only previous-year question papers (PYQs).

**COGNIGRAPH-AI solves all three** by grounding every response in ChromaDB-indexed textbooks and real VTU question papers, tracking student mastery on a prerequisite DAG, enforcing Socratic questioning below a `0.80` mastery threshold, and dynamically scaling answer structure and word depth (`156` / `280` / `387` words for A* search at `5M` / `8M` / `10M`) with curated examiner keywords.

---

## ✨ Key Technical Features

* **Dual-Mode Pedagogical Engine (`Learning` vs. `VTU Exam`):**
  * **Learning Mode (`"learn"`):** Warm, intuitive, plain-English explanations focused on conceptual understanding and everyday analogies.
  * **VTU Exam Mode (`"vtu_exam"`):** Smoothly shifts the UI theme (`mode-vtu-exam`) with subtle CSS transitions and formats every explanation strictly to VTU semester step-marking schemes.
* **Mark-Wise Answer Scaling (`5M` | `8M` | `10M`):**
  * Dynamic pill selector visible only in `VTU Exam` mode (defaults to `10M`, matching VTU BCS515B's `10 + 10` paper split).
  * Enforces distinct depth, section breakdowns, worked examples, complexity bounds, and **curated textbook examiner keywords** (eliminating noisy routing aliases such as `astar` or `a-star`):
    * **5M:** Crisp Definition (`1-2M`), 3–4 Key Points (`2-3M`), Short Example (`1M`), Examiner Keywords.
    * **8M:** Definition (`1-2M`), Algorithm/Steps (`3-4M`), Worked Example (`1-2M`), Complexity/Pros-Cons (`1M`), Examiner Keywords.
    * **10M:** Definition & Core Principle (`2M`), Detailed Algorithm/Formula/Subcategories (`4M`), Multi-Step Worked Trace (`2M`), Complexity & Advantages/Limitations (`2M`), Examiner Keywords.
* **DAG Mastery Routing & Socratic Guardrails:**
  * Models the 5-module BCS515B syllabus as a prerequisite graph (`backend/bcs515b_dag.json`) visualized interactively in the frontend (`DagGraph.jsx`).
  * Tracks student mastery and cognitive load metrics, enforcing Socratic guidance whenever mastery is below `0.80` on assessment turns—preventing answer-leakage in both text and exam modes.
* **Multi-Source RAG & OCR PYQ Pipeline:**
  * Vector search powered by **ChromaDB** over module textbooks and newly ingested VTU exam papers in `backend/notes/`:
    * `BCS515B-dec-2024-jan-2025.pdf` — *scanned/image-only PDF processed via **RapidOCR** (`rapidocr_onnxruntime`) + PyMuPDF (`fitz`)*.
    * `BCS515B-june-july-2025.pdf` — *6 indexed chunks*.
    * `BCS515B-model-set-1-paper.pdf` — *7 indexed chunks*.
  * Structured PYQ bank (`backend/bcs515b_pyq.json`) mapping **15 high-yield questions across 13 DAG nodes** with priority levels, marks, and keyword cues.
  * Intent detector (`is_pyq_request`) injects `VTU_PYQ_REF` directly into the prompt when students ask for repeated or important exam questions.
* **Live Voice Teacher Integration:**
  * Dedicated voice tutoring flow (`backend/voice_teacher.py` & `cognigraph-ui/src/VoiceCall.jsx`) whose real-time transcripts sync seamlessly into the normal chat stream without interfering with exam-mode formatting.
* **Fault-Tolerant Persistence:**
  * Uses **MongoDB** for persistent student progress, with an automatic **in-memory fallback** when MongoDB is unreachable—ensuring zero-downtime local development and demos.

---

## 🏗️ System Architecture

```text
React + Vite Frontend (cognigraph-ui)
 ├── Dual-Mode Toggle & Theme Shift (Learning / VTU Exam)
 ├── Mark-Wise Selector (5M / 8M / 10M)
 ├── Interactive DAG Graph (DagGraph.jsx)
 └── Live Voice Call (VoiceCall.jsx -> syncs transcripts to chat)
            │
            ▼  POST /api/chat { message, answer_mode, marks, ... }
FastAPI Backend (backend/main.py)
 ├── Guardrails & Routing (is_syllabus_related, update_dag_and_route, <0.80 Socratic check)
 ├── Prompt & Exam Engine (engine.py: PYQ detection, mark-wise instructions, alias-free keywords)
 ├── RAG Layer (ChromaDB + ingest.py with PyMuPDF & RapidOCR for scanned PDFs)
 └── Storage Layer (MongoDB primary + automatic in-memory fallback)
```

---

## 📂 Repository Structure

```text
AIChatBot/
├── backend/
│   ├── main.py                # FastAPI routes (/api/chat), Pydantic validation, exam normalization
│   ├── engine.py              # Compressed prompt builder, PYQ detector, mark-wise scaling
│   ├── database.py            # ChromaDB RAG queries & MongoDB/in-memory persistence
│   ├── ingest.py              # PDF & RapidOCR ingestion pipeline
│   ├── voice_teacher.py       # Live voice teacher backend logic
│   ├── bcs515b_dag.json       # BCS515B curriculum DAG nodes & prerequisites
│   ├── bcs515b_pyq.json       # Curated PYQ dataset (13 nodes, 15 questions)
│   ├── requirements.txt       # Python dependencies
│   └── notes/                 # Textbooks & VTU PYQ PDFs (Dec 24-Jan 25, Jun-Jul 25, Model Set 1)
├── cognigraph-ui/
│   ├── src/
│   │   ├── App.jsx            # Chat interface, mode toggle, 5M/8M/10M selector, markdown renderer
│   │   ├── App.css            # Responsive layout & smooth Learning/VTU Exam theme transitions
│   │   ├── DagGraph.jsx       # Interactive curriculum DAG visualization
│   │   └── VoiceCall.jsx      # Real-time voice call component
│   └── package.json
├── CONTRIBUTING.md            # Team setup, protected files & Git PR workflow
└── README.md
```

---

## 🛠️ Tech Stack

| Layer | Technologies |
| :--- | :--- |
| **Backend API** | Python, FastAPI, Uvicorn, Pydantic |
| **AI & RAG** | Google GenAI / OpenAI-compatible LLM API, ChromaDB |
| **Document & OCR** | PyMuPDF (`fitz`), RapidOCR (`rapidocr_onnxruntime`) |
| **Database** | MongoDB (`pymongo`) with automatic in-memory fallback |
| **Frontend** | React, Vite, CSS3 |
| **Version Control** | Git (branch-based PR workflow documented in `CONTRIBUTING.md`) |

---

## 🚀 Getting Started (Local Development)

### 1. Clone & Configure Environment
```powershell
git clone <repo-url>
cd AIChatBot
```

Create `backend/.env` (**never commit this file**):
```env
GEMINI_API_KEY="your_api_key"
LLM_BASE_URL="[https://generativelanguage.googleapis.com/v1beta/openai/](https://generativelanguage.googleapis.com/v1beta/openai/)"
OPENAI_MODEL="gemini-3.5-flash-lite"
MONGO_URI="your_mongodb_uri"
```

### 2. Run Backend & Frontend (2 Terminals)

**Terminal 1 — Backend (FastAPI):**
```powershell
cd backend
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install rapidocr_onnxruntime
python ingest.py
uvicorn main:app --reload --port 8000
```

**Terminal 2 — Frontend (React / Vite):**
```powershell
cd cognigraph-ui
npm install
npm run dev
```

Open **`http://localhost:5173`** in your browser.

---

## ✅ Verification & Quality Practices

* **Syntax & Build Checks:** `python -m compileall -q backend` and `npm run build` in `cognigraph-ui/`.
* **API & Contract Validation:** Pydantic validation for `answer_mode: Literal["learn", "vtu_exam"]` and `marks: Literal[5, 8, 10] | None`, ensuring deterministic section headers and clean keyword lists.
* **Non-Regression Guardrails:** Protected DAG routing, mastery calculations, Socratic `< 0.80` enforcement, and voice call transcript syncing.
* **Source-Filtered Retrieval Testing:** Verified ChromaDB indexing and source-filtered query accuracy across all three ingested VTU exam paper PDFs.

---

## 🤝 Contributing

Contributors should follow the branch-and-PR workflow in `CONTRIBUTING.md`. Never push directly to `main`.
