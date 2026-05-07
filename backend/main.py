"""
FastAPI app for the Codebase Investigator.

Endpoints:
  POST /api/repos          — start cloning a repo (background task)
  GET  /api/repos/{id}     — poll clone status
  POST /api/repos/{id}/ask — ask a question (SSE stream)
  GET  /api/repos/{id}/history — full conversation history
  DELETE /api/repos/{id}   — cleanup session + cloned repo
"""
import asyncio
import json
import traceback
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .auditor import run_audit
from .investigator import extract_citations, extract_claims, run_investigator
from .models import (
    AskRequest,
    LoadRepoRequest,
    LoadRepoResponse,
    SessionState,
    StatusResponse,
    TurnRecord,
)
from .repo_manager import cleanup_repo, clone_repo, count_files, detect_stack
from .session_store import create_session, delete_session, get_session, update_session


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield


app = FastAPI(title="Codebase Investigator", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Background clone task
# ---------------------------------------------------------------------------

def _clone_task(session_id: str, github_url: str) -> None:
    session = get_session(session_id)
    if not session:
        return
    try:
        repo_path = clone_repo(github_url, session_id)
        stack = detect_stack(repo_path)
        # Extract repo name from URL
        parts = github_url.rstrip("/").split("/")
        repo_name = f"{parts[-2]}/{parts[-1]}" if len(parts) >= 2 else parts[-1]

        session.repo_path = str(repo_path)
        session.repo_name = repo_name
        session.detected_stack = stack
        session.status = "ready"
        update_session(session)
    except Exception as e:
        session = get_session(session_id)
        if session:
            session.status = "error"
            session.error = str(e)
            update_session(session)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.post("/api/repos", response_model=LoadRepoResponse)
async def load_repo(request: LoadRepoRequest, background_tasks: BackgroundTasks):
    session_id = create_session(request.github_url)
    background_tasks.add_task(_clone_task, session_id, request.github_url)
    return LoadRepoResponse(session_id=session_id, status="loading")


@app.get("/api/repos/{session_id}", response_model=StatusResponse)
async def repo_status(session_id: str):
    session = get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    if session.status == "ready":
        try:
            file_count = count_files(Path(session.repo_path))
        except Exception:
            file_count = 0
        return StatusResponse(
            status="ready",
            repo_name=session.repo_name,
            detected_stack=session.detected_stack,
            file_count=file_count,
        )
    elif session.status == "error":
        return StatusResponse(status="error", error=session.error)
    else:
        return StatusResponse(status="loading")


@app.post("/api/repos/{session_id}/ask")
async def ask_question(session_id: str, request: AskRequest):
    session = get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    if session.status != "ready":
        raise HTTPException(status_code=400, detail=f"Session not ready (status: {session.status})")
    if not request.question.strip():
        raise HTTPException(status_code=400, detail="Question cannot be empty")

    repo_path = Path(session.repo_path)
    question = request.question.strip()

    async def event_stream():
        nonlocal session
        session.turn_count += 1
        current_turn = session.turn_count
        update_session(session)

        full_answer = ""
        citations_data = []

        try:
            # --- Investigator phase ---
            async for event in run_investigator(session, question, repo_path):
                yield f"data: {json.dumps(event)}\n\n"

                if event["type"] == "answer_done":
                    full_answer = event["answer"]
                    citations_data = event["citations"]
                elif event["type"] == "error":
                    return

            if not full_answer:
                yield f"data: {json.dumps({'type': 'error', 'message': 'No answer produced'})}\n\n"
                return

            # --- Update conversation history ---
            # Reload fresh session state (might have been updated)
            session = get_session(session_id)

            # Append user + assistant messages to history
            session.messages.append({"role": "user", "content": question})
            session.messages.append({"role": "assistant", "content": full_answer})

            # --- Audit phase (separate call) ---
            yield f"data: {json.dumps({'type': 'auditing'})}\n\n"

            from .models import Citation
            citations = [Citation(**c) for c in citations_data]

            # Run audit in thread pool to avoid blocking event loop
            loop = asyncio.get_event_loop()
            audit = await loop.run_in_executor(
                None,
                run_audit,
                question,
                full_answer,
                citations,
                session.claims,
                repo_path,
            )

            # --- Extract and store claims ---
            new_claims = extract_claims(question, full_answer, current_turn)
            session.claims.extend(new_claims)

            # Store turn record
            turn_record = TurnRecord(
                turn=current_turn,
                question=question,
                answer=full_answer,
                citations=citations,
                audit=audit,
                claims=new_claims,
            )
            session.turns.append(turn_record)
            update_session(session)

            yield f"data: {json.dumps({'type': 'audit', 'data': audit.model_dump()})}\n\n"
            yield f"data: {json.dumps({'type': 'done', 'turn': current_turn})}\n\n"

        except Exception:
            tb = traceback.format_exc()
            yield f"data: {json.dumps({'type': 'error', 'message': tb[:500]})}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.get("/api/repos/{session_id}/history")
async def get_history(session_id: str):
    session = get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    return {
        "session_id": session_id,
        "repo_url": session.repo_url,
        "repo_name": session.repo_name,
        "turn_count": session.turn_count,
        "turns": [t.model_dump() for t in session.turns],
    }


@app.delete("/api/repos/{session_id}")
async def delete_repo(session_id: str):
    session = get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    cleanup_repo(session_id)
    delete_session(session_id)
    return {"status": "deleted"}


# ---------------------------------------------------------------------------
# Serve frontend
# ---------------------------------------------------------------------------

FRONTEND_DIR = Path(__file__).parent.parent / "frontend"


@app.get("/")
async def serve_index():
    index = FRONTEND_DIR / "index.html"
    if index.exists():
        return FileResponse(str(index))
    raise HTTPException(status_code=404, detail="Frontend not found")


# Fallback for any unmatched routes → serve index.html (SPA support)
@app.get("/{full_path:path}")
async def catch_all(full_path: str):
    index = FRONTEND_DIR / "index.html"
    if index.exists():
        return FileResponse(str(index))
    raise HTTPException(status_code=404, detail="Not found")
