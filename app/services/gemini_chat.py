import re
import logging
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import httpx
from fastapi import HTTPException

from app.config import settings

GEMINI_API = "https://generativelanguage.googleapis.com/v1beta/models"
HANDBOOK_SOURCE = "Student Handbook (2025–26)"
HANDBOOK_LINK = "https://www.hartford.edu/current-students/student-handbook/default.aspx"
HANDBOOK_PATH = Path(__file__).resolve().parents[1] / "data" / "student_handbook.txt"
SYSTEM_INSTRUCTION = (
    "Summarize the supplied public University of Hartford Student Handbook excerpt for the question. "
    "Use only that excerpt and state when it does not answer the question. "
    "Identify the edition as 2025–26 and refer users to the current handbook for policy or deadlines. "
    "Give general information in plain text, without deciding a case. Keep the answer under 180 words."
)


@dataclass(frozen=True)
class HandbookTopic:
    question: str
    keywords: str
    first_heading: str
    next_heading: str


TOPICS = (
    HandbookTopic(
        "How does a student conduct appeal work?",
        r"appeal\w*",
        "D. Appeals",
        "ARTICLE VIII: INTERPRETATION AND REVISION",
    ),
    HandbookTopic(
        "How do students prepare for a conduct hearing?",
        r"hearings?|\badvis[eo]r\w*\b",
        "3. Notification of Complaint & Scheduling",
        "B. Hearing Actions (Sanctions)",
    ),
    HandbookTopic(
        "What are student conduct sanctions?",
        r"sanctions?|probation",
        "B. Hearing Actions (Sanctions)",
        "C. Interim Measures",
    ),
    HandbookTopic(
        "What does the handbook say about conduct expectations?",
        r"handbook|conduct expectations|code of (?:student )?conduct|conduct policies|conduct rules",
        "II. Basic Premise",
        "IV. Definitions",
    ),
)
EXAMPLE_QUESTIONS = tuple(topic.question for topic in TOPICS)


@lru_cache(maxsize=1)
def _public_handbook() -> str:
    return HANDBOOK_PATH.read_text(encoding="utf-8")


def _get_handbook_excerpt(topic: HandbookTopic) -> str:
    handbook = _public_handbook()
    start = handbook.find(f"\n{topic.first_heading}\n")
    if start < 0:
        raise HTTPException(status_code=503, detail="The handbook excerpt is unavailable. Use the handbook link.")
    end = handbook.find(f"\n{topic.next_heading}\n", start + 1)
    if end < 0:
        raise HTTPException(status_code=503, detail="The handbook excerpt is unavailable. Use the handbook link.")
    return handbook[start:end].strip()


