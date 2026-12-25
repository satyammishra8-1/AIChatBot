# Team Guide: How to contribute in the project.

## 1. First-Time Setup
1. Clone the repo:
   git clone <repo-url>
   cd AIChatBot

2. Create a `.env` file inside `backend/` (ask the team lead for the keys — never push `.env` to GitHub):
   GEMINI_API_KEY="your_api_key"
   LLM_BASE_URL="https://generativelanguage.googleapis.com/v1beta/openai/"
   OPENAI_MODEL="gemini-3.5-flash-lite"
   MONGO_URI="your_mongodb_uri"

## 2. How to Run the Project (Open 2 Terminals)

Terminal 1 — Backend:
cd backend
python -m venv venv
venv\Scripts\activate
pip install fastapi uvicorn chromadb pymongo python-dotenv google-genai openai pymupdf4llm python-multipart
python ingest.py
uvicorn main:app --reload --port 8000

Terminal 2 — Frontend:
cd cognigraph-ui
npm install
npm run dev

## 3. Rules for Pushing Code (Git Workflow)
Never edit or push directly to `main`. Always use your own branch:

1. Get the latest code first:
   git checkout main
   git pull origin main

2. Create your own branch:
   git checkout -b your-name/feature-name

3. Save and upload your work:
   git add .
   git commit -m "what you changed"
   git push -u origin your-name/feature-name

4. Go to GitHub and click "Compare & pull request" to merge into `main`.