import os
import tempfile
import uuid
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from app.auth import enforce_csrf, get_csrf_token
from app.content_defaults import PAGES
from app.content_service import get_published_guidance
from app.database import get_db
from app.dependencies import get_current_user
from app.models import User
from app.schemas import ChatRequest, TrainingQuizSubmission
from app.services.gemini_chat import EXAMPLE_QUESTIONS, HANDBOOK_LINK, HANDBOOK_SOURCE, answer_handbook_question
from app.services.overdue_sanctions import OverdueSanctionsError, process_overdue_sanctions_workbook
from app.services.training import MODULE_KEYS, PUBLIC_MODULES, QUIZZES, completed_modules, record_completion

router = APIRouter()
_DOWNLOAD_TTL = timedelta(hours=1)
_generated_downloads: dict[str, dict[str, str | int | datetime]] = {}


def _cleanup_expired_downloads() -> None:
    now = datetime.utcnow()
    expired_ids = [
        file_id
        for file_id, metadata in _generated_downloads.items()
        if isinstance(metadata.get("expires_at"), datetime) and metadata["expires_at"] < now
    ]
    for file_id in expired_ids:
        metadata = _generated_downloads.pop(file_id, None)
        path = metadata.get("path") if metadata else None
        if isinstance(path, str) and os.path.exists(path):
            try:
                os.remove(path)
            except OSError:
                pass


def render_portal_page(request: Request, user: User, db: Session, page_name: str, **context):
    template_name = "index.html" if page_name == "dashboard" else f"{page_name}.html"
    return request.app.state.templates.TemplateResponse(
        request=request,
        name=template_name,
        context={
            "user": user,
            "page_name": page_name,
            "page_label": PAGES[page_name]["label"],
            "all_pages": PAGES,
            "csrf_token": get_csrf_token(request),
            "guidance": get_published_guidance(db, page_name),
            **context,
        },
    )


@router.get("/")
def root_redirect(request: Request):
    if request.session.get("user_id"):
        return RedirectResponse(url="/dashboard", status_code=303)
    return RedirectResponse(url="/login", status_code=303)


