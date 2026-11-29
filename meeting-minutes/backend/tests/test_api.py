"""API against a real PostgreSQL with row-level security (connections as mahdar_app)."""

from __future__ import annotations

import subprocess

import pytest
from fastapi.testclient import TestClient
from helpers import analysis, item, seg, transcript

H = {"X-Requested-With": "mahdar"}
PASSWORD = "correct horse battery staple"


@pytest.fixture(scope="module")
def app(database):
    import importlib

    import mahdar.main

    importlib.reload(mahdar.main)
    return mahdar.main.app


@pytest.fixture(scope="module")
def orgs(database):
    from mahdar.cli import _create_org_and_admin
    from mahdar.db import repo
    from mahdar.db.core import system_tx
    from mahdar.security.passwords import hash_password

    a_org, _a_admin = _create_org_and_admin("جهة أ", "admin-a@example.com", "مدير أ", PASSWORD)
    b_org, _ = _create_org_and_admin("جهة ب", "admin-b@example.com", "مدير ب", PASSWORD)
    with system_tx() as c:
        repo.create_user(c, a_org, "viewer-a@example.com", "مطلع", hash_password(PASSWORD), "viewer")
        repo.create_user(c, a_org, "editor-a@example.com", "محرر", hash_password(PASSWORD), "editor")
    return {"a": a_org, "b": b_org}


def login(app, email: str) -> TestClient:
    c = TestClient(app)
    r = c.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return c


@pytest.fixture(scope="module")
def tone(tmp_path_factory):
    p = tmp_path_factory.mktemp("audio") / "tone.wav"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-ar", "16000", str(p)],
        check=True,
    )
    return p


def test_login_and_me(app, orgs):
    c = login(app, "admin-a@example.com")
    me = c.get("/api/auth/me").json()
    assert me["role"] == "admin" and me["org_name"] == "جهة أ"


def test_wrong_password_and_lockout(app, orgs):
    c = TestClient(app)
    for _ in range(5):
        assert (
            c.post(
                "/api/auth/login", json={"email": "editor-a@example.com", "password": "wrong-password-123"}
            ).status_code
            == 401
        )
    r = c.post("/api/auth/login", json={"email": "editor-a@example.com", "password": PASSWORD})
    assert r.status_code == 401 and "مقفل" in r.json()["detail"]
    from sqlalchemy import text

    from mahdar.db.core import system_tx

    with system_tx() as conn:
        conn.execute(
            text("update users set failed_logins = 0, locked_until = null where email = 'editor-a@example.com'")
        )


def test_state_changes_need_the_csrf_header(app, orgs):
    c = login(app, "admin-a@example.com")
    assert c.post("/api/glossary", json={"term": "ERP"}).status_code == 403
    assert (
        c.post(
            "/api/glossary", json={"term": "ERP", "variants": ["إي آر بي"], "category": "acronym"}, headers=H
        ).status_code
        == 201
    )


def test_glossary_term_imported_without_variants_lists_an_empty_list(app, orgs):
    # Observed: terms imported from a JSON file had no variants; the Settings page crashed on them.
    from mahdar.db import repo
    from mahdar.db.core import org_tx

    with org_tx(orgs["a"]) as c:
        repo.upsert_glossary(c, orgs["a"], {"term": "سارة", "category": "person"})
    c = login(app, "admin-a@example.com")
    terms = {t["term"]: t for t in c.get("/api/glossary").json()}
    assert terms["سارة"]["variants"] == [] and terms["سارة"]["note"] is None


def test_viewer_cannot_upload_or_edit(app, orgs, tone):
    c = login(app, "viewer-a@example.com")
    with open(tone, "rb") as f:
        r = c.post("/api/meetings", data={"title": "اختبار"}, files={"file": ("tone.wav", f, "audio/wav")}, headers=H)
    assert r.status_code == 403
    assert c.post("/api/glossary", json={"term": "X"}, headers=H).status_code == 403


