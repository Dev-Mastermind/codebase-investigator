"""
Investigator agent: Claude with code tools, agentic tool loop, SSE streaming.
"""
import json
import re
import os
from typing import AsyncGenerator
from pathlib import Path

import anthropic

from .models import Citation, Claim, SessionState
from .tools import INVESTIGATOR_TOOLS, execute_tool

INVESTIGATOR_MODEL = os.getenv("INVESTIGATOR_MODEL", "claude-sonnet-4-6")
MAX_TOOL_ROUNDS = 35

SYSTEM_TEMPLATE = """\
You are an expert code investigator. You have been given access to a GitHub repository and must answer questions about it by reading the actual code — not from memory or assumptions.

Repository: {repo_url}
Detected stack: {stack}

INVESTIGATION RULES:
1. Always use tools to read actual code before making claims. Never guess or hallucinate file paths or function names.
2. Cite every factual claim with [file:start_line-end_line]. Example: "The JWT is signed in [src/auth/jwt.py:45-52]."
3. Distinguish between what the code does and what you infer/recommend. Use "I infer" or "This suggests" for conclusions.
4. For opinion/recommendation questions, ground your suggestions in what you actually observed — no generic advice.
5. Say explicitly when you can't determine something from static analysis alone.
6. Be thorough but focused. Depth on what matters beats breadth on everything.
7. Stop tool use when you have enough evidence to answer confidently. Do not over-investigate.

{claims_context}\
"""

CLAIMS_CONTEXT_TEMPLATE = """\
PRIOR CLAIMS IN THIS CONVERSATION (maintain consistency — do not silently contradict these):
{claims_list}

If your answer must correct a prior claim, explicitly say: "Correction from turn N: ..."
"""


def _build_system(session: SessionState) -> str:
    stack = ", ".join(session.detected_stack) if session.detected_stack else "Unknown"

    if session.claims:
        claims_lines = []
        for c in session.claims[-30:]:  # last 30 claims
            refs = ", ".join(c.file_refs) if c.file_refs else "no citation"
            claims_lines.append(f"  [Turn {c.turn}] {c.text} ({refs})")
        claims_context = CLAIMS_CONTEXT_TEMPLATE.format(claims_list="\n".join(claims_lines))
    else:
        claims_context = ""

    return SYSTEM_TEMPLATE.format(
        repo_url=session.repo_url,
        stack=stack,
        claims_context=claims_context,
    )


def extract_citations(text: str) -> list[Citation]:
    """Parse [file:start-end] and [file:line] citations from answer text."""
    citations = []
    seen = set()
    # Match [path/to/file.ext:10-20] or [path/to/file.ext:10]
    pattern = r'\[([^\[\]\s]+?\.[a-zA-Z0-9]+):(\d+)(?:-(\d+))?\]'
    for m in re.finditer(pattern, text):
        file_path = m.group(1)
        start = int(m.group(2))
        end = int(m.group(3)) if m.group(3) else start
        raw = m.group(0)
        key = (file_path, start, end)
        if key not in seen:
            seen.add(key)
            citations.append(Citation(file=file_path, start_line=start, end_line=end, raw=raw))
    return citations


def extract_claims(question: str, answer: str, turn: int) -> list[Claim]:
    """Extract factual claims with their citations for the claims registry."""
    citations = extract_citations(answer)
    file_refs = [f"{c.file}:{c.start_line}-{c.end_line}" for c in citations]

    # Build a condensed claim per sentence that has a citation
    claim_sentences = []
    sentences = re.split(r'(?<=[.!?])\s+', answer)
    for sent in sentences:
        if re.search(r'\[[^\[\]]+:\d+', sent):
            clean = re.sub(r'\[[^\[\]]+:\d+[^\]]*\]', '[cited]', sent).strip()
            if clean and len(clean) > 15:
                claim_sentences.append(clean[:200])

    if not claim_sentences and citations:
        claim_sentences = [f"Answer about: {question[:100]}"]

    claims = []
    for sent in claim_sentences[:5]:  # cap at 5 claims per turn
        claims.append(Claim(turn=turn, text=sent, file_refs=file_refs[:3]))
    return claims


