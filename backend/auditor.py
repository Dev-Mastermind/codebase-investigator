"""
Audit agent: completely separate Claude call, no tools, no investigator context.

Receives:
  - The user's question
  - The investigator's answer (truncated if huge)
  - Actual file content for each cited location (fetched independently, capped)
  - Prior claims from the session

Returns a structured Audit with trust level, verified citations, issues, missing checks.

Self-scoring rule enforced by design:
  - This function is called AFTER the investigator finishes
  - It gets a fresh client, fresh messages, no shared context
  - It cannot access tools — it receives raw evidence as text
  - Forced JSON output via tool_use to prevent truncated/unparseable responses
"""
import os
from pathlib import Path

import anthropic

from .models import (
    Audit,
    AuditIssue,
    Citation,
    Claim,
    TrustLevel,
    VerifiedCitation,
    CitationStatus,
)
from .repo_manager import read_file

AUDITOR_MODEL = os.getenv("AUDITOR_MODEL", "claude-sonnet-4-6")

MAX_ANSWER_CHARS = 6000     # truncate very long answers to keep audit prompt manageable
MAX_CITATIONS = 8           # check only the first N citations
MAX_CITATION_LINES = 40     # limit lines fetched per citation

AUDITOR_SYSTEM = """\
You are a rigorous, impartial audit system for AI-generated code analysis.

You receive a question, an AI-generated answer, the actual file content for each citation, and prior claims from this conversation.

YOUR JOB: Determine whether the answer is trustworthy and flag problems.

CHECK EACH OF THESE:
1. CITATION ACCURACY — For each [file:lines] citation, does the provided file content actually support the claim made?
   - "verified": content clearly supports the claim
   - "inaccurate": content does NOT support the claim (hallucination or misread)
   - "not_found": file/lines could not be fetched (may indicate hallucination)
   - "unchecked": no content provided for this citation

2. REASONING QUALITY — Are conclusions logically supported by the code shown? Flag unsupported leaps.

3. OVERCONFIDENCE — Does the answer assert definitive facts the code doesn't clearly establish?

4. CONSISTENCY — Does this answer contradict prior claims without acknowledging it?

5. COMPLETENESS — Are there obvious files or patterns the investigator should have checked?

RULES:
- You have no tools. Analyze only what is given.
- Do not be lenient. Your job is to protect the user from bad information.
- If citations check out and reasoning is sound, say so — don't manufacture issues.
- Be specific: name the file and line, quote the discrepancy.

You MUST call the submit_audit tool with your findings. Do not respond in plain text.
"""

# Tool definition to force structured JSON output from auditor
AUDIT_TOOL = {
    "name": "submit_audit",
    "description": "Submit the completed audit of the investigator's answer.",
    "input_schema": {
        "type": "object",
        "properties": {
            "trust_level": {
                "type": "string",
                "enum": ["high", "medium", "low", "unreliable"],
                "description": "Overall trust level of the answer",
            },
            "verified_citations": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "file": {"type": "string"},
                        "lines": {"type": "string"},
                        "status": {
                            "type": "string",
                            "enum": ["verified", "inaccurate", "not_found", "unchecked"],
                        },
                        "note": {"type": "string"},
                    },
                    "required": ["file", "status"],
                },
            },
            "issues": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "severity": {
                            "type": "string",
                            "enum": ["critical", "moderate", "minor"],
                        },
                        "description": {"type": "string"},
                    },
                    "required": ["severity", "description"],
                },
            },
            "missing_checks": {
                "type": "array",
                "items": {"type": "string"},
            },
            "overall_assessment": {
                "type": "string",
                "description": "2-3 sentence summary of trustworthiness",
            },
        },
        "required": ["trust_level", "verified_citations", "issues", "missing_checks", "overall_assessment"],
    },
}


