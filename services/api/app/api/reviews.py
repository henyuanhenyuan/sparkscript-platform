from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from app.core import auth
from app.core.auth import CurrentUser
from app.core.errors import ApiError
from app.core.feedback_repo import submit_review
from app.core.request import check_origin, read_json

router = APIRouter(tags=["reviews"])
require_submit = auth.require_permission("review.submit")

Identifier = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_\-/]+$"),
]


class ReviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scriptId: Identifier
    feedbackIds: list[Identifier] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def unique_ids(self):
        if len(set(self.feedbackIds)) != len(self.feedbackIds):
            raise ValueError("反馈编号不能重复")
        return self


@router.post("/reviews", status_code=201)
async def create_review(
    request: Request, response: Response, user: CurrentUser = Depends(require_submit)
) -> dict:
    check_origin(request)
    try:
        body = ReviewIn.model_validate(await read_json(request, 20000))
    except ValidationError:
        raise ApiError(400, "请求内容格式不正确。")
    review, created = await submit_review(user, body.scriptId, body.feedbackIds)
    if not created:
        response.status_code = 200
    return {"review": review, "created": created}
