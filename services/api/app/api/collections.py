from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core import auth
from app.core.auth import CurrentUser
from app.core.collections import create_collection, list_collections, update_collection
from app.core.errors import ApiError
from app.core.request import check_origin, read_json
from app.core.scripts.repo import validate_id

router = APIRouter(tags=["collections"])
require_read = auth.require_permission("collection.read")
require_write = auth.require_permission("collection.write")

Kind = Literal["video", "phrase"]


class CollectionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Kind
    title: str = Field(min_length=1, max_length=160)
    sourceUrl: str = Field(default="", max_length=2000)
    publishedOn: str = Field(default="", max_length=10)
    category: str = Field(default="", max_length=80)
    sellingPoints: list[str] = Field(default_factory=list, max_length=10)
    transcript: str = Field(default="", max_length=20000)
    notes: str = Field(default="", max_length=4000)
    structure: list[dict[str, Any]] = Field(default_factory=list, max_length=30)
    shoppingCart: bool = False
    creator: str = Field(default="", max_length=80)
    followers: int | None = Field(default=None, ge=0)
    openingBorrowable: bool = False
    productBorrowable: bool = False
    goldenQuote: str = Field(default="", max_length=4000)
    applicableCategories: list[str] = Field(default_factory=list, max_length=10)


class CollectionPatch(CollectionIn):
    kind: Kind | None = None
    title: str | None = Field(default=None, min_length=1, max_length=160)
    expectedRevision: int = Field(gt=0)
    status: Literal["active", "archived"] | None = None


@router.get("/collections")
async def collections_list(request: Request, _: CurrentUser = Depends(require_read)) -> dict:
    return await list_collections(
        kind=(request.query_params.get("kind") or "").strip() or None,
        status=(request.query_params.get("status") or "active").strip(),
        query=request.query_params.get("q") or "",
        category=request.query_params.get("category") or "",
    )


@router.post("/collections", status_code=201)
async def collections_create(request: Request, user: CurrentUser = Depends(require_write)) -> dict:
    check_origin(request)
    try:
        body = CollectionIn.model_validate(await read_json(request, 60_000))
    except ValidationError:
        raise ApiError(400, "收集库内容格式不正确。")
    data = body.model_dump()
    kind = data.pop("kind")
    return await create_collection(user, kind, data)


@router.patch("/collections/{collection_id}")
async def collections_update(
    collection_id: str, request: Request, user: CurrentUser = Depends(require_write)
) -> dict:
    check_origin(request)
    validate_id(collection_id)
    try:
        body = CollectionPatch.model_validate(await read_json(request, 60_000))
    except ValidationError:
        raise ApiError(400, "收集库内容格式不正确。")
    data = body.model_dump(exclude_unset=True)
    expected = data.pop("expectedRevision")
    data.pop("kind", None)
    return await update_collection(user, collection_id, data, expected)