"""Run with python -m scripts.smoke_portal_workflows against isolated synthetic data."""

import json
import os
import re
from datetime import date
from io import BytesIO
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from sqlalchemy import select


def csrf_token(html: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match
    return match[1]


def sign_in(client: TestClient, username: str) -> None:
    response = client.post(
        "/login",
        data={
            "username": username,
            "password": "synthetic-test-passphrase",
            "csrf_token": csrf_token(client.get("/login").text),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text


def verify() -> None:
    from app.database import SessionLocal
    from app.main import app
    from app.models import EditableContent
    from app.services.training import MODULE_KEYS, QUIZZES

    first, second = MODULE_KEYS[:2]
    answers = [question["answer"] for question in QUIZZES[first]["questions"]]
    with TestClient(app) as admin, TestClient(app) as staff:
        assert admin.get("/healthz").json() == {"status": "ok"}
        assert 'class="portal-primary">Sign In' in admin.get("/login").text
        sign_in(admin, "test_admin")
        sign_in(staff, "test_staff")

        dashboard = admin.get("/dashboard")
        assert "Start Training" in dashboard.text
        assert "Run an Overdue Sanctions Report" in dashboard.text
        assert "Content Admin" in dashboard.text
        assert "Content Admin" not in staff.get("/dashboard").text
        token = csrf_token(dashboard.text)
        submission = {"csrf_token": token, "answers": answers}
        assert admin.post(f"/api/training/{second}/quiz", json=submission).status_code == 409
        assert admin.post(f"/api/training/{first}/quiz", json={**submission, "csrf_token": "invalid"}).status_code == 403
        assert admin.post(f"/api/training/{first}/quiz", json={**submission, "answers": []}).status_code == 422
        wrong = answers.copy()
        wrong[0] = (wrong[0] + 1) % len(QUIZZES[first]["questions"][0]["options"])
        failed = admin.post(f"/api/training/{first}/quiz", json={**submission, "answers": wrong}).json()
        assert failed["incorrect"] == [1] and failed["completed"] == []
        for _ in range(2):
            passed = admin.post(f"/api/training/{first}/quiz", json=submission).json()
            assert passed["score"] == 100 and passed["completed"] == [first]
        assert "Continue Training" in admin.get("/dashboard").text
        assert "Start Training" in staff.get("/dashboard").text
        with TestClient(app) as another_device:
            sign_in(another_device, "test_admin")
            assert "Continue Training" in another_device.get("/dashboard").text

        editor = "/admin/content/case-handling"
        case_path = "/case-handling"
        with SessionLocal() as db:
            legacy = db.scalar(select(EditableContent).where(
                EditableContent.page_name == "case-handling",
                EditableContent.section_key == "overview",
            ))
            legacy_id = legacy.id
            legacy.body = "Previously saved private draft"
            legacy.metadata_json = {"existing_setting": True}
            db.commit()
        assert "Previously saved private draft" in admin.get(editor).text
        staff_page = staff.get(case_path).text
        assert "Previously saved private draft" not in staff_page
        assert "Staff Guidance" not in staff_page
        update = {"title": "Review Test <Note>", "body": "Synthetic guidance", "csrf_token": token}
        assert admin.get(editor).status_code == 200
        assert staff.post(f"{editor}/overview", data=update, follow_redirects=False).status_code == 303
        assert "Synthetic guidance" not in staff.get(case_path).text
        result = admin.post(f"{editor}/overview", data=update)
        assert "Your changes are live" in result.text
        published = staff.get(case_path).text
        assert "Staff Guidance" in published
        assert "Review Test &lt;Note&gt;" in published and "Synthetic guidance" in published
        with SessionLocal() as db:
            assert db.get(EditableContent, legacy_id).metadata_json == {
                "existing_setting": True,
                "staff_guidance_published": True,
            }
        assert admin.get("/admin/content/escalation").status_code == 404

        verify_gemini_chat(staff)

        overdue = staff.get("/overdue-sanctions").text
        assert overdue.index('id="process-report"') < overdue.index('id="export-instructions"')
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["Full Name", "Assigned Sanctions", "Status", "Next Deadline"])
        sheet.append(["Synthetic Record", "Example training item", "Open", date(2026, 11, 29)])
        stream = BytesIO()
        workbook.save(stream)

        for date_to, expected in (("2026-11-30", 1), ("2026-11-28", 0)):
            report = staff.post(
                "/api/overdue-sanctions/process",
                files={"file": ("synthetic-maxient.xlsx", stream.getvalue())},
                data={"date_from": "2026-11-01", "date_to": date_to},
            )
            assert report.status_code == 200, report.text
            payload = report.json()
            assert payload["total_rows"] == len(payload["preview_rows"]) == expected
            assert admin.get(payload["download_url"]).status_code == 404
            download = staff.get(payload["download_url"])
            assert download.status_code == 200
            output = load_workbook(BytesIO(download.content))
            assert output["Overdue Sanctions"].max_row == 1 + expected


def verify_gemini_chat(staff: TestClient) -> None:
    from app.services.gemini_chat import EXAMPLE_QUESTIONS, HANDBOOK_SOURCE

    route = "/api/ai-chat"
    assert all(question in staff.get("/ai-chat").text for question in EXAMPLE_QUESTIONS)
    prompt = "How do hearings work? Synthetic user detail"
    with patch("app.services.gemini_chat.httpx.Client", side_effect=AssertionError("Unexpected Google request")):
        assert staff.post(route, json={"message": prompt}).status_code == 503
        result = staff.post(route, json={"message": "How do I use Maxient?"}).json()
        assert result["sources"] == ["Overdue Sanctions"]
        assert staff.post(route, json={"message": "unrelated"}).json()["sources"] == [HANDBOOK_SOURCE]

    original_client = httpx.Client

    def mock_gemini(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert str(request.url) == (
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-flash-latest:generateContent"
        )
        assert request.headers["x-goog-api-key"] == "synthetic-gemini-key"
        assert "synthetic-gemini-key" not in str(request.url)
        assert b"Synthetic user detail" not in request.content
        assert b"Synthetic history detail" not in request.content
        parsed = json.loads(request.content)
        text = parsed["contents"][0]["parts"][0]["text"]
        assert "How do students prepare for a conduct hearing?" in text
        assert "Notification of Complaint" in text
        assert "systemInstruction" in parsed
        return httpx.Response(200, json={
            "candidates": [{
                "finishReason": "STOP",
                "content": {"parts": [{"text": "Private reasoning", "thought": True}, {"text": "Check your notice."},
                                      {"text": "See the handbook."}]},
            }],
        })

    with patch.dict(os.environ, {"GEMINI_API_KEY": "synthetic-gemini-key"}):
        from app.config import Settings

        with patch("app.services.gemini_chat.settings", Settings()):
            transport = httpx.MockTransport(mock_gemini)
            with patch("app.services.gemini_chat.httpx.Client", lambda **kwargs: original_client(transport=transport, **kwargs)):
                result = staff.post(route, json={
                    "message": prompt,
                    "history": [{"role": "user", "content": "Synthetic history detail"}],
                })
                assert result.json() == {"answer": "Check your notice.\nSee the handbook.", "sources": [HANDBOOK_SOURCE]}

            for upstream, expected in ((400, 503), (403, 503), (404, 503), (429, 429), (503, 502), (200, 502)):
                def rejected(request: httpx.Request) -> httpx.Response:
                    return httpx.Response(upstream, json={"error": {"message": "synthetic upstream detail"}})

                transport = httpx.MockTransport(rejected)
                with patch("app.services.gemini_chat.httpx.Client", lambda **kwargs: original_client(transport=transport, **kwargs)):
                    result = staff.post(route, json={"message": prompt})
                    assert result.status_code == expected
                    assert "synthetic upstream detail" not in result.text

            def timeout(request: httpx.Request) -> httpx.Response:
                raise httpx.ReadTimeout("synthetic timeout", request=request)

            transport = httpx.MockTransport(timeout)
            with patch("app.services.gemini_chat.httpx.Client", lambda **kwargs: original_client(transport=transport, **kwargs)):
                assert staff.post(route, json={"message": prompt}).status_code == 504


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        with patch.dict(
            os.environ,
            {
                "SECRET_KEY": "synthetic-test-only-session-key-at-least-32-characters",
                "DATABASE_URL": f"sqlite:///{temp}/portal.db",
                "SECURE_COOKIES": "false",
                "INITIAL_ADMIN_USERNAME": "test_admin",
                "INITIAL_ADMIN_PASSWORD": "synthetic-test-passphrase",
                "INITIAL_USER_USERNAME": "test_staff",
                "INITIAL_USER_PASSWORD": "synthetic-test-passphrase",
                "GEMINI_API_KEY": "",
                "GEMINI_MODEL": "gemini-flash-latest",
            },
        ), patch("tempfile.tempdir", temp):
            verify()
    print("Portal workflow smoke checks passed.")
