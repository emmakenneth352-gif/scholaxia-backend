"""SCHOLAXIA — School CBT / Examination engine API (owner spec §1–§32).

Two connected parts, both server-authoritative (§30):

  /school-cbt/...          — School Management System (staff, tenant-scoped)
  /school-cbt/student/...  — Student CBT portal (reg number + access code)

Security rules enforced on EVERY request (deny-by-default):
  valid student → belongs to school → assigned to exam → exam belongs to
  school → exam available → attempt valid → not already submitted.

The backend is the ONLY authority for exam rules: it stores the question
order and option order per attempt (randomization mapping, §10), computes
the deadline server-side (§7), marks submissions server-side (§29), and
keeps scores hidden until the school publishes them (§22).
"""
import hashlib
import json
import logging
import re
import secrets
import string
from datetime import datetime, timedelta
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select, delete, func, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.deps import require_school_staff
from app.core.purge import purge_user
from app.core.school_pin import require_write_pin
from app.core.subject_catalog_seed import JSS_SUBJECTS, SKILLS
from app.core.subjects import JAMB_UTME_SUBJECTS
from app.core.datetime_utils import naive_utc_now, to_naive_utc
from app.core.security import decode_token, hash_password
from app.models.school_cbt import (
    EXAM_MODES,
    SchoolExQuestionBank,
    SchoolExQuestion,
    SchoolExam,
    SchoolExamQuestion,
    SchoolExamAssignment,
    SchoolExamAccessCode,
    SchoolExamAttempt,
    SchoolExamAnswer,
    SchoolExamDownload,
    SchoolExamSyncLog,
    SchoolExamResult,
    grade_from_percentage,
)
from app.models.user import User, UserRole, StudentProfile
from app.models.school_campus import SchoolCampus
from app.models.school_subjects import LEVEL_CLASSES, normalize_class_name

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/school-cbt",
    tags=["School CBT"],
    # Every change/delete needs the school admin PIN; reads stay open.
    dependencies=[Depends(require_write_pin)],
)

STUDENT_TOKEN_TTL_HOURS = 18

# ── Brute-force protection (§13/§14): server-side counters per code ──────
LOGIN_MAX_FAILURES = 5
LOGIN_LOCK_MINUTES = 15


def _code_secret(code: str) -> str:
    """Constant-looking storage for access codes (staff can view them, but we
    never store the raw code as the only copy — hash enables lookup)."""
    return code.strip().upper()


# ═════════════════════════════════════════════════════════════════════════
# HELPERS — tenant scoping + authorization
# ═════════════════════════════════════════════════════════════════════════

def _uuid_or_none(value) -> Optional[UUID]:
    """Coerce a JWT/user id to UUID for UUID columns (raw str breaks the bind)."""
    try:
        return UUID(str(value)) if value else None
    except (ValueError, TypeError, AttributeError):
        return None


class VerifyPasswordIn(BaseModel):
    password: str = Field(min_length=1, max_length=256)