def test_upload_validation(app, orgs, tmp_path):
    c = login(app, "editor-a@example.com")
    bad = tmp_path / "notes.txt"
    bad.write_text("ليس ملفاً صوتياً")
    with open(bad, "rb") as f:
        r = c.post("/api/meetings", data={"title": "اختبار"}, files={"file": ("notes.txt", f, "text/plain")}, headers=H)
    assert r.status_code == 422 and "امتداد" in r.json()["detail"]
    fake = tmp_path / "fake.mp3"
    fake.write_bytes(b"not really audio" * 100)
    with open(fake, "rb") as f:
        r = c.post("/api/meetings", data={"title": "اختبار"}, files={"file": ("fake.mp3", f, "audio/mpeg")}, headers=H)
    assert r.status_code == 422


@pytest.fixture(scope="module")
def meeting(app, orgs, tone):
    """An uploaded meeting with a transcript, an analysis and a verification already stored."""
    c = login(app, "editor-a@example.com")
    with open(tone, "rb") as f:
        r = c.post(
            "/api/meetings",
            data={"title": "اجتماع اختبار", "meeting_date": "2026-12-01", "classification": "confidential"},
            files={"file": ("tone.wav", f, "audio/wav")},
            headers=H,
        )
    assert r.status_code == 201, r.text
    mid = r.json()["id"]
    from mahdar.db import repo
    from mahdar.db.core import org_tx
    from mahdar.pipeline.verification import verify

    t = transcript(
        seg("S0001", "SPK_1", "إذن تقرر اعتماد ميزانية المرحلة الأولى بمبلغ مليونين وأربعمائة ألف جنيه.", 0, 6),
        seg("S0002", "SPK_2", "إحنا شايفين إن النظام ده ممكن يوفر وقت، بس محتاجين نراجع التكلفة الأول.", 6, 12),
    )
    an = analysis(
        item(
            "I001",
            "decision_approved",
            "تقرر اعتماد ميزانية المرحلة الأولى بمبلغ 2,400,000 جنيه.",
            [("S0001", "تقرر اعتماد ميزانية المرحلة الأولى")],
        ),
        item("I002", "decision_approved", "تقرر اعتماد النظام.", [("S0002", "النظام ده ممكن يوفر وقت")]),
    )
    rep, _ = verify(t, an, meta={}, glossary=[], llm=None)
    with org_tx(orgs["a"]) as conn:
        repo.save_artifact(conn, orgs["a"], mid, "transcript", t.model_dump(), agent="test")
        repo.save_artifact(conn, orgs["a"], mid, "analysis", an.model_dump(), agent="test")
        repo.save_artifact(conn, orgs["a"], mid, "verification", rep.model_dump(), agent="test")
    return mid


def test_upload_is_queued_and_audited(app, meeting):
    c = login(app, "editor-a@example.com")
    d = c.get(f"/api/meetings/{meeting}").json()
    assert d["status"] == "uploaded" and d["job"]["status"] == "queued" and d["classification"] == "confidential"
    actions = [e["action"] for e in c.get(f"/api/meetings/{meeting}/audit").json()]
    assert "meeting.uploaded" in actions


def test_other_organization_cannot_see_the_meeting(app, meeting):
    b = login(app, "admin-b@example.com")
    assert b.get(f"/api/meetings/{meeting}").status_code == 404
    assert b.get(f"/api/meetings/{meeting}/transcript").status_code == 404
    assert b.get("/api/meetings").json() == []
    assert b.get(f"/api/meetings/{meeting}/audio?start=0&end=1").status_code == 404


def test_row_level_security_blocks_queries_without_the_right_organization(meeting, orgs):
    # Even a raw query on the application role sees nothing outside its organization.
    from sqlalchemy import text

    from mahdar.db.core import org_tx, system_tx

    with system_tx() as c:
        assert c.execute(text("select count(*) from meetings")).scalar_one() == 0
        assert c.execute(text("select count(*) from artifacts")).scalar_one() == 0
    with org_tx(orgs["b"]) as c:
        assert c.execute(text("select count(*) from meetings")).scalar_one() == 0
    with org_tx(orgs["a"]) as c:
        assert c.execute(text("select count(*) from meetings")).scalar_one() >= 1


