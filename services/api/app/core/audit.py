import hashlib
import json
import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.config import settings
from app.core.errors import ApiError

SEGMENT_FIELDS = ("id", "label", "mode", "speech", "visual")
HEX64 = re.compile(r"^[a-f0-9]{64}$")


class AuditReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: Literal["codex", "local"]
    model: str = Field(min_length=1, max_length=100)
    verdict: Literal["pass"]
    summary: str = Field(min_length=1, max_length=6000)
    reviewedAt: str = Field(min_length=1, max_length=64)
    calls: int = Field(ge=1, le=10)
    inputHash: str
    outputHash: str
    usage: Any = None


def validate_receipt(value: object) -> dict:
    try:
        receipt = AuditReceipt.model_validate(value)
    except ValidationError:
        raise ApiError(400, "审核记录格式不正确。")
    if not HEX64.match(receipt.inputHash) or not HEX64.match(receipt.outputHash):
        raise ApiError(400, "审核记录格式不正确。")
    if receipt.provider == "local" and not settings.local_audit_enabled:
        raise ApiError(400, "本地审核未启用。")
    try:
        datetime.fromisoformat(receipt.reviewedAt.replace("Z", "+00:00"))
    except ValueError:
        raise ApiError(400, "审核记录格式不正确。")
    return receipt.model_dump()


def output_hash(script_id: str, expected_version: int, feedback_ids: list[str], segments: list[dict]) -> str:
    payload = {
        "scriptId": script_id,
        "expectedVersion": expected_version,
        "feedbackIds": sorted(feedback_ids),
        "segments": [
            {field: segment.get(field) for field in SEGMENT_FIELDS}
            for segment in segments
        ],
    }
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
