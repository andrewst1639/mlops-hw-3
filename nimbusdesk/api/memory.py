from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from nimbusdesk.api.auth import Principal, get_principal
from nimbusdesk.storage import memory


router = APIRouter(prefix="/memory")

CurrentUser = Annotated[
    Principal,
    Depends(get_principal),
]


class MemoryCreateRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )

    text: str = Field(
        min_length=1,
        max_length=1000,
    )

    ttl_days: int | None = Field(
        default=None,
        ge=1,
        le=365,
        strict=True,
    )


class MemoryUpdateRequest(MemoryCreateRequest):

    expected_version: int = Field(
        ge=1,
        strict=True,
    )


class MemorySearchRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )

    query: str = Field(
        min_length=1,
        max_length=1200,
    )

    top_k: int = Field(default=3, ge=1, le=10)

    min_similarity: float = Field(
        default=0.75,
        ge=0,
        le=1,
    )


def memory_http_error(exc: Exception) -> HTTPException:

    error = str(exc)

    status_code = {
        "memory_unavailable": 404,
        "memory_version_conflict": 409,
    }.get(error, 400)

    return HTTPException(
        status_code=status_code,
        detail=error,
    )


@router.post("", status_code=201)
def create(body: MemoryCreateRequest, user: CurrentUser):

    try:
        return memory.create_memory(
            user=user,
            text=body.text,
            ttl_days=body.ttl_days,
        )
    except memory.MemoryStoreError as exc:
        raise memory_http_error(exc) from exc


@router.get("")
def list_items(user: CurrentUser):

    return {
        "items": memory.list_memories(user),
    }


@router.post("/search")
def search(body: MemorySearchRequest, user: CurrentUser):

    try:
        return {
            "items": memory.search_memory(
                user=user,
                query=body.query,
                top_k=body.top_k,
                min_similarity=body.min_similarity,
            ),
        }
    except memory.MemoryStoreError as exc:
        raise memory_http_error(exc) from exc


@router.put("/{memory_id}")
def update(
    memory_id: UUID,
    body: MemoryUpdateRequest,
    user: CurrentUser,
):
    try:
        return memory.update_memory(
            user=user,
            memory_id=str(memory_id),
            text=body.text,
            expected_version=body.expected_version,
            ttl_days=body.ttl_days,
        )
    except memory.MemoryStoreError as exc:
        raise memory_http_error(exc) from exc


@router.delete("/{memory_id}")
def delete(memory_id: UUID, user: CurrentUser):

    deleted = memory.delete_memory(
        user=user,
        memory_id=str(memory_id),
    )

    if not deleted:
        raise HTTPException(
            status_code=404,
            detail="memory_unavailable",
        )

    return {"status": "deleted"}