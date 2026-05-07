import uuid
from typing import Optional
from .models import SessionState


_sessions: dict[str, SessionState] = {}


def create_session(repo_url: str) -> str:
    session_id = str(uuid.uuid4())
    _sessions[session_id] = SessionState(
        session_id=session_id,
        repo_url=repo_url,
        repo_name="",
        repo_path="",
        detected_stack=[],
        messages=[],
        claims=[],
        turn_count=0,
        turns=[],
        status="loading",
    )
    return session_id


def get_session(session_id: str) -> Optional[SessionState]:
    return _sessions.get(session_id)


def update_session(session: SessionState) -> None:
    _sessions[session.session_id] = session


def delete_session(session_id: str) -> None:
    _sessions.pop(session_id, None)