def test_queries_filter_by_organization_even_when_rls_is_bypassed(meeting, orgs):
    # The owner role bypasses RLS here (superuser in tests): the repository's own filters must hold.
    from sqlalchemy import text

    from mahdar.db import repo
    from mahdar.db.core import owner_engine, runtime_role_bypasses_rls

    assert not runtime_role_bypasses_rls()  # the API and worker role is subject to RLS
    with owner_engine().begin() as c:
        c.execute(text("select set_config('mahdar.org_id', :o, true)"), {"o": orgs["b"]})
        assert repo.list_meetings(c) == []
        assert repo.get_meeting(c, meeting) is None
        assert repo.latest_artifact(c, meeting, "transcript") is None
        assert repo.meeting_blobs(c, meeting) == []
        assert repo.audit_entries(c, orgs["b"], meeting) == []
    with owner_engine().begin() as c:
        c.execute(text("select set_config('mahdar.org_id', :o, true)"), {"o": orgs["a"]})
        assert repo.get_meeting(c, meeting) is not None


def test_content_is_encrypted_at_rest(meeting, orgs):
    from sqlalchemy import text

    from mahdar.db.core import owner_engine

    with owner_engine().connect() as c:
        raw = b"".join(bytes(r[0]) for r in c.execute(text("select content_enc from artifacts")))
        meta = b"".join(bytes(r[0]) for r in c.execute(text("select meta_enc from meetings")))
    assert "ميزانية".encode() not in raw and "اجتماع اختبار".encode() not in meta


def test_items_review_is_recorded_with_before_and_after(app, meeting):
    c = login(app, "editor-a@example.com")
    data = c.get(f"/api/meetings/{meeting}/items").json()
    by_id = {i["id"]: i for i in data["items"]}
    assert by_id["I001"]["verification"]["status"] == "verified_rules_only"
    assert by_id["I002"]["verification"]["final_type"] in ("proposal", "agreement_tentative")
    r = c.post(
        f"/api/meetings/{meeting}/items/I002/review", json={"decision": "rejected", "note": "رأي وليس قراراً"}, headers=H
    )
    assert r.status_code == 200
    entry = next(e for e in c.get(f"/api/meetings/{meeting}/audit").json() if e["action"] == "item.rejected")
    assert entry["details"]["after"]["decision"] == "rejected" and entry["actor_name"] == "محرر"


def test_viewer_cannot_review(app, meeting):
    c = login(app, "viewer-a@example.com")
    assert (
        c.post(f"/api/meetings/{meeting}/items/I001/review", json={"decision": "accepted"}, headers=H).status_code
        == 403
    )


def test_speaker_naming_is_versioned(app, meeting):
    c = login(app, "editor-a@example.com")
    r = c.patch(
        f"/api/meetings/{meeting}/speakers/SPK_1", json={"display_name": "أحمد علي", "title": "رئيس اللجنة"}, headers=H
    )
    assert r.status_code == 200 and r.json()["speaker"]["confirmed"] is True
    t = c.get(f"/api/meetings/{meeting}/transcript").json()
    assert t["version"] >= 2 and t["speakers"][0]["display_name"] == "أحمد علي"


def test_segment_correction_requires_a_reason(app, meeting):
    c = login(app, "editor-a@example.com")
    assert (
        c.patch(
            f"/api/meetings/{meeting}/transcript/segments/S0002", json={"text_verbatim": "x"}, headers=H
        ).status_code
        == 422
    )
    r = c.patch(
        f"/api/meetings/{meeting}/transcript/segments/S0002",
        json={"text_verbatim": "إحنا شايفين إن النظام ده ممكن يوفر وقت.", "reason": "استماع"},
        headers=H,
    )
    assert r.status_code == 200 and "edited" in r.json()["segment"]["flags"]


def test_cannot_approve_unreviewed_minutes(app, meeting):
    from mahdar.cli import _create_org_and_admin  # noqa: F401  (approver created below)
    from mahdar.db import repo
    from mahdar.db.core import system_tx
    from mahdar.security.passwords import hash_password

    c = login(app, "admin-a@example.com")
    org = c.get("/api/auth/me").json()["org_id"]
    with system_tx() as conn:
        if not repo.find_user_by_email(conn, "approver-a@example.com"):
            repo.create_user(conn, org, "approver-a@example.com", "معتمِد", hash_password(PASSWORD), "approver")
    a = login(app, "approver-a@example.com")
    r = a.post(f"/api/meetings/{meeting}/approve", headers=H)
    assert r.status_code == 409
    e = login(app, "editor-a@example.com")
    assert e.post(f"/api/meetings/{meeting}/approve", headers=H).status_code == 403