@router.post("/verify-password")
async def verify_staff_password(
    payload: VerifyPasswordIn,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Confirm the staff member's LOGIN password (used before deletes/clears)."""
    from app.core.security import verify_password

    user = (await db.execute(select(User).where(User.id == _uuid_or_404(str(current_user.get("sub")), "Not signed in")))).scalar_one_or_none()
    if not user or not getattr(user, "hashed_password", None):
        raise HTTPException(status_code=400, detail="This account has no login password set")
    if not verify_password(payload.password or "", user.hashed_password):
        raise HTTPException(status_code=403, detail="Wrong password")
    return {"ok": True}


def _uuid_or_404(value: str, detail: str = "Not found") -> UUID:
    """Coerce a path id to UUID — raw str in a UUID comparison breaks the bind."""
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(status_code=404, detail=detail)


def _staff_school_id(current_user: dict, school_id: Optional[str] = None) -> UUID:
    """Staff caller's tenant. Main admin must pass school_id explicitly."""
    sid = current_user.get("school_id") if current_user.get("role") == "school_admin" else school_id
    if not sid:
        raise HTTPException(status_code=400, detail="Select a school first")
    try:
        return UUID(str(sid))
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid school id")


async def _get_school_exam(db: AsyncSession, exam_id: str, school_id: UUID) -> SchoolExam:
    """Exam must exist AND belong to this school (spec §30 — server-side
    check on every request; never trust a client-supplied exam id alone)."""
    try:
        eid = UUID(str(exam_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Exam not found")
    exam = (await db.execute(select(SchoolExam).where(SchoolExam.id == eid))).scalar_one_or_none()
    if not exam or exam.school_id != school_id:
        raise HTTPException(status_code=404, detail="Exam not found")
    return exam


def _exam_row(exam: SchoolExam, question_count: int = 0, submission_count: int = 0) -> dict:
    return {
        "id": str(exam.id),
        "title": exam.title,
        "subject": exam.subject,
        "class_name": exam.class_name,
        "exam_type": exam.exam_type,
        "session": exam.session,
        "term": exam.term,
        "instructions": exam.instructions,
        "exam_mode": exam.exam_mode,
        "total_mark": exam.total_mark,
        "duration_minutes": exam.duration_minutes,
        "questions_to_display": exam.questions_to_display or question_count,
        "questions_to_answer": exam.questions_to_answer or question_count,
        "randomize_questions": bool(exam.randomize_questions),
        "randomize_options": bool(exam.randomize_options),
        "allow_review": bool(exam.allow_review),
        "allow_previous": bool(exam.allow_previous),
        "allow_flagging": bool(exam.allow_flagging),
        "exam_date": exam.exam_date.isoformat() if exam.exam_date else None,
        "scheduled_start": exam.scheduled_start.isoformat() if exam.scheduled_start else None,
        "scheduled_end": exam.scheduled_end.isoformat() if exam.scheduled_end else None,
        "max_attempts": exam.max_attempts or 1,
        "retake_student_ids": list(exam.retake_student_ids or []),
        "results_published": bool(exam.results_published),
        "status": exam.status,
        "is_published": bool(exam.is_published),
        "question_count": question_count,
        "submission_count": submission_count,
        "created_at": exam.created_at.isoformat() if exam.created_at else None,
    }


async def _sync_exam_questions_from_bank(
    db: AsyncSession, exam: SchoolExam, sid: UUID
) -> int:
    """Copy the matching class/subject bank questions into an exam.

    Used when an exam is published or re-scheduled while it still has zero
    questions — e.g. the schedule was saved before the upload finished, or the
    class name was stored as "JSS 1" while the bank said "JSS1". Class names are
    compared on the canonical key so spacing/case never hides a bank again.
    """
    cls_norm = normalize_class_name(exam.class_name)
    subj = (exam.subject or "").strip()
    q = (
        select(SchoolExQuestion)
        .join(SchoolExQuestionBank, SchoolExQuestionBank.id == SchoolExQuestion.bank_id)
        .where(
            SchoolExQuestionBank.school_id == sid,
            func.upper(func.replace(SchoolExQuestionBank.class_name, " ", "")) == cls_norm,
            SchoolExQuestion.status == "active",
        )
    )
    if subj and subj.upper() != "ALL":
        q = q.where(func.lower(SchoolExQuestionBank.subject) == subj.lower())
    bank_qs = (await db.execute(q)).scalars().all()
    for i, bq in enumerate(bank_qs):
        db.add(
            SchoolExamQuestion(
                exam_id=exam.id,
                school_id=sid,
                bank_question_id=bq.id,
                question_text=bq.question_text,
                option_a=bq.option_a,
                option_b=bq.option_b,
                option_c=bq.option_c,
                option_d=bq.option_d,
                correct_option=bq.correct_option,
                question_type=bq.question_type if bq.question_type in ("mcq", "true_false", "multi_select", "theory") else "mcq",
                topic=bq.topic,
                marks=bq.marks,
                image_url=bq.image_url,
                position=i,
            )
        )
    return len(bank_qs)


async def _exam_question_count(db: AsyncSession, exam_id) -> int:
    return int(
        (
            await db.execute(
                select(func.count(SchoolExamQuestion.id)).where(
                    SchoolExamQuestion.exam_id == exam_id
                )
            )
        ).scalar_one()
        or 0
    )


async def _ensure_exam_has_questions(db: AsyncSession, exam: SchoolExam, sid: UUID) -> int:
    """Copy questions into an exam that has none yet; return how many landed.

    A school publishes an exam whose questions never arrived — the bank upload
    finished after the schedule was saved, the bank's class/subject was typed
    differently ("JSS 1" vs "JSS1"), or a wizard-created exam only kept the
    ticked bank ids. That left "0 questions" on screen and needed a SECOND
    publish to work. Recover on the first publish instead: first by class +
    subject, then by the exam's own bank ids.
    """
    if await _exam_question_count(db, exam.id):
        return 0
    added = await _sync_exam_questions_from_bank(db, exam, sid)
    if not added and exam.bank_ids:
        bank_uuids: list[UUID] = []
        for raw in exam.bank_ids:
            try:
                bank_uuids.append(UUID(str(raw)))
            except (ValueError, AttributeError, TypeError):
                continue
        if bank_uuids:
            rows = (
                await db.execute(
                    select(SchoolExQuestion).where(
                        SchoolExQuestion.bank_id.in_(bank_uuids),
                        SchoolExQuestion.school_id == sid,
                        SchoolExQuestion.status == "active",
                    )
                )
            ).scalars().all()
            for i, bq in enumerate(rows):
                db.add(
                    SchoolExamQuestion(
                        exam_id=exam.id,
                        school_id=sid,
                        bank_question_id=bq.id,
                        question_text=bq.question_text,
                        option_a=bq.option_a,
                        option_b=bq.option_b,
                        option_c=bq.option_c,
                        option_d=bq.option_d,
                        correct_option=bq.correct_option,
                        question_type=bq.question_type if bq.question_type in ("mcq", "true_false", "multi_select", "theory") else "mcq",
                        topic=bq.topic,
                        marks=bq.marks,
                        image_url=bq.image_url,
                        position=i,
                    )
                )
            added = len(rows)
    if added:
        # Never ask for more questions than the exam actually holds.
        if (exam.questions_to_display or 0) > added:
            exam.questions_to_display = added
        if (exam.questions_to_answer or 0) > added:
            exam.questions_to_answer = added
        await db.flush()
    return added


def _exam_window_open(exam: SchoolExam, now: datetime) -> bool:
    if exam.scheduled_start and now < exam.scheduled_start:
        return False
    if exam.scheduled_end and now > exam.scheduled_end:
        return False
    return True


async def _student_for_exam(db: AsyncSession, exam: SchoolExam, student_id: UUID) -> None:
    """Verify the student is actually assigned to this exam (spec §12/§30).

    Assignment = explicit assignment row OR class-list membership OR the
    exam has no restriction at all (whole school). Everything else → 403.
    """
    row = (
        await db.execute(
            select(SchoolExamAssignment.id).where(
                SchoolExamAssignment.exam_id == exam.id,
                SchoolExamAssignment.student_id == student_id,
            )
        )
    ).scalar_one_or_none()
    if row:
        return
    if exam.assigned_student_ids:
        listed = {str(x) for x in exam.assigned_student_ids}
        if str(student_id) in listed:
            return
        raise HTTPException(status_code=403, detail="You are not assigned to this examination")
    if exam.assigned_class_names:
        profile = (
            await db.execute(select(StudentProfile).where(StudentProfile.user_id == student_id))
        ).scalar_one_or_none()
        cls = (getattr(profile, "education_level", None) or "").upper() if profile else ""
        if cls and cls in {str(c).upper() for c in exam.assigned_class_names}:
            return
        raise HTTPException(status_code=403, detail="You are not assigned to this examination")
    # No restriction configured → whole school may take it.


def _exam_questions_available(exam: SchoolExam, questions: list[SchoolExamQuestion]) -> list[SchoolExamQuestion]:
    """§9 — questions to display vs to answer. Display ≤ bank available."""
    qs = list(questions)
    if exam.questions_to_display and exam.questions_to_display > 0:
        qs = qs[: exam.questions_to_display]
    return qs


def _repair_paper_order(
    exam: SchoolExam,
    questions: list[SchoolExamQuestion],
    stored_order: list | None,
    stored_options: dict | None,
) -> tuple[list[str], dict]:
    """Keep a sitting's stored paper valid after the exam's questions change.

    Re-uploading questions or re-scheduling an exam replaces the exam question
    rows. An attempt/download made before that still points at the OLD ids, so
    its paper came back EMPTY (blank question panel + endless palette dots) or
    graded only the handful of ids that survived — which is how different
    students ended up with inflated 48/49/50 marks in the same exam.

    Existing (still valid) ids keep their order. Any slot lost to a replaced
    question is filled from the exam's current paper so the student still sits
    the number of questions the exam promises.
    """
    by_id = {str(q.id): q for q in questions}
    pool = _paper_order(exam, list(questions))
    # The stored paper is JSON written by earlier deploys, so its shape cannot
    # be trusted: an unexpected value here used to raise inside /start and hand
    # that student a bare 500 while the rest of the class carried on. Anything
    # unusable simply means "no saved paper" and a fresh one is built.
    stored = list(stored_order) if isinstance(stored_order, (list, tuple)) else []
    chosen: list[str] = []
    seen: set[str] = set()
    for qid in stored:
        try:
            key = str(qid)
        except Exception:
            continue
        if key in by_id and key not in seen:
            chosen.append(key)
            seen.add(key)
    if not chosen:
        chosen = list(pool)
        seen = set(chosen)
    elif len(chosen) < len(pool):
        for qid in pool:
            if len(chosen) >= len(pool):
                break
            if qid not in seen:
                chosen.append(qid)
                seen.add(qid)
    options: dict = {}
    if isinstance(stored_options, dict):
        options = {str(k): v for k, v in stored_options.items()}
    elif isinstance(stored_options, (list, tuple)):
        try:
            options = {str(k): v for k, v in dict(stored_options).items()}
        except Exception:
            options = {}
    missing = [by_id[qid] for qid in chosen if qid not in options]
    if missing:
        try:
            options.update(_make_option_order(missing, exam.randomize_options))
        except Exception:
            logger.warning("option order could not be built for exam %s", exam.id)
    return chosen, options


def _paper_order(exam: SchoolExam, questions: list[SchoolExamQuestion]) -> list[str]:
    """§9/§10 — build ONE student's paper order.

    When randomization is on the whole bank is shuffled BEFORE the
    ``questions_to_display`` cap is applied, so two students get a different
    subset and a different order (not the same first N questions). The order
    is stored on the attempt/download row so marking always agrees with what
    the student actually saw.
    """
    # One entry per distinct question: a question uploaded twice in the Exam
    # Bank must never appear twice on a paper ("Q1 shows up again at Q10").
    ids = []
    seen: set[str] = set()
    for q in questions:
        fp = re.sub(r"[^a-z0-9]+", "", (q.question_text or "").lower())
        if fp:
            if fp in seen:
                continue
            seen.add(fp)
        ids.append(str(q.id))
    if exam.randomize_questions:
        secrets.SystemRandom().shuffle(ids)
    limit = int(exam.questions_to_display or 0)
    if limit > 0:
        ids = ids[:limit]
    return ids


async def _attempt_of(db: AsyncSession, attempt_id: str, student_id: str, exam_id: str) -> SchoolExamAttempt:
    """Attempt must belong to THIS student and THIS exam (spec §30 — blocks
    another student's attempt id even if guessed)."""
    try:
        aid = UUID(str(attempt_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Attempt not found")
    att = (await db.execute(select(SchoolExamAttempt).where(SchoolExamAttempt.id == aid))).scalar_one_or_none()
    if not att or str(att.student_id) != str(student_id) or str(att.exam_id) != str(exam_id):
        raise HTTPException(status_code=404, detail="Attempt not found")
    return att


async def _sync_log(
    db: AsyncSession,
    exam: SchoolExam,
    student_id,
    event: str,
    attempt_id=None,
    channel: str = "online",
    detail: dict | None = None,
) -> None:
    db.add(
        SchoolExamSyncLog(
            school_id=exam.school_id,
            exam_id=exam.id,
            attempt_id=attempt_id,
            student_id=student_id,
            event=event,
            channel=channel,
            detail=detail or {},
        )
    )


def _option_map_for(question: SchoolExamQuestion, option_order: dict | None) -> dict:
    """§10 — options randomized per attempt; mapping kept server-side.

    Display labels are ALWAYS positional A–D top-to-bottom (JAMB style, see
    the CBT mockup); randomization shuffles which CONTENT sits under each
    label. Marking maps the chosen label back through attempt.option_order.
    """
    base = [
        question.option_a,
        question.option_b,
        question.option_c,
        question.option_d,
    ]
    order = (option_order or {}).get(str(question.id))
    seq = base
    if order:
        try:
            seq = [base[i] for i in order]
        except Exception:
            seq = base
    return {"options": [{"label": "ABCD"[i], "text": txt} for i, txt in enumerate(seq)]}


def _map_answer_back(q: SchoolExamQuestion, chosen_label: str, option_order: dict | None) -> str:
    """Convert the label the student saw back to the CONTENT position letter
    that `correct_option` refers to. Without randomization, identity."""
    order = (option_order or {}).get(str(q.id))
    if not order:
        return (chosen_label or "").upper()
    try:
        # base index i holds the content letter chr(65+i); order[i] is which
        # base entry the student saw at display position i.
        base_pos = order["ABCD".index((chosen_label or "").upper())]
        return chr(65 + int(base_pos))
    except Exception:
        return (chosen_label or "").upper()


def _make_option_order(questions: list[SchoolExamQuestion], randomize: bool) -> dict:
    if not randomize:
        return {}
    order = {}
    for q in questions:
        perm = list(range(4))
        for i in range(3, 0, -1):
            j = secrets.randbelow(i + 1)
            perm[i], perm[j] = perm[j], perm[i]
        order[str(q.id)] = perm
    return order


# ═════════════════════════════════════════════════════════════════════════
# STAFF — Exam Bank / Question Bank (§2/§3)
# ═════════════════════════════════════════════════════════════════════════

class BankIn(BaseModel):
    school_id: Optional[str] = None
    name: str
    subject: str
    class_name: str
    description: Optional[str] = None


class BankQuestionIn(BaseModel):
    question_text: str
    option_a: str = ""
    option_b: str = ""
    option_c: str = ""
    option_d: str = ""
    correct_option: str = ""
    question_type: str = "mcq"
    topic: Optional[str] = None
    sub_topic: Optional[str] = None
    marks: int = 1
    difficulty: str = "medium"
    explanation: Optional[str] = None
    year: Optional[str] = None
    tags: list[str] = []
    image_url: Optional[str] = None
    status: str = "active"


@router.get("/banks")
async def list_banks(
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    sid = _staff_school_id(current_user, school_id)
    rows = (
        await db.execute(
            select(SchoolExQuestionBank)
            .where(SchoolExQuestionBank.school_id == sid)
            .order_by(SchoolExQuestionBank.created_at.desc())
        )
    ).scalars().all()
    counts = (
        await db.execute(
            select(SchoolExQuestion.bank_id, func.count(SchoolExQuestion.id))
            .where(SchoolExQuestion.school_id == sid)
            .group_by(SchoolExQuestion.bank_id)
        )
    ).all()
    cmap = {str(b): int(c) for b, c in counts}
    return {
        "banks": [
            {
                "id": str(b.id),
                "name": b.name,
                "subject": b.subject,
                "class_name": b.class_name,
                "description": b.description,
                "status": b.status,
                "question_count": cmap.get(str(b.id), 0),
                "created_at": b.created_at.isoformat() if b.created_at else None,
            }
            for b in rows
        ]
    }


@router.post("/banks", status_code=201)
async def create_bank(
    payload: BankIn,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    sid = _staff_school_id(current_user, payload.school_id)
    # A bank only feeds an exam when its class and subject match the exam's.
    # Free text like "JSS2-SS3" or "CODING" matched nothing, so the bank sat
    # full of questions that no exam could ever find.
    cls_raw = (payload.class_name or "").strip()
    cls_norm = normalize_class_name(cls_raw)
    valid_classes = [c for classes in LEVEL_CLASSES.values() for c in classes]
    if cls_norm not in {normalize_class_name(c) for c in valid_classes}:
        raise HTTPException(
            status_code=400,
            detail=f"Class must be one of: {', '.join(valid_classes)}. "
            "One bank serves one class — create Coding & Programming for JSS 2 and another for SS 1.",
        )
    if not (payload.subject or "").strip():
        raise HTTPException(status_code=400, detail="Pick the subject this bank belongs to")
    bank = SchoolExQuestionBank(
        school_id=sid,
        name=(payload.name or "").strip() or f"{payload.subject.strip()} {cls_raw} Bank",
        subject=payload.subject.strip(),
        class_name=cls_raw.upper(),
        description=(payload.description or "").strip() or None,
        created_by=_uuid_or_none(current_user.get("sub")),
    )
    db.add(bank)
    await db.flush()
    return {"id": str(bank.id), "name": bank.name, "question_count": 0}


class BankImportIn(BaseModel):
    """Reference pattern — questions are UPLOADED per class. Defaults applied
    to every question in the file; class/subject feed the bank's identity."""
    class_name: str
    subject: str
    name: Optional[str] = None      # bank name; defaults to "<Subject> <Class> Bank"
    topic: Optional[str] = None
    marks: int = 1


@router.post("/banks/import", status_code=201)
async def import_bank_questions(
    file: UploadFile = File(...),
    class_name: str = Form(...),
    subject: str = Form(...),
    name: Optional[str] = Form(None),
    topic: Optional[str] = Form(None),
    marks: int = Form(1),
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Upload a question file (.csv / .json / .pdf) into the school's question
    bank for ONE class + subject — exactly like the reference dashboard's
    "Upload New Questions" flow (bank per class, e.g. JS1/JS2/.../SS3).

    Creates the bank if the school has none for that class+subject; appends to
    the existing one otherwise. Returns per-question parse issues, if any."""
    from app.services.cbt_import import parse_cbt_file

    sid = _staff_school_id(current_user, school_id)
    cls = (class_name or "").strip().upper()
    subj = (subject or "").strip()
    if not cls or not subj:
        raise HTTPException(status_code=400, detail="class_name and subject are required")

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="The uploaded file is empty")
    stem = (file.filename or "questions").rsplit(".", 1)[0].replace("_", " ").replace("-", " ").strip() or subj
    defaults = {
        "title": (name or "").strip() or f"{subj} {cls}",
        "subject": subj,
        "duration_minutes": 60,
        "exam_type": "SCHOOL",
        "is_published": True,
    }
    name_lower = (file.filename or "").lower()
    flagged = 0
    try:
        parsed = parse_cbt_file(file.filename or "", content, defaults)
    except ValueError as exc:
        # Notes-style PDFs usually fail the strict parser (no marked answers,
        # low confidence). The question bank is a DRAFT store — accept the
        # extraction and flag incomplete answers instead of rejecting the
        # whole upload; the school fixes the answer key in the bank.
        if not (name_lower.endswith(".pdf") or content[:5] == b"%PDF-"):
            raise HTTPException(status_code=400, detail=str(exc))
        from app.services.cbt_pdf_parser import parse_pdf_questions

        result = parse_pdf_questions(content)
        extracted = result["questions"]
        if not extracted:
            raise HTTPException(status_code=400, detail=str(exc))
        flagged = sum(1 for q in extracted if not str(q.get("correct_option") or "").strip())
        parsed = [
            {
                "title": defaults["title"],
                "subject": subj,
                "duration_minutes": 60,
                "questions": [
                    {
                        "question_text": q.get("question_text"),
                        "option_a": q.get("option_a"),
                        "option_b": q.get("option_b"),
                        "option_c": q.get("option_c"),
                        "option_d": q.get("option_d"),
                        "correct_option": q.get("correct_option") or "",
                    }
                    for q in extracted
                ],
            }
        ]

    qs = []
    for item in parsed:
        for q in item.get("questions") or []:
            if not str(q.get("question_text") or "").strip():
                continue
            opt = str(q.get("correct_option") or "").strip().upper()[:1]
            qs.append(
                {
                    "question_text": str(q.get("question_text"))[:4000],
                    "option_a": str(q.get("option_a") or "")[:1000],
                    "option_b": str(q.get("option_b") or "")[:1000],
                    "option_c": str(q.get("option_c") or "")[:1000],
                    "option_d": str(q.get("option_d") or "")[:1000],
                    # No key stays empty — silently storing "A" made every
                    # uploaded question look answered with A.
                    "correct_option": opt if opt in ("A", "B", "C", "D") else "",
                    "topic": (str(q.get("topic") or topic or "").strip() or None),
                    "marks": int(q.get("marks") or marks or 1),
                }
            )
    if not qs:
        raise HTTPException(status_code=400, detail="No usable questions found in the file")
    flagged = sum(1 for q in qs if not q["correct_option"])

    # One bank per class+subject — reuse it, or create it on first upload.
    bank = (
        await db.execute(
            select(SchoolExQuestionBank).where(
                SchoolExQuestionBank.school_id == sid,
                func.upper(func.replace(SchoolExQuestionBank.class_name, " ", ""))
                == normalize_class_name(cls),
                func.lower(SchoolExQuestionBank.subject) == subj.lower(),
            )
        )
    ).scalars().first()
    if not bank:
        bank = SchoolExQuestionBank(
            school_id=sid,
            name=(name or "").strip() or f"{subj} {cls} Bank",
            subject=subj,
            class_name=cls,
            created_by=_uuid_or_none(current_user.get("sub")),
        )
        db.add(bank)
        await db.flush()

    # Re-uploading the same file must not add a second copy of every question.
    # Match on the same loose fingerprint as the guided upload
    # (/bank-uploads/confirm): a question already in this bank is repaired in
    # place or skipped, never duplicated.
    from app.services.cbt_bank_import import normalize_question_text

    def _shape(text: str) -> str:
        return re.sub(r"[^a-z0-9]", "", (text or "").lower())

    existing_rows = (
        await db.execute(select(SchoolExQuestion).where(SchoolExQuestion.bank_id == bank.id))
    ).scalars().all()
    by_norm: dict[str, SchoolExQuestion] = {}
    by_shape: dict[str, SchoolExQuestion] = {}
    for row in existing_rows:
        n = normalize_question_text(row.question_text)
        if n:
            by_norm.setdefault(n, row)
        s = _shape(row.question_text)
        if s:
            by_shape.setdefault(s, row)

    added = updated = skipped = 0
    seen: set[str] = set()
    touched: list[SchoolExQuestion] = []
    for q in qs:
        norm = normalize_question_text(q["question_text"])
        shape = _shape(q["question_text"])
        if norm and norm in seen:
            skipped += 1
            continue
        if norm:
            seen.add(norm)
        matched = by_norm.get(norm) if norm else None
        if matched is None and shape:
            matched = by_shape.get(shape)
        if matched is not None:
            changed = False
            text = q["question_text"].strip()[:4000]
            if text and text != (matched.question_text or ""):
                matched.question_text = text
                changed = True
            for field in ("option_a", "option_b", "option_c", "option_d"):
                val = (q.get(field) or "").strip()[:1000]
                if val and val != (getattr(matched, field) or ""):
                    setattr(matched, field, val)
                    changed = True
            if q["correct_option"] and q["correct_option"] != (matched.correct_option or ""):
                matched.correct_option = q["correct_option"]
                changed = True
            if q.get("topic") and q["topic"] != (matched.topic or ""):
                matched.topic = q["topic"]
                changed = True
            if changed:
                updated += 1
                touched.append(matched)
            else:
                skipped += 1
            continue
        new_row = SchoolExQuestion(
            school_id=sid,
            bank_id=bank.id,
            question_text=q["question_text"].strip()[:4000],
            option_a=q["option_a"],
            option_b=q["option_b"],
            option_c=q["option_c"],
            option_d=q["option_d"],
            correct_option=q["correct_option"],
            question_type="mcq",
            topic=q["topic"],
            marks=max(1, min(int(q["marks"]), 100)),
        )
        db.add(new_row)
        if norm:
            by_norm[norm] = new_row
        if shape:
            by_shape.setdefault(shape, new_row)
        added += 1
    await db.flush()
    if touched:
        from app.services.bank_sync import sync_questions_to_papers

        await sync_questions_to_papers(db, touched)
    bank_total = (
        await db.execute(
            select(func.count(SchoolExQuestion.id)).where(SchoolExQuestion.bank_id == bank.id)
        )
    ).scalar_one()
    return {
        "ok": True,
        "bank_id": str(bank.id),
        "bank_name": bank.name,
        "class_name": bank.class_name,
        "added": added,
        "updated": updated,
        "skipped_duplicate": skipped,
        "flagged": flagged,
        "bank_total": int(bank_total or 0),
    }


async def _purge_bank_questions(db: AsyncSession, question_ids: list) -> int:
    """Delete bank questions without tripping the exam-snapshot foreign keys.

    `school_exam_questions.bank_question_id` points at the bank with no
    ON DELETE rule, so deleting a bank question that an exam had copied raised
    a ForeignKeyViolation — the "Request failed (500)" the portal showed on
    Clear. A copy inside a paper nobody has started goes with the question
    (that is what Clear means, and it lets the same schedule pick up the
    re-uploaded questions); a copy inside a paper that already has attempts is
    kept — a student's paper and scores must not change underneath them — and
    only unlinked from the bank.
    """
    if not question_ids:
        return 0
    copies = (
        await db.execute(
            select(SchoolExamQuestion.id, SchoolExamQuestion.exam_id).where(
                SchoolExamQuestion.bank_question_id.in_(question_ids)
            )
        )
    ).all()
    exam_ids = {ex for _, ex in copies}
    started: set[str] = set()
    if exam_ids:
        started = {
            str(r)
            for r in (
                await db.execute(
                    select(SchoolExamAttempt.exam_id)
                    .where(SchoolExamAttempt.exam_id.in_(exam_ids))
                    .distinct()
                )
            ).scalars().all()
        }
    keep = [qid for qid, ex in copies if str(ex) in started]
    drop = [qid for qid, ex in copies if str(ex) not in started]
    if keep:
        await db.execute(
            update(SchoolExamQuestion)
            .where(SchoolExamQuestion.id.in_(keep))
            .values(bank_question_id=None)
        )
    if drop:
        await db.execute(delete(SchoolExamQuestion).where(SchoolExamQuestion.id.in_(drop)))
    await db.execute(delete(SchoolExQuestion).where(SchoolExQuestion.id.in_(question_ids)))
    await db.flush()
    return len(question_ids)


@router.delete("/banks/{bank_id}")
async def delete_bank(
    bank_id: str,
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    sid = _staff_school_id(current_user, school_id)
    bank = (await db.execute(select(SchoolExQuestionBank).where(SchoolExQuestionBank.id == _uuid_or_404(bank_id, "Question bank not found")))).scalar_one_or_none()
    if not bank or bank.school_id != sid:
        raise HTTPException(status_code=404, detail="Question bank not found")
    qids = (
        await db.execute(select(SchoolExQuestion.id).where(SchoolExQuestion.bank_id == bank.id))
    ).scalars().all()
    await _purge_bank_questions(db, list(qids))
    await db.delete(bank)
    await db.flush()
    return {"ok": True}


@router.get("/banks/{bank_id}/questions")
async def list_bank_questions(
    bank_id: str,
    topic: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    bank = (await db.execute(select(SchoolExQuestionBank).where(SchoolExQuestionBank.id == _uuid_or_404(bank_id, "Question bank not found")))).scalar_one_or_none()
    if not bank or bank.school_id != _staff_school_id(current_user):
        raise HTTPException(status_code=404, detail="Question bank not found")
    q = select(SchoolExQuestion).where(SchoolExQuestion.bank_id == bank.id).order_by(SchoolExQuestion.created_at.desc() if hasattr(SchoolExQuestion, "created_at") else SchoolExQuestion.question_text)
    if topic:
        q = q.where(SchoolExQuestion.topic == topic)
    rows = (await db.execute(q)).scalars().all()
    return {
        "bank": {"id": str(bank.id), "name": bank.name, "subject": bank.subject, "class_name": bank.class_name},
        "questions": [
            {
                "id": str(r.id),
                "question_text": r.question_text,
                "option_a": r.option_a,
                "option_b": r.option_b,
                "option_c": r.option_c,
                "option_d": r.option_d,
                "correct_option": r.correct_option,
                "question_type": r.question_type,
                "topic": r.topic,
                "sub_topic": r.sub_topic,
                "marks": r.marks,
                "difficulty": r.difficulty,
                "explanation": r.explanation,
                "year": r.year,
                "tags": list(r.tags or []),
                "image_url": r.image_url,
                "status": r.status,
            }
            for r in rows
        ],
    }


@router.post("/banks/{bank_id}/questions", status_code=201)
async def add_bank_questions(
    bank_id: str,
    payload: list[BankQuestionIn],
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    bank = (await db.execute(select(SchoolExQuestionBank).where(SchoolExQuestionBank.id == _uuid_or_404(bank_id, "Question bank not found")))).scalar_one_or_none()
    if not bank or bank.school_id != _staff_school_id(current_user):
        raise HTTPException(status_code=404, detail="Question bank not found")
    if not payload:
        raise HTTPException(status_code=400, detail="Add at least one question")
    made = []
    for q in payload[:500]:
        # An unanswered key stays empty. Defaulting it to "A" marked every
        # student wrong on a question the school had not keyed yet, and made a
        # theory question score as a failed MCQ.
        copt = (q.correct_option or "").strip().upper().replace(" ", "")
        if copt and q.question_type in ("mcq", "true_false", "multi_select") and any(
            ch not in "ABCD," for ch in copt
        ):
            raise HTTPException(
                status_code=400, detail="correct_option must be letters A–D (e.g. A or A,C)"
            )
        copt = ",".join(sorted({ch for ch in copt if ch in "ABCD"})) if "," in copt else copt
        row = SchoolExQuestion(
            bank_id=bank.id,
            school_id=bank.school_id,
            question_text=q.question_text.strip(),
            option_a=(q.option_a or "").strip(),
            option_b=(q.option_b or "").strip(),
            option_c=(q.option_c or "").strip(),
            option_d=(q.option_d or "").strip(),
            correct_option=copt,
            question_type=q.question_type if q.question_type in ("mcq", "true_false", "multi_select", "theory") else "mcq",
            topic=(q.topic or "").strip() or None,
            sub_topic=(q.sub_topic or "").strip() or None,
            marks=max(1, min(int(q.marks or 1), 100)),
            difficulty=q.difficulty if q.difficulty in ("easy", "medium", "hard") else "medium",
            explanation=(q.explanation or "").strip() or None,
            year=(q.year or "").strip() or None,
            tags=[t.strip() for t in (q.tags or []) if str(t).strip()],
            image_url=(q.image_url or "").strip() or None,
            status=q.status if q.status in ("draft", "active", "archived") else "active",
        )
        db.add(row)
        made.append(row)
    await db.flush()
    return {"added": len(made), "ids": [str(r.id) for r in made]}


class BankQuestionPatchIn(BaseModel):
    """Edit one bank question — every field optional."""
    question_text: Optional[str] = None
    option_a: Optional[str] = None
    option_b: Optional[str] = None
    option_c: Optional[str] = None
    option_d: Optional[str] = None
    correct_option: Optional[str] = None
    question_type: Optional[str] = None
    topic: Optional[str] = None
    sub_topic: Optional[str] = None
    marks: Optional[int] = None
    difficulty: Optional[str] = None
    explanation: Optional[str] = None
    image_url: Optional[str] = None
    status: Optional[str] = None


@router.patch("/banks/{bank_id}/questions/{question_id}")
async def edit_bank_question(
    bank_id: str,
    question_id: str,
    payload: BankQuestionPatchIn,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    bank = (await db.execute(select(SchoolExQuestionBank).where(SchoolExQuestionBank.id == _uuid_or_404(bank_id, "Question bank not found")))).scalar_one_or_none()
    if not bank or bank.school_id != _staff_school_id(current_user):
        raise HTTPException(status_code=404, detail="Question bank not found")
    row = (await db.execute(select(SchoolExQuestion).where(SchoolExQuestion.id == _uuid_or_404(question_id, "Question not found")))).scalar_one_or_none()
    if not row or row.bank_id != bank.id:
        raise HTTPException(status_code=404, detail="Question not found")
    data = payload.model_dump(exclude_unset=True)
    if "question_text" in data:
        if not (data["question_text"] or "").strip():
            raise HTTPException(status_code=400, detail="Question text cannot be empty")
        row.question_text = data["question_text"].strip()
    for f in ("option_a", "option_b", "option_c", "option_d", "sub_topic", "explanation"):
        if f in data:
            setattr(row, f, (data[f] or "").strip() or ("" if f.startswith("option_") else None))
    if "correct_option" in data:
        copt = (data["correct_option"] or "A").upper().replace(" ", "")
        if any(ch not in "ABCD" for ch in copt):
            raise HTTPException(status_code=400, detail="correct_option must be letters A–D")
        row.correct_option = copt
    if "question_type" in data and data["question_type"] in ("mcq", "true_false", "multi_select", "theory"):
        row.question_type = data["question_type"]
    if "topic" in data:
        row.topic = (data["topic"] or "").strip() or None
    if "marks" in data:
        row.marks = max(1, min(int(data["marks"] or 1), 100))
    if "difficulty" in data and data["difficulty"] in ("easy", "medium", "hard"):
        row.difficulty = data["difficulty"]
    if "image_url" in data:
        row.image_url = (data["image_url"] or "").strip() or None
    if "status" in data and data["status"] in ("draft", "active", "archived"):
        row.status = data["status"]
    await db.flush()
    # Exams hold a COPY of the bank question, so an edit made here (a diagram
    # attached after the exam was built, or a maths symbol fixed by hand)
    # otherwise never reached the paper. Sync unstarted papers only.
    from app.services.bank_sync import sync_questions_to_papers

    await sync_questions_to_papers(db, [row])
    return {"ok": True, "id": str(row.id)}


@router.delete("/banks/{bank_id}/questions")
async def clear_bank_questions(
    bank_id: str,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Remove ALL questions in the bank — the bank itself is kept."""
    bank = (await db.execute(select(SchoolExQuestionBank).where(SchoolExQuestionBank.id == _uuid_or_404(bank_id, "Question bank not found")))).scalar_one_or_none()
    if not bank or bank.school_id != _staff_school_id(current_user):
        raise HTTPException(status_code=404, detail="Question bank not found")
    qids = (
        await db.execute(select(SchoolExQuestion.id).where(SchoolExQuestion.bank_id == bank.id))
    ).scalars().all()
    cleared = await _purge_bank_questions(db, list(qids))
    return {"ok": True, "cleared": cleared}


@router.delete("/banks/{bank_id}/questions/{question_id}")
async def delete_bank_question(
    bank_id: str,
    question_id: str,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    bank = (await db.execute(select(SchoolExQuestionBank).where(SchoolExQuestionBank.id == _uuid_or_404(bank_id, "Question bank not found")))).scalar_one_or_none()
    if not bank or bank.school_id != _staff_school_id(current_user):
        raise HTTPException(status_code=404, detail="Question bank not found")
    row = (await db.execute(select(SchoolExQuestion).where(SchoolExQuestion.id == _uuid_or_404(question_id, "Question not found")))).scalar_one_or_none()
    if not row or row.bank_id != bank.id:
        raise HTTPException(status_code=404, detail="Question not found")
    await _purge_bank_questions(db, [row.id])
    return {"ok": True}


# ═════════════════════════════════════════════════════════════════════════
# STAFF — Create / manage examinations (§4–§12, §25–§28)
# ═════════════════════════════════════════════════════════════════════════

class ExamQuestionIn(BankQuestionIn):
    """A question written directly into the exam (bank-optional)."""


class ExamCreateIn(BaseModel):
    school_id: Optional[str] = None
    title: str
    subject: str
    class_name: str
    exam_type: str = "SCHOOL"
    session: Optional[str] = None
    term: Optional[str] = None
    instructions: Optional[str] = None
    exam_mode: str = "ONLINE"          # ONLINE / OFFLINE / HYBRID (§5)
    total_mark: int = 100              # §6 — school decides, never assumed
    duration_minutes: int = 60         # §7
    questions_to_display: int = 0      # §8/§9
    questions_to_answer: int = 0
    randomize_questions: bool = True   # §10 — per-student paper by default
    randomize_options: bool = True
    allow_review: bool = True
    allow_previous: bool = True
    allow_flagging: bool = True
    bank_ids: list[str] = []           # §11 — source banks
    selected_question_ids: list[str] = []  # §11 Option A — manual
    topic_picks: list[dict] = []       # §11 Option B — [{topic, count}]
    auto_pick_count: int = 0           # §11 Option C — random N
    questions: list[ExamQuestionIn] = []   # hand-typed questions
    exam_date: Optional[datetime] = None   # §26 item 5
    scheduled_start: Optional[datetime] = None
    scheduled_end: Optional[datetime] = None
    assigned_student_ids: list[str] = []   # §26 item 6
    assigned_class_names: list[str] = []
    generate_codes: bool = True            # §26 item 7
    access_code_expires_at: Optional[datetime] = None
    max_attempts: int = 1
    publish: bool = False                  # §26 item 8 — Save Draft vs Publish


def _pick_bank_questions(
    bank_qs: list[SchoolExQuestion],
    selected_ids: list[str],
    topic_picks: list[dict],
    auto_pick: int,
) -> list[SchoolExQuestion]:
    """§11 — manual / by-topic / random selection from the Exam Bank."""
    picked: list[SchoolExQuestion] = []
    seen: set = set()

    def add(items: list[SchoolExQuestion]):
        for it in items:
            if it.id not in seen:
                seen.add(it.id)
                picked.append(it)

    if selected_ids:
        sel = {str(s) for s in selected_ids}
        add([q for q in bank_qs if str(q.id) in sel])
    for tp in topic_picks or []:
        topic = str(tp.get("topic") or "").strip()
        count = int(tp.get("count") or 0)
        pool = [q for q in bank_qs if (q.topic or "").strip().lower() == topic.lower() and q.id not in seen]
        if count and len(pool) > count:
            idx = secrets.SystemRandom().sample(range(len(pool)), count)
            pool = [pool[i] for i in idx]
        add(pool)
    remaining = [q for q in bank_qs if q.id not in seen]
    if auto_pick and len(remaining) > auto_pick:
        idx = secrets.SystemRandom().sample(range(len(remaining)), auto_pick)
        remaining = [remaining[i] for i in idx]
    add(remaining[:auto_pick] if auto_pick else remaining)
    return picked


@router.post("/exams", status_code=201)
async def create_exam(
    payload: ExamCreateIn,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    sid = _staff_school_id(current_user, payload.school_id)
    mode = (payload.exam_mode or "ONLINE").upper()
    if mode not in EXAM_MODES:
        raise HTTPException(status_code=400, detail="exam_mode must be ONLINE, OFFLINE or HYBRID")

    exam = SchoolExam(
        school_id=sid,
        title=payload.title.strip(),
        subject=payload.subject.strip(),
        class_name=payload.class_name.strip().upper(),
        exam_type=(payload.exam_type or "SCHOOL").strip().upper(),
        session=(payload.session or "").strip() or None,
        term=(payload.term or "").strip() or None,
        instructions=(payload.instructions or "").strip() or None,
        exam_mode=mode,
        total_mark=max(1, min(int(payload.total_mark or 100), 1000)),
        duration_minutes=max(5, min(int(payload.duration_minutes or 60), 600)),
        questions_to_display=max(0, int(payload.questions_to_display or 0)),
        questions_to_answer=max(0, int(payload.questions_to_answer or 0)),
        randomize_questions=bool(payload.randomize_questions),
        randomize_options=bool(payload.randomize_options),
        allow_review=bool(payload.allow_review),
        allow_previous=bool(payload.allow_previous),
        allow_flagging=bool(payload.allow_flagging),
        bank_ids=[str(b) for b in payload.bank_ids if str(b).strip()],
        selected_question_ids=[str(q) for q in payload.selected_question_ids if str(q).strip()],
        auto_pick_count=max(0, int(payload.auto_pick_count or 0)),
        exam_date=payload.exam_date,
        scheduled_start=payload.scheduled_start,
        scheduled_end=payload.scheduled_end,
        assigned_student_ids=[str(s) for s in payload.assigned_student_ids if str(s).strip()] or None,
        assigned_class_names=[str(c).strip().upper() for c in payload.assigned_class_names if str(c).strip()] or None,
        access_code_expires_at=payload.access_code_expires_at,
        max_attempts=max(1, min(int(payload.max_attempts or 1), 10)),
        status="draft" if not payload.publish else "published",
        is_published=bool(payload.publish),
        created_by=_uuid_or_none(current_user.get("sub")),
    )
    db.add(exam)
    await db.flush()

    # Source questions: hand-typed + bank selection (§11)
    rows: list[tuple] = []  # (text, a,b,c,d, correct, type, topic, marks, bank_q_id, image_url)
    for q in payload.questions:
        if not q.question_text.strip():
            continue
        copt = (q.correct_option or "A").upper().replace(" ", "")
        rows.append((
            q.question_text.strip(), (q.option_a or "").strip(), (q.option_b or "").strip(),
            (q.option_c or "").strip(), (q.option_d or "").strip(), copt,
            q.question_type or "mcq", (q.topic or "").strip() or None,
            max(1, min(int(q.marks or 1), 100)), None,
            (q.image_url or "").strip() or None,
        ))
    if payload.bank_ids:
        bq = (
            await db.execute(
                select(SchoolExQuestion).where(
                    SchoolExQuestion.bank_id.in_([UUID(b) for b in payload.bank_ids if b]),
                    SchoolExQuestion.school_id == sid,
                    SchoolExQuestion.status == "active",
                )
            )
        ).scalars().all()
        for q in _pick_bank_questions(list(bq), payload.selected_question_ids, payload.topic_picks, payload.auto_pick_count):
            rows.append((
                q.question_text, q.option_a, q.option_b, q.option_c, q.option_d, q.correct_option,
                q.question_type, q.topic, q.marks, q.id, q.image_url,
            ))
    if not rows:
        raise HTTPException(status_code=400, detail="Add questions — type them or pick from the Exam Bank")

    for i, (txt, a, b, c, d, copt, qtype, topic, marks, bank_qid, img) in enumerate(rows):
        db.add(
            SchoolExamQuestion(
                exam_id=exam.id,
                school_id=sid,
                bank_question_id=bank_qid,
                question_text=txt[:4000],
                option_a=a[:1000],
                option_b=b[:1000],
                option_c=c[:1000],
                option_d=d[:1000],
                # Keep an empty key empty: inventing "A" marked every student
                # wrong on a question the school had not keyed.
                correct_option=copt or "",
                question_type=qtype if qtype in ("mcq", "true_false", "multi_select", "theory") else "mcq",
                topic=topic,
                marks=marks,
                image_url=img,
                position=i,
            )
        )
    await db.flush()

    # §12 — materialize assignments; §13 — access codes.
    assigned = await _materialize_assignments(db, exam, sid)
    codes_made = 0
    if payload.generate_codes:
        codes_made = await _ensure_access_codes(db, exam)

    await db.flush()
    return {
        "id": str(exam.id),
        "title": exam.title,
        "status": exam.status,
        "question_count": len(rows),
        "students_assigned": assigned,
        "access_codes_created": codes_made,
    }


async def _materialize_assignments(db: AsyncSession, exam: SchoolExam, sid: UUID) -> int:
    """§12 — explicit student rows; class lists resolve at login time but we
    also create rows for students already in those classes."""
    count = 0
    existing = {
        str(r) for r in (
            await db.execute(
                select(SchoolExamAssignment.student_id).where(SchoolExamAssignment.exam_id == exam.id)
            )
        ).scalars().all()
    }
    for s in exam.assigned_student_ids or []:
        try:
            suid = UUID(str(s))
        except ValueError:
            continue
        if str(suid) in existing:
            continue
        db.add(SchoolExamAssignment(school_id=sid, exam_id=exam.id, student_id=suid, subject=exam.subject))
        existing.add(str(suid))
        count += 1
    for cls in exam.assigned_class_names or []:
        students = (
            await db.execute(
                select(User.id)
                .join(StudentProfile, StudentProfile.user_id == User.id)
                .where(
                    User.school_id == sid,
                    User.role == UserRole.student,
                    func.upper(func.replace(StudentProfile.education_level, " ", ""))
                    == normalize_class_name(str(cls)),
                )
            )
        ).scalars().all()
        for suid in students:
            if str(suid) in existing:
                continue
            db.add(
                SchoolExamAssignment(
                    school_id=sid, exam_id=exam.id, student_id=suid,
                    class_name=str(cls).upper(), subject=exam.subject,
                )
            )
            existing.add(str(suid))
            count += 1
    return count


async def _ensure_access_codes(db: AsyncSession, exam: SchoolExam) -> int:
    """§13 — one REG NUMBER + access code per assigned student.

    Pass 7: a student registered BEFORE scheduling already holds an exam-less
    credential row (the printed slip). That row is attached to this exam — the
    slip keeps working — instead of minting new credentials.

    Batched on purpose: this runs for every scheduled exam, and the old
    per-student/per-exam queries made "Approve All" crawl through thousands of
    round trips on a hosted database.
    """
    students = (
        await db.execute(select(SchoolExamAssignment.student_id).where(SchoolExamAssignment.exam_id == exam.id))
    ).scalars().all()
    have = {
        str(r) for r in (
            await db.execute(select(SchoolExamAccessCode.student_id).where(SchoolExamAccessCode.exam_id == exam.id))
        ).scalars().all()
    }
    missing = [suid for suid in students if str(suid) not in have]
    if not missing:
        return 0
    # Every credential already issued to these students, newest first: the
    # exam-less row is the printed slip, and the OLDEST row is the student's
    # identity (reg number + access code shared by all their subjects).
    issued = (
        await db.execute(
            select(SchoolExamAccessCode)
            .where(SchoolExamAccessCode.student_id.in_(missing))
            .order_by(SchoolExamAccessCode.created_at.desc())
        )
    ).scalars().all()
    by_student: dict[str, list[SchoolExamAccessCode]] = {}
    for c in issued:
        by_student.setdefault(str(c.student_id), []).append(c)
    made = 0
    for suid in missing:
        own = by_student.get(str(suid), [])  # newest → oldest
        # ONE identity per student: the OLDEST row is the slip printed at
        # registration. Every other row copies it — including rows minted
        # before this rule — so scheduling, approving or re-scheduling never
        # changes the code a student was handed.
        ident = own[-1] if own else None
        reg = ident.reg_number if ident is not None else await _reg_number_for(db, exam.school_id, suid)
        code_value = (
            ident.access_code
            if ident is not None
            else await _new_access_code_unique(db, exclude_student_id=suid)
        )
        if ident is not None:
            for c in own:
                if c.reg_number != reg or c.access_code != code_value:
                    c.reg_number = reg
                    c.access_code = code_value
        # Reuse the credential issued at registration (exam-less row) so the
        # printed slip's reg number + access code keep working.
        pending = next((c for c in own if c.exam_id is None), None)
        if pending is not None:
            pending.exam_id = exam.id
            pending.expires_at = exam.access_code_expires_at
            made += 1
            continue
        # A new subject row inherits the student's state. Without this the
        # freshly scheduled paper read "Pending" and an approved student fell
        # back into Pending Approvals every time the schedule changed.
        approved0 = any(bool(c.is_approved) for c in own)
        restricted0 = any(bool(c.is_restricted) for c in own)
        db.add(
            SchoolExamAccessCode(
                school_id=exam.school_id,
                exam_id=exam.id,
                student_id=suid,
                reg_number=reg,
                access_code=code_value,
                expires_at=exam.access_code_expires_at,
                is_approved=approved0,
                is_restricted=restricted0,
            )
        )
        made += 1
    return made


async def _campus_prefix(db: AsyncSession, school_id: UUID) -> str:
    """Short school prefix for registration numbers (6 characters max)."""
    campus = (
        await db.execute(select(SchoolCampus).where(SchoolCampus.id == school_id))
    ).scalar_one_or_none()
    prefix = ""
    if campus is not None:
        code = (getattr(campus, "code", None) or "").strip().upper()
        if not code:
            # Derive a short prefix from the school name (letters only).
            words = [w for w in "".join(ch for ch in (campus.name or "") if ch.isalpha() or ch.isspace()).split() if w]
            if words:
                code = "".join(w[0] for w in words[:4]).upper()
        if code:
            prefix = code[:6]
    return prefix or "SXA"


async def _next_simple_reg(db: AsyncSession, prefix: str) -> str:
    """{PREFIX}/{NNNN} — e.g. SBY/0001.

    Students copy this off a printed slip by hand, so the number is short and
    sequential instead of a six-digit random tail. Uniqueness is still checked
    across ALL schools because the student login looks a reg number up globally.
    """
    used = {
        (r or "").strip().upper()
        for r in (
            await db.execute(
                select(SchoolExamAccessCode.reg_number).where(
                    SchoolExamAccessCode.reg_number.like(f"{prefix}/%")
                )
            )
        ).scalars().all()
    }
    n = 1
    for r in used:
        tail = r.rsplit("/", 1)[-1]
        # Only the new 4-digit sequence counts — the old "SBY/26/515595"
        # tail is six digits and must not push the counter to 515596.
        if tail.isdigit() and len(tail) <= 4:
            n = max(n, int(tail) + 1)
    cand = f"{prefix}/{n:04d}"
    while cand in used:
        n += 1
        cand = f"{prefix}/{n:04d}"
    return cand


async def _reg_number_for(db: AsyncSession, school_id: UUID, student_id) -> str:
    """One stable registration number per student (Pass 7).

    Pattern: {CAMPUS-CODE}/{NNNN} — e.g. DLC/0007 — school-prefixed, short and
    easy to type. Falls back to SXA/0001 when the campus has no short code.
    The same student always keeps the same number across every exam they are
    assigned to. Schools that set their own admission number
    (school_student_id) keep it.
    """
    profile = (
        await db.execute(select(StudentProfile).where(StudentProfile.user_id == student_id))
    ).scalar_one_or_none()
    if profile and getattr(profile, "school_student_id", None):
        return profile.school_student_id

    # Same student already has a reg number (from a pending credential or an
    # earlier exam) → reuse it so every slip shows the same number.
    existing = (
        await db.execute(
            select(SchoolExamAccessCode.reg_number)
            .where(SchoolExamAccessCode.student_id == student_id)
            .order_by(SchoolExamAccessCode.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if existing:
        return existing

    return await _next_simple_reg(db, await _campus_prefix(db, school_id))


def _new_access_code() -> str:
    """6-digit access code (e.g. 482913).

    The old SCH-82K7-X91P format mixed letters and digits with hyphens and
    students mistyped it. Six digits are read off a slip and typed on a phone
    keypad without mistakes; the 5-failure server-side lock still stops
    guessing.
    """
    return "".join(str(secrets.randbelow(10)) for _ in range(6))


async def _new_access_code_unique(db: AsyncSession, exclude_student_id=None) -> str:
    """Access code that no OTHER student already holds (Pass 7)."""
    for _ in range(25):
        cand = _new_access_code()
        q = select(SchoolExamAccessCode.id).where(SchoolExamAccessCode.access_code == cand)
        if exclude_student_id is not None:
            q = q.where(SchoolExamAccessCode.student_id != exclude_student_id)
        if (await db.execute(q)).scalar_one_or_none() is None:
            return cand
    return _new_access_code()


async def _mint_pending_credential(db: AsyncSession, school_id: UUID, student_id) -> SchoolExamAccessCode:
    """Issue the student's reg number + access code at REGISTRATION time.

    The row starts exam-less (exam_id NULL) — the printed slip is final — and
    _ensure_access_codes() attaches it to each scheduled exam, so the same
    reg number + access code keep working for every exam of that class.
    """
    pending = (
        await db.execute(
            select(SchoolExamAccessCode)
            .where(
                SchoolExamAccessCode.student_id == student_id,
                SchoolExamAccessCode.exam_id.is_(None),
            )
            .order_by(SchoolExamAccessCode.created_at.desc())
            .limit(1)
        )
    ).scalars().first()
    if pending is not None:
        return pending
    # A student who already has credentials never gets a second identity —
    # the slip printed today must keep working for every later exam.
    ident = (
        await db.execute(
            select(SchoolExamAccessCode)
            .where(SchoolExamAccessCode.student_id == student_id)
            .order_by(SchoolExamAccessCode.created_at)
            .limit(1)
        )
    ).scalars().first()
    if ident is not None:
        reg = ident.reg_number
        code = ident.access_code
    else:
        reg = await _reg_number_for(db, school_id, student_id)
        code = await _new_access_code_unique(db, exclude_student_id=student_id)
    approved0, restricted0 = await _credential_flags(db, student_id)
    row = SchoolExamAccessCode(
        school_id=school_id,
        exam_id=None,
        student_id=student_id,
        reg_number=reg,
        access_code=code,
        is_approved=approved0,
        is_restricted=restricted0,
    )
    db.add(row)
    await db.flush()
    return row


async def _canonical_credential(db: AsyncSession, student_id) -> tuple[Optional[str], Optional[str]]:
    """The (reg number, access code) printed on a student's slip.

    A student holds one credential row per scheduled subject plus the exam-less
    row minted at registration. The FIRST row ever minted is the identity the
    slip shows, so the Approve page and the slip agree only if everything reads
    that row — reading the newest row is what made an access code look like it
    changed after approval.
    """
    row = (
        await db.execute(
            select(SchoolExamAccessCode)
            .where(SchoolExamAccessCode.student_id == student_id)
            .order_by(SchoolExamAccessCode.created_at)
            .limit(1)
        )
    ).scalars().first()
    if row is None:
        return None, None
    return row.reg_number, row.access_code


async def _apply_identity(
    db: AsyncSession,
    student_id,
    reg: str,
    code: str,
    *,
    reset_lock: bool = False,
) -> int:
    """Write ONE reg number + access code to every row of a student, and to
    their school-office candidate record (the printed slip and the external
    login read that copy)."""
    rows = (
        await db.execute(
            select(SchoolExamAccessCode).where(SchoolExamAccessCode.student_id == student_id)
        )
    ).scalars().all()
    for row in rows:
        row.reg_number = reg
        row.access_code = code
        if reset_lock:
            row.failed_attempts = 0
            row.locked_until = None
    try:
        from app.models.school_office import SchoolExamCandidate

        await db.execute(
            update(SchoolExamCandidate)
            .where(SchoolExamCandidate.user_id == student_id)
            .values(rec_number=reg, candidate_id=reg, access_code=code)
        )
    except Exception:  # pragma: no cover — candidate sync is best-effort
        pass
    return len(rows)


async def _credential_flags(db: AsyncSession, student_id) -> tuple[bool, bool]:
    """(approved, restricted) for one student, read from ANY credential row.

    Approval and restriction belong to the STUDENT: a student holds one
    access-code row per scheduled subject plus the exam-less row printed on the
    slip. Writing the flag to a single row meant the next scheduled subject left
    the newest row "Pending", so an approved student dropped back into Pending
    Approvals and had to be approved again.
    """
    rows = (
        await db.execute(
            select(SchoolExamAccessCode.is_approved, SchoolExamAccessCode.is_restricted)
            .where(SchoolExamAccessCode.student_id == student_id)
        )
    ).all()
    return (
        any(bool(a) for a, _ in rows),
        any(bool(r) for _, r in rows),
    )


async def _set_student_flags(
    db: AsyncSession,
    student_id,
    *,
    approved: bool | None = None,
    restricted: bool | None = None,
) -> int:
    """Write approval / restriction to EVERY credential row of one student."""
    rows = (
        await db.execute(
            select(SchoolExamAccessCode).where(SchoolExamAccessCode.student_id == student_id)
        )
    ).scalars().all()
    for row in rows:
        if approved is not None:
            row.is_approved = bool(approved)
        if restricted is not None:
            row.is_restricted = bool(restricted)
    return len(rows)


class ExamPatchIn(BaseModel):
    """§28 — publishing locks the critical config; schedule/status stay editable."""
    scheduled_start: Optional[datetime] = None
    scheduled_end: Optional[datetime] = None
    exam_date: Optional[datetime] = None
    is_published: Optional[bool] = None
    status: Optional[str] = None
    results_published: Optional[bool] = None


class ScheduleIn(BaseModel):
    """Reference pattern — scheduling is a SEPARATE step from question upload.
    Pick the class, set the date/time + duration, save."""
    exam_date: Optional[datetime] = None
    scheduled_start: Optional[datetime] = None
    scheduled_end: Optional[datetime] = None
    duration_minutes: Optional[int] = Field(default=None, ge=5, le=300)
    venue: Optional[str] = Field(default=None, max_length=120)


@router.get("/roster/{class_name}")
async def class_roster(
    class_name: str,
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Registered Students in Selected Class (reference Schedule tab):
    every student in the class, which of the class's exams they are assigned
    to, their reg number + code status, and their submission counts."""
    sid = _staff_school_id(current_user, school_id)
    cls = (class_name or "").strip().upper()
    cls_norm = normalize_class_name(class_name)
    students = (
        await db.execute(
            select(User)
            .join(StudentProfile, StudentProfile.user_id == User.id)
            .where(
                User.school_id == sid,
                User.role == UserRole.student,
                func.upper(func.replace(StudentProfile.education_level, " ", "")) == cls_norm,
            )
            .order_by(User.full_name)
        )
    ).scalars().all()
    class_exams = (
        await db.execute(
            select(SchoolExam)
            .where(
                SchoolExam.school_id == sid,
                func.upper(func.replace(SchoolExam.class_name, " ", "")) == cls_norm,
            )
            .order_by(SchoolExam.created_at.desc())
        )
    ).scalars().all()
    exam_ids = [e.id for e in class_exams]
    assigns: dict[str, set[str]] = {str(su.id): set() for su in students}
    codes: dict[str, SchoolExamAccessCode] = {}
    subs: dict[str, int] = {}
    if exam_ids:
        for a in (
            await db.execute(
                select(SchoolExamAssignment).where(
                    SchoolExamAssignment.exam_id.in_(exam_ids)
                )
            )
        ).scalars().all():
            key = str(a.student_id)
            if key in assigns:
                assigns[key].add(str(a.exam_id))
        for c in (
            await db.execute(
                select(SchoolExamAccessCode).where(SchoolExamAccessCode.exam_id.in_(exam_ids))
            )
        ).scalars().all():
            codes.setdefault(str(c.student_id), c)  # first code wins (per exam)
        for exam_id, cnt in (
            await db.execute(
                select(SchoolExamAttempt.student_id, func.count(SchoolExamAttempt.id))
                .where(
                    SchoolExamAttempt.exam_id.in_(exam_ids),
                    SchoolExamAttempt.submitted_at != None,  # noqa: E711
                )
                .group_by(SchoolExamAttempt.student_id)
            )
        ).all():
            subs[str(exam_id)] = int(cnt)
    # Everything the student registered for — scheduled subjects plus the
    # subjects picked at registration (a class with 14 subjects and 3 exams
    # scheduled must still list 14).
    _picked_roster = await _picked_subjects_map(db, sid)
    subjects_by_student: dict[str, list[str]] = {}
    for su in students:
        _picked_set = {
            s for s in _picked_roster.get(str(su.id), []) if str(s).upper() != "ALL"
        }
        subjects_by_student[str(su.id)] = sorted(
            {e.subject for e in class_exams if str(e.id) in assigns[str(su.id)]} | _picked_set
        )
    return {
        "class_name": cls,
        "exams": [
            {"id": str(e.id), "subject": e.subject, "title": e.title, "is_published": bool(e.is_published)}
            for e in class_exams
        ],
        "students": [
            {
                "student_id": str(su.id),
                "full_name": su.full_name,
                "class_name": cls,
                "subjects_registered": subjects_by_student[str(su.id)],
                "exam_count": len(assigns[str(su.id)]),
                "exams_taken": int(subs.get(str(su.id), 0)),
                "reg_number": (codes.get(str(su.id)).reg_number if codes.get(str(su.id)) else None),
                "has_code": bool(codes.get(str(su.id))),
                "access_code": (codes.get(str(su.id)).access_code if codes.get(str(su.id)) else None),
                "is_restricted": bool(codes.get(str(su.id)).is_restricted if codes.get(str(su.id)) else False),
            }
            for su in students
        ],
    }


def _class_key(name: str) -> str:
    """Class keys ignore case and spacing: "JSS 1" == "jss1" == "JSS1 A"? no —
    arms keep their letter, only spaces/case/separators go."""
    return re.sub(r"[\s_-]+", "", (name or "").strip().upper())


def _class_subject_map(campus) -> dict[str, list[str]]:
    raw = getattr(campus, "portal_class_subjects", None) or {}
    out: dict[str, list[str]] = {}
    if isinstance(raw, dict):
        for key, vals in raw.items():
            k = _class_key(str(key))
            subs = [str(s).strip() for s in (vals or []) if str(s or "").strip()]
            if k and subs:
                out[k] = sorted(set(subs), key=str.lower)
    return out


# A class the school has not configured yet still needs real subjects: the
# junior curriculum for JSS/primary, the 25 JAMB UTME subjects for senior.
# Before this, a class whose only papers were Basic Science and English showed
# exactly those two in Register Student.
_JUNIOR_DEFAULT_SUBJECTS = [s for s in JSS_SUBJECTS if s not in SKILLS]


def _default_subjects_for_class(cls: str) -> list[str]:
    key = _class_key(cls)
    if not key:
        return []
    if key.startswith(("JS", "PRI", "BAS", "NUR")):
        return list(_JUNIOR_DEFAULT_SUBJECTS)
    return list(JAMB_UTME_SUBJECTS)


def _subjects_for_class(configured: dict[str, list[str]], cls: str, school_subjects: list[str]) -> list[str]:
    """The subjects a class offers during registration.

    1. exactly what the admin saved for that class (SS2 A and SS2 C can
       differ), else
    2. the same track's first class — SS2/SS3 carry SS1's subjects, so the
       school only configures SS1 and then picks per student, else
    3. the school-wide subject list, else
    4. the class's own curriculum (junior list / JAMB UTME list), so a class
       is never down to only the subjects that already have exams.
    """
    key = _class_key(cls)
    if key in configured:
        return configured[key]
    m = re.match(r"^([A-Z]+)(\d+)", key)
    if m and int(m.group(2)) > 1:
        base = m.group(1) + "1"
        inherited: list[str] = []
        for k, subs in configured.items():
            if k.startswith(base):
                inherited.extend(subs)
        if inherited:
            return sorted(set(inherited), key=str.lower)
    return list(school_subjects or _default_subjects_for_class(cls))


@router.get("/students/register")
async def register_form_options(
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Dropdown data for the Register Student form: class categories
    (Junior/Senior), classes and the subjects prepared per class."""
    sid = _staff_school_id(current_user, school_id)
    exams = (
        await db.execute(select(SchoolExam).where(SchoolExam.school_id == sid))
    ).scalars().all()
    classes: dict[str, set[str]] = {}
    for e in exams:
        cls = (e.class_name or "").strip().upper()
        if cls:
            classes.setdefault(cls, set()).add(e.subject)
    # Merge the school's own registries (Classes tab / Subjects tab) so the
    # dropdowns are NEVER empty just because no exam exists yet.
    campus = (
        await db.execute(select(SchoolCampus).where(SchoolCampus.id == sid))
    ).scalar_one_or_none()
    reg_classes = [
        str((c.get("name") if isinstance(c, dict) else c) or "").strip().upper()
        for c in (getattr(campus, "portal_classes", None) or [])
    ]
    reg_subjects = [
        str((s.get("name") if isinstance(s, dict) else s) or "").strip()
        for s in (getattr(campus, "portal_subjects", None) or [])
    ]
    # Classes the school created are always listed. Their subjects come from
    # the "Subjects per Class" setup below — NOT from every subject in the
    # school, which used to put Physics and Chemistry under a GS1 student.
    for cls in filter(None, reg_classes):
        classes.setdefault(cls, set())
    # Fallback 2 — classes that actually have students; subjects already in
    # the question bank. Guarantees usable dropdowns for a fresh school.
    for (cls,) in (
        await db.execute(
            select(func.upper(StudentProfile.education_level))
            .join(User, User.id == StudentProfile.user_id)
            .where(User.school_id == sid, User.role == UserRole.student)
            .distinct()
        )
    ).all():
        if cls:
            classes.setdefault(cls, set())
    for b in (
        await db.execute(
            select(SchoolExQuestionBank).where(SchoolExQuestionBank.school_id == sid)
        )
    ).scalars().all():
        if b.class_name:
            classes.setdefault(b.class_name.upper(), set()).add(b.subject)
    # Subjects the admin added per class win. A class that was never
    # configured inherits the first class of its track (SS2/SS3 ← SS1,
    # GS2/GS3 ← GS1, JSS2/JSS3 ← JSS1) and only falls back to the school-wide
    # subject list when nothing has been set anywhere.
    configured = _class_subject_map(campus)
    for cls in list(classes):
        subs = _subjects_for_class(configured, cls, reg_subjects)
        if subs:
            classes[cls].update(subs)

    cats: dict[str, list[str]] = {"junior": [], "senior": [], "other": []}
    for cls in sorted(classes):
        if cls.startswith("JS"):
            cats["junior"].append(cls)
        elif cls.startswith("SS"):
            cats["senior"].append(cls)
        else:
            cats["other"].append(cls)
    return {
        "categories": [
            {"id": "junior", "name": "Junior Secondary", "classes": cats["junior"]},
            {"id": "senior", "name": "Senior Secondary", "classes": cats["senior"]},
            {"id": "other", "name": "Other Classes", "classes": cats["other"]},
        ],
        "class_subjects": {cls: sorted(subs) for cls, subs in classes.items()},
    }


class RegisterStudentIn(BaseModel):
    """Reference 'Register Student for Exam' form — names, class, subjects.
    Registration Number + Access Code are ALWAYS generated server-side.

    Pass 8 — subjects is a MULTI-select: any number of subjects or ["ALL"].
    The legacy single `subject` field is still accepted for compatibility.
    """
    first_name: str = Field(min_length=1, max_length=80)
    middle_name: Optional[str] = Field(default=None, max_length=80)
    surname: str = Field(min_length=1, max_length=80)
    class_name: str = Field(min_length=1, max_length=40)
    subject: Optional[str] = Field(default=None, max_length=120)  # legacy: one subject or "ALL"
    subjects: Optional[list[str]] = Field(default=None, max_length=60)  # new: one, many or ["ALL"]


@router.post("/students/register", status_code=201)
async def register_exam_student(
    payload: RegisterStudentIn,
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Register a student for exams (reference flow): creates the student,
    assigns them to the class+subject exam(s) and issues their Registration
    Number + Access Code immediately."""
    sid = _staff_school_id(current_user, school_id)
    full = " ".join(
        x for x in [payload.first_name.strip(), (payload.middle_name or "").strip(), payload.surname.strip()] if x
    )
    cls = payload.class_name.strip().upper()

    # Duplicate registration guard: the same student pressed twice (or typed
    # again next day) used to become a SECOND student with a second slip — two
    # identities for one child, and neither slip reliably worked. Match on
    # name + class inside this school, ignoring case and spacing.
    norm_key = "".join(full.lower().split())
    dup = (
        await db.execute(
            select(User, SchoolExamAccessCode)
            .join(StudentProfile, StudentProfile.user_id == User.id)
            .outerjoin(SchoolExamAccessCode, SchoolExamAccessCode.student_id == User.id)
            .where(
                User.school_id == sid,
                User.role == UserRole.student,
                func.replace(func.lower(User.full_name), " ", "") == norm_key,
                func.upper(func.replace(func.coalesce(StudentProfile.education_level, ""), " ", ""))
                == normalize_class_name(cls),
            )
            .order_by(SchoolExamAccessCode.created_at.desc())
            .limit(1)
        )
    ).first()
    if dup is not None:
        du, dc = dup
        if dc is not None:
            # Already on the roster: hand back the SAME slip instead of an
            # error, so registering a class twice (or re-adding students who
            # came over from the Scholaxia portal) never blocks the school and
            # never mints a second identity for one child.
            try:
                req = json.loads(dc.requested_subjects or "[]")
            except Exception:
                req = []
            return {
                "student_id": str(du.id),
                "full_name": du.full_name,
                "class_name": cls,
                "exams_assigned": 0,
                "subjects": [s for s in req if str(s).upper() != "ALL"],
                "requested_subjects": req,
                "reg_number": dc.reg_number,
                "access_code": dc.access_code,
                "already_registered": True,
            }
        raise HTTPException(status_code=409, detail=f"{du.full_name} is already registered in {cls}.")

    # Exam-scoped students never log into the main app; email is a unique
    # placeholder (they sign in with REG NUMBER + ACCESS CODE, §14).
    while True:
        email = f"exam.{secrets.token_hex(6).lower()}@students.scholaxia.local"
        if (await db.execute(select(User.id).where(User.email == email))).scalar_one_or_none() is None:
            break
    user = User(
        email=email,
        hashed_password=hash_password(secrets.token_urlsafe(12)),
        full_name=full[:120],
        role=UserRole.student,
        is_verified=True,
        is_active=True,
        school_id=sid,
    )
    db.add(user)
    await db.flush()
    db.add(StudentProfile(user_id=user.id, education_level=cls))
    await db.flush()

    # Pass 7 — reference flow: the slip is FINAL at registration. Reg number
    # (new unique pattern) + access code are issued NOW, even when the subject
    # is not scheduled yet; scheduling attaches the same credential to the
    # exam instead of minting a new one, so the printed credentials work.
    cred = await _mint_pending_credential(db, sid, user.id)
    try:
        _sel0 = [s.strip() for s in (payload.subjects or []) if s and s.strip()]
        if not _sel0 and payload.subject and payload.subject.strip():
            _sel0 = [payload.subject.strip()]
        cred.requested_subjects = json.dumps(["ALL"] if any(s.upper() == "ALL" for s in _sel0) else sorted(set(_sel0)))
    except Exception:
        pass
    # A freshly registered student waits in Pending until the school admin
    # approves them in Confirm Registration.
    cred.is_approved = False

    # Pass 8 — multi-select subjects: any number, or ALL. Falls back to the
    # legacy single `subject` field when `subjects` is not sent.
    sel = [s.strip() for s in (payload.subjects or []) if s and s.strip()]
    if not sel and payload.subject and payload.subject.strip():
        sel = [payload.subject.strip()]
    if not sel:
        raise HTTPException(status_code=422, detail="Select at least one subject")
    is_all = any(s.upper() == "ALL" for s in sel)

    q = select(SchoolExam).where(
        SchoolExam.school_id == sid,
        func.upper(func.replace(SchoolExam.class_name, " ", "")) == normalize_class_name(cls),
    )
    if not is_all:
        q = q.where(func.lower(SchoolExam.subject).in_([s.lower() for s in sel]))
    exams = (await db.execute(q)).scalars().all()
    for e in exams:
        db.add(
            SchoolExamAssignment(
                school_id=sid, exam_id=e.id, student_id=user.id,
                class_name=cls, subject=e.subject,
            )
        )
        await _ensure_access_codes(db, e)
    await db.flush()
    code = (
        await db.execute(
            select(SchoolExamAccessCode)
            .where(SchoolExamAccessCode.student_id == user.id)
            .order_by(SchoolExamAccessCode.created_at.desc())
        )
    ).scalars().first()
    return {
        "student_id": str(user.id),
        "full_name": user.full_name,
        "class_name": cls,
        "exams_assigned": len(exams),
        # `subjects` = subjects that actually have exams assigned (drives the
        # slip). `requested_subjects` = what the school picked at registration.
        "subjects": sorted({e.subject for e in exams}),
        "requested_subjects": ["ALL"] if is_all else sorted({s for s in sel}),
        "reg_number": cred.reg_number,
        "access_code": cred.access_code,
    }


@router.get("/exam-students")
async def exam_students_aggregate(
    class_name: Optional[str] = None,
    subject: Optional[str] = None,
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Reference 'Manage Exam Students' table across ALL exams: Reg Number,
    Full Name, Class, Subject, Access Code, Status — filterable."""
    sid = _staff_school_id(current_user, school_id)
    q = (
        select(SchoolExamAccessCode, SchoolExam, User, StudentProfile)
        # OUTER join: a student whose subject is not scheduled yet holds an
        # exam-less registration credential. The old inner join silently
        # dropped them, so a list of 14 registrations printed only the 10 with
        # a scheduled exam.
        .outerjoin(SchoolExam, SchoolExam.id == SchoolExamAccessCode.exam_id)
        .outerjoin(StudentProfile, StudentProfile.user_id == SchoolExamAccessCode.student_id)
        .join(User, User.id == SchoolExamAccessCode.student_id)
        .where(SchoolExamAccessCode.school_id == sid)
        .order_by(SchoolExamAccessCode.reg_number)
    )
    if class_name and str(class_name).strip().upper() != "ALL":
        q = q.where(
            func.upper(func.replace(func.coalesce(SchoolExam.class_name, StudentProfile.education_level, ""), " ", ""))
            == normalize_class_name(str(class_name))
        )
    if subject and str(subject).strip().upper() != "ALL":
        q = q.where(func.lower(func.coalesce(SchoolExam.subject, "")) == str(subject).strip().lower())
    rows = (await db.execute(q)).all()
    picked_all = await _picked_subjects_map(db, sid)
    now = naive_utc_now()
    out = []
    for code, exam, user, prof in rows:
        try:
            _picked = json.loads(code.requested_subjects) if code.requested_subjects else []
        except Exception:
            _picked = []
        exam_subject = exam.subject if exam is not None else (", ".join(_picked) if _picked else None)
        class_label = ((exam.class_name if exam is not None else None) or (prof.education_level if prof else "") or "").upper()
        out.append(
            {
                "student_id": str(user.id),
                "exam_id": str(exam.id) if exam is not None else None,
                "full_name": user.full_name,
                "class_name": class_label,
                "subject": exam_subject,
                # Every subject picked at registration, so printing a slip from
                # this table shows all of them and not just the scheduled one.
                "subjects": [s for s in _picked if str(s).upper() != "ALL"],
                "requested_subjects": _picked,
                "reg_number": code.reg_number,
                "access_code": code.access_code,
                "exam_taken": bool(code.is_used),
                "locked": bool(code.locked_until and code.locked_until > now),
                "status": "used" if code.is_used else ("locked" if code.locked_until and code.locked_until > now else "pending"),
            }
        )
    return {"students": out}


def _reg_key(expr):
    """Portable normalization for registration / admission numbers.

    Slips come back typed with and without separators ("DL/26/515595",
    "dl26515595", "DL-26-515595"), so numbers are compared on their letters
    and digits only. Nested replace() is used instead of regexp_replace so the
    same SQL runs on Postgres and on the SQLite test database.
    """
    key = func.upper(func.coalesce(expr, ""))
    for ch in (" ", "/", "-", "_", ".", "\\"):
        key = func.replace(key, ch, "")
    return key


def _reg_key_text(reg: str) -> str:
    return "".join(ch for ch in (reg or "").upper() if ch.isalnum())


class _RegOnlyCredit:
    """Stand-in credential for a student approved for school exams through the
    school roster (admission number only) instead of Register Student.

    They have no access-code row, so the lookup used to answer "no student
    found" for a student the school could see on Approve Students.
    """

    def __init__(self, reg_number: str):
        self.reg_number = reg_number
        self.access_code = ""
        self.is_used = False
        self.requested_subjects = None
        self.is_restricted = False


async def _retake_rows_from_roster(db: AsyncSession, sid: UUID, reg: str):
    """Last resort for "Grant Retake": match the student by admission number.

    Exam registrations mint an access-code row; students approved through the
    school roster keep only StudentProfile.school_student_id, so their slip
    number never matched and teachers were told "no student found" for a
    student they had just approved. Their scheduled exams are returned, and a
    null-exam row is returned when nothing is scheduled yet so the page still
    shows who the student is.
    """
    key = _reg_key_text(reg)
    if not key:
        return []
    students = (
        await db.execute(
            select(User, StudentProfile)
            .join(StudentProfile, StudentProfile.user_id == User.id)
            .where(
                User.school_id == sid,
                User.role == UserRole.student,
                _reg_key(StudentProfile.school_student_id) == key,
            )
        )
    ).all()
    out = []
    for user, _profile in students:
        codes = (
            await db.execute(
                select(SchoolExamAccessCode)
                .where(SchoolExamAccessCode.student_id == user.id)
                .order_by(SchoolExamAccessCode.created_at.desc())
            )
        ).scalars().all()
        any_code = codes[0] if codes else _RegOnlyCredit(reg)
        code_by_exam = {str(c.exam_id): c for c in codes if c.exam_id}
        exams = (
            await db.execute(
                select(SchoolExam)
                .join(SchoolExamAssignment, SchoolExamAssignment.exam_id == SchoolExam.id)
                .where(
                    SchoolExamAssignment.student_id == user.id,
                    SchoolExam.school_id == sid,
                )
                .order_by(SchoolExam.subject)
            )
        ).scalars().all()
        if not exams:
            # Assignments can be cleaned up after results — the exams the
            # student actually sat still allow a retake.
            exams = (
                await db.execute(
                    select(SchoolExam)
                    .join(SchoolExamResult, SchoolExamResult.exam_id == SchoolExam.id)
                    .where(
                        SchoolExamResult.student_id == user.id,
                        SchoolExam.school_id == sid,
                    )
                    .order_by(SchoolExam.subject)
                )
            ).scalars().all()
        if exams:
            for exam in exams:
                out.append((code_by_exam.get(str(exam.id), any_code), exam, user))
        else:
            out.append((any_code, None, user))
    return out


async def _retake_rows(db: AsyncSession, sid: UUID, reg: str):
    """Access-code rows for one registration number.

    Older slips were saved without a school_id, so a strict school filter made
    the lookup answer "no student found" — that is what broke retakes for
    teachers. When the strict pass is empty we fall back to the student's own
    school, which keeps the tenant check while finding those rows. Numbers are
    then compared without separators, and finally the school roster's
    admission numbers are searched.
    """
    q = (
        select(SchoolExamAccessCode, SchoolExam, User)
        .join(User, User.id == SchoolExamAccessCode.student_id)
        .outerjoin(SchoolExam, SchoolExam.id == SchoolExamAccessCode.exam_id)
        .where(func.upper(func.trim(SchoolExamAccessCode.reg_number)) == reg)
        .order_by(SchoolExamAccessCode.created_at.desc())
    )
    rows = (await db.execute(q.where(SchoolExamAccessCode.school_id == sid))).all()
    if not rows:
        rows = (await db.execute(q.where(User.school_id == sid))).all()
    if not rows:
        key = _reg_key_text(reg)
        loose = (
            select(SchoolExamAccessCode, SchoolExam, User)
            .join(User, User.id == SchoolExamAccessCode.student_id)
            .outerjoin(SchoolExam, SchoolExam.id == SchoolExamAccessCode.exam_id)
            .where(_reg_key(SchoolExamAccessCode.reg_number) == key)
            .order_by(SchoolExamAccessCode.created_at.desc())
        )
        rows = (await db.execute(loose.where(SchoolExamAccessCode.school_id == sid))).all()
        if not rows:
            rows = (await db.execute(loose.where(User.school_id == sid))).all()
    if rows:
        return rows
    return await _retake_rows_from_roster(db, sid, reg)


# Registration numbers contain slashes (SA/26/112101) and the browser sends
# them percent-encoded, so the value must be matched as a path — a plain
# {reg_number} segment made every lookup answer "API route not found".
@router.get("/retake-lookup/{reg_number:path}")
async def retake_lookup(
    reg_number: str,
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Reference 'Grant Exam Retake': type a registration number → fetch the
    student's exams + scores → grant the retake on any of them.
    Pending credentials (no scheduled exam yet) are included so the lookup
    always finds the student."""
    sid = _staff_school_id(current_user, school_id)
    reg = (reg_number or "").strip().upper()
    rows = await _retake_rows(db, sid, reg)
    out = []
    for code, exam, user in rows:
        res = None
        if exam is not None:
            # A retaken student has more than one result now — show the latest.
            res = (
                await db.execute(
                    select(SchoolExamResult)
                    .where(
                        SchoolExamResult.exam_id == exam.id,
                        SchoolExamResult.student_id == user.id,
                    )
                    .order_by(SchoolExamResult.created_at.desc())
                    .limit(1)
                )
            ).scalars().first()
        try:
            requested = json.loads(code.requested_subjects) if code.requested_subjects else []
        except Exception:
            requested = []
        out.append(
            {
                "student_id": str(user.id),
                "exam_id": str(exam.id) if exam is not None else None,
                "student_name": user.full_name,
                "class_name": ((exam.class_name if exam is not None else "") or "").upper(),
                "subject": exam.subject if exam is not None else None,
                "submitted": bool(code.is_used),
                "score": (res.final_score if res else None),
                "total_mark": (res.total_mark if res else None),
                "percentage": (res.percentage if res else None),
                "grade": (res.grade if res else None),
                "is_retake": bool(getattr(res, "is_retake", False)),
                "requested_subjects": requested,
            }
        )
    # One line per paper: the pending credential row ("not scheduled yet") and
    # old duplicate papers must not turn two subjects into three or four lines.
    ordered = sorted(
        out,
        key=lambda r: (0 if r.get("exam_id") else 1, 0 if r.get("score") is not None else 1),
    )
    deduped: list[dict] = []
    seen_exams: set[str] = set()
    seen_subjects: set[str] = set()
    for row in ordered:
        eid = row.get("exam_id")
        if not eid:
            continue
        if eid in seen_exams:
            continue
        subj_key = (row.get("subject") or "").strip().lower()
        if subj_key in seen_subjects:
            continue
        seen_exams.add(eid)
        seen_subjects.add(subj_key)
        deduped.append(row)
    if not deduped:
        deduped = [r for r in ordered if not r.get("exam_id")][:1]
    return {"matches": deduped}


class ScheduleSaveIn(BaseModel):
    """Reference 'Exam Schedule Management' — the schedule IS the exam setup.
    One slot per class+subject: subjects, question count, duration, start."""
    class_category: Optional[str] = None
    class_name: str = Field(min_length=1, max_length=40)
    subjects: list[str] = Field(min_length=1)
    question_count: int = Field(ge=1, le=200)
    duration_minutes: int = Field(ge=1, le=300)
    starts_at: datetime
    # The closing time the school picks on the form. When it is left out the
    # end stays start + duration, so older clients keep working.
    ends_at: Optional[datetime] = None
    # Optional: saving a schedule must never reset a mark the examiner already
    # set (it used to force every scheduled exam back to 100, which is why
    # scores always came back "out of 100").
    total_mark: Optional[int] = Field(default=None, ge=1)


async def _delete_exam_rows(db: AsyncSession, exam: SchoolExam) -> None:
    """Delete a paper and every row that only exists because of it.

    The foreign keys decide the order: results, answers and sync logs all point
    at an attempt, and answers point at the paper's questions, so those children
    must go BEFORE the rows they reference. Deleting the attempts first (as this
    used to) raised a FK violation, which is the 500 teachers saw on "Delete
    this paper".
    """
    qids = (
        await db.execute(select(SchoolExamQuestion.id).where(SchoolExamQuestion.exam_id == exam.id))
    ).scalars().all()
    att_ids = (
        await db.execute(select(SchoolExamAttempt.id).where(SchoolExamAttempt.exam_id == exam.id))
    ).scalars().all()
    if att_ids:
        await db.execute(delete(SchoolExamAnswer).where(SchoolExamAnswer.attempt_id.in_(att_ids)))
        await db.execute(
            update(SchoolExamSyncLog)
            .where(SchoolExamSyncLog.attempt_id.in_(att_ids))
            .values(attempt_id=None)
        )
    if qids:
        await db.execute(delete(SchoolExamAnswer).where(SchoolExamAnswer.exam_question_id.in_(qids)))
    # Sync logs carry a NOT NULL exam_id, so they must go with the paper too.
    await db.execute(delete(SchoolExamSyncLog).where(SchoolExamSyncLog.exam_id == exam.id))
    for rel in (SchoolExamResult, SchoolExamDownload):
        await db.execute(delete(rel).where(rel.exam_id == exam.id))
    if att_ids:
        await db.execute(delete(SchoolExamAttempt).where(SchoolExamAttempt.id.in_(att_ids)))
    for rel in (SchoolExamQuestion, SchoolExamAssignment):
        await db.execute(delete(rel).where(rel.exam_id == exam.id))
    # The credential row is the student's identity (the printed slip) — detach
    # it from the removed paper instead of deleting it.
    await db.execute(
        update(SchoolExamAccessCode)
        .where(SchoolExamAccessCode.exam_id == exam.id)
        .values(exam_id=None)
    )
    await db.execute(delete(SchoolExam).where(SchoolExam.id == exam.id))
    try:
        db.expunge(exam)
    except Exception:
        pass
    await db.flush()


async def _exam_has_sitting(db: AsyncSession, exam: SchoolExam) -> bool:
    """True once anybody sat or scored this paper — deleting it would destroy a
    record the school must be able to show (a mark is evidence)."""
    attempts = (
        await db.execute(
            select(func.count(SchoolExamAttempt.id)).where(SchoolExamAttempt.exam_id == exam.id)
        )
    ).scalar_one()
    if int(attempts or 0):
        return True
    results = (
        await db.execute(
            select(func.count(SchoolExamResult.id)).where(SchoolExamResult.exam_id == exam.id)
        )
    ).scalar_one()
    return bool(int(results or 0))


def _unschedule_exam(exam: SchoolExam) -> None:
    """Take a paper off the calendar while keeping every score it produced."""
    exam.exam_date = None
    exam.scheduled_start = None
    exam.scheduled_end = None
    exam.is_published = False
    exam.status = "draft"


async def _dedupe_class_exams(db: AsyncSession, sid: UUID, cls_norm: str) -> int:
    """Keep exactly ONE paper per class + subject.

    Re-saving a subject (or double-tapping Save) used to leave the previous
    paper behind: the schedule showed "Digital Marketing" twice and the Results
    tab listed two collections for one subject. The keeper is the paper that
    actually has a sitting, else the one holding questions, else the newest;
    the spare copies are never sat, so they are deleted and their credential
    rows detached (never deleted) to keep the printed access code valid.
    """
    exams = (
        await db.execute(
            select(SchoolExam)
            .where(
                SchoolExam.school_id == sid,
                func.upper(func.replace(SchoolExam.class_name, " ", "")) == cls_norm,
            )
            .order_by(SchoolExam.created_at.asc())
        )
    ).scalars().all()
    groups: dict[str, list[SchoolExam]] = {}
    for e in exams:
        groups.setdefault((e.subject or "").strip().lower(), []).append(e)
    removed = 0
    for rows in groups.values():
        if len(rows) < 2:
            continue
        ids = [r.id for r in rows]
        sittings = dict(
            (str(eid), int(c))
            for eid, c in (
                await db.execute(
                    select(SchoolExamAttempt.exam_id, func.count(SchoolExamAttempt.id))
                    .where(SchoolExamAttempt.exam_id.in_(ids))
                    .group_by(SchoolExamAttempt.exam_id)
                )
            ).all()
        )
        qcounts = dict(
            (str(eid), int(c))
            for eid, c in (
                await db.execute(
                    select(SchoolExamQuestion.exam_id, func.count(SchoolExamQuestion.id))
                    .where(SchoolExamQuestion.exam_id.in_(ids))
                    .group_by(SchoolExamQuestion.exam_id)
                )
            ).all()
        )
        keeper = max(
            rows,
            key=lambda e: (
                sittings.get(str(e.id), 0),
                qcounts.get(str(e.id), 0),
                e.created_at or datetime(1970, 1, 1),
            ),
        )
        for e in rows:
            if e is keeper:
                continue
            if sittings.get(str(e.id), 0):
                continue  # a second paper somebody sat: keep the record
            # Never throw away questions that were uploaded into the spare
            # copy: move them onto the paper being kept when it holds none.
            if qcounts.get(str(e.id), 0) and not qcounts.get(str(keeper.id), 0):
                await db.execute(
                    update(SchoolExamQuestion)
                    .where(SchoolExamQuestion.exam_id == e.id)
                    .values(exam_id=keeper.id)
                )
                qcounts[str(keeper.id)] = qcounts.get(str(e.id), 0)
            await _delete_exam_rows(db, e)
            removed += 1
    return removed


@router.post("/schedule/save")
async def save_schedule(
    payload: ScheduleSaveIn,
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Save the exam schedule for a class (reference semantics).

    Creates (or updates) one published exam PER SUBJECT with the given
    question count / duration / start time. Subjects that were scheduled
    before but left out now are removed (like the reference's clear+rewrite
    of the class schedule document). Students of the class see the exams
    from their window; questions must exist in the per-class bank.
    """
    sid = _staff_school_id(current_user, school_id)
    cls = payload.class_name.strip().upper()
    # Class names are stored in several shapes ("JSS1", "JSS 1", "jss1")
    # depending on where they were created. Compare on the canonical key so a
    # bank uploaded as "JSS 1" is found when the schedule says "JSS1" — the
    # mismatch made Save Schedule report 0 created/0 questions and forced a
    # second publish.
    cls_norm = normalize_class_name(payload.class_name)
    # A subject that was scheduled before must keep ONE paper: update that
    # paper's time instead of adding a second "Digital Marketing" row. This
    # also heals duplicates left by earlier saves (and by a double-tapped
    # Save) before the update below picks the row to edit.
    await _dedupe_class_exams(db, sid, cls_norm)
    want = {s.strip() for s in payload.subjects if s.strip()}
    if not want:
        raise HTTPException(status_code=400, detail="Select at least one subject")
    # Pass 8 — "ALL" expands to every subject that has questions in the class
    # bank (subjects with an empty bank are skipped by the loop below anyway,
    # but expanding ALL here schedules the whole class curriculum in one
    # click from the portal or the desktop's Host exam panel).
    if "all" in {w.lower() for w in want}:
        bank_subjects = (
            await db.execute(
                select(SchoolExQuestionBank.subject).where(
                    SchoolExQuestionBank.school_id == sid,
                    func.upper(func.replace(SchoolExQuestionBank.class_name, " ", "")) == cls_norm,
                )
            )
        ).scalars().all()
        want = {str(s).strip() for s in bank_subjects if s and str(s).strip()}
        if not want:
            raise HTTPException(status_code=400, detail="No question banks for this class yet — upload questions first")
    # The web portal sends an ISO timestamp WITH timezone (…Z) from the
    # datetime-local picker — normalize to naive UTC before any comparison
    # with naive_utc_now() (Pass 7: hosting an exam via Save Schedule 500'd).
    start = to_naive_utc(payload.starts_at)
    # The exam now has an explicit closing time. Anything started before it is
    # cut off at it (see start_attempt), so a late starter cannot write past
    # the end the school set.
    end = to_naive_utc(payload.ends_at) if payload.ends_at else start + timedelta(minutes=int(payload.duration_minutes))
    if end <= start:
        raise HTTPException(status_code=400, detail="The end date & time must be after the start date & time")
    now = naive_utc_now()

    exams = (
        await db.execute(
            select(SchoolExam).where(
                SchoolExam.school_id == sid,
                func.upper(func.replace(SchoolExam.class_name, " ", "")) == cls_norm,
            )
        )
    ).scalars().all()
    by_subject: dict[str, SchoolExam] = {}
    for e in exams:
        by_subject.setdefault((e.subject or "").strip().lower(), e)

    async def bank_count(subject: str) -> int:
        rows = (
            await db.execute(
                select(func.count(SchoolExQuestion.id))
                .join(SchoolExQuestionBank, SchoolExQuestionBank.id == SchoolExQuestion.bank_id)
                .where(
                    SchoolExQuestionBank.school_id == sid,
                    func.upper(func.replace(SchoolExQuestionBank.class_name, " ", "")) == cls_norm,
                    func.lower(SchoolExQuestionBank.subject) == subject.strip().lower(),
                )
            )
        ).scalar_one()
        return int(rows or 0)

    async def class_bank_questions(subject: str) -> list[SchoolExQuestion]:
        return (
            await db.execute(
                select(SchoolExQuestion)
                .join(SchoolExQuestionBank, SchoolExQuestionBank.id == SchoolExQuestion.bank_id)
                .where(
                    SchoolExQuestionBank.school_id == sid,
                    func.upper(func.replace(SchoolExQuestionBank.class_name, " ", "")) == cls_norm,
                    func.lower(SchoolExQuestionBank.subject) == subject.strip().lower(),
                    SchoolExQuestion.status == "active",
                )
            )
        ).scalars().all()

    def _exam_question(exam_id, q: SchoolExQuestion, position: int) -> SchoolExamQuestion:
        return SchoolExamQuestion(
            exam_id=exam_id,
            school_id=sid,
            bank_question_id=q.id,
            question_text=q.question_text,
            option_a=q.option_a,
            option_b=q.option_b,
            option_c=q.option_c,
            option_d=q.option_d,
            correct_option=q.correct_option,
            question_type=q.question_type if q.question_type in ("mcq", "true_false", "multi_select", "theory") else "mcq",
            topic=q.topic,
            marks=q.marks,
            image_url=q.image_url,
            position=position,
        )

    made, updated, missing = 0, 0, []
    for subject in sorted(want, key=str.lower):
        avail = await bank_count(subject)
        if avail == 0:
            missing.append(subject)
            continue
        exam = by_subject.get(subject.strip().lower())
        if exam:
            exam.duration_minutes = int(payload.duration_minutes)
            exam.questions_to_display = min(int(payload.question_count), avail)
            if payload.total_mark:
                exam.total_mark = int(payload.total_mark)
            exam.exam_date = start
            exam.scheduled_start = start
            exam.scheduled_end = end
            exam.is_published = start <= now or exam.is_published
            exam.status = "published" if (start <= now or exam.is_published) else "draft"
            # An exam published before its questions existed (or whose bank
            # was filled after the schedule was saved) can stay at 0
            # questions forever — top it up on save so one publish is enough.
            await _ensure_exam_has_questions(db, exam, sid)
            updated += 1
        else:
            exam = SchoolExam(
                school_id=sid,
                title=f"{subject} — {cls}",
                subject=subject.strip(),
                class_name=cls,
                exam_type="SCHOOL",
                exam_mode="ONLINE",
                total_mark=int(payload.total_mark or 100),
                duration_minutes=int(payload.duration_minutes),
                questions_to_display=min(int(payload.question_count), avail),
                assigned_class_names=[cls],
                exam_date=start,
                scheduled_start=start,
                scheduled_end=end,
                is_published=start <= now,
                status="published" if start <= now else "draft",
            )
            db.add(exam)
            await db.flush()
            # §8 — fill exam questions from the class bank (all of them; the
            # engine shows questions_to_display of them per attempt).
            bank_qs = await class_bank_questions(subject)
            for i, q in enumerate(bank_qs):
                db.add(_exam_question(exam.id, q, i))
            # Reference flow — every student REGISTERED for this class gets
            # assigned + their access code the moment the subject is scheduled.
            class_students = (
                await db.execute(
                    select(User.id)
                    .join(StudentProfile, StudentProfile.user_id == User.id)
                    .where(
                        User.school_id == sid,
                        User.role == UserRole.student,
                        func.upper(func.replace(StudentProfile.education_level, " ", "")) == cls_norm,
                    )
                )
            ).scalars().all()
            have_assign = {
                str(r)
                for r in (
                    await db.execute(
                        select(SchoolExamAssignment.student_id).where(SchoolExamAssignment.exam_id == exam.id)
                    )
                ).scalars().all()
            }
            for suid in class_students:
                if str(suid) not in have_assign:
                    db.add(
                        SchoolExamAssignment(
                            school_id=sid, exam_id=exam.id, student_id=suid,
                            class_name=cls, subject=exam.subject,
                        )
                    )
            await _ensure_access_codes(db, exam)
            made += 1
    # Subjects no longer scheduled → their exams are removed (class schedule
    # is rewritten, exactly like the reference overwrites its doc).
    removed = 0
    for subject, exam in list(by_subject.items()):
        if subject in {w.strip().lower() for w in want}:
            continue
        if await _exam_has_sitting(db, exam):
            # Somebody sat or scored it: leaving the subject out of the schedule
            # takes the paper off the calendar, never off the Result Book.
            _unschedule_exam(exam)
            continue
        await _delete_exam_rows(db, exam)
        removed += 1
    await db.flush()
    return {
        "ok": True,
        "class_name": cls,
        "created": made,
        "updated": updated,
        "removed": removed,
        "missing_questions": missing,
    }


@router.delete("/schedule/{class_name}")
async def clear_schedule(
    class_name: str,
    force: bool = Query(False),
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Clear the class's schedule (reference 'Clear').

    Papers nobody has sat are removed. Papers that already have submissions are
    kept — their scores are a record — unless force=true, which deletes the
    sittings too: that is how a practice paper is thrown away before the real
    one is scheduled, so students get a fresh paper instead of an "already
    taken" tick.

    The student's credential row is DETACHED from a removed paper, never
    deleted: it carries the reg number + access code printed on their slip, and
    deleting it minted a brand-new access code on the next save.
    """
    sid = _staff_school_id(current_user, school_id)
    exams = (
        await db.execute(
            select(SchoolExam).where(
                SchoolExam.school_id == sid,
                func.upper(func.replace(SchoolExam.class_name, " ", ""))
                == normalize_class_name(class_name),
            )
        )
    ).scalars().all()
    removed = 0
    kept = 0
    for exam in exams:
        if not force and await _exam_has_sitting(db, exam):
            # Plain Clear removes the SCHEDULE, not the record: the paper comes
            # off the calendar and every score stays in Results. Only the
            # explicit "Delete papers + scores" (force) throws sittings away.
            _unschedule_exam(exam)
            kept += 1
            continue
        await _delete_exam_rows(db, exam)
        removed += 1
    await db.flush()
    return {"ok": True, "removed": removed, "kept": kept, "unscheduled": kept}


@router.get("/schedule")
async def schedule_overview(
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Exam Schedule Management (reference layout): per class — Subjects,
    Date & Time, Duration, Venue/Class — plus the exams sitting in that class.
    Scheduling is fully decoupled from question upload."""
    sid = _staff_school_id(current_user, school_id)
    exams = (
        await db.execute(select(SchoolExam).where(SchoolExam.school_id == sid).order_by(SchoolExam.created_at.desc()))
    ).scalars().all()
    qcounts: dict[str, int] = {}
    if exams:
        qcounts = dict(
            (str(exam_id), int(c))
            for exam_id, c in (
                await db.execute(
                    select(SchoolExamQuestion.exam_id, func.count(SchoolExamQuestion.id))
                    .where(SchoolExamQuestion.exam_id.in_([e.id for e in exams]))
                    .group_by(SchoolExamQuestion.exam_id)
                )
            ).all()
        )
    now = naive_utc_now()
    out = []
    for e in exams:
        cls = (e.class_name or "—").upper()
        out.append(
            {
                "exam_id": str(e.id),
                "class_name": cls,
                "subjects": e.subject,
                "exam_date": e.exam_date.isoformat() if e.exam_date else None,
                "scheduled_start": e.scheduled_start.isoformat() if e.scheduled_start else (e.exam_date.isoformat() if e.exam_date else None),
                "scheduled_end": e.scheduled_end.isoformat() if e.scheduled_end else None,
                "duration_minutes": e.duration_minutes,
                "venue": cls,
                "questions": qcounts.get(str(e.id), 0),
                "questions_to_display": e.questions_to_display or qcounts.get(str(e.id), 0),
                # The mark the paper is scored out of (20/30/50/100) — shown on
                # the schedule and used by the auto-marking engine.
                "total_mark": e.total_mark,
                "status": e.status,
                "is_published": bool(e.is_published),
                "window_open": bool(
                    e.is_published
                    and (not e.scheduled_start or e.scheduled_start <= now)
                    and (not e.scheduled_end or e.scheduled_end >= now)
                ),
            }
        )
    return {"schedule": out}


@router.patch("/exams/{exam_id}/schedule")
async def reschedule_exam(
    exam_id: str,
    payload: ScheduleIn,
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Reschedule ONE exam (reference: pick class → set date/time + duration →
    save). Once the window opens, students of that class see the exam on login
    and can write it. Duration edits apply to future attempts only."""
    sid = _staff_school_id(current_user, school_id)
    exam = await _get_school_exam(db, exam_id, sid)
    if payload.exam_date is not None:
        exam.exam_date = to_naive_utc(payload.exam_date)
    if payload.scheduled_start is not None:
        start = to_naive_utc(payload.scheduled_start)
        exam.scheduled_start = start
        if payload.scheduled_end is None:
            dur = payload.duration_minutes or exam.duration_minutes
            exam.scheduled_end = start + timedelta(minutes=int(dur))
    if payload.scheduled_end is not None:
        exam.scheduled_end = to_naive_utc(payload.scheduled_end)
    if payload.duration_minutes is not None:
        exam.duration_minutes = int(payload.duration_minutes)
    await db.flush()
    return {"ok": True, "status": exam.status, "duration_minutes": exam.duration_minutes}


@router.patch("/exams/{exam_id}")
async def patch_exam(
    exam_id: str,
    payload: ExamPatchIn,
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    sid = _staff_school_id(current_user, school_id)
    exam = await _get_school_exam(db, exam_id, sid)
    if payload.is_published is not None:
        exam.is_published = bool(payload.is_published)
        exam.status = "published" if payload.is_published else "draft"
    if payload.status in ("draft", "published", "completed", "archived"):
        exam.status = payload.status
    if payload.results_published is not None:
        exam.results_published = bool(payload.results_published)
    if payload.exam_date is not None:
        exam.exam_date = payload.exam_date
    if payload.scheduled_start is not None:
        exam.scheduled_start = payload.scheduled_start
    if payload.scheduled_end is not None:
        exam.scheduled_end = payload.scheduled_end
    await db.flush()
    # Publishing an exam that still has zero questions used to leave it stuck
    # at "0 questions" until the school published a second time. Fill it on the
    # first publish so one click is enough.
    if exam.is_published:
        await _ensure_exam_has_questions(db, exam, sid)
    count = await _exam_question_count(db, exam.id)
    return {
        "ok": True,
        "status": exam.status,
        "is_published": exam.is_published,
        "question_count": count,
        "warning": (
            "This exam still has 0 questions — upload or add questions before students open it."
            if exam.is_published and count == 0
            else None
        ),
    }


@router.delete("/exams/{exam_id}")
async def delete_exam(
    exam_id: str,
    force: bool = Query(False),
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    sid = _staff_school_id(current_user, school_id)
    exam = await _get_school_exam(db, exam_id, sid)
    subs = (
        await db.execute(select(func.count(SchoolExamAttempt.id)).where(SchoolExamAttempt.exam_id == exam.id))
    ).scalar_one()
    if int(subs or 0) > 0 and not force:
        raise HTTPException(status_code=400, detail="This exam already has submissions — archive it instead")
    # Explicit per-paper erase: only THIS paper's sittings/scores go. The other
    # subjects in the class keep their schedule and results, and each student's
    # slip (access code) is detached rather than deleted.
    await _delete_exam_rows(db, exam)
    return {"ok": True}


@router.get("/exams")
async def list_exams(
    school_id: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """§25 — Exam list with the reference dashboard's columns."""
    sid = _staff_school_id(current_user, school_id)
    q = select(SchoolExam).where(SchoolExam.school_id == sid).order_by(SchoolExam.created_at.desc())
    if status:
        q = q.where(SchoolExam.status == status)
    exams = (await db.execute(q)).scalars().all()
    if not exams:
        return {"exams": []}
    ids = [e.id for e in exams]
    qcounts = dict(
        (str(exam_id), int(c))
        for exam_id, c in (
            await db.execute(
                select(SchoolExamQuestion.exam_id, func.count(SchoolExamQuestion.id))
                .where(SchoolExamQuestion.exam_id.in_(ids))
                .group_by(SchoolExamQuestion.exam_id)
            )
        ).all()
    )
    scounts = dict(
        (str(exam_id), int(c))
        for exam_id, c in (
            await db.execute(
                select(SchoolExamAttempt.exam_id, func.count(SchoolExamAttempt.id))
                .where(SchoolExamAttempt.exam_id.in_(ids), SchoolExamAttempt.submitted_at != None)  # noqa: E711
                .group_by(SchoolExamAttempt.exam_id)
            )
        ).all()
    )
    return {"exams": [_exam_row(e, qcounts.get(str(e.id), 0), scounts.get(str(e.id), 0)) for e in exams]}


@router.get("/exams/{exam_id}")
async def exam_detail(
    exam_id: str,
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """§27 — preview: full config + assigned students (no answers leaked)."""
    sid = _staff_school_id(current_user, school_id)
    exam = await _get_school_exam(db, exam_id, sid)
    qs = (
        await db.execute(
            select(SchoolExamQuestion).where(SchoolExamQuestion.exam_id == exam.id).order_by(SchoolExamQuestion.position)
        )
    ).scalars().all()
    assignments = (
        await db.execute(
            select(SchoolExamAssignment, User)
            .join(User, User.id == SchoolExamAssignment.student_id)
            .where(SchoolExamAssignment.exam_id == exam.id)
            .order_by(User.full_name)
        )
    ).all()
    codes = {
        str(c.student_id): c
        for c in (
            await db.execute(select(SchoolExamAccessCode).where(SchoolExamAccessCode.exam_id == exam.id))
        ).scalars().all()
    }
    students = []
    for assign, user in assignments:
        code = codes.get(str(user.id))
        students.append(
            {
                "student_id": str(user.id),
                "full_name": user.full_name,
                "email": user.email if not str(user.email or "").endswith(".scholaxia.local") else None,
                "class_name": assign.class_name or exam.class_name,
                "reg_number": code.reg_number if code else None,
                "access_code": code.access_code if code else None,
                "code_used": bool(code and code.is_used),
            }
        )
    row = _exam_row(exam, len(qs), len(students))
    row["assigned"] = students
    return row


@router.post("/exams/{exam_id}/questions", status_code=201)
async def add_exam_questions(
    exam_id: str,
    payload: list[ExamQuestionIn],
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    sid = _staff_school_id(current_user, school_id)
    exam = await _get_school_exam(db, exam_id, sid)
    if exam.status == "completed":
        raise HTTPException(status_code=400, detail="Exam is completed — questions can no longer change")
    pos = (
        await db.execute(select(func.max(SchoolExamQuestion.position)).where(SchoolExamQuestion.exam_id == exam.id))
    ).scalar_one() or 0
    added = 0
    for q in payload[:300]:
        if not q.question_text.strip():
            continue
        pos += 1
        db.add(
            SchoolExamQuestion(
                exam_id=exam.id,
                school_id=sid,
                question_text=q.question_text.strip()[:4000],
                option_a=(q.option_a or "").strip()[:1000],
                option_b=(q.option_b or "").strip()[:1000],
                option_c=(q.option_c or "").strip()[:1000],
                option_d=(q.option_d or "").strip()[:1000],
                correct_option=(q.correct_option or "").strip().upper(),
                topic=(q.topic or "").strip() or None,
                marks=max(1, min(int(q.marks or 1), 100)),
                image_url=(q.image_url or "").strip() or None,
                position=pos,
            )
        )
        added += 1
    await db.flush()
    return {"added": added}


@router.post("/exams/{exam_id}/schedule")
async def schedule_exam(
    exam_id: str,
    payload: ExamPatchIn,
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    return await patch_exam(exam_id, payload, school_id, current_user, db)


# ── Access codes (§13): dedicated generation tab ─────────────────────────
# The portal keeps Reg Number + Access Code generation on its OWN tab,
# separate from exam-student assignment. These endpoints power it.

class CodesIn(BaseModel):
    """Generate credentials on demand. None of the fields are required —
    an empty payload generates codes for every student already assigned to
    the exam (missing ones only, never rotates existing codes)."""
    student_ids: list[str] = []   # explicit students (joined to the exam if needed)
    class_names: list[str] = []   # or whole classes, resolved through the school
    regenerate: bool = False      # True → also issue NEW codes to students who have one


async def _codes_for(db: AsyncSession, exam: SchoolExam, payload: CodesIn, sid: UUID) -> int:
    """Ensure every wanted student has an assignment row + access code.
    Returns how many NEW codes were minted."""
    # Resolve wanted students (explicit ids ∪ class members), school-scoped.
    wanted: list[UUID] = []
    for s in payload.student_ids or []:
        try:
            wanted.append(UUID(str(s)))
        except ValueError:
            continue
    for cls in payload.class_names or []:
        c_norm = normalize_class_name(str(cls))
        if not c_norm:
            continue
        wanted.extend(
            (
                await db.execute(
                    select(User.id)
                    .join(StudentProfile, StudentProfile.user_id == User.id)
                    .where(
                        User.school_id == sid,
                        User.role == UserRole.student,
                        func.upper(func.replace(StudentProfile.education_level, " ", "")) == c_norm,
                    )
                )
            ).scalars().all()
        )
    # Tenant guard (§30) — explicit ids must belong to THIS school.
    if wanted:
        allowed = {
            str(r)
            for r in (
                await db.execute(
                    select(User.id).where(
                        User.id.in_(wanted),
                        User.school_id == sid,
                        User.role == UserRole.student,
                    )
                )
            ).scalars().all()
        }
        if len(allowed) != len({str(w) for w in wanted}):
            raise HTTPException(status_code=400, detail="Some students were not found in your school")
        wanted = [UUID(v) for v in allowed]

    have_assignment = {
        str(r) for r in (
            await db.execute(
                select(SchoolExamAssignment.student_id).where(SchoolExamAssignment.exam_id == exam.id)
            )
        ).scalars().all()
    }
    for suid in wanted:
        if str(suid) not in have_assignment:
            db.add(
                SchoolExamAssignment(
                    school_id=sid, exam_id=exam.id, student_id=suid, subject=exam.subject,
                )
            )
            have_assignment.add(str(suid))
    await db.flush()

    codes = {
        str(c.student_id): c
        for c in (
            await db.execute(select(SchoolExamAccessCode).where(SchoolExamAccessCode.exam_id == exam.id))
        ).scalars().all()
    }
    made = 0
    for suid in {str(u) for u in wanted}:
        row = codes.get(suid)
        if row and not payload.regenerate:
            continue
        if row:
            # One slip = one code: rotate EVERY row of this student, not just
            # this exam's, so the printed code stays the single working one.
            new_code = await _new_access_code_unique(db, exclude_student_id=UUID(suid))
            sib = (
                await db.execute(
                    select(SchoolExamAccessCode).where(
                        SchoolExamAccessCode.student_id == UUID(suid)
                    )
                )
            ).scalars().all()
            for r2 in sib:
                r2.access_code = new_code
                r2.failed_attempts = 0
                r2.locked_until = None
        else:
            # Never mint a second identity: a student who already holds a slip
            # keeps its reg number + access code on this paper too.
            ident_reg, ident_code = await _canonical_credential(db, UUID(suid))
            db.add(
                SchoolExamAccessCode(
                    school_id=exam.school_id,
                    exam_id=exam.id,
                    student_id=UUID(suid),
                    reg_number=ident_reg or await _reg_number_for(db, exam.school_id, UUID(suid)),
                    access_code=ident_code or await _new_access_code_unique(db, exclude_student_id=UUID(suid)),
                    expires_at=exam.access_code_expires_at,
                )
            )
        made += 1
    # Codes for assigned students who have none yet (e.g. class-bulk assigns).
    made += await _ensure_access_codes(db, exam)
    return made


@router.post("/exams/{exam_id}/access-codes")
async def generate_codes(
    exam_id: str,
    payload: CodesIn | None = None,
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """§13 — generate Registration Numbers + Access Codes on demand.
    Empty body = fill in codes for students already assigned; pass
    student_ids / class_names to admit more students; regenerate=True
    re-issues codes (old ones stop working immediately)."""
    sid = _staff_school_id(current_user, school_id)
    exam = await _get_school_exam(db, exam_id, sid)
    made = await _codes_for(db, exam, payload or CodesIn(), sid)
    await db.flush()
    return {"ok": True, "new_codes": made}


@router.get("/exams/{exam_id}/codes")
async def list_codes(
    exam_id: str,
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Credential slips for printing: one row per assigned student."""
    sid = _staff_school_id(current_user, school_id)
    exam = await _get_school_exam(db, exam_id, sid)
    assignments = {
        str(a.student_id): a
        for a in (
            await db.execute(select(SchoolExamAssignment).where(SchoolExamAssignment.exam_id == exam.id))
        ).scalars().all()
    }
    rows = (
        await db.execute(
            select(SchoolExamAccessCode, User)
            .join(User, User.id == SchoolExamAccessCode.student_id)
            .where(SchoolExamAccessCode.exam_id == exam.id)
            .order_by(SchoolExamAccessCode.reg_number)
        )
    ).all()
    now = naive_utc_now()
    out = []
    for code, user in rows:
        assign = assignments.get(str(user.id))
        out.append(
            {
                "student_id": str(user.id),
                "full_name": user.full_name,
                "class_name": (assign.class_name if assign else None) or exam.class_name,
                "reg_number": code.reg_number,
                "access_code": code.access_code,
                "is_used": bool(code.is_used),
                "locked": bool(code.locked_until and code.locked_until > now),
                "expires_at": code.expires_at.isoformat() if code.expires_at else None,
            }
        )
    return {"codes": out}


@router.post("/exams/{exam_id}/codes/{student_id}/reset")
async def reset_code(
    exam_id: str,
    student_id: str,
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Issue a FRESH access code for one student (old code invalid; lock and
    failure counters cleared). Use when a student forgets theirs or gets locked."""
    sid = _staff_school_id(current_user, school_id)
    exam = await _get_school_exam(db, exam_id, sid)
    row = (
        await db.execute(
            select(SchoolExamAccessCode).where(
                SchoolExamAccessCode.exam_id == exam.id,
                SchoolExamAccessCode.student_id == UUID(student_id),
            )
        )
    ).scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="No access code found for this student on this exam")
    # Rotate EVERY row of the student (and their candidate slip): changing only
    # this exam's row left the other subjects on the old code, so the new code
    # worked for one paper and failed on the next.
    new_code = await _new_access_code_unique(db, exclude_student_id=UUID(student_id))
    await _apply_identity(db, UUID(student_id), row.reg_number, new_code, reset_lock=True)
    row.expires_at = exam.access_code_expires_at
    await db.flush()
    return {"ok": True, "reg_number": row.reg_number, "access_code": new_code}


@router.delete("/exams/{exam_id}/codes/{student_id}")
async def revoke_code(
    exam_id: str,
    student_id: str,
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Stop a student from logging into THIS exam (e.g. wrong assignment).
    Their login immediately returns 'Registration number or access code is
    incorrect' because the code row is gone."""
    sid = _staff_school_id(current_user, school_id)
    exam = await _get_school_exam(db, exam_id, sid)
    res = await db.execute(
        delete(SchoolExamAccessCode).where(
            SchoolExamAccessCode.exam_id == exam.id,
            SchoolExamAccessCode.student_id == UUID(student_id),
        )
    )
    await db.execute(
        delete(SchoolExamAssignment).where(
            SchoolExamAssignment.exam_id == exam.id,
            SchoolExamAssignment.student_id == UUID(student_id),
        )
    )
    await db.flush()
    return {"ok": True, "revoked": int(res.rowcount or 0)}


@router.get("/codes/students")
async def codes_student_directory(
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Compact student directory for the codes tab's assign form."""
    sid = _staff_school_id(current_user, school_id)
    rows = (
        await db.execute(
            select(User, StudentProfile)
            .join(StudentProfile, StudentProfile.user_id == User.id)
            .where(User.school_id == sid, User.role == UserRole.student, User.is_active == True)  # noqa: E712
            .order_by(User.full_name)
        )
    ).all()
    return {
        "students": [
            {
                "id": str(u.id),
                "full_name": u.full_name,
                "class_name": (p.education_level or "").upper() if p else None,
                "school_student_id": getattr(p, "school_student_id", None) if p else None,
            }
            for u, p in rows
        ]
    }


# ═════════════════════════════════════════════════════════════════════════
# STAFF — Confirm Registration hub: registered students per class with
# approval, restriction, edit and delete (each + all) + filters.
# ═════════════════════════════════════════════════════════════════════════

async def _dedupe_students(
    db: AsyncSession, sid: UUID, class_name: Optional[str] = None
) -> list[str]:
    """Collapse duplicate exam registrations of the same child.

    Pressing Register twice (or registering again another day) used to leave
    two or three student accounts with the same name in the same class, each
    with its own slip — "one person showing 3 registrations". The account that
    owns a sitting is kept (else the oldest one), and the copies are removed
    only when they hold no exam data. Real roster students are skipped: only
    exam-registration accounts (...@students.scholaxia.local) are removed.
    """
    rows = (
        await db.execute(
            select(User, StudentProfile)
            .join(StudentProfile, StudentProfile.user_id == User.id)
            .where(User.school_id == sid, User.role == UserRole.student)
            .order_by(User.created_at.asc())
        )
    ).all()
    want_cls = normalize_class_name(class_name) if class_name and str(class_name).upper() != "ALL" else None
    groups: dict[tuple[str, str], list[tuple[User, StudentProfile]]] = {}
    for u, p in rows:
        cls_key = normalize_class_name(p.education_level or "")
        if want_cls and cls_key != want_cls:
            continue
        name_key = "".join((u.full_name or "").lower().split())
        groups.setdefault((cls_key, name_key), []).append((u, p))
    removed: list[str] = []
    for own in groups.values():
        if len(own) < 2:
            continue
        ids = [u.id for u, _ in own]
        sat = {
            str(uid)
            for uid in (
                await db.execute(
                    select(SchoolExamAttempt.student_id)
                    .where(SchoolExamAttempt.student_id.in_(ids))
                    .distinct()
                )
            ).scalars().all()
        }
        with_codes = {
            str(uid)
            for uid in (
                await db.execute(
                    select(SchoolExamAccessCode.student_id)
                    .where(SchoolExamAccessCode.student_id.in_(ids))
                    .distinct()
                )
            ).scalars().all()
        }
        # Keep the account that owns the slip (or the sittings), not a roster
        # account created for the same child with no exam credentials.
        keeper = next((u for u, _ in own if str(u.id) in sat), None) or next(
            (u for u, _ in own if str(u.id) in with_codes), own[0][0]
        )
        for u, _p in own:
            if u.id == keeper.id or str(u.id) in sat:
                continue
            if not (u.email or "").endswith("@students.scholaxia.local"):
                continue  # a real roster account: never deleted here
            try:
                await purge_user(db, u.id)
            except HTTPException:
                continue
            removed.append(u.full_name or str(u.id))
    return removed


@router.get("/registrations")
async def registrations_list(
    class_name: Optional[str] = None,
    subject: Optional[str] = None,
    q: Optional[str] = Query(None, max_length=120),
    status: Optional[str] = None,  # all | approved | pending | restricted
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Every registered exam student with their subjects, credentials and
    status — powers the Confirm Registration hub. `status` filters:
    pending (not assigned to any exam), approved, restricted."""
    sid = _staff_school_id(current_user, school_id)
    # One child, one slip: double registrations (same name + class) are removed
    # as this approval hub loads, so the school never has to hunt and delete
    # them by hand. Accounts holding sittings are kept.
    await _dedupe_students(db, sid, class_name)
    stu = (
        await db.execute(
            select(User, StudentProfile)
            .join(StudentProfile, StudentProfile.user_id == User.id)
            .where(User.school_id == sid, User.role == UserRole.student)
            .order_by(User.full_name)
        )
    ).all()
    codes = (
        await db.execute(
            select(SchoolExamAccessCode)
            .where(SchoolExamAccessCode.school_id == sid)
            .order_by(SchoolExamAccessCode.created_at.desc())
        )
    ).scalars().all()
    exams = (
        await db.execute(select(SchoolExam).where(SchoolExam.school_id == sid))
    ).scalars().all()
    code_by_student: dict[str, SchoolExamAccessCode] = {}
    codes_by_student: dict[str, list[SchoolExamAccessCode]] = {}
    for c in codes:  # newest → oldest
        key = str(c.student_id)
        codes_by_student.setdefault(key, []).append(c)
    for key, own_rows in codes_by_student.items():
        # The OLDEST row is the credential printed on the slip at registration.
        # Showing the newest row made an approved student's access code look
        # "changed" as soon as another subject was scheduled.
        code_by_student[key] = own_rows[-1]
    subj_by_exam = {str(e.id): e.subject for e in exams}
    assigns = (
        await db.execute(
            select(SchoolExamAssignment).where(SchoolExamAssignment.school_id == sid)
        )
    ).scalars().all()
    subj_by_student: dict[str, set[str]] = {}
    for a in assigns:
        subj_by_student.setdefault(str(a.student_id), set())
        s = subj_by_exam.get(str(a.exam_id))
        if s:
            subj_by_student[str(a.student_id)].add(s)
    needle = (q or "").strip().lower()
    cls_filter = (class_name or "").strip().upper()
    subj_filter = (subject or "").strip().lower()
    out = []
    # Subjects the school PICKED at registration live on the credential minted
    # then. Once the exam is scheduled that row is re-pointed at the exam, and
    # scheduling also mints extra exam rows, so "newest row wins" showed only
    # the 1–3 scheduled subjects on Approve Students. Read them from any
    # credential of the student that still carries the picked list.
    picked_by_student = await _picked_subjects_map(db, sid)
    for u, p in stu:
        cred = code_by_student.get(str(u.id))
        _requested = picked_by_student.get(str(u.id)) or []
        _picked = {s for s in _requested if s and s.upper() != "ALL"}
        subjects = sorted(subj_by_student.get(str(u.id), set()) | _picked)
        cls = (p.education_level or "").upper() if p else ""
        if cls_filter and cls_filter != "ALL" and cls != cls_filter:
            continue
        if subj_filter and subj_filter != "ALL" and not any(s.lower() == subj_filter for s in subjects):
            continue
        if needle and needle not in (u.full_name or "").lower() and needle not in ((cred.reg_number if cred else "") or "").lower():
            continue
        # Approval is a property of the STUDENT, not of the one credential row
        # the list happens to display: they hold a row per scheduled subject.
        # Reading a single row made an approved student look Pending again
        # after the next subject was scheduled.
        own_codes = codes_by_student.get(str(u.id), [])
        restricted = any(bool(c.is_restricted) for c in own_codes)
        approved = any(bool(c.is_approved) for c in own_codes)
        st = "restricted" if restricted else ("approved" if approved else "pending")
        if status and status != "all" and st != status:
            continue
        out.append(
            {
                "student_id": str(u.id),
                "full_name": u.full_name,
                "class_name": cls or None,
                "email": u.email if u.email and "@students.scholaxia.local" not in u.email else None,
                "school_student_id": getattr(p, "school_student_id", None) if p else None,
                "subjects": subjects,
                "requested_subjects": _requested,
                "subjects_text": ", ".join(subjects) if subjects else None,
                "reg_number": cred.reg_number if cred else None,
                "access_code": cred.access_code if cred else None,
                "is_active": bool(u.is_active),
                "is_restricted": restricted,
                "status": st,
                "created_at": (u.created_at.isoformat() if getattr(u, "created_at", None) else None),
            }
        )
    return {
        "students": out,
        "counts": {
            "all": len(out),
            "approved": sum(1 for s in out if s["status"] == "approved"),
            "pending": sum(1 for s in out if s["status"] == "pending"),
            "restricted": sum(1 for s in out if s["status"] == "restricted"),
            # Unfiltered headcount: lets the portal tell "no students at all"
            # apart from "filters hide every student".
            "total": len(stu),
        },
    }


class DedupeIn(BaseModel):
    """Scope for the duplicate-registration cleanup (empty = whole school)."""
    class_name: Optional[str] = None


@router.post("/registrations/dedupe")
async def registrations_dedupe(
    payload: DedupeIn | None = None,
    class_name: Optional[str] = Query(None),
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Remove duplicate registrations (same student, same class) on demand."""
    sid = _staff_school_id(current_user, school_id)
    cls = class_name or (payload.class_name if payload else None)
    names = await _dedupe_students(db, sid, cls)
    await db.flush()
    return {"ok": True, "removed": len(names), "students": names}


class SimplifyCodesIn(BaseModel):
    """Which students get short credentials (empty = the whole school)."""
    class_name: Optional[str] = None


@router.post("/registrations/simple-codes")
async def registrations_simple_codes(
    payload: SimplifyCodesIn | None = None,
    class_name: Optional[str] = None,
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Re-issue SHORT credentials for students registered with long slips.

    New registrations get SBY/0001 + a 6-digit code automatically; this turns
    the students who already hold the old six-digit/year reg number and
    SCH-XXXX-XXXX code into the same simple pair. One reg number and ONE code
    are written to every row of a student (the slip is shared by all their
    subjects), and any lock-out is cleared. A school admission number
    (school_student_id) is kept as the reg number. Printed old slips stop
    working — the portal warns before calling this.
    """
    sid = _staff_school_id(current_user, school_id)
    cls = ((payload.class_name if payload else None) or class_name or "").strip()

    q = (
        select(User, StudentProfile)
        .join(StudentProfile, StudentProfile.user_id == User.id)
        .where(User.school_id == sid, User.role == UserRole.student)
    )
    if cls and cls.upper() != "ALL":
        q = q.where(
            func.upper(func.replace(func.coalesce(StudentProfile.education_level, ""), " ", ""))
            == normalize_class_name(cls)
        )
    students = (await db.execute(q.order_by(User.full_name))).all()

    codes = (
        await db.execute(
            select(SchoolExamAccessCode).where(SchoolExamAccessCode.school_id == sid)
        )
    ).scalars().all()
    by_student: dict[str, list[SchoolExamAccessCode]] = {}
    for c in codes:
        by_student.setdefault(str(c.student_id), []).append(c)

    prefix = await _campus_prefix(db, sid)
    changed = 0
    for u, prof in students:
        own = by_student.get(str(u.id)) or []
        if not own:
            # Registered on the roster but never minted a slip — mint one now
            # so they get simple credentials like everyone else.
            own = [await _mint_pending_credential(db, sid, u.id)]
            by_student[str(u.id)] = own
            await db.flush()
        admission = getattr(prof, "school_student_id", None) if prof else None
        new_reg = admission or await _next_simple_reg(db, prefix)
        new_code = await _new_access_code_unique(db, exclude_student_id=u.id)
        await _apply_identity(db, u.id, new_reg, new_code, reset_lock=True)
        changed += 1
        # Flush per student so the next student never reuses their number/code.
        await db.flush()
    return {"ok": True, "students": changed, "class_name": cls or None}


class RegistrationEditIn(BaseModel):
    """Edit student information from the Confirm Registration hub."""
    full_name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    class_name: Optional[str] = Field(default=None, min_length=1, max_length=40)
    email: Optional[str] = Field(default=None, max_length=255)
    # Subjects picked (or missed) at registration. Sent as the FULL list; the
    # school can add the subject a student forgot and it is attached to that
    # subject's scheduled papers straight away.
    subjects: Optional[list[str]] = None


@router.patch("/registrations/{student_id}")
async def registration_edit(
    student_id: str,
    payload: RegistrationEditIn,
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    sid = _staff_school_id(current_user, school_id)
    u = (
        await db.execute(
            select(User).where(User.id == UUID(student_id), User.school_id == sid, User.role == UserRole.student)
        )
    ).scalar_one_or_none()
    if not u:
        raise HTTPException(status_code=404, detail="Student not found")
    if payload.full_name and payload.full_name.strip():
        u.full_name = payload.full_name.strip()[:120]
    if payload.email is not None and payload.email.strip():
        u.email = payload.email.strip().lower()
    if payload.class_name and payload.class_name.strip():
        p = (await db.execute(select(StudentProfile).where(StudentProfile.user_id == u.id))).scalar_one_or_none()
        if p:
            p.education_level = payload.class_name.strip().upper()
    attached = 0
    subjects_out: list[str] | None = None
    if payload.subjects is not None:
        # Normalise the list (trim, case-insensitive dedupe) and keep "ALL".
        subjects_out = []
        for raw in payload.subjects:
            name = str(raw or "").strip()
            if name and name.upper() not in {s.upper() for s in subjects_out}:
                subjects_out.append(name[:120])
        # ONE slip per student: every credential row carries the same list.
        codes = (
            await db.execute(
                select(SchoolExamAccessCode).where(SchoolExamAccessCode.student_id == u.id)
            )
        ).scalars().all()
        for c in codes:
            c.requested_subjects = json.dumps(subjects_out)
        # The school-office candidate record (when one exists) uses the same list.
        from app.models.school_office import SchoolExamCandidate

        cand = (
            await db.execute(
                select(SchoolExamCandidate).where(
                    SchoolExamCandidate.user_id == u.id,
                    SchoolExamCandidate.school_id == sid,
                )
            )
        ).scalars().first()
        if cand is not None:
            cand.subjects = subjects_out
        # Attach the student to papers of the newly added subjects even when
        # they were already approved — otherwise a missed subject would only
        # appear after the whole class was re-approved.
        prof = (
            await db.execute(select(StudentProfile).where(StudentProfile.user_id == u.id))
        ).scalar_one_or_none()
        cls = (getattr(prof, "education_level", None) or "") if prof else ""
        if cls:
            wants_all = not subjects_out or any(s.upper() == "ALL" for s in subjects_out)
            wanted = {s.lower() for s in subjects_out} - {"all"}
            exams = (
                await db.execute(
                    select(SchoolExam).where(
                        SchoolExam.school_id == sid,
                        func.upper(func.replace(SchoolExam.class_name, " ", ""))
                        == normalize_class_name(cls),
                    )
                )
            ).scalars().all()
            for ex in exams:
                if not wants_all and (ex.subject or "").lower() not in wanted:
                    continue
                has = (
                    await db.execute(
                        select(SchoolExamAssignment.id).where(
                            SchoolExamAssignment.exam_id == ex.id,
                            SchoolExamAssignment.student_id == u.id,
                        )
                    )
                ).scalar_one_or_none()
                if has is None:
                    db.add(
                        SchoolExamAssignment(
                            school_id=sid,
                            exam_id=ex.id,
                            student_id=u.id,
                            class_name=(ex.class_name or "").upper(),
                            subject=ex.subject,
                        )
                    )
                    await db.flush()
                    attached += 1
                await _ensure_access_codes(db, ex)
    await db.flush()
    return {
        "updated": True,
        "full_name": u.full_name,
        **({"subjects": subjects_out, "exams_attached": attached} if subjects_out is not None else {}),
    }


async def _picked_subjects_map(db: AsyncSession, school_id: UUID) -> dict[str, list[str]]:
    """Subjects each student picked at REGISTRATION, from every store that
    keeps them.

    The picked list used to live only on the credential row minted at
    registration. Scheduling re-points that row at an exam and mints further
    exam rows (which carry no list), and students registered through the
    school-office "Register Candidate" form never had a list at all — so the
    slip and the approval screen showed only the 1–3 subjects that happened to
    be scheduled. Merge every credential row of the student with their
    candidate record so 14 picked subjects stay 14.
    """
    from app.models.school_office import SchoolExamCandidate

    out: dict[str, list[str]] = {}

    def _merge(student_key: str, values) -> None:
        if isinstance(values, str):
            try:
                values = json.loads(values)
            except Exception:
                values = [values]
        cur = out.setdefault(student_key, [])
        for v in values or []:
            s = str(v).strip()
            if s and s.upper() not in {x.upper() for x in cur}:
                cur.append(s)

    for _sid, raw in (
        await db.execute(
            select(SchoolExamAccessCode.student_id, SchoolExamAccessCode.requested_subjects)
            .where(SchoolExamAccessCode.school_id == school_id)
        )
    ).all():
        if raw:
            _merge(str(_sid), raw)
    for uid, subs in (
        await db.execute(
            select(SchoolExamCandidate.user_id, SchoolExamCandidate.subjects)
            .where(SchoolExamCandidate.school_id == school_id)
        )
    ).all():
        if uid is not None and subs:
            _merge(str(uid), subs)
    return out


def _requested_filter(req: list[str] | None) -> list[str] | None:
    """Subjects picked at REGISTRATION that approve may attach.
    Returns None = attach to every exam of the class ("ALL" selected, or no
    list recorded). Otherwise the lowercase subject names the school picked —
    approve must NOT add anything else."""
    req = [str(s).strip() for s in (req or []) if str(s).strip()]
    if not req:
        return None
    if any(s.upper() == "ALL" for s in req):
        return None
    return [s.lower() for s in req] or None


async def _own_student(db: AsyncSession, sid: UUID, student_id: str) -> User:
    u = (
        await db.execute(
            select(User).where(User.id == UUID(student_id), User.school_id == sid, User.role == UserRole.student)
        )
    ).scalar_one_or_none()
    if not u:
        raise HTTPException(status_code=404, detail="Student not found")
    return u


@router.post("/registrations/{student_id}/approve")
async def registration_approve(
    student_id: str,
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Approve a registered student: issues their reg number + access code if
    missing and attaches them to every published exam of their class."""
    sid = _staff_school_id(current_user, school_id)
    u = await _own_student(db, sid, student_id)
    cred = await _mint_pending_credential(db, sid, u.id)
    # The approval screen is where a "changed" access code used to appear: it
    # displayed whichever credential row was newest. Approving now heals every
    # row (and the candidate slip) back to the identity printed at registration.
    ident_reg, ident_code = await _canonical_credential(db, u.id)
    if ident_reg and ident_code:
        await _apply_identity(db, u.id, ident_reg, ident_code)
    p = (await db.execute(select(StudentProfile).where(StudentProfile.user_id == u.id))).scalar_one_or_none()
    cls = (p.education_level or "").upper() if p else ""
    want = _requested_filter((await _picked_subjects_map(db, sid)).get(str(u.id)))
    _eq = select(SchoolExam).where(
        SchoolExam.school_id == sid,
        func.upper(func.replace(SchoolExam.class_name, " ", ""))
        == normalize_class_name(cls),
    )
    if want is not None:
        _eq = _eq.where(func.lower(SchoolExam.subject).in_(want))
    exams = (await db.execute(_eq)).scalars().all()
    attached = 0
    for e in exams:
        exists = (
            await db.execute(
                select(SchoolExamAssignment.id).where(
                    SchoolExamAssignment.exam_id == e.id, SchoolExamAssignment.student_id == u.id
                )
            )
        ).scalar_one_or_none()
        if not exists:
            db.add(SchoolExamAssignment(school_id=sid, exam_id=e.id, student_id=u.id, class_name=cls, subject=e.subject))
            attached += 1
    for e in exams:
        await _ensure_access_codes(db, e)
    # Write the decision to EVERY credential row (and clear a restriction):
    # approving only the registration row left the student's other subject rows
    # Pending, so they reappeared in Pending Approvals.
    await _set_student_flags(db, u.id, approved=True, restricted=False)
    await db.flush()
    return {
        "approved": True,
        "attached": attached,
        "reg_number": ident_reg or cred.reg_number,
        "access_code": ident_code or cred.access_code,
    }


@router.post("/registrations/approve-all")
async def registrations_approve_all(
    class_name: Optional[str] = Query(None),
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Approve every pending student (optionally of one class) at once."""
    sid = _staff_school_id(current_user, school_id)
    rows = (
        await db.execute(
            select(User.id, StudentProfile.education_level)
            .join(StudentProfile, StudentProfile.user_id == User.id)
            .where(User.school_id == sid, User.role == UserRole.student)
        )
    ).all()
    cls_filter = (class_name or "").strip().upper()
    # Preload what the school already decided. The old `if uid in assigned:
    # continue` skipped every student whose subjects were already scheduled —
    # which is most of them — so "Approve All" reported success but changed
    # nothing and everyone stayed Pending.
    state = (
        await db.execute(
            select(
                SchoolExamAccessCode.student_id,
                SchoolExamAccessCode.is_approved,
                SchoolExamAccessCode.is_restricted,
            ).where(SchoolExamAccessCode.school_id == sid)
        )
    ).all()
    approved_ids = {str(s) for s, ap, _ in state if ap}
    restricted_ids = {str(s) for s, _, rs in state if rs}
    _picked_all = await _picked_subjects_map(db, sid)
    # One query for every existing assignment instead of one per student per
    # subject — that round-trip storm is why the button appeared to hang.
    assigned_pairs = {
        (str(eid), str(stu))
        for eid, stu in (
            await db.execute(
                select(SchoolExamAssignment.exam_id, SchoolExamAssignment.student_id)
                .where(SchoolExamAssignment.school_id == sid)
            )
        ).all()
    }
    approved, attached_total = 0, 0
    for uid, edu in rows:
        cls = (edu or "").upper()
        cls_norm = normalize_class_name(edu)
        if cls_filter and cls_filter != "ALL" and cls_norm != normalize_class_name(cls_filter):
            continue
        if str(uid) in restricted_ids:
            # Restricted students are reopened from the Restricted tab, so a
            # blanket approve must never silently lift their block.
            continue
        if str(uid) in approved_ids:
            # Already approved: nothing to decide, and scheduling keeps their
            # exams attached.
            continue
        cred = await _mint_pending_credential(db, sid, uid)
        want = _requested_filter(_picked_all.get(str(uid)))
        _aq = select(SchoolExam).where(
            SchoolExam.school_id == sid,
            func.upper(func.replace(SchoolExam.class_name, " ", "")) == cls_norm,
            SchoolExam.is_published == True,  # noqa: E712
        )
        if want is not None:
            _aq = _aq.where(func.lower(SchoolExam.subject).in_(want))
        exams = (await db.execute(_aq)).scalars().all()
        for e in exams:
            if (str(e.id), str(uid)) not in assigned_pairs:
                db.add(SchoolExamAssignment(school_id=sid, exam_id=e.id, student_id=uid, class_name=cls, subject=e.subject))
                assigned_pairs.add((str(e.id), str(uid)))
                attached_total += 1
        approved += 1
        # EVERY row, not just the one returned above: the approval list reads
        # the student's newest credential row.
        await _set_student_flags(db, uid, approved=True)
    for e in (
        await db.execute(select(SchoolExam).where(SchoolExam.school_id == sid, SchoolExam.is_published == True))  # noqa: E712
    ).scalars().all():
        await _ensure_access_codes(db, e)
    await db.flush()
    return {"approved": approved, "attached": attached_total}


class RestrictIn(BaseModel):
    restricted: bool
    student_ids: Optional[list[str]] = Field(default=None, max_length=2000)  # omitted = ALL
    class_name: Optional[str] = Field(default=None, max_length=40)


@router.post("/registrations/restrict")
async def registrations_restrict(
    payload: RestrictIn,
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Restrict or unrestrict one student, several, a whole class — or all."""
    sid = _staff_school_id(current_user, school_id)
    if payload.student_ids:
        targets = [UUID(x) for x in payload.student_ids]
    else:
        q = select(User.id).where(User.school_id == sid, User.role == UserRole.student)
        if payload.class_name and payload.class_name.strip().upper() != "ALL":
            q = q.join(StudentProfile, StudentProfile.user_id == User.id).where(
                func.upper(func.replace(StudentProfile.education_level, " ", ""))
                == normalize_class_name(payload.class_name)
            )
        targets = (await db.execute(q)).scalars().all()
    changed = 0
    for uid in targets:
        for cred in (
            await db.execute(select(SchoolExamAccessCode).where(SchoolExamAccessCode.student_id == uid))
        ).scalars().all():
            cred.is_restricted = bool(payload.restricted)
            changed += 1
    await db.flush()
    return {"restricted": bool(payload.restricted), "codes_updated": changed, "students": len(targets)}


@router.delete("/registrations/{student_id}")
async def registration_delete_one(
    student_id: str,
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Delete one registered exam student with all their exam data."""
    sid = _staff_school_id(current_user, school_id)
    u = await _own_student(db, sid, student_id)
    uid = u.id
    await purge_user(db, uid)
    return {"deleted": 1}


class DeleteAllIn(BaseModel):
    student_ids: Optional[list[str]] = Field(default=None, max_length=2000)
    class_name: Optional[str] = Field(default=None, max_length=40)
    # Deleting the WHOLE school is a separate, explicit act: an empty body must
    # never be read as "every student".
    all: bool = False


@router.post("/registrations/delete-all")
async def registrations_delete_all(
    payload: DeleteAllIn,
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Delete several students, a whole class — or all registered students."""
    sid = _staff_school_id(current_user, school_id)
    by_class = bool(payload.class_name and payload.class_name.strip().upper() != "ALL")
    if payload.student_ids:
        ids = [UUID(x) for x in payload.student_ids]
    elif by_class or payload.all:
        q = select(User.id).where(User.school_id == sid, User.role == UserRole.student)
        if by_class:
            q = q.join(StudentProfile, StudentProfile.user_id == User.id).where(
                func.upper(func.replace(StudentProfile.education_level, " ", ""))
                == normalize_class_name(payload.class_name)
            )
        ids = (await db.execute(q)).scalars().all()
    else:
        raise HTTPException(
            status_code=400,
            detail="Nothing selected. Tick the students to delete, pick a class, or ask to delete every student.",
        )
    n = 0
    for uid in ids:
        await purge_user(db, uid)
        n += 1
    return {"deleted": n}


class RegistrationsCsvIn(BaseModel):
    student_ids: Optional[list[str]] = Field(default=None, max_length=2000)  # omitted = ALL


@router.post("/registrations/export")
async def registrations_export(
    payload: RegistrationsCsvIn,
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """CSV export of the registered-student table (name, class, subjects,
    reg number, access code, status) — for printing or archiving."""
    import csv as _csv
    import io as _io

    sid = _staff_school_id(current_user, school_id)
    q = (
        select(User, StudentProfile)
        .join(StudentProfile, StudentProfile.user_id == User.id)
        .where(User.school_id == sid, User.role == UserRole.student)
        .order_by(User.full_name)
    )
    if payload.student_ids:
        q = q.where(User.id.in_([UUID(x) for x in payload.student_ids]))
    rows = (await db.execute(q)).all()
    codes = {
        str(c.student_id): c
        for c in (
            await db.execute(select(SchoolExamAccessCode).where(SchoolExamAccessCode.school_id == sid))
        ).scalars().all()
    }
    exams = {str(e.id): e.subject for e in (
        await db.execute(select(SchoolExam).where(SchoolExam.school_id == sid))
    ).scalars().all()}
    assigns = (
        await db.execute(select(SchoolExamAssignment).where(SchoolExamAssignment.school_id == sid))
    ).scalars().all()
    subj: dict[str, set[str]] = {}
    for a in assigns:
        s = exams.get(str(a.exam_id))
        if s:
            subj.setdefault(str(a.student_id), set()).add(s)
    buf = _io.StringIO()
    w = _csv.writer(buf)
    w.writerow(["Full Name", "Class", "Subjects", "Reg Number", "Access Code", "Status"])
    for u, p in rows:
        c = codes.get(str(u.id))
        ss = sorted(subj.get(str(u.id), set()))
        w.writerow(
            [
                u.full_name,
                (p.education_level or "").upper() if p else "",
                "; ".join(ss),
                c.reg_number if c else "",
                c.access_code if c else "",
                "Restricted" if (c and c.is_restricted) else ("Approved" if ss else "Pending"),
            ]
        )
    from fastapi.responses import Response

    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="scholaxia-registered-students.csv"'},
    )


# ═════════════════════════════════════════════════════════════════════════
# STAFF — Result card template (colors, logo, signatures, remarks,
# category weights/percentages) + printable report data.
# ═════════════════════════════════════════════════════════════════════════

TEMPLATE_KEYS = {
    "school_name", "tagline", "logo_url", "session_label", "term_label",
    "accent_color", "header_bg", "header_text", "border_color", "band_color",
    "show_photo", "show_qr", "show_position", "footer_note",
    "categories", "remarks", "signatures",
}


def _clean_template(t: dict) -> dict:
    return {k: v for k, v in (t or {}).items() if k in TEMPLATE_KEYS}


@router.get("/results-template")
async def results_template_get(
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    sid = _staff_school_id(current_user, school_id)
    campus = (await db.execute(select(SchoolCampus).where(SchoolCampus.id == sid))).scalar_one_or_none()
    if not campus:
        raise HTTPException(status_code=404, detail="School not found")
    tpl = _clean_template(getattr(campus, "result_template", None) or {})
    tpl.setdefault("school_name", campus.name)
    tpl.setdefault("logo_url", campus.logo_url)
    tpl.setdefault(
        "categories",
        [
            {"key": "ca1", "label": "CA 1", "percent": 10},
            {"key": "ca2", "label": "CA 2", "percent": 10},
            {"key": "mid_term", "label": "Mid-Term", "percent": 20},
            {"key": "end_term", "label": "End-Term", "percent": 60},
        ],
    )
    tpl.setdefault(
        "remarks",
        {"teacher": "", "head": "", "affective": [
            {"label": "Attendance", "grade": ""}, {"label": "Conduct", "grade": ""},
            {"label": "Class Participation", "grade": ""}, {"label": "Teamwork", "grade": ""},
        ]},
    )
    tpl.setdefault(
        "signatures",
        [
            {"name": "", "title": "Teacher (Signature)", "image_url": ""},
            {"name": "", "title": "Head of School (Signature)", "image_url": ""},
        ],
    )
    return {"template": tpl}


class TemplateCategory(BaseModel):
    key: str = Field(max_length=40)
    label: str = Field(max_length=60)
    percent: float = Field(ge=0, le=100)


class TemplateSignature(BaseModel):
    name: str = Field(default="", max_length=120)
    title: str = Field(default="", max_length=120)
    image_url: str = Field(default="", max_length=500)


class TemplateAffective(BaseModel):
    label: str = Field(max_length=60)
    grade: str = Field(default="", max_length=60)


class ResultTemplateIn(BaseModel):
    school_name: Optional[str] = Field(default=None, max_length=255)
    tagline: Optional[str] = Field(default=None, max_length=255)
    logo_url: Optional[str] = Field(default=None, max_length=500)
    session_label: Optional[str] = Field(default=None, max_length=40)
    term_label: Optional[str] = Field(default=None, max_length=80)
    accent_color: Optional[str] = Field(default=None, max_length=20)
    header_bg: Optional[str] = Field(default=None, max_length=20)
    header_text: Optional[str] = Field(default=None, max_length=20)
    border_color: Optional[str] = Field(default=None, max_length=20)
    band_color: Optional[str] = Field(default=None, max_length=20)
    show_photo: Optional[bool] = None
    show_qr: Optional[bool] = None
    show_position: Optional[bool] = None
    footer_note: Optional[str] = Field(default=None, max_length=500)
    categories: Optional[list[TemplateCategory]] = Field(default=None, max_length=12)
    remarks: Optional[dict] = None
    signatures: Optional[list[TemplateSignature]] = Field(default=None, max_length=6)


@router.put("/results-template")
async def results_template_put(
    payload: ResultTemplateIn,
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    sid = _staff_school_id(current_user, school_id)
    campus = (await db.execute(select(SchoolCampus).where(SchoolCampus.id == sid))).scalar_one_or_none()
    if not campus:
        raise HTTPException(status_code=404, detail="School not found")
    incoming = payload.model_dump(exclude_none=True)
    cats = incoming.pop("categories", None)
    sigs = incoming.pop("signatures", None)
    rem = incoming.pop("remarks", None)
    tpl = _clean_template(getattr(campus, "result_template", None) or {})
    tpl.update(incoming)
    if cats is not None:
        total = sum(float(c.get("percent", 0)) for c in cats)
        if abs(total - 100) > 0.5:
            raise HTTPException(status_code=422, detail=f"Category percentages must add up to 100% (currently {total:g}%)")
        tpl["categories"] = cats
    if sigs is not None:
        tpl["signatures"] = sigs
    if rem is not None:
        tpl["remarks"] = rem
    campus.result_template = tpl
    await db.flush()
    return {"saved": True, "template": tpl}


@router.post("/community/upload")
async def cbt_upload_image(
    file: UploadFile = File(...),
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
):
    """Upload a question diagram for the school portal.

    The portal's "Add diagram" button posts here under the /school-cbt prefix.
    That path did not exist (the only upload route was /api/v1/community/upload),
    so every diagram upload failed and questions were stored with no image —
    which is why exams showed no diagrams. Staff-only, images only.
    """
    _staff_school_id(current_user, school_id)
    name = (file.filename or "diagram").strip()
    content = await file.read()
    if len(content) > 20 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Image is too large (max 20MB).")
    if not name.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif")):
        raise HTTPException(status_code=400, detail="Upload a PNG, JPG, WebP or GIF image.")
    from app.services.media_service import upload_file as _up

    try:
        result = _up(content, "cbt", filename=name)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Upload failed: {str(e)}")
    url = result.get("secure_url") or result.get("url") or ""
    return {"file_url": url, "secure_url": url, "image_url": url, "file_type": "image"}


@router.post("/results-template/upload-logo")
async def results_template_upload_logo(
    file: UploadFile = File(...),
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
):
    """Upload the school logo for the report card (also saved on the campus)."""
    name = (file.filename or "logo").strip()
    content = await file.read()
    if len(content) > 5 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Logo too large (max 5MB).")
    if not name.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif")):
        raise HTTPException(status_code=400, detail="Upload a PNG, JPG, WebP or GIF image.")
    from app.services.media_service import upload_file as _up

    try:
        result = _up(content, "logos", filename=name)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Upload failed: {str(e)}")
    return {"logo_url": result["secure_url"]}


@router.post("/results-template/upload-signature")
async def results_template_upload_signature(
    file: UploadFile = File(...),
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
):
    """Upload a signature stamp image (PNG with transparent background works best)."""
    name = (file.filename or "signature").strip()
    content = await file.read()
    if len(content) > 3 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Signature image too large (max 3MB).")
    if not name.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif")):
        raise HTTPException(status_code=400, detail="Upload a PNG, JPG, WebP or GIF image.")
    from app.services.media_service import upload_file as _up

    try:
        result = _up(content, "signatures", filename=name)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Upload failed: {str(e)}")
    return {"image_url": result["secure_url"]}


# ═════════════════════════════════════════════════════════════════════════
# STAFF — Results (§29), publish (§22), Grant Exam Retake
# ═════════════════════════════════════════════════════════════════════════

@router.get("/exams/{exam_id}/results")
async def exam_results(
    exam_id: str,
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Reference-dashboard results table: student, reg number, correct, score,
    percentage, grade, date — per exam."""
    sid = _staff_school_id(current_user, school_id)
    exam = await _get_school_exam(db, exam_id, sid)
    rows = (
        await db.execute(
            select(SchoolExamResult, User)
            .join(User, User.id == SchoolExamResult.student_id)
            .where(SchoolExamResult.exam_id == exam.id)
            # Paper-collection order: the table follows the time each student
            # submitted (earliest first) instead of mixing yesterday's sitting
            # among today's, which made the marks look shuffled.
            .order_by(SchoolExamResult.created_at.asc(), User.full_name.asc())
        )
    ).all()
    code_rows = (
        await db.execute(
            select(SchoolExamAccessCode).where(SchoolExamAccessCode.exam_id == exam.id)
        )
    ).scalars().all()
    reg_by_student = {str(c.student_id): (c.reg_number or "") for c in code_rows}
    out = []
    for res, user in rows:
        out.append(
            {
                "student_id": str(user.id),
                "student_name": user.full_name,
                "class_name": exam.class_name,
                "subject": exam.subject,
                "reg_number": reg_by_student.get(str(user.id), ""),
                "total_questions": res.total_questions,
                "questions_answered": res.questions_answered,
                "correct_answers": res.correct_count,
                "wrong_answers": res.wrong_count,
                "raw_score": res.raw_score,
                "total_mark": res.total_mark,
                "final_score": res.final_score,
                "percentage": res.percentage,
                "grade": res.grade,
                "is_retake": bool(getattr(res, "is_retake", False)),
                "attempt_no": int(getattr(res, "attempt_no", 1) or 1),
                "is_published": bool(res.is_published),
                "submitted_at": res.created_at.isoformat() if res.created_at else None,
            }
        )
    return {"exam": _exam_row(exam), "results": out}


class RetakeIn(BaseModel):
    student_ids: list[str] = Field(..., min_length=1)


# ── Retake history ───────────────────────────────────────────────────────
# The class history behind "Grant Retake": every sitting of every exam for a
# registration number, with its score and whether a retake was already granted.


@router.get("/retake-history/{reg_number:path}")
async def retake_history(
    reg_number: str,
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    sid = _staff_school_id(current_user, school_id)
    reg = (reg_number or "").strip().upper()
    rows = await _retake_rows(db, sid, reg)
    if not rows:
        return {"student": None, "history": []}
    student = rows[0][2]
    history = []
    seen_exams: set[str] = set()
    for code, exam, user in rows:
        if exam is None or str(exam.id) in seen_exams:
            continue
        seen_exams.add(str(exam.id))
        # EVERY sitting, oldest first: the original score stays on record and
        # each retake is listed under it, so a teacher can show the child
        # "29 → then 28" instead of arguing about a mark that was overwritten.
        results = (
            await db.execute(
                select(SchoolExamResult)
                .where(
                    SchoolExamResult.exam_id == exam.id,
                    SchoolExamResult.student_id == user.id,
                )
                .order_by(SchoolExamResult.created_at.asc())
            )
        ).scalars().all()
        granted_at = (
            await db.execute(
                select(func.max(SchoolExamSyncLog.created_at)).where(
                    SchoolExamSyncLog.exam_id == exam.id,
                    SchoolExamSyncLog.student_id == user.id,
                    SchoolExamSyncLog.event == "retake_granted",
                )
            )
        ).scalar()
        for res in (results or [None]):
            history.append(
                {
                    "exam_id": str(exam.id),
                    "subject": exam.subject,
                    "class_name": (exam.class_name or "").upper(),
                    "session": exam.session,
                    "term": exam.term,
                    "submitted": bool(res is not None),
                    "score": (res.final_score if res else None),
                    "total_mark": (res.total_mark if res else None) or (exam.total_mark or None),
                    "percentage": (res.percentage if res else None),
                    "grade": (res.grade if res else None),
                    "is_retake": bool(getattr(res, "is_retake", False)),
                    "attempt_no": int(getattr(res, "attempt_no", 1) or 1),
                    "sitting_at": res.created_at.isoformat() if (res and res.created_at) else None,
                    "retake_granted_at": granted_at.isoformat() if granted_at else None,
                }
            )
    history.sort(
        key=lambda h: (h.get("retake_granted_at") or "", h.get("sitting_at") or ""), reverse=True
    )
    return {
        "student": {
            "id": str(student.id),
            "name": student.full_name,
            "class_name": (history[0]["class_name"] if history else "") or "",
            "total_sittings": len(history),
        },
        "history": history,
    }

@router.post("/exams/{exam_id}/retake")
async def grant_retake(
    exam_id: str,
    payload: RetakeIn,
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Reference dashboard's \"Grant Exam Retake\": listed students may sit the
    exam again. The old attempt, answers and result are KEPT (they are the
    evidence a teacher shows the child); the slip is re-opened and the retake
    gets its own result row marked as a retake."""
    sid = _staff_school_id(current_user, school_id)
    exam = await _get_school_exam(db, exam_id, sid)
    granted = []
    for s in payload.student_ids:
        try:
            suid = UUID(str(s))
        except ValueError:
            continue
        # The previous sitting is EVIDENCE: its attempt, answers and result
        # stay on record, so the Results tab shows the first mark next to the
        # retake instead of quietly replacing it. Only the cached download is
        # dropped (a retake gets a freshly randomized paper) and the slip is
        # re-opened so the student can start again.
        await db.execute(
            delete(SchoolExamDownload).where(
                SchoolExamDownload.exam_id == exam.id, SchoolExamDownload.student_id == suid
            )
        )
        # Re-open the same slip: is_used also drives the "submitted" badge in
        # the retake lookup, so leaving it set made a granted retake look done.
        await db.execute(
            SchoolExamAccessCode.__table__.update()
            .where(
                SchoolExamAccessCode.exam_id == exam.id,
                SchoolExamAccessCode.student_id == suid,
            )
            .values(is_used=False, used_at=None, failed_attempts=0, locked_until=None, expires_at=None)
        )
        await _sync_log(
            db, exam, suid, "retake_granted",
            detail={"granted_by": str(current_user.get("sub") or "")},
        )
        retakes = [str(x) for x in (exam.retake_student_ids or [])]
        if str(suid) not in retakes:
            retakes.append(str(suid))
        exam.retake_student_ids = retakes
        granted.append(str(suid))
    await db.flush()
    return {"ok": True, "retake_granted": granted}


@router.post("/exams/{exam_id}/publish-results")
async def publish_results(
    exam_id: str,
    publish: bool = Query(True),
    school_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """§22 — students see their scores only after the school publishes."""
    sid = _staff_school_id(current_user, school_id)
    exam = await _get_school_exam(db, exam_id, sid)
    exam.results_published = bool(publish)
    await db.execute(
        SchoolExamResult.__table__.update()
        .where(SchoolExamResult.exam_id == exam.id)
        .values(is_published=bool(publish), published_at=naive_utc_now() if publish else None)
    )
    await db.flush()
    return {"ok": True, "results_published": exam.results_published}


# ═════════════════════════════════════════════════════════════════════════
# STUDENT CBT PORTAL (§14–§23) — reg number + access code, server-side auth
# ═════════════════════════════════════════════════════════════════════════

class StudentLoginIn(BaseModel):
    school_slug: Optional[str] = None
    reg_number: str = Field(min_length=2, max_length=60)
    access_code: str = Field(min_length=4, max_length=60)


@router.post("/student/login")
async def student_exam_login(
    payload: StudentLoginIn,
    db: AsyncSession = Depends(get_db),
):
    """§14 — student logs in with Registration Number + Access Code.

    Returns a short-lived exam-scoped token. Brute-force protected
    server-side: 5 failures locks that code for 15 minutes.
    """
    reg = payload.reg_number.strip().upper()
    code = payload.access_code.strip().upper()
    now = naive_utc_now()

    # Slips carry separators ("DL/26/515595") and students type them with
    # spaces, dashes or none at all. Compare letters + digits only — the same
    # normalization the retake lookup uses — otherwise a student holding a
    # perfectly valid slip was told "registration number or access code is
    # incorrect" just for typing it differently.
    rows = (
        await db.execute(
            select(SchoolExamAccessCode).where(
                _reg_key(SchoolExamAccessCode.reg_number) == _reg_key_text(reg),
            )
        )
    ).scalars().all()
    code_key = _reg_key_text(code)
    matches = [r for r in rows if _reg_key_text(r.access_code) == code_key]
    # The slip's one access code is shared by every subject's row, so prefer a
    # live exam row — an expired slot must not lock the student out of the
    # subjects that are still open.
    row = (
        next((r for r in matches if r.exam_id is not None and not (r.expires_at and r.expires_at < now)), None)
        or next((r for r in matches if not (r.expires_at and r.expires_at < now)), None)
        or (matches[0] if matches else None)
    )
    if not row:
        # §13/§14 brute-force protection: a matching REG NUMBER with a wrong
        # code increments a server-side counter; 5 failures locks the code.
        for r in rows:
            _mark_login_failure(r)
        if rows:
            await db.flush()
        raise HTTPException(status_code=401, detail="Registration number or access code is incorrect")

    if row.locked_until and row.locked_until > now:
        mins = int((row.locked_until - now).total_seconds() // 60) + 1
        raise HTTPException(status_code=429, detail=f"Too many attempts — try again in {mins} minute(s)")
    if row.expires_at and row.expires_at < now:
        raise HTTPException(status_code=403, detail="This access code has expired")

    exam = (
        await db.execute(select(SchoolExam).where(SchoolExam.id == row.exam_id))
    ).scalar_one_or_none() if row.exam_id else None

    student = (await db.execute(select(User).where(User.id == row.student_id))).scalar_one_or_none()
    if not student or not student.is_active:
        raise HTTPException(status_code=403, detail="This student account is not active")
    if row.is_restricted:
        raise HTTPException(status_code=403, detail="Access restricted — contact your school")
    # Registration-first flow: the slip's credential stays exam-less until the
    # subject is scheduled, and an exam whose start time has not come is not
    # published yet. Neither means the student is unregistered, so log them in
    # — the portal then lists their subjects and marks the papers that are not
    # open yet instead of refusing the login outright (which read as "this
    # examination is not available yet" for every freshly registered student).
    if exam is not None and not exam.is_published:
        exam = None
    school_id = exam.school_id if exam is not None else (student.school_id or row.school_id)

    # Success — reset the failure counter.
    row.failed_attempts = 0
    await db.flush()
    # ONE device at a time (owner report: two students could sit the same
    # account together). Every login stamps a fresh session id on ALL of this
    # student's credential rows and the token carries it; any older token then
    # fails _exam_student, so the first device is signed out immediately.
    session_id = secrets.token_hex(16)
    await db.execute(
        SchoolExamAccessCode.__table__.update()
        .where(SchoolExamAccessCode.student_id == student.id)
        .values(active_session=session_id)
    )
    await db.flush()
    # Exam-scoped token (independent of the main app's token_version so a
    # school-student logout never invalidates a downloaded offline exam).
    from jose import jwt as _jwt
    from app.core.config import settings as _settings

    token = _jwt.encode(
        {
            "sub": str(student.id),
            "role": "student",
            "exp": datetime.utcnow() + timedelta(hours=STUDENT_TOKEN_TTL_HOURS),
            "type": "access",
            "sv": -1,
            "scope": "school_exam",
            "jti": session_id,
        },
        _settings.SECRET_KEY,
        algorithm=_settings.ALGORITHM,
    )
    return {
        "access_token": token,
        "token_type": "bearer",
        "student": {"full_name": student.full_name, "reg_number": row.reg_number},
        "school_id": str(school_id) if school_id else None,
        "exam_id": str(exam.id) if exam is not None else None,
    }


async def _exam_student(db: AsyncSession, credentials) -> tuple[User, SchoolExamAccessCode | None]:
    """Resolve the exam-scoped student token → user. Deny by default (§30).

    ONLY tokens minted by the CBT portal login (scope="school_exam") are
    accepted here — the main Scholaxia app cannot drive the exam engine."""
    if credentials is None or not getattr(credentials, "credentials", None):
        raise HTTPException(status_code=401, detail="Not authenticated")
    payload = decode_token(credentials.credentials)
    if not payload or payload.get("type") != "access" or not payload.get("sub"):
        raise HTTPException(status_code=401, detail="Session expired — log in again")
    if payload.get("scope") != "school_exam":
        raise HTTPException(status_code=403, detail="Log in with your examination access code")
    user = (await db.execute(select(User).where(User.id == UUID(payload["sub"])))).scalar_one_or_none()
    if not user or not user.is_active or user.role != UserRole.student:
        raise HTTPException(status_code=401, detail="Not authorized")
    # Single active session: a newer login on another device replaces the id,
    # so this (older) token is no longer the account's live session. Tokens
    # minted before this rule carry no jti and keep working until they expire.
    tok_session = payload.get("jti")
    if tok_session:
        live = (
            await db.execute(
                select(SchoolExamAccessCode.id)
                .where(
                    SchoolExamAccessCode.student_id == user.id,
                    SchoolExamAccessCode.active_session == tok_session,
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if live is None:
            raise HTTPException(
                status_code=401,
                detail="This account was signed in on another device. Log in again here to take it back.",
            )
    rows = (
        await db.execute(
            select(SchoolExamAccessCode)
            .where(
                SchoolExamAccessCode.student_id == user.id,
                SchoolExamAccessCode.is_used == False,  # noqa: E712
            )
            .order_by(SchoolExamAccessCode.created_at.desc())
        )
    ).scalars().all()
    # Prefer the exam-scoped credential; fall back to the registration
    # credential (exam-less, issued on the printed slip) so a student whose
    # subject is not scheduled yet can still open the portal and see it.
    code = next((c for c in rows if c.exam_id is not None), None) or (rows[0] if rows else None)
    return user, code


from fastapi import Security  # noqa: E402
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials  # noqa: E402

exam_bearer = HTTPBearer(auto_error=False)


def _exam_credentials(credentials: HTTPAuthorizationCredentials | None = Security(exam_bearer)):
    return credentials


def _mark_login_failure(row: SchoolExamAccessCode) -> None:
    row.failed_attempts = int(row.failed_attempts or 0) + 1
    if row.failed_attempts >= LOGIN_MAX_FAILURES:
        row.locked_until = naive_utc_now() + timedelta(minutes=LOGIN_LOCK_MINUTES)
        row.failed_attempts = 0


@router.get("/student/my-exams")
async def student_my_exams(
    credentials: HTTPAuthorizationCredentials | None = Depends(_exam_credentials),
    db: AsyncSession = Depends(get_db),
):
    """§15 — ONLY the exams this student is assigned to. Never the school
    dashboard; never another student's exam."""
    user, _code = await _exam_student(db, credentials)
    uid = str(user.id)
    now = naive_utc_now()

    assignments = (
        await db.execute(select(SchoolExamAssignment).where(SchoolExamAssignment.student_id == user.id))
    ).scalars().all()
    exam_ids = {a.exam_id for a in assignments}
    out = []
    if exam_ids:
        exams = (
            await db.execute(
                select(SchoolExam)
                .where(SchoolExam.id.in_(list(exam_ids)), SchoolExam.is_published == True)  # noqa: E712
                .order_by(SchoolExam.exam_date.desc().nullslast(), SchoolExam.created_at.desc())
            )
        ).scalars().all()
        attempts = {
            a.exam_id: a
            for a in (
                await db.execute(
                    select(SchoolExamAttempt).where(
                        SchoolExamAttempt.student_id == user.id, SchoolExamAttempt.status == "submitted"
                    )
                )
            ).scalars().all()
        }
        in_progress = {
            a.exam_id
            for a in (
                await db.execute(
                    select(SchoolExamAttempt).where(
                        SchoolExamAttempt.student_id == user.id,
                        SchoolExamAttempt.status == "in_progress",
                    )
                )
            ).scalars().all()
        }
        downloads = {
            d.exam_id for d in (
                await db.execute(select(SchoolExamDownload).where(SchoolExamDownload.student_id == user.id))
            ).scalars().all()
        }
        # One query for every result (newest first) instead of one query per
        # exam: a whole class refreshing at once multiplied that burst into
        # pool timeouts, which surfaced as "Request failed (500)" for some
        # students while the rest loaded fine.
        results: dict = {}
        for r in (
            await db.execute(
                select(SchoolExamResult)
                .where(SchoolExamResult.student_id == user.id)
                .order_by(SchoolExamResult.created_at.desc())
            )
        ).scalars().all():
            results.setdefault(r.exam_id, r)
        qcounts = dict(
            (str(eid), int(c))
            for eid, c in (
                await db.execute(
                    select(SchoolExamQuestion.exam_id, func.count(SchoolExamQuestion.id))
                    .where(SchoolExamQuestion.exam_id.in_(list(exam_ids)))
                    .group_by(SchoolExamQuestion.exam_id)
                )
            ).all()
        )
        for e in exams:
            qc = qcounts.get(str(e.id), 0)
            if qc == 0:
                continue
            att = attempts.get(e.id)
            retake_granted = str(user.id) in {str(x) for x in (e.retake_student_ids or [])}
            # A granted retake (or a running attempt) stays open even after the
            # exam's scheduled window closes — otherwise "Grant Retake" could
            # never actually be used once the exam day is over.
            window_open = _exam_window_open(e, now) or retake_granted or (e.id in in_progress)
            res = results.get(e.id)
            out.append(
                {
                    "id": str(e.id),
                    "title": e.title,
                    "subject": e.subject,
                    "class_name": e.class_name,
                    "session": e.session,
                    "term": e.term,
                    "questions": qc,
                    "questions_to_answer": e.questions_to_answer or qc,
                    "duration_minutes": e.duration_minutes,
                    "total_mark": e.total_mark,
                    "exam_mode": e.exam_mode,
                    # Read by the exam portal BEFORE the paper opens, so every
                    # student sees the rules on screen before the clock runs.
                    "instructions": e.instructions,
                    "allow_review": bool(e.allow_review),
                    "allow_previous": bool(e.allow_previous),
                    "allow_flagging": bool(e.allow_flagging),
                    # A granted retake is a fresh sitting: report it as open/not
                    # taken even if an old submitted attempt was left behind, so
                    # every client offers a way back into the paper.
                    "status": "Open" if retake_granted else ("Completed" if att else ("Open" if window_open else "Closed")),
                    "window_open": window_open,
                    "scheduled_start": e.scheduled_start.isoformat() if e.scheduled_start else None,
                    "scheduled_end": e.scheduled_end.isoformat() if e.scheduled_end else None,
                    "exam_date": e.exam_date.isoformat() if e.exam_date else None,
                    "downloaded": str(e.id) in downloads or e.exam_mode == "ONLINE",
                    "needs_download": e.exam_mode in ("OFFLINE", "HYBRID") and str(e.id) not in downloads,
                    "attempt_status": (
                        "submitted" if (att and not retake_granted)
                        else ("in_progress" if e.id in in_progress else "not_started")
                    ),
                    "retake_granted": retake_granted,
                    "results_published": bool(e.results_published),
                    "result": (
                        {
                            "final_score": res.final_score,
                            "total_mark": res.total_mark,
                            "percentage": res.percentage,
                            "grade": res.grade,
                            "correct": res.correct_count,
                            "total_questions": res.total_questions,
                        }
                        if res and e.results_published and not retake_granted
                        else None
                    ),
                }
            )
    return {"student": user.full_name, "exams": out}


@router.post("/student/exams/{exam_id}/download")
async def download_exam(
    exam_id: str,
    credentials: HTTPAuthorizationCredentials | None = Depends(_exam_credentials),
    db: AsyncSession = Depends(get_db),
):
    """§16/§17 — download ONLY for OFFLINE/HYBRID exams, ONLY when assigned."""
    user, _code = await _exam_student(db, credentials)
    exam = await _get_school_exam(db, exam_id, user.school_id)
    if exam.exam_mode not in ("OFFLINE", "HYBRID"):
        raise HTTPException(status_code=400, detail="This examination is online — no download needed")
    await _student_for_exam(db, exam, user.id)
    qs = (
        await db.execute(
            select(SchoolExamQuestion).where(SchoolExamQuestion.exam_id == exam.id).order_by(SchoolExamQuestion.position)
        )
    ).scalars().all()
    by_id = {str(q.id): q for q in qs}
    # §10 — the student's paper is decided HERE, at download time, and stored
    # server-side; start_attempt reuses the exact same mapping so the offline
    # copy and the marking key always agree.
    dl_order = _paper_order(exam, list(qs))
    dl_options = _make_option_order([by_id[i] for i in dl_order], exam.randomize_options)
    # Correct answers NEVER leave the server (§30).
    package = {
        "exam": {
            "id": str(exam.id),
            "title": exam.title,
            "subject": exam.subject,
            "class_name": exam.class_name,
            "instructions": exam.instructions,
            "exam_mode": exam.exam_mode,
            "duration_minutes": exam.duration_minutes,
            "total_mark": exam.total_mark,
            "questions_to_answer": exam.questions_to_answer or len(dl_order),
            "allow_review": bool(exam.allow_review),
            "allow_previous": bool(exam.allow_previous),
            "allow_flagging": bool(exam.allow_flagging),
        },
        "questions": [],
    }
    exists = (
        await db.execute(
            select(SchoolExamDownload).where(
                SchoolExamDownload.exam_id == exam.id, SchoolExamDownload.student_id == user.id
            )
        )
    ).scalar_one_or_none()
    # Re-download returns the SAME mapping as the first download, repaired
    # against the exam's current questions so a re-uploaded paper never hands
    # the device an empty or short package.
    dl_order, dl_options = _repair_paper_order(
        exam, list(qs), (exists.question_order if exists else None) or dl_order,
        (exists.option_order if exists else None) or dl_options,
    )
    # Emit the package in the student's stored order with positional labels.
    ordered = [by_id[i] for i in dl_order if i in by_id]
    if not ordered:
        raise HTTPException(
            status_code=409,
            detail="This examination has no questions yet — contact your school exam officer",
        )
    package["questions"] = [
        {
            "id": str(q.id),
            "question_text": q.question_text,
            "topic": q.topic,
            "image_url": q.image_url,
            "question_type": q.question_type,
            **_option_map_for(q, dl_options),
        }
        for q in ordered
    ]
    # The checksum we hand the device MUST be the one verify-download returns.
    # It covers the full package (questions in the student's order + options),
    # not just the question-id order the row used to store — devices were
    # failing their §18 integrity self-check on every revalidation.
    body = json.dumps(package, sort_keys=True).encode()
    final_checksum = hashlib.sha256(body).hexdigest()[:32]
    package["checksum"] = final_checksum
    if not exists:
        db.add(
            SchoolExamDownload(
                school_id=exam.school_id,
                exam_id=exam.id,
                student_id=user.id,
                checksum=final_checksum,
                verified=True,
                question_order=dl_order,
                option_order=dl_options,
            )
        )
        await _sync_log(db, exam, user.id, "exam_downloaded", detail={"checksum": final_checksum})
    else:
        # Keep the repaired paper on the receipt: the next start/sync reuses it.
        exists.question_order = dl_order
        exists.option_order = dl_options
        if exists.checksum != final_checksum:
            # Self-heal rows written by the older order-only hash.
            exists.checksum = final_checksum
    await db.flush()
    return package


@router.post("/student/exams/{exam_id}/verify-download")
async def verify_download(
    exam_id: str,
    credentials: HTTPAuthorizationCredentials | None = Depends(_exam_credentials),
    db: AsyncSession = Depends(get_db),
):
    """§18 — revalidate with the server when connectivity allows."""
    user, _code = await _exam_student(db, credentials)
    exam = await _get_school_exam(db, exam_id, user.school_id)
    rec = (
        await db.execute(
            select(SchoolExamDownload).where(
                SchoolExamDownload.exam_id == exam.id, SchoolExamDownload.student_id == user.id
            )
        )
    ).scalar_one_or_none()
    return {
        "verified": bool(rec and rec.verified),
        "checksum": rec.checksum if rec else None,
        "exam_mode": exam.exam_mode,
    }


@router.get("/student/exams/{exam_id}")
async def exam_details(
    exam_id: str,
    credentials: HTTPAuthorizationCredentials | None = Depends(_exam_credentials),
    db: AsyncSession = Depends(get_db),
):
    """§19 — exam details before start."""
    user, _code = await _exam_student(db, credentials)
    exam = await _get_school_exam(db, exam_id, user.school_id)
    await _student_for_exam(db, exam, user.id)
    qc = (
        await db.execute(select(func.count(SchoolExamQuestion.id)).where(SchoolExamQuestion.exam_id == exam.id))
    ).scalar_one()
    dl = (
        await db.execute(
            select(SchoolExamDownload).where(
                SchoolExamDownload.exam_id == exam.id, SchoolExamDownload.student_id == user.id
            )
        )
    ).scalar_one_or_none()
    return {
        "id": str(exam.id),
        "title": exam.title,
        "subject": exam.subject,
        "class_name": exam.class_name,
        "session": exam.session,
        "term": exam.term,
        "instructions": exam.instructions,
        "questions": int(qc or 0),
        "questions_to_answer": exam.questions_to_answer or int(qc or 0),
        "total_mark": exam.total_mark,
        "duration_minutes": exam.duration_minutes,
        "exam_mode": exam.exam_mode,
        "allow_review": bool(exam.allow_review),
        "allow_previous": bool(exam.allow_previous),
        "allow_flagging": bool(exam.allow_flagging),
        "downloaded": bool(dl),
        "window_open": _exam_window_open(exam, naive_utc_now()),
    }


@router.post("/student/exams/{exam_id}/start")
async def start_attempt(
    exam_id: str,
    credentials: HTTPAuthorizationCredentials | None = Depends(_exam_credentials),
    db: AsyncSession = Depends(get_db),
):
    """§19/§20 — officially start. The server keeps the authoritative
    started_at/deadline (§7). One attempt at a time; resumable."""
    user, code = await _exam_student(db, credentials)
    exam = await _get_school_exam(db, exam_id, user.school_id)
    if not exam.is_published:
        raise HTTPException(status_code=403, detail="This examination is not available")
    await _student_for_exam(db, exam, user.id)

    existing = (
        await db.execute(
            select(SchoolExamAttempt).where(
                SchoolExamAttempt.exam_id == exam.id,
                SchoolExamAttempt.student_id == user.id,
                SchoolExamAttempt.status == "in_progress",
            )
        )
    ).scalar_one_or_none()
    retake_ids = {str(x) for x in (exam.retake_student_ids or [])}
    is_retake = str(user.id) in retake_ids
    if existing and existing.deadline_at and existing.deadline_at <= naive_utc_now():
        # The clock on this sitting already ran out and the student never
        # finished it: the paper was opened while the school was testing, or
        # the old window-end cap cut the timer short. Handing that attempt
        # back gave the page 0 seconds, so the paper opened and auto-submitted
        # at once — students read that as "the questions can't load" and "the
        # timer is fast". Retire it so the student gets a clean sitting.
        existing.status = "abandoned"
        existing.sync_status = "abandoned"
        await _sync_log(db, exam, user.id, "attempt_expired", attempt_id=existing.id)
        await db.flush()
        existing = None
    if existing:
        # Resuming a live attempt is always allowed; the attempt's own
        # deadline is the authority (not the exam's scheduling window).
        attempt = existing
    else:
        if not _exam_window_open(exam, naive_utc_now()) and not is_retake:
            raise HTTPException(
                status_code=403,
                detail="This examination is closed — its window has ended. Ask your exam officer to reopen it.",
            )

        # OFFLINE exams must be downloaded first (§16).
        if exam.exam_mode == "OFFLINE":
            dl = (
                await db.execute(
                    select(SchoolExamDownload).where(
                        SchoolExamDownload.exam_id == exam.id, SchoolExamDownload.student_id == user.id
                    )
                )
            ).scalar_one_or_none()
            if not dl:
                raise HTTPException(status_code=400, detail="Download the examination first")

        past = (
            await db.execute(
                select(func.count(SchoolExamAttempt.id)).where(
                    SchoolExamAttempt.exam_id == exam.id,
                    SchoolExamAttempt.student_id == user.id,
                    # A sitting that expired unfinished never graded anything,
                    # so it must not eat the student's one attempt.
                    SchoolExamAttempt.status != "abandoned",
                )
            )
        ).scalar_one()
        # A granted retake (single-use flag, consumed right below) always
        # opens exactly one more sitting. It cannot rely on an attempt count
        # any more: a retake's attempt is now KEPT on record instead of being
        # deleted, so counting attempts would block the second retake.
        if int(past or 0) >= int(exam.max_attempts or 1) and not is_retake:
            raise HTTPException(status_code=403, detail="You have already taken this examination")
        # A granted retake buys exactly ONE more sit — consume it as soon as
        # the new attempt starts so the flag cannot be reused for free attempts.
        if is_retake:
            exam.retake_student_ids = [x for x in retake_ids if x != str(user.id)]
        started = naive_utc_now()
        # EVERY student gets the paper's full duration from their OWN start.
        # Cutting the clock at the exam window's end gave whoever started a
        # few minutes later a shorter paper, so two students writing the same
        # examination saw different times and one "ran out faster". The
        # window now decides only WHEN a paper may be started, not how long
        # the student gets once it has started.
        deadline = started + timedelta(minutes=int(exam.duration_minutes or 60))
        attempt = SchoolExamAttempt(
            school_id=exam.school_id,
            exam_id=exam.id,
            student_id=user.id,
            started_at=started,
            deadline_at=deadline,
        )
        db.add(attempt)
        await db.flush()
        # Mark THIS exam's credential (the slip's single access code is shared
        # by every subject's row, so "the" credential is not necessarily this
        # exam's row).
        exam_code = (
            await db.execute(
                select(SchoolExamAccessCode).where(
                    SchoolExamAccessCode.student_id == user.id,
                    SchoolExamAccessCode.exam_id == exam.id,
                )
            )
        ).scalar_one_or_none() or code
        if exam_code and not exam_code.is_used and exam_code.exam_id is not None:
            exam_code.is_used = True
            exam_code.used_at = started
        await _sync_log(db, exam, user.id, "attempt_started", attempt_id=attempt.id)

    qs = (
        await db.execute(
            select(SchoolExamQuestion).where(SchoolExamQuestion.exam_id == exam.id).order_by(SchoolExamQuestion.position)
        )
    ).scalars().all()
    by_id = {str(q.id): q for q in qs}
    # §18 — a student who already DOWNLOADED the package answers against that
    # fixed copy, so the attempt reuses the downloaded order; only
    # never-downloaded (online) attempts get a freshly randomized paper.
    dl_rec = (
        await db.execute(
            select(SchoolExamDownload).where(
                SchoolExamDownload.exam_id == exam.id, SchoolExamDownload.student_id == user.id
            )
        )
    ).scalar_one_or_none()
    # §10 — per-attempt mapping: reuse the DOWNLOADED mapping when one exists
    # (offline copy ≡ marking key); otherwise randomize fresh. A stored order
    # whose question ids were replaced is repaired instead of silently grading
    # a smaller paper (that bug produced blank papers and inflated marks).
    if not attempt.question_order and dl_rec and dl_rec.question_order:
        attempt.question_order = list(dl_rec.question_order)
        # Same untrusted-shape rule as _repair_paper_order: a download row with
        # a non-dict option order must not 500 this student's paper.
        attempt.option_order = (
            {str(k): v for k, v in dl_rec.option_order.items()}
            if isinstance(dl_rec.option_order, dict) else {}
        )
    if not attempt.question_order:
        attempt.question_order = _paper_order(exam, list(qs))
    attempt.question_order, attempt.option_order = _repair_paper_order(
        exam, list(qs), attempt.question_order, attempt.option_order
    )
    await db.flush()

    ordered = [by_id[i] for i in attempt.question_order if i in by_id]
    if not ordered:
        raise HTTPException(
            status_code=409,
            detail="This examination has no questions available yet — contact your school exam officer",
        )
    answers = {
        str(a.exam_question_id): {"answer": a.answer, "is_flagged": bool(a.is_flagged)}
        for a in (
            await db.execute(select(SchoolExamAnswer).where(SchoolExamAnswer.attempt_id == attempt.id))
        ).scalars().all()
    }
    remaining = max(0, int((attempt.deadline_at - naive_utc_now()).total_seconds())) if attempt.deadline_at else int(exam.duration_minutes or 60) * 60
    return {
        "attempt_id": str(attempt.id),
        "exam": {
            "id": str(exam.id),
            "title": exam.title,
            "subject": exam.subject,
            "exam_mode": exam.exam_mode,
            "total_mark": exam.total_mark,
            "duration_minutes": exam.duration_minutes,
            "questions_to_answer": exam.questions_to_answer or len(ordered),
            "allow_review": bool(exam.allow_review),
            "allow_previous": bool(exam.allow_previous),
            "allow_flagging": bool(exam.allow_flagging),
            "instructions": exam.instructions,
        },
        "seconds_remaining": remaining,
        "questions": [
            {
                "id": str(q.id),
                "question_text": q.question_text,
                "topic": q.topic,
                "question_type": q.question_type,
                "image_url": q.image_url,
                **_option_map_for(q, attempt.option_order),
                "saved_answer": answers.get(str(q.id), {}).get("answer"),
                "is_flagged": answers.get(str(q.id), {}).get("is_flagged", False),
            }
            for q in ordered
        ],
    }


class AnswerIn(BaseModel):
    attempt_id: str
    question_id: str
    answer: Optional[str] = None   # "A"…/"A,C" — label the student SAW
    is_flagged: Optional[bool] = None
    offline_sync: bool = False


@router.post("/student/answers")
async def save_answer(
    payload: AnswerIn,
    credentials: HTTPAuthorizationCredentials | None = Depends(_exam_credentials),
    db: AsyncSession = Depends(get_db),
):
    """§21 — auto-save every answer. Attempt ownership re-verified; deadline
    enforced server-side."""
    user, _code = await _exam_student(db, credentials)
    try:
        aid = UUID(payload.attempt_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Attempt not found")
    attempt = (await db.execute(select(SchoolExamAttempt).where(SchoolExamAttempt.id == aid))).scalar_one_or_none()
    if not attempt or str(attempt.student_id) != str(user.id):
        raise HTTPException(status_code=404, detail="Attempt not found")
    if attempt.status == "submitted":
        raise HTTPException(status_code=409, detail="This attempt was already submitted")
    exam = (await db.execute(select(SchoolExam).where(SchoolExam.id == attempt.exam_id))).scalar_one_or_none()
    if not exam:
        raise HTTPException(status_code=404, detail="Exam not found")
    if attempt.deadline_at and naive_utc_now() > attempt.deadline_at and not payload.offline_sync:
        raise HTTPException(status_code=409, detail="Time is up — submit your examination")

    qid = payload.question_id
    qrow = None
    if qid:
        try:
            quuid = UUID(qid)
        except ValueError:
            raise HTTPException(status_code=404, detail="Question not found in this exam")
        qrow = (
            await db.execute(
                select(SchoolExamQuestion).where(
                    SchoolExamQuestion.id == quuid, SchoolExamQuestion.exam_id == attempt.exam_id
                )
            )
        ).scalar_one_or_none()
    if not qrow:
        raise HTTPException(status_code=404, detail="Question not found in this exam")

    row = (
        await db.execute(
            select(SchoolExamAnswer).where(
                SchoolExamAnswer.attempt_id == attempt.id, SchoolExamAnswer.exam_question_id == qrow.id
            )
        )
    ).scalar_one_or_none()
    if not row:
        row = SchoolExamAnswer(
            school_id=attempt.school_id,
            attempt_id=attempt.id,
            exam_question_id=qrow.id,
            student_id=user.id,
        )
        db.add(row)
    if payload.answer is not None:
        row.answer = (payload.answer or "").strip().upper()[:50] or None
    if payload.is_flagged is not None:
        row.is_flagged = bool(payload.is_flagged)
    row.synced_offline = bool(payload.offline_sync)
    await db.flush()
    if payload.offline_sync:
        await _sync_log(db, exam, user.id, "answer_synced", attempt_id=attempt.id, channel="offline_sync")
    return {"ok": True}


class SubmitIn(BaseModel):
    attempt_id: str
    is_auto_submit: bool = False
    offline_sync: bool = False
    started_at: Optional[datetime] = None
    submitted_at: Optional[datetime] = None
    client: Optional[str] = None


@router.post("/student/exams/{exam_id}/submit")
async def submit_attempt(
    exam_id: str,
    payload: SubmitIn,
    credentials: HTTPAuthorizationCredentials | None = Depends(_exam_credentials),
    db: AsyncSession = Depends(get_db),
):
    """§22/§23 — final submission. Idempotent; marked server-side (§29);
    scores hidden until the school publishes them."""
    user, _code = await _exam_student(db, credentials)
    attempt = await _attempt_of(db, payload.attempt_id, str(user.id), exam_id)
    exam = await _get_school_exam(db, exam_id, user.school_id)

    if attempt.status == "submitted":
        # Duplicate/replayed submission — idempotent success (offline queues).
        await _sync_log(
            db, exam, user.id, "duplicate_ignored", attempt_id=attempt.id,
            channel="offline_sync" if payload.offline_sync else "online",
        )
        await db.flush()
        return {
            "ok": True,
            "already_submitted": True,
            "sync_status": "synced",
            "message": "Your examination was already submitted successfully.",
        }

    now = naive_utc_now()
    if attempt.deadline_at and now > attempt.deadline_at:
        payload.is_auto_submit = True  # server knows it was late → auto

    qs_all = (
        await db.execute(select(SchoolExamQuestion).where(SchoolExamQuestion.exam_id == exam.id))
    ).scalars().all()
    # Mark ONLY the paper this student actually received. Previously every
    # bank question was counted, so "display 20 of 40" scored students out of
    # 40 and any unseen question counted as wrong.
    by_id = {str(q.id): q for q in qs_all}
    if attempt.question_order:
        # The paper this attempt received may reference questions that were
        # re-uploaded since. Repair it against the current paper so marking
        # never falls back to a subset (inflated 48/49/50) or zero questions.
        order, opt_order = _repair_paper_order(
            exam, list(qs_all), attempt.question_order, attempt.option_order
        )
        attempt.question_order = order
        attempt.option_order = opt_order
        qs = [by_id[i] for i in order if i in by_id]
    else:
        qs = _exam_questions_available(exam, list(qs_all))
    ans_rows = (
        await db.execute(select(SchoolExamAnswer).where(SchoolExamAnswer.attempt_id == attempt.id))
    ).scalars().all()
    answers = {str(a.exam_question_id): (a.answer or "") for a in ans_rows}

    # §29 — AUTO MARKING: raw score → configured total mark.
    # A question whose answer key was never set cannot be marked, so it is left
    # out of the paper totals instead of failing the student for the school's
    # missing key.
    gradable = [q for q in qs if (q.correct_option or "").strip()] or list(qs)
    total_q = len(gradable)
    answered = 0
    correct = 0
    wrong = 0
    raw_score = 0.0
    raw_total = 0.0
    for q in gradable:
        raw_total += float(q.marks or 1)
        given = answers.get(str(q.id), "")
        if given:
            answered += 1
            mapped = _map_answer_back(q, given.split(",")[0], attempt.option_order) if "," not in given else None
            if "," in given:
                # multi-select: exact set match
                chosen = set(given.split(","))
                truth = set((q.correct_option or "").split(","))
                if chosen == truth and truth:
                    correct += 1
                    raw_score += float(q.marks or 1)
                else:
                    wrong += 1
            elif mapped and mapped == (q.correct_option or "").strip().upper():
                correct += 1
                raw_score += float(q.marks or 1)
            else:
                wrong += 1
        else:
            # Left blank: not answered AND not correct. Counting only wrong
            # answers made a 1-of-5 paper read "1 correct · 0 wrong".
            wrong += 1

    raw_total = raw_total or float(total_q or 1)
    pct_raw = (raw_score / raw_total) * 100 if raw_total else 0.0
    total_mark = int(exam.total_mark or 100)
    final_score = round(pct_raw / 100 * total_mark, 2)
    percentage = round(pct_raw, 2)
    grade = grade_from_percentage(percentage)

    attempt.status = "submitted"
    attempt.submitted_at = now
    attempt.is_auto_submitted = bool(payload.is_auto_submit)
    attempt.sync_status = "synced"

    res = (
        await db.execute(
            select(SchoolExamResult).where(
                SchoolExamResult.exam_id == exam.id,
                SchoolExamResult.student_id == user.id,
                SchoolExamResult.attempt_id == attempt.id,
            )
        )
    ).scalar_one_or_none()
    if not res:
        # Each sitting keeps its OWN result row: a retake must never overwrite
        # the score the student already earned — that mark is what the teacher
        # compares the new one against.
        prior = (
            await db.execute(
                select(func.count(SchoolExamResult.id)).where(
                    SchoolExamResult.exam_id == exam.id,
                    SchoolExamResult.student_id == user.id,
                )
            )
        ).scalar_one()
        res = SchoolExamResult(
            school_id=exam.school_id,
            exam_id=exam.id,
            student_id=user.id,
            attempt_id=attempt.id,
            is_retake=bool(prior),
            attempt_no=int(prior or 0) + 1,
        )
        db.add(res)
    res.attempt_id = attempt.id
    res.total_questions = total_q
    res.questions_answered = answered
    res.correct_count = correct
    res.wrong_count = wrong
    res.raw_score = raw_score
    res.raw_total = raw_total
    res.total_mark = total_mark
    res.final_score = final_score
    res.percentage = percentage
    res.grade = grade
    res.is_published = bool(exam.results_published)

    await _sync_log(
        db, exam, user.id, "submitted", attempt_id=attempt.id,
        channel="offline_sync" if payload.offline_sync else "online",
        detail={
            "client": payload.client,
            "is_auto_submit": payload.is_auto_submit,
            "answered": answered,
            "correct": correct,
            "device_submitted_at": payload.submitted_at.isoformat() if payload.submitted_at else None,
            "device_started_at": payload.started_at.isoformat() if payload.started_at else None,
        },
    )
    await db.flush()

    published = bool(exam.results_published)
    return {
        "ok": True,
        "already_submitted": False,
        "sync_status": "synced",
        "summary": {
            "total_questions": total_q,
            "answered": answered,
            "correct": correct,
            "wrong": wrong,
            "raw_score": raw_score,
            "total_mark": total_mark,
            "final_score": final_score if published else None,
            "percentage": percentage if published else None,
            "grade": grade if published else None,
        },
        "result_hidden": not published,
        "message": (
            "Exam submitted successfully. Your result will be available when your school publishes it."
            if not published
            else "Exam submitted successfully — see your result."
        ),
    }


class OfflineBatchIn(BaseModel):
    """§23 — encrypted-at-rest local queue flushed when internet returns."""
    attempt_id: Optional[str] = None
    exam_id: Optional[str] = None      # required when starting offline (start_offline)
    start_offline: bool = False        # no attempt exists yet — create one on sync
    answers: list[dict] = []   # [{question_id, answer, is_flagged}]
    submit: bool = False
    is_auto_submit: bool = False
    started_at: Optional[datetime] = None
    submitted_at: Optional[datetime] = None
    client: Optional[str] = None


@router.post("/student/sync")
async def offline_sync(
    payload: OfflineBatchIn,
    credentials: HTTPAuthorizationCredentials | None = Depends(_exam_credentials),
    db: AsyncSession = Depends(get_db),
):
    """Batch sync of offline answers, then optional submit. Each answer is
    validated against the server's own attempt/question mapping (§30).

    True-offline start: with start_offline=True and no attempt_id, the device
    took the exam entirely offline (downloaded package) — create the attempt
    NOW, reusing the downloaded question mapping so the marking key agrees.
    """
    user, code = await _exam_student(db, credentials)
    attempt = None
    if payload.attempt_id:
        try:
            aid = UUID(payload.attempt_id)
        except ValueError:
            raise HTTPException(status_code=404, detail="Attempt not found")
        attempt = (await db.execute(select(SchoolExamAttempt).where(SchoolExamAttempt.id == aid))).scalar_one_or_none()
        if not attempt or str(attempt.student_id) != str(user.id):
            raise HTTPException(status_code=404, detail="Attempt not found")

    if attempt is None:
        if not payload.start_offline:
            raise HTTPException(status_code=404, detail="Attempt not found")
        if not payload.exam_id:
            raise HTTPException(status_code=400, detail="exam_id is required to start offline")
        exam = await _get_school_exam(db, payload.exam_id, user.school_id)
        await _student_for_exam(db, exam, user.id)
        if not exam.is_published:
            raise HTTPException(status_code=403, detail="This examination is not available")
        # Reuse an in-progress attempt if the device already started server-side.
        attempt = (
            await db.execute(
                select(SchoolExamAttempt).where(
                    SchoolExamAttempt.exam_id == exam.id,
                    SchoolExamAttempt.student_id == user.id,
                    SchoolExamAttempt.status == "in_progress",
                )
            )
        ).scalar_one_or_none()
        if attempt is None:
            past = (
                await db.execute(
                    select(func.count(SchoolExamAttempt.id)).where(
                        SchoolExamAttempt.exam_id == exam.id,
                        SchoolExamAttempt.student_id == user.id,
                        SchoolExamAttempt.status != "abandoned",
                    )
                )
            ).scalar_one()
            allowed = int(exam.max_attempts or 1) + (1 if str(user.id) in {str(x) for x in (exam.retake_student_ids or [])} else 0)
            if int(past or 0) >= allowed:
                raise HTTPException(status_code=403, detail="You have already taken this examination")
            dl_rec = (
                await db.execute(
                    select(SchoolExamDownload).where(
                        SchoolExamDownload.exam_id == exam.id, SchoolExamDownload.student_id == user.id
                    )
                )
            ).scalar_one_or_none()
            if not dl_rec:
                # An offline attempt MUST be based on a downloaded package so
                # the device's paper and the server's marking key agree.
                raise HTTPException(status_code=400, detail="Download the examination first")
            retakes = [str(x) for x in (exam.retake_student_ids or [])]
            if str(user.id) in retakes:
                exam.retake_student_ids = [x for x in retakes if x != str(user.id)]
            qs_off = (
                await db.execute(
                    select(SchoolExamQuestion).where(SchoolExamQuestion.exam_id == exam.id).order_by(SchoolExamQuestion.position)
                )
            ).scalars().all()
            by_off = {str(q.id): q for q in qs_off}
            # Device clocks send tz-aware ISO strings; normalize to naive UTC
            # so deadline comparisons never mix naive and aware datetimes.
            now_off = naive_utc_now()
            started = to_naive_utc(payload.started_at) if payload.started_at else now_off
            dur_off = timedelta(minutes=int(exam.duration_minutes or 60))
            # A device clock is not evidence: a phone an hour fast or slow must
            # not change how much time the paper had, or two students on
            # different devices end up with different timers.
            if started > now_off or started < now_off - dur_off * 2:
                started = now_off
            # Full duration from the student's own start — same rule as online.
            deadline = started + dur_off
            attempt = SchoolExamAttempt(
                school_id=exam.school_id,
                exam_id=exam.id,
                student_id=user.id,
                started_at=started,
                deadline_at=deadline,
            )
            # Offline copy ≡ marking key: reuse the downloaded mapping, repaired
            # against the current paper (re-uploads replace question ids).
            order_off, opt_off = _repair_paper_order(
                exam, list(qs_off), dl_rec.question_order or _paper_order(exam, list(qs_off)),
                dl_rec.option_order,
            )
            attempt.question_order = order_off
            attempt.option_order = opt_off
            db.add(attempt)
            await db.flush()
            if code and not code.is_used:
                code.is_used = True
                code.used_at = started
            await _sync_log(db, exam, user.id, "attempt_started", attempt_id=attempt.id, channel="offline_sync")

    exam = (await db.execute(select(SchoolExam).where(SchoolExam.id == attempt.exam_id))).scalar_one_or_none()
    if not exam:
        raise HTTPException(status_code=404, detail="Exam not found")
    valid_qids = {
        str(q.id) for q in (
            await db.execute(select(SchoolExamQuestion).where(SchoolExamQuestion.exam_id == attempt.exam_id))
        ).scalars().all()
    }
    synced = 0
    if attempt.status != "submitted":
        for item in payload.answers or []:
            qid = str(item.get("question_id") or "")
            if qid not in valid_qids:
                continue  # forged/foreign question ids are dropped silently
            ans = (str(item.get("answer") or "") or None)
            row = (
                await db.execute(
                    select(SchoolExamAnswer).where(
                        SchoolExamAnswer.attempt_id == attempt.id,
                        SchoolExamAnswer.exam_question_id == UUID(qid),
                    )
                )
            ).scalar_one_or_none()
            if not row:
                row = SchoolExamAnswer(
                    school_id=attempt.school_id, attempt_id=attempt.id,
                    exam_question_id=UUID(qid), student_id=user.id,
                )
                db.add(row)
            if ans is not None:
                row.answer = ans.strip().upper()[:50] or None
            if item.get("is_flagged") is not None:
                row.is_flagged = bool(item.get("is_flagged"))
            row.synced_offline = True
            synced += 1
        await _sync_log(
            db, exam, user.id, "offline_batch", attempt_id=attempt.id, channel="offline_sync",
            detail={"synced": synced, "submit": bool(payload.submit)},
        )
        await db.flush()
    result = None
    if payload.submit:
        result = await submit_attempt(
            attempt.exam_id,
            SubmitIn(
                attempt_id=str(attempt.id),
                is_auto_submit=payload.is_auto_submit,
                offline_sync=True,
                started_at=to_naive_utc(payload.started_at) if payload.started_at else None,
                submitted_at=to_naive_utc(payload.submitted_at) if payload.submitted_at else None,
                client=payload.client,
            ),
            credentials,
            db,
        )
    return {"ok": True, "answers_synced": synced, "result": result}


@router.get("/student/results")
async def student_results(
    credentials: HTTPAuthorizationCredentials | None = Depends(_exam_credentials),
    db: AsyncSession = Depends(get_db),
):
    """§29 — student sees only PUBLISHED results."""
    user, _code = await _exam_student(db, credentials)
    rows = (
        await db.execute(
            select(SchoolExamResult, SchoolExam)
            .join(SchoolExam, SchoolExam.id == SchoolExamResult.exam_id)
            .where(
                SchoolExamResult.student_id == user.id,
                SchoolExamResult.is_published == True,  # noqa: E712
            )
            .order_by(SchoolExamResult.created_at.desc())
        )
    ).all()
    return {
        "results": [
            {
                "exam_id": str(exam.id),
                "exam_title": exam.title,
                "subject": exam.subject,
                "class_name": exam.class_name,
                "total_questions": r.total_questions,
                "questions_answered": r.questions_answered,
                "correct": r.correct_count,
                "wrong": r.wrong_count,
                "raw_score": r.raw_score,
                "total_mark": r.total_mark,
                "final_score": r.final_score,
                "percentage": r.percentage,
                "grade": r.grade,
                "is_retake": bool(getattr(r, "is_retake", False)),
                "attempt_no": int(getattr(r, "attempt_no", 1) or 1),
                "date": r.created_at.isoformat() if r.created_at else None,
            }
            for r, exam in rows
        ]
    }
