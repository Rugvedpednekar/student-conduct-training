import json
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import TrainingCompletion

_QUIZ_FILE = Path(__file__).resolve().parents[1] / "data" / "training_quizzes.json"
QUIZZES = json.loads(_QUIZ_FILE.read_text(encoding="utf-8"))
MODULE_KEYS = tuple(QUIZZES)

PUBLIC_MODULES = {
    key: {
        "title": module["title"],
        "questions": [{"q": question["q"], "options": question["options"]} for question in module["questions"]],
    }
    for key, module in QUIZZES.items()
}


def completed_modules(db: Session, user_id: int) -> list[str]:
    saved = set(db.scalars(select(TrainingCompletion.module_key).where(TrainingCompletion.user_id == user_id)))
    return [key for key in MODULE_KEYS if key in saved]


def record_completion(db: Session, user_id: int, module_key: str) -> None:
    if db.get(TrainingCompletion, (user_id, module_key)) is not None:
        return

    db.add(TrainingCompletion(user_id=user_id, module_key=module_key))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        # A retried or concurrent submission can already have recorded this completion.
        if db.get(TrainingCompletion, (user_id, module_key)) is None:
            raise
