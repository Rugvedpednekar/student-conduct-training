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


def get_published_guidance(db: Session, page_name: str) -> list[EditableContent]:
    defaults = {
        section["section_key"]: (section["title"], section["body"])
        for section in EDITABLE_PAGES.get(page_name, {}).get("sections", [])
    }
    return [
        section for section in get_page_content(db, page_name)
        if defaults.get(section.section_key) != (section.title, section.body)
    ]
