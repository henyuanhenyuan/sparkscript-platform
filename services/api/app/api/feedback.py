from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, StringConstraints, ValidationError

from app.core import auth
from app.core.auth import CurrentUser
from app.core.errors import ApiError
from app.core.feedback_repo import create_feedback, create_feedbacks_batch, update_feedback
from app.core.request import check_origin, read_json

router = APIRouter(tags=["feedback"])
require_submit = auth.require_permission("feedback.submit")
require_edit = auth.require_permission("feedback.edit_own")

Identifier = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_\-/]+$"),
]
Tag = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class FeedbackFields(BaseModel):
    proposedText: str = Field(max_length=12000)
    proposedVisual: str = Field(max_length=6000)
    reason: Reason
    tags: list[Tag] = Field(min_length=1, max_length=12)
    referenceUrl: HttpUrl


class FeedbackIn(FeedbackFields):
    model_config = ConfigDict(extra="forbid")
    scriptId: Identifier
    segmentId: Identifier
    baseVersion: int = Field(gt=0)


class FeedbackPatch(FeedbackFields):
    model_config = ConfigDict(extra="forbid")
    expectedRevision: int = Field(gt=0)


class FeedbackBatchItem(FeedbackFields):
    model_config = ConfigDict(extra="forbid")
    segmentId: Identifier


class FeedbackBatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scriptId: Identifier
    items: list[FeedbackBatchItem] = Field(min_length=1, max_length=50)


def _invalid() -> ApiError:
    return ApiError(400, "请求内容格式不正确。")


@router.post("/feedback", status_code=201)
async def submit_feedback(request: Request, user: CurrentUser = Depends(require_submit)) -> dict:
    check_origin(request)
    try:
        body = FeedbackIn.model_validate(await read_json(request, 30000))
    except ValidationError:
        raise _invalid()
    feedback = await create_feedback(
        user,
        body.scriptId,
        body.segmentId,
        body.baseVersion,
        body.proposedText,
        body.proposedVisual,
        body.reason,
        body.tags,
        str(body.referenceUrl),
    )
    return {"feedback": feedback}


@router.post("/feedback/batch", status_code=201)
async def submit_feedback_batch(request: Request, user: CurrentUser = Depends(require_submit)) -> dict:
    check_origin(request)
    try:
        body = FeedbackBatchIn.model_validate(await read_json(request, 200_000))
    except ValidationError:
        raise _invalid()
    return await create_feedbacks_batch(
        user, body.scriptId, [item.model_dump(mode="json") for item in body.items]
    )


@router.patch("/feedback/{feedback_id}")
async def edit_feedback(
    feedback_id: str, request: Request, user: CurrentUser = Depends(require_edit)
) -> dict:
    check_origin(request)
    try:
        body = FeedbackPatch.model_validate(await read_json(request, 30000))
    except ValidationError:
        raise _invalid()
    feedback = await update_feedback(
        user,
        feedback_id,
        body.expectedRevision,
        body.proposedText,
        body.proposedVisual,
        body.reason,
        body.tags,
        str(body.referenceUrl),
    )
    return {"feedback": feedback}