def test_privacy_settings_validate_providers(app, orgs):
    c = login(app, "admin-a@example.com")
    assert c.put("/api/org/privacy", json={"audio": ["nobody"], "transcript": []}, headers=H).status_code == 422
    r = c.put(
        "/api/org/privacy",
        json={"audio": [], "transcript": ["anthropic"], "max_classification_external": "internal"},
        headers=H,
    )
    assert r.status_code == 200 and r.json()["privacy"]["transcript"] == ["anthropic"]


def test_external_provider_needs_both_switches(orgs, meeting):
    import os

    from mahdar import privacy
    from mahdar.config import get_settings
    from mahdar.db import repo
    from mahdar.db.core import org_tx

    with org_tx(orgs["a"]) as c:
        m = repo.get_meeting(c, meeting)
        with pytest.raises(privacy.NotAuthorized):  # not allowed by the installation
            privacy.authorize(c, orgs["a"], m, "anthropic", "transcript")
    os.environ["MAHDAR_ALLOWED_EXTERNAL_PROVIDERS"] = "anthropic"
    get_settings.cache_clear()
    try:
        with org_tx(orgs["a"]) as c:
            m = repo.get_meeting(c, meeting)
            with pytest.raises(privacy.NotAuthorized) as exc:  # confidential > internal
                privacy.authorize(c, orgs["a"], m, "anthropic", "transcript")
            assert "تصنيف" in exc.value.reason_ar
            with pytest.raises(privacy.NotAuthorized):  # audio not allowed by the organization
                privacy.authorize(c, orgs["a"], {**m, "classification": "internal"}, "anthropic", "audio")
            assert privacy.authorize(
                c, orgs["a"], {**m, "classification": "internal"}, "anthropic", "transcript"
            ).external
            assert not privacy.authorize(c, orgs["a"], m, "faster_whisper", "audio").external
    finally:
        os.environ.pop("MAHDAR_ALLOWED_EXTERNAL_PROVIDERS")
        get_settings.cache_clear()


def test_delete_removes_files_and_keeps_the_audit(app, orgs, tone):
    c = login(app, "editor-a@example.com")
    with open(tone, "rb") as f:
        mid = c.post(
            "/api/meetings", data={"title": "للحذف"}, files={"file": ("tone.wav", f, "audio/wav")}, headers=H
        ).json()["id"]
    assert c.delete(f"/api/meetings/{mid}", headers=H).status_code == 200
    assert c.get(f"/api/meetings/{mid}").status_code == 404
    from mahdar.db import repo
    from mahdar.db.core import org_tx

    with org_tx(orgs["a"]) as conn:
        assert any(
            e["action"] == "meeting.deleted" and e["target_id"] == mid for e in repo.audit_entries(conn, orgs["a"])
        )


def test_health_and_openapi(app, database):
    c = TestClient(app)
    assert c.get("/healthz").json() == {"ok": True, "service": "mahdar"}
    assert c.get("/readyz").status_code == 200
    paths = c.get("/openapi.json").json()["paths"]
    assert "/api/meetings/{meeting_id}/items/{item_id}/review" in paths
    r = c.get("/healthz")
    assert "default-src 'self'" in r.headers["content-security-policy"]


# --- Findings of the security review ---------------------------------------------------------------
def _approve_directly(orgs, meeting):
    """Puts the meeting in the approved state as an approver's approval would."""
    from datetime import UTC, datetime

    from mahdar.db import repo
    from mahdar.db.core import org_tx

    with org_tx(orgs["a"]) as c:
        review = (repo.latest_artifact(c, meeting, "review") or (0, {}))[1]
        repo.save_artifact(
            c,
            orgs["a"],
            meeting,
            "review",
            {**review, "reviewed_by": "x", "reviewed_by_name": "م", "approved_by": "y", "approved_by_name": "معتمِد"},
            agent="test",
        )
        repo.update_meeting(c, meeting, minutes_status="approved", approved_at=datetime.now(UTC))