def _answer_with_gemini(message: str) -> tuple[str, list[str]]:
    # Route internal workflow questions locally. Gemini receives only known public topics and excerpts.
    if re.search(r"\b(maxient|overdue sanctions?)\b", message, re.IGNORECASE):
        return "Use the Overdue Sanctions guide for Maxient exports, report processing, and staff follow-up.", ["Overdue Sanctions"]
    if re.search(r"\b(crf|case resolution form|hearing resolution letters?)\b", message, re.IGNORECASE):
        return "Use the Case Handling guide for the internal resolution form and letter workflow.", ["Case Handling"]

    topic = next((item for item in TOPICS if item.question.casefold() == message.strip().casefold()), None)
    if topic is None:
        topic = next((item for item in TOPICS if re.search(rf"\b(?:{item.keywords})\b", message, re.IGNORECASE)), None)
    if topic is None:
        return "Choose a general handbook topic such as hearings, appeals, sanctions, or conduct expectations.", [HANDBOOK_SOURCE]

    api_key = settings.gemini_api_key.get_secret_value().strip()
    if not api_key:
        raise HTTPException(status_code=503, detail="AI Chat is unavailable until a Gemini key is configured. Use the handbook link.")
    model = settings.gemini_model.strip().removeprefix("models/")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", model):
        raise HTTPException(status_code=503, detail="The Gemini model setting is invalid. Contact the portal administrator.")

    payload = {
        "systemInstruction": {"parts": [{"text": SYSTEM_INSTRUCTION}]},
        "contents": [{
            "role": "user",
            "parts": [{"text": f"Question: {topic.question}\n\nPublic handbook excerpt:\n{_get_handbook_excerpt(topic)}"}],
        }],
        "generationConfig": {"maxOutputTokens": 2048},
    }
    try:
        with httpx.Client(timeout=25.0) as client:
            response = client.post(
                f"{GEMINI_API}/{model}:generateContent",
                headers={"x-goog-api-key": api_key},
                json=payload,
            )
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="Gemini took too long to respond. Try again.") from None
    except httpx.RequestError:
        raise HTTPException(status_code=502, detail="Gemini could not be reached. Try again shortly.") from None

    if response.status_code == 429:
        raise HTTPException(status_code=429, detail="Gemini has reached its request limit. Wait before retrying or use the handbook.")
    if response.status_code in {400, 401, 403, 404}:
        raise HTTPException(status_code=503, detail="Gemini rejected the request. Ask the portal administrator to check the key and model.")
    if not response.is_success:
        logging.getLogger(__name__).warning('Gemini upstream HTTP %s', response.status_code)
        raise HTTPException(status_code=502, detail="Gemini is temporarily unavailable. Try again shortly.")

    try:
        result = response.json()
        candidate = (result.get("candidates") or [{}])[0]
        blocked = (result.get("promptFeedback") or {}).get("blockReason")
        finish_reason = candidate.get("finishReason")
        parts = (candidate.get("content") or {}).get("parts", [])
        answer = "\n".join(part["text"].strip() for part in parts if not part.get("thought") and part.get("text")).strip()
    except (ValueError, AttributeError, KeyError, TypeError):
        raise HTTPException(status_code=502, detail="Gemini returned an unreadable response. Try again.") from None

    if blocked or finish_reason not in {None, "STOP"} or not answer:
        raise HTTPException(status_code=502, detail="Gemini did not return a complete answer. Try again or use the handbook.")

    return answer, [HANDBOOK_SOURCE]


# Reviewed summaries of the bundled 2025–26 public handbook, not generated answers.
_LOCAL_SUMMARIES = (
    "Only the respondent may appeal a hearing resolution. Submit the appeal electronically through the self-service portal to the Dean of Students or designee within five calendar days of receiving the resolution notification. The grounds are a material procedural error that would substantially change the outcome, or previously unknown evidence that would substantially change it (the latter is unavailable if the student did not attend the scheduled hearing). The appeal is reviewed for timeliness and grounds; the written decision may uphold, reverse, or modify the resolution and is final.",
    "Check your University email for the written complaint and hearing notice. The notice identifies the alleged violations, hearing officer, time and location. Generally it is delivered at least two business days before the hearing unless the notice period is waived. Students can respond to allegations and present relevant information. An eligible full-time University faculty or staff advisor may accompany them, subject to handbook restrictions. A hearing may proceed in a student's absence.",
    "Sanctions may be imposed individually or together when a student is found responsible for a conduct violation. Examples include disciplinary warning, probation, restitution, loss of privileges, suspension and expulsion. The severity depends on the violation and related circumstances. Missing a sanction deadline may result in more severe sanctions. Staff should consult the handbook and the actual resolution for applicable requirements.",
    "Students are responsible for knowing and following University policies, exercising reasonable judgment, and respecting the welfare and rights of others. The conduct process generally provides notice of the complaint, an opportunity to review it, and an opportunity to respond before a decision."
)


def answer_handbook_question(message: str) -> tuple[str, list[str]]:
    try:
        return _answer_with_gemini(message)
    except HTTPException as exc:
        if exc.status_code not in {429, 502, 503, 504}:
            raise
        topic = next((item for item in TOPICS if item.question.casefold() == message.strip().casefold()), None)
        if topic is None:
            topic = next((item for item in TOPICS if re.search(rf"\b(?:{item.keywords})\b", message, re.IGNORECASE)), None)
        if topic is None:
            raise
        logging.getLogger(__name__).warning("Using local handbook summary after provider error %s", exc.status_code)
        return (
            "Handbook summary (offline fallback; Gemini is unavailable):\n\n"
            + _LOCAL_SUMMARIES[TOPICS.index(topic)]
            + "\n\nThis is based on the 2025–26 handbook. Confirm current policies and deadlines using the official handbook link.",
            [HANDBOOK_SOURCE],
        )