def _build_audit_prompt(
    question: str,
    answer: str,
    citations_with_content: list[dict],
    prior_claims: list[Claim],
) -> str:
    parts = []
    parts.append(f"## Question\n{question}\n")

    # Truncate very long answers
    if len(answer) > MAX_ANSWER_CHARS:
        truncated = answer[:MAX_ANSWER_CHARS]
        parts.append(f"## Answer to Audit (truncated at {MAX_ANSWER_CHARS} chars)\n{truncated}\n[... truncated ...]\n")
    else:
        parts.append(f"## Answer to Audit\n{answer}\n")

    if citations_with_content:
        parts.append(f"## Cited File Contents (fetched independently, showing first {MAX_CITATIONS})\n")
        for item in citations_with_content:
            cit = item["citation"]
            content = item["content"]
            # Truncate content to keep prompt manageable
            lines = content.split("\n")
            if len(lines) > MAX_CITATION_LINES + 3:
                content = "\n".join(lines[:MAX_CITATION_LINES]) + f"\n[... {len(lines) - MAX_CITATION_LINES} more lines ...]"
            parts.append(f"### [{cit['file']}:{cit.get('start_line', '?')}-{cit.get('end_line', '?')}]")
            parts.append(f"```\n{content}\n```\n")
    else:
        parts.append("## Cited File Contents\n(No citations found in answer)\n")

    if prior_claims:
        parts.append("## Prior Claims in This Conversation\n")
        for c in prior_claims[-15:]:
            refs = ", ".join(c.file_refs) if c.file_refs else "—"
            parts.append(f"- [Turn {c.turn}] {c.text} (refs: {refs})")
        parts.append("")

    parts.append("Call submit_audit with your findings.")
    return "\n".join(parts)


def _fetch_citation_content(repo_path: Path, citations: list[Citation]) -> list[dict]:
    results = []
    for cit in citations[:MAX_CITATIONS]:
        # Narrow the line range for the auditor to just what was cited
        start = cit.start_line
        end = cit.end_line
        if start and end and (end - start) > MAX_CITATION_LINES:
            end = start + MAX_CITATION_LINES
        content = read_file(repo_path, cit.file, start_line=start, end_line=end)
        results.append({
            "citation": cit.model_dump(),
            "content": content,
        })
    return results


def _parse_tool_result(data: dict) -> Audit:
    try:
        trust_level = TrustLevel(data.get("trust_level", "medium"))
    except ValueError:
        trust_level = TrustLevel.MEDIUM

    verified = []
    for v in data.get("verified_citations", []):
        try:
            status = CitationStatus(v.get("status", "unchecked"))
        except ValueError:
            status = CitationStatus.UNCHECKED
        verified.append(VerifiedCitation(
            file=v.get("file", ""),
            lines=v.get("lines"),
            status=status,
            note=v.get("note"),
        ))

    issues = []
    for iss in data.get("issues", []):
        issues.append(AuditIssue(
            severity=iss.get("severity", "minor"),
            description=iss.get("description", ""),
        ))

    return Audit(
        trust_level=trust_level,
        verified_citations=verified,
        issues=issues,
        missing_checks=data.get("missing_checks", []),
        overall_assessment=data.get("overall_assessment", ""),
    )


def _fallback_audit(reason: str) -> Audit:
    return Audit(
        trust_level=TrustLevel.MEDIUM,
        verified_citations=[],
        issues=[AuditIssue(severity="minor", description=f"Audit system error: {reason}")],
        missing_checks=[],
        overall_assessment=f"Audit could not complete: {reason}",
    )


def run_audit(
    question: str,
    answer: str,
    citations: list[Citation],
    prior_claims: list[Claim],
    repo_path: Path,
) -> Audit:
    """
    Synchronous audit call — completely separate from the investigator.
    No tools, no shared context, no message history from the investigator.
    Uses tool_use to force structured JSON output (prevents truncation bugs).
    """
    client = anthropic.Anthropic()

    # Independently fetch cited content
    citation_content = _fetch_citation_content(repo_path, citations)

    prompt = _build_audit_prompt(question, answer, citation_content, prior_claims)

    try:
        response = client.messages.create(
            model=AUDITOR_MODEL,
            system=AUDITOR_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
            tools=[AUDIT_TOOL],
            tool_choice={"type": "tool", "name": "submit_audit"},
            max_tokens=4096,
        )

        for block in response.content:
            if block.type == "tool_use" and block.name == "submit_audit":
                return _parse_tool_result(block.input)

        return _fallback_audit("Auditor did not call submit_audit tool.")
    except anthropic.APIError as e:
        return _fallback_audit(f"API error: {e}")
    except Exception as e:
        return _fallback_audit(f"Unexpected error: {e}")