def test_any_change_withdraws_an_approval(app, orgs, meeting):
    from mahdar.db import repo
    from mahdar.db.core import org_tx

    _approve_directly(orgs, meeting)
    c = login(app, "editor-a@example.com")
    r = c.post(
        f"/api/meetings/{meeting}/minutes/edits",
        json={"section": "decisions", "item_ids": ["I001"], "text": "نص آخر", "reason": "تعديل"},
        headers=H,
    )
    assert r.status_code == 200
    with org_tx(orgs["a"]) as conn:
        m = repo.get_meeting(conn, meeting)
        review = repo.latest_artifact(conn, meeting, "review")[1]
    assert m["minutes_status"] == "draft_requires_review" and m["approved_by"] is None
    assert "approved_by" not in review and "reviewed_by" not in review
    actions = [e["action"] for e in c.get(f"/api/meetings/{meeting}/audit").json()]
    assert "minutes.approval_withdrawn" in actions


def test_completing_review_of_approved_minutes_is_refused(app, orgs, meeting):
    _approve_directly(orgs, meeting)
    c = login(app, "editor-a@example.com")
    assert c.post(f"/api/meetings/{meeting}/review/complete", headers=H).status_code == 409


def test_approve_recomputes_the_gates(app, orgs, meeting):
    from mahdar.db import repo
    from mahdar.db.core import org_tx

    with org_tx(orgs["a"]) as conn:  # cached columns say "reviewed, no critical issue": they lie
        review = (repo.latest_artifact(conn, meeting, "review") or (0, {}))[1]
        clean = {k: v for k, v in review.items() if not k.startswith("approved_")}
        repo.save_artifact(conn, orgs["a"], meeting, "review", {**clean, "items": {}, "reviewed_by": "x"}, agent="test")
        repo.update_meeting(
            conn, meeting, minutes_status="reviewed", critical_open=0, approved_by=None, approved_at=None
        )
    a = login(app, "approver-a@example.com")
    r = a.post(f"/api/meetings/{meeting}/approve", headers=H)
    assert r.status_code == 409  # the reclassified decision is an open critical issue


def test_lowering_classification_needs_an_approver(app, orgs, meeting):
    e = login(app, "editor-a@example.com")
    assert e.patch(f"/api/meetings/{meeting}", json={"classification": "public"}, headers=H).status_code == 403
    assert e.patch(f"/api/meetings/{meeting}", json={"classification": "secret"}, headers=H).status_code == 200
    a = login(app, "approver-a@example.com")
    assert a.patch(f"/api/meetings/{meeting}", json={"classification": "confidential"}, headers=H).status_code == 200


def test_audio_excerpt_rejects_bad_bounds(app, meeting):
    c = login(app, "viewer-a@example.com")
    for q in ("start=inf&end=inf", "start=5&end=2", "start=nan&end=3", "start=0&end=700"):
        assert c.get(f"/api/meetings/{meeting}/audio?{q}").status_code == 422, q


def test_password_reset_ends_existing_sessions(app, orgs):
    v = login(app, "viewer-a@example.com")
    admin = login(app, "admin-a@example.com")
    uid = next(u["id"] for u in admin.get("/api/users").json() if u["email"] == "viewer-a@example.com")
    assert admin.patch(f"/api/users/{uid}", json={"password": PASSWORD}, headers=H).status_code == 200
    assert v.get("/api/auth/me").status_code == 401


def test_upload_without_a_session_is_refused_before_the_body(app, database, tone):
    c = TestClient(app)
    with open(tone, "rb") as f:
        r = c.post("/api/meetings", data={"title": "x"}, files={"file": ("tone.wav", f, "audio/wav")}, headers=H)
    assert r.status_code == 401


def test_login_message_does_not_reveal_accounts(app, orgs):
    c = TestClient(app)
    unknown = c.post("/api/auth/login", json={"email": "nobody@example.com", "password": "x" * 12}).json()["detail"]
    known = c.post("/api/auth/login", json={"email": "admin-a@example.com", "password": "x" * 12}).json()["detail"]
    assert unknown == known
    from sqlalchemy import text

    from mahdar.db.core import system_tx

    with system_tx() as conn:
        conn.execute(text("update users set failed_logins = 0, locked_until = null"))
