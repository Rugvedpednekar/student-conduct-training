from sqlalchemy import select
from sqlalchemy.orm import Session

from app.content_defaults import PAGES
from app.models import EditableContent


def get_page_definition(page_name: str):
    return PAGES.get(page_name)


def get_page_content(db: Session, page_name: str) -> list[EditableContent]:
    rows = db.scalars(select(EditableContent).where(EditableContent.page_name == page_name).order_by(EditableContent.id)).all()
    if rows:
        return rows

    default = PAGES.get(page_name, {"sections": []})
    fallback = []
    for section in default["sections"]:
        fallback.append(
            EditableContent(
                page_name=page_name,
                section_key=section["section_key"],
                title=section["title"],
                body=section["body"],
                metadata_json=section.get("metadata_json"),
            )
        )
    return fallback


# These pages have live templates that can display supplemental staff guidance.
EDITABLE_PAGES = {slug: page for slug, page in PAGES.items() if slug not in {"escalation", "quick-reference"}}


STAFF_GUIDANCE_PUBLISHED = "staff_guidance_published"


def get_published_guidance(db: Session, page_name: str) -> list[EditableContent]:
    if page_name not in EDITABLE_PAGES:
        return []
    return [
        section for section in get_page_content(db, page_name)
        if isinstance(section.metadata_json, dict) and section.metadata_json.get(STAFF_GUIDANCE_PUBLISHED) is True
    ]
