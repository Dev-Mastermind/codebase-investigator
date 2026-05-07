from pydantic import BaseModel, field_validator
from typing import Optional
from enum import Enum


class TrustLevel(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    UNRELIABLE = "unreliable"


class CitationStatus(str, Enum):
    VERIFIED = "verified"
    INACCURATE = "inaccurate"
    NOT_FOUND = "not_found"
    UNCHECKED = "unchecked"


class Citation(BaseModel):
    file: str
    start_line: Optional[int] = None
    end_line: Optional[int] = None
    raw: str


class VerifiedCitation(BaseModel):
    file: str
    lines: Optional[str] = None
    status: CitationStatus
    note: Optional[str] = None


class AuditIssue(BaseModel):
    severity: str  # critical | moderate | minor
    description: str


class Audit(BaseModel):
    trust_level: TrustLevel
    verified_citations: list[VerifiedCitation]
    issues: list[AuditIssue]
    missing_checks: list[str]
    overall_assessment: str


class Claim(BaseModel):
    turn: int
    text: str
    file_refs: list[str]


class ConversationMessage(BaseModel):
    role: str
    content: str
    turn: int


class TurnRecord(BaseModel):
    turn: int
    question: str
    answer: str
    citations: list[Citation]
    audit: Audit
    claims: list[Claim]


class SessionState(BaseModel):
    session_id: str
    repo_url: str
    repo_name: str
    repo_path: str
    detected_stack: list[str]
    messages: list[dict]  # raw anthropic message format
    claims: list[Claim]
    turn_count: int
    turns: list[TurnRecord]
    status: str  # "loading" | "ready" | "error"
    error: Optional[str] = None


class LoadRepoRequest(BaseModel):
    github_url: str

    @field_validator("github_url")
    @classmethod
    def validate_github_url(cls, v: str) -> str:
        v = v.strip().rstrip("/")
        if not (v.startswith("https://github.com/") or v.startswith("http://github.com/")):
            raise ValueError("Only public GitHub URLs are supported")
        parts = v.replace("https://github.com/", "").replace("http://github.com/", "").split("/")
        if len(parts) < 2:
            raise ValueError("URL must point to a repository (owner/repo)")
        return v


class LoadRepoResponse(BaseModel):
    session_id: str
    status: str


class StatusResponse(BaseModel):
    status: str  # "loading" | "ready" | "error"
    repo_name: Optional[str] = None
    detected_stack: Optional[list[str]] = None
    file_count: Optional[int] = None
    error: Optional[str] = None


class AskRequest(BaseModel):
    question: str


class SseEvent(BaseModel):
    type: str
    data: Optional[dict] = None
    text: Optional[str] = None
