from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import enforce_csrf, get_csrf_token
from app.content_defaults import PAGES
from app.content_service import EDITABLE_PAGES, STAFF_GUIDANCE_PUBLISHED, get_page_content
from app.database import get_db
from app.dependencies import require_role
from app.models import EditableContent, User

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("")
def admin_home(request: Request, user: User = Depends(require_role("admin"))):
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="admin_index.html",
        context={
            "user": user,
            "page_label": "Content Admin",
            "all_pages": PAGES,
            "editable_pages": EDITABLE_PAGES,
            "csrf_token": get_csrf_token(request),
        },
    )


@router.get("/content/{page_name}")
def admin_edit_page(
    request: Request,
    page_name: str,
    saved: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_role("admin")),
):
    if page_name not in EDITABLE_PAGES:
        return JSONResponse(status_code=404, content={"detail": "This page is unavailable in Content Admin."})

    sections = get_page_content(db, page_name)
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="admin_page_edit.html",
        context={
            "user": user,
            "edit_page": page_name,
            "page_label": PAGES[page_name]["label"],
            "sections": sections,
            "saved": next((section for section in sections if section.section_key == saved), None),
            "all_pages": PAGES,
            "csrf_token": get_csrf_token(request),
        },
    )


@router.post("/content/{page_name}/{section_key}")
def admin_update_section(
    request: Request,
    page_name: str,
    section_key: str,
    title: str = Form(..., min_length=1, max_length=255),
    body: str = Form(..., min_length=1, max_length=10000),
    csrf_token: str = Form(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_role("admin")),
):
    enforce_csrf(request, csrf_token)
    if page_name not in EDITABLE_PAGES:
        return JSONResponse(status_code=404, content={"detail": "This page is unavailable in Content Admin."})

    content = db.scalar(
        select(EditableContent).where(
            EditableContent.page_name == page_name,
            EditableContent.section_key == section_key,
        )
    )
    if content is None:
        return JSONResponse(status_code=404, content={"detail": "This guidance section does not exist."})

    title, body = title.strip(), body.strip()
    if not title or not body:
        return JSONResponse(status_code=422, content={"detail": "Enter a title and guidance before saving."})

    metadata = content.metadata_json
    if not isinstance(metadata, dict):
        metadata = {"legacy_metadata": metadata} if metadata is not None else {}
    content.title = title
    content.body = body
    content.metadata_json = {**metadata, STAFF_GUIDANCE_PUBLISHED: True}
    db.commit()

    return RedirectResponse(url=f"/admin/content/{page_name}?saved={section_key}#{section_key}", status_code=303)
