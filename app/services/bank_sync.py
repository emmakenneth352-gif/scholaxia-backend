"""Push a bank question's edits through to the papers that copied it.

An exam keeps its own copy of every question (``SchoolExamQuestion``) so a paper
cannot change under a student mid-exam. The cost was that correcting a question
in the bank never reached the exam: a teacher re-uploaded the Word file with the
maths intact (or typed ``x^{2}`` over a flat ``x2``) and students still saw the
old text, which read as "nothing changed". Copy the corrected question into
every paper that has no attempts; a paper someone has already sat is left
exactly as it was.
"""

from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.school_cbt import SchoolExamAttempt, SchoolExamQuestion

_SYNC_FIELDS = (
    "question_text",
    "option_a",
    "option_b",
    "option_c",
    "option_d",
    "correct_option",
    "question_type",
    "topic",
    "marks",
    "image_url",
)


async def sync_questions_to_papers(db: AsyncSession, questions) -> int:
    """Copy ``questions`` (bank rows) over their copies in unstarted papers.

    Returns how many exam-question copies were updated.
    """
    rows = [q for q in questions if q is not None and getattr(q, "id", None) is not None]
    if not rows:
        return 0
    bank_ids = [q.id for q in rows]

    exam_ids = (
        await db.execute(
            select(SchoolExamQuestion.exam_id)
            .where(SchoolExamQuestion.bank_question_id.in_(bank_ids))
            .distinct()
        )
    ).scalars().all()
    started: list = []
    if exam_ids:
        started = list(
            (
                await db.execute(
                    select(SchoolExamAttempt.exam_id)
                    .where(SchoolExamAttempt.exam_id.in_(exam_ids))
                    .distinct()
                )
            ).scalars().all()
        )

    pushed = 0
    for question in rows:
        stmt = update(SchoolExamQuestion).where(
            SchoolExamQuestion.bank_question_id == question.id
        )
        if started:
            stmt = stmt.where(SchoolExamQuestion.exam_id.notin_(started))
        result = await db.execute(
            stmt.values(**{field: getattr(question, field, None) for field in _SYNC_FIELDS})
        )
        pushed += int(result.rowcount or 0)
    await db.flush()
    return pushed