async def run_investigator(
    session: SessionState,
    question: str,
    repo_path: Path,
) -> AsyncGenerator[dict, None]:
    """
    Async generator yielding SSE-style event dicts:
      {"type": "tool_call", "name": ..., "input": ...}
      {"type": "tool_result", "name": ..., "preview": ...}
      {"type": "answer_chunk", "text": ...}
      {"type": "answer_done", "answer": ..., "citations": [...]}
      {"type": "error", "message": ...}
    """
    client = anthropic.Anthropic()

    system = _build_system(session)

    # Build messages: prior history + new user turn
    messages = list(session.messages)
    messages.append({"role": "user", "content": question})

    full_answer = ""
    tool_rounds = 0
    SOFT_CAP = MAX_TOOL_ROUNDS - 8  # inject "wrap up" signal before hard limit
    soft_cap_injected = False

    try:
        while tool_rounds <= MAX_TOOL_ROUNDS:
            # Inject wrap-up nudge after soft cap to break search loops
            if tool_rounds >= SOFT_CAP and not soft_cap_injected:
                soft_cap_injected = True
                messages.append({
                    "role": "user",
                    "content": (
                        "[System] You have used many tool calls. Stop searching and write your final answer now "
                        "based on what you have already read. If something is unclear, say so explicitly — "
                        "do not use more tools."
                    ),
                })

            response = client.messages.create(
                model=INVESTIGATOR_MODEL,
                system=system,
                messages=messages,
                tools=INVESTIGATOR_TOOLS,
                max_tokens=4096,
            )

            # Collect text content from this response
            response_text = ""
            for block in response.content:
                if hasattr(block, "text"):
                    response_text += block.text

            if response.stop_reason == "end_turn":
                full_answer += response_text
                # Stream the answer in chunks
                words = full_answer.split(" ")
                chunk = ""
                for word in words:
                    chunk += word + " "
                    if len(chunk) > 60:
                        yield {"type": "answer_chunk", "text": chunk}
                        chunk = ""
                if chunk:
                    yield {"type": "answer_chunk", "text": chunk}

                citations = extract_citations(full_answer)
                yield {
                    "type": "answer_done",
                    "answer": full_answer,
                    "citations": [c.model_dump() for c in citations],
                }
                return

            elif response.stop_reason == "tool_use":
                # Add assistant message with tool use blocks
                messages.append({"role": "assistant", "content": response.content})

                # Process each tool call
                tool_results = []
                for block in response.content:
                    if block.type == "tool_use":
                        tool_name = block.name
                        tool_input = block.input

                        yield {"type": "tool_call", "name": tool_name, "input": tool_input}

                        result = execute_tool(repo_path, tool_name, tool_input)

                        # Preview: first 200 chars
                        preview = result[:200] + ("..." if len(result) > 200 else "")
                        yield {"type": "tool_result", "name": tool_name, "preview": preview}

                        tool_results.append({
                            "type": "tool_result",
                            "tool_use_id": block.id,
                            "content": result,
                        })

                messages.append({"role": "user", "content": tool_results})
                tool_rounds += 1

            else:
                # Unexpected stop reason
                full_answer += response_text
                citations = extract_citations(full_answer)
                yield {
                    "type": "answer_done",
                    "answer": full_answer or "(No answer generated)",
                    "citations": [c.model_dump() for c in citations],
                }
                return

        yield {"type": "error", "message": "Investigator exceeded max tool rounds without finishing."}

    except anthropic.APIError as e:
        yield {"type": "error", "message": f"API error: {e}"}
    except Exception as e:
        yield {"type": "error", "message": f"Unexpected error: {e}"}