@router.get("/dashboard", response_class=HTMLResponse)
def dashboard(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    completed = completed_modules(db, user.id)
    next_key = next((key for key in MODULE_KEYS if key not in completed), None)
    return render_portal_page(
        request, user, db, "dashboard",
        completed_count=len(completed), module_count=len(MODULE_KEYS),
        next_module=PUBLIC_MODULES[next_key]["title"] if next_key else None,
    )


@router.get("/training-flow", response_class=HTMLResponse)
def training_flow(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return render_portal_page(
        request, user, db, "training-flow",
        completed=completed_modules(db, user.id), modules=PUBLIC_MODULES,
    )


@router.post("/api/training/{module_key}/quiz")
def submit_training_quiz(
    module_key: str,
    submission: TrainingQuizSubmission,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    enforce_csrf(request, submission.csrf_token)
    module = QUIZZES.get(module_key)
    if module is None:
        return JSONResponse(status_code=404, content={"detail": "Training module not found."})

    completed = completed_modules(db, user.id)
    index = MODULE_KEYS.index(module_key)
    if index and module_key not in completed and MODULE_KEYS[index - 1] not in completed:
        return JSONResponse(status_code=409, content={"detail": "Complete the previous module first."})

    questions = module["questions"]
    if len(submission.answers) != len(questions) or any(
        not 0 <= answer < len(question["options"])
        for answer, question in zip(submission.answers, questions)
    ):
        return JSONResponse(status_code=422, content={"detail": "Choose an answer for every question."})

    incorrect = [
        index for index, (answer, question) in enumerate(zip(submission.answers, questions), start=1)
        if answer != question["answer"]
    ]
    if not incorrect:
        record_completion(db, user.id, module_key)
        completed = completed_modules(db, user.id)
    return {
        "incorrect": incorrect,
        "score": round(100 * (len(questions) - len(incorrect)) / len(questions)),
        "completed": completed,
    }


@router.get("/office-overview", response_class=HTMLResponse)
def office_overview(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return render_portal_page(request, user, db, "office-overview")


@router.get("/systems", response_class=HTMLResponse)
def systems(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return render_portal_page(request, user, db, "systems")


@router.get("/responsibilities", response_class=HTMLResponse)
def responsibilities(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return render_portal_page(request, user, db, "responsibilities")


@router.get("/case-handling", response_class=HTMLResponse)
def case_handling(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return render_portal_page(request, user, db, "case-handling")


@router.get("/sanctions", response_class=HTMLResponse)
def sanctions(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return render_portal_page(request, user, db, "sanctions")


@router.get("/overdue-sanctions", response_class=HTMLResponse)
def overdue_sanctions_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return render_portal_page(request, user, db, "overdue-sanctions")


@router.post("/api/overdue-sanctions/process")
async def process_overdue_sanctions(
    file: UploadFile = File(...),
    date_from: str = Form(...),
    date_to: str = Form(...),
    user: User = Depends(get_current_user),
):
    filename = file.filename or "overdue-sanctions.xlsx"
    if not filename.lower().endswith(".xlsx"):
        return JSONResponse(status_code=400, content={"detail": "Please upload a .xlsx file exported from Maxient."})

    uploaded_bytes = await file.read()
    if not uploaded_bytes:
        return JSONResponse(status_code=400, content={"detail": "Uploaded file is empty."})

    try:
        parsed_date_from = datetime.strptime(date_from, "%Y-%m-%d").date()
        parsed_date_to = datetime.strptime(date_to, "%Y-%m-%d").date()
    except ValueError:
        return JSONResponse(status_code=400, content={"detail": "Invalid date format. Use YYYY-MM-DD."})

    if parsed_date_from > parsed_date_to:
        return JSONResponse(status_code=400, content={"detail": "Invalid date range. 'From' date cannot be later than 'To' date."})

    try:
        processed = process_overdue_sanctions_workbook(
            uploaded_bytes,
            date_from=parsed_date_from,
            date_to=parsed_date_to,
        )
    except OverdueSanctionsError as exc:
        return JSONResponse(status_code=400, content={"detail": str(exc)})
    except Exception:
        return JSONResponse(status_code=400, content={"detail": "Spreadsheet parsing error. Please verify the uploaded export format."})

    safe_from = parsed_date_from.strftime("%m-%d-%Y")
    safe_to = parsed_date_to.strftime("%m-%d-%Y")
    out_name = f"Overdue Sanctions ({safe_from} - {safe_to}).xlsx"
    temp_dir = tempfile.gettempdir()
    file_id = uuid.uuid4().hex
    temp_path = os.path.join(temp_dir, f"overdue-sanctions-{file_id}.xlsx")
    with open(temp_path, "wb") as output_file:
        output_file.write(processed.workbook_content)

    _cleanup_expired_downloads()
    _generated_downloads[file_id] = {
        "path": temp_path,
        "filename": out_name,
        "user_id": user.id,
        "expires_at": datetime.utcnow() + _DOWNLOAD_TTL,
    }

    return JSONResponse(
        status_code=200,
        content={
            "total_rows": processed.total_rows,
            "preview_columns": processed.preview_columns,
            "preview_rows": processed.preview_rows,
            "download_url": f"/api/overdue-sanctions/download/{file_id}",
            "download_filename": out_name,
        },
    )


@router.get("/api/overdue-sanctions/download/{file_id}")
def download_overdue_sanctions_file(
    file_id: str,
    user: User = Depends(get_current_user),
):
    _cleanup_expired_downloads()
    file_info = _generated_downloads.get(file_id)
    if not file_info or file_info["user_id"] != user.id:
        return JSONResponse(status_code=404, content={"detail": "Download file not found or expired. Please process the report again."})

    path = file_info.get("path")
    filename = file_info["filename"]
    if not isinstance(path, str) or not os.path.exists(path):
        _generated_downloads.pop(file_id, None)
        return JSONResponse(status_code=404, content={"detail": "Download file not found or expired. Please process the report again."})

    with open(path, "rb") as file_stream:
        content = file_stream.read()

    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=headers,
    )


@router.get("/parent-letters", response_class=HTMLResponse)
def parent_letters(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return render_portal_page(request, user, db, "parent-letters")


@router.get("/hearing", response_class=HTMLResponse)
def hearing_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return render_portal_page(request, user, db, "hearing")




@router.get("/about", response_class=HTMLResponse)
def about_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return render_portal_page(request, user, db, "about")


@router.get("/ai-chat", response_class=HTMLResponse)
def ai_chat_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return render_portal_page(
        request, user, db, "ai-chat",
        example_questions=EXAMPLE_QUESTIONS, handbook_link=HANDBOOK_LINK,
        source_links={
            HANDBOOK_SOURCE: HANDBOOK_LINK,
            "Case Handling": "/case-handling",
            "Overdue Sanctions": "/overdue-sanctions",
        },
    )


@router.post("/api/ai-chat", response_class=JSONResponse)
def ai_chat(
    payload: ChatRequest,
    user: User = Depends(get_current_user),
):
    try:
        answer, sources = answer_handbook_question(payload.message)
        return {"answer": answer, "sources": sources}
    except HTTPException as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    except Exception:
        return JSONResponse(
            status_code=500,
            content={"detail": "AI Chat encountered an unexpected error. Please contact Student Conduct staff if this continues."},
        )
