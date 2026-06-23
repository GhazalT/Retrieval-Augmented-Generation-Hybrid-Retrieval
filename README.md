# RAG Q&A Studio

RAG Q&A Studio is a local web application for asking questions over uploaded PDF files and SQLite databases.
It lets each user create isolated chats, upload documents or databases into a specific chat, and receive answers
with retrieved context and citations.

## Features

- User registration, login, and logout
- Per-user chat history
- Isolated knowledge base for every chat
- PDF upload and indexing
- SQLite database upload and indexing
- Hybrid retrieval for better answers
- Retrieved chunks and citation display
- Persian/Farsi text normalization and RTL display support
- Free and premium demo plans
- Light mode and dark mode
- Installable app shell using a web manifest and service worker

## Tech Stack

- **Backend:** FastAPI
- **Server:** Uvicorn
- **Validation:** Pydantic
- **Database:** SQLite
- **PDF text extraction:** pypdf
- **Frontend:** HTML, CSS, Vanilla JavaScript
- **Optional ML retrieval:** sentence-transformers
- **Optional OCR:** PyMuPDF, EasyOCR, pytesseract

## Project Structure

```text
app/
  main.py                  FastAPI routes, auth, chats, uploads, billing demo
  rag.py                   RAG engine, hybrid retrieval, PDF/SQLite ingestion, optional OCR

static/
  index.html               Main app layout
  app.js                   Frontend state, API calls, chat UI
  styles.css               Responsive UI, light/dark themes
  service-worker.js        App shell caching
  manifest.webmanifest     PWA metadata
  icon.svg                 App icon

requirements.txt           Core dependencies
requirements-ml.txt        Optional ML/OCR dependencies
```

## Retrieval Method

The app uses **hybrid retrieval**, combining sparse and dense scoring.

### Sparse Retrieval

Sparse retrieval is implemented with TF-IDF over normalized tokens. It is useful for exact keyword matches,
file-specific terms, names, and phrases.

### Dense Retrieval

Dense retrieval uses `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` when the optional dependency
and model are available locally.

If the model is not installed, the app falls back to hashed character n-gram vectors. This keeps the project
fully runnable without heavy ML dependencies while still adding a dense-like similarity signal.

### Hybrid Score

```text
final_score = 0.62 * sparse_score + 0.38 * dense_score
```

This approach keeps the reliability of keyword search and adds semantic-style matching for better results.

## OCR For Scanned PDFs

Normal text PDFs are read with `pypdf`.

For image-only or scanned PDFs, the app can optionally use OCR:

- `PyMuPDF` renders PDF pages as images.
- `EasyOCR` is tried first for Persian/English OCR.
- `pytesseract` can be used as a fallback if Tesseract is installed.

OCR dependencies are optional because they are heavier than the core app dependencies.

## Installation

Create and activate a virtual environment:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

Install the core dependencies:

```powershell
pip install -r requirements.txt
```

Optional: install ML/OCR dependencies for semantic dense retrieval and scanned PDF OCR:

```powershell
pip install -r requirements-ml.txt
```

For `pytesseract`, install the Tesseract OCR engine separately. EasyOCR may download OCR model files the first
time it runs.

## Run

Start the FastAPI server:

```powershell
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open the app:

```text
http://127.0.0.1:8000
```

## How It Works

1. A user registers or logs in.
2. The user creates or selects a chat.
3. The user uploads PDF or SQLite sources into that chat.
4. The app extracts text and splits it into chunks.
5. The RAG engine builds sparse and dense retrieval vectors.
6. The user asks a question.
7. Hybrid retrieval finds the most relevant chunks.
8. The answer is shown with retrieved context and citations.

## Free And Premium Demo Logic

The project includes a local demo plan system:

- Free users can create up to 3 chats.
- Free users can ask up to 3 questions.
- Premium users can create unlimited chats and ask unlimited questions.
- Monthly premium price: `$10`
- Yearly premium price: `$30`

This is a local demo checkout flow, not a real payment gateway.

## Notes

- Existing indexed files may need to be re-uploaded to benefit from newly added OCR extraction.
- If optional ML dependencies are not installed, the app still runs with the built-in hybrid fallback.
- For production use, add a real payment provider, stronger session management, HTTPS, and deployment-specific
  database settings.
