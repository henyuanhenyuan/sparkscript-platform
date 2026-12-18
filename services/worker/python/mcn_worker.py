#!/usr/bin/env python3
"""P9 Python rewrite worker, orchestrated with LangGraph.

Claims one feedback batch at a time, rewrites only the feedback sentences with
the configured chat model (Ollama by default, or an OpenAI-compatible
endpoint), runs a review and a final audit, then saves. Every node is
checkpointed to PostgreSQL so a crash or model failure resumes from the last
completed step instead of regenerating.

Environment:
    WORKER_SITE            API origin, e.g. http://127.0.0.1:8000
    REWRITE_WORKER_TOKEN   service bearer token
    DATABASE_URL           PostgreSQL DSN for LangGraph checkpoints (required)
    MODEL_PROVIDER         ollama | openai-compatible, default ollama
    MODEL_BASE_URL         provider base URL, default OLLAMA_BASE_URL
    MODEL_API_KEY          optional bearer token for openai-compatible
    CHAT_MODEL             chat model name, default LOCAL_MODEL
    OLLAMA_BASE_URL        default http://127.0.0.1:11434
    LOCAL_MODEL            legacy chat model name
    WORKER_ONCE            "1" claims one job and exits
    WORKER_TIMEOUT         seconds per model call, default 600
    WORKER_AUDIT_ROUNDS    extra final-audit repair rounds, default 1 (max 2)
    WORKER_RUNS_DIR        receipts, default .worker-runs
"""

import hashlib
import json
import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypedDict
from urllib.parse import urlparse

import httpx
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

try:  # Postgres checkpoints are required; there is no silent SQLite fallback.
    import psycopg
    from langgraph.checkpoint.postgres import PostgresSaver
except ImportError:  # pragma: no cover - reported clearly when the worker starts
    psycopg = None
    PostgresSaver = None

API_PATH = "/api/automatic-rewrite"
SEGMENT_FIELDS = ("id", "label", "mode", "speech", "visual")
HERE = Path(__file__).resolve().parent

EDIT_INSTRUCTION = (
    "只返回有反馈行的 edits，每个 id 一行。其余行由程序原样保留。"
    "员工写好的成句逐字保留，只有意见才改写；只删口播则 speech 置空，保留可用的原画面，"
    "不读出“无”或“-”。反馈要求换一个场景/辅助卖点时，必须同步换本行画面，"
    "不退回已被员工否决的旧场景。遇到明确事实冲突请指出，保留员工要求的场景、力度和自然口语。"
    "context 是未涉及行，candidate 是本次改句，按 order 合并为当前有效全文，"
    "改过的 feedback.proposedText 是指定成句，必须逐字保留，不二创、不否决。"
    "按 referenceStructure 复刻参考视频的开头与段落顺序，只替换卖点；"
    "卖点最多 4 个，主卖点必须第一，辅助卖点可调序，卖点可融合，衔接要有过渡。"
    "不写详情页式罗列和生硬广告词，多写使用感受；照抄的好话术做同义替换。"
    "referenceStructure 为空时以 tasks/references 里的参考视频为准。避免无法支持的宣称。"
    "decision 只能是 revise 或 blocked；blocked 时在 changeSummary 说明缺什么事实。"
)

REVIEW_INSTRUCTION = (
    "本地初审：逐条核对反馈是否在候选稿中实际落实。每条反馈必须有一条检查记录。"
    "met 表示这条反馈已经在候选稿里真正改到；quote 必须逐字引用候选稿对应字段里的原文，"
    "不能引用员工建议或你的改写建议；字段为空时 field 用 speech 且 quote 留空。"
    "如果候选只复述上句而反馈要求进一步解释或展示，判 met=false 并在 issues 里说明还缺什么。"
    "不要按个人润色偏好退回员工明确认可的表达。"
)

AUDIT_INSTRUCTION = (
    "本地终审：初审通过后再做一次完整终审。逐条核对反馈是否在候选稿中落实，"
    "并结合审核依据检查事实、口播与画面配合、重复与遗漏。每条反馈必须有一条检查记录。"
    "met=false 时在 issues 里写明实际改法；quote 必须逐字引用候选稿对应字段，"
    "不能引用员工建议或你的改写建议；字段为空时 field 用 speech 且 quote 留空。"
    "只按实际送审稿判断，建议中的改法不算已改；事实缺口要指出，不按个人润色偏好退稿。"
)

PATCH_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "decision": {"type": "string", "enum": ["revise", "blocked"]},
        "changeSummary": {"type": "string"},
        "edits": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "id": {"type": "string"},
                    "speech": {"type": "string"},
                    "visual": {"type": "string"},
                },
                "required": ["id", "speech", "visual"],
            },
        },
    },
    "required": ["decision", "changeSummary", "edits"],
}

CHECK_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "verdict": {"type": "string", "enum": ["pass", "needs_changes"]},
        "summary": {"type": "string"},
        "issues": {"type": "array", "items": {"type": "string"}},
        "checks": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "feedbackId": {"type": "string"},
                    "segmentId": {"type": "string"},
                    "met": {"type": "boolean"},
                    "reason": {"type": "string"},
                    "quote": {"type": "string"},
                    "field": {"type": "string", "enum": ["speech", "visual"]},
                },
                "required": ["feedbackId", "segmentId", "met", "reason", "quote", "field"],
            },
        },
    },
    "required": ["verdict", "summary", "issues", "checks"],
}


class WorkerState(TypedDict, total=False):
    scriptId: str
    version: int
    feedbackIds: list[str]
    feedback: list[dict]
    originalSegments: list[dict]
    sentenceLocks: list[dict]
    material: dict
    rules: Any
    segments: list[dict]
    summary: str
    generatedFingerprint: str
    blocked: str
    review: dict
    reviewFingerprint: str
    reviewAttempts: int
    audit: dict
    auditFingerprint: str
    auditPrompt: str
    auditUsage: dict
    auditRounds: int
    receipt: dict


class WorkerError(Exception):
    def __init__(self, message: str, reason: str = "generation_failed") -> None:
        super().__init__(message)
        self.reason = reason


@dataclass
class Config:
    site: str
    token: str
    provider: str
    base_url: str
    api_key: str
    model: str
    once: bool
    timeout: int
    audit_rounds: int
    runs_dir: Path
    database_url: str


def log(event: str, **data: object) -> None:
    print(json.dumps({"at": datetime.now(timezone.utc).isoformat(), "event": event, **data}, ensure_ascii=False), flush=True)


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def compact(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def output_hash(script_id: str, version: int, feedback_ids: list[str], segments: list[dict]) -> str:
    payload = {
        "scriptId": script_id,
        "expectedVersion": version,
        "feedbackIds": sorted(feedback_ids),
        "segments": [{field: segment.get(field) for field in SEGMENT_FIELDS} for segment in segments],
    }
    return hashlib.sha256(compact(payload).encode("utf-8")).hexdigest()


def load_config() -> Config:
    site = os.environ.get("WORKER_SITE", "").strip()
    token = os.environ.get("REWRITE_WORKER_TOKEN", "").strip()
    if not site or not token:
        raise SystemExit("WORKER_SITE and REWRITE_WORKER_TOKEN are required")
    parsed = urlparse(site)
    if parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost")):
        raise SystemExit("Worker site must be HTTPS or localhost")
    provider = os.environ.get("MODEL_PROVIDER", "ollama").strip() or "ollama"
    if provider not in ("ollama", "openai-compatible"):
        provider = "ollama"
    default_base = (
        os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
        if provider == "ollama"
        else ""
    )
    base_url = (os.environ.get("MODEL_BASE_URL") or default_base).strip().rstrip("/")
    model = (os.environ.get("CHAT_MODEL") or os.environ.get("LOCAL_MODEL") or "").strip()
    return Config(
        site=site.rstrip("/"),
        token=token,
        provider=provider,
        base_url=base_url,
        api_key=os.environ.get("MODEL_API_KEY", "").strip(),
        model=model,
        once=os.environ.get("WORKER_ONCE", "") == "1",
        timeout=int(os.environ.get("WORKER_TIMEOUT", "600")),
        audit_rounds=max(0, min(2, int(os.environ.get("WORKER_AUDIT_ROUNDS", "1")))),
        runs_dir=Path(os.environ.get("WORKER_RUNS_DIR", ".worker-runs")),
        database_url=os.environ.get("DATABASE_URL", "").strip(),
    )


def _target_ids(feedback: list[dict]) -> set[str]:
    return {row["segmentId"] for row in feedback}


def _rejection_placeholder(feedback: dict) -> bool:
    return (
        feedback.get("proposedText") == ""
        and feedback.get("proposedVisual") == ""
        and str(feedback.get("reason", "")).startswith("团队不认可此稿，退回重写（未提供逐句原因）。")
    )


def _employee_copy(feedback: list[dict], original: list[dict]) -> dict[str, str]:
    copy: dict[str, str] = {}
    for row in feedback:
        if row.get("status") and row["status"] != "submitted":
            continue
        if _rejection_placeholder(row):
            continue
        current = next((seg for seg in original if seg["id"] == row.get("segmentId")), None)
        value = row.get("proposedText")
        if not isinstance(value, str) or value == (current or {}).get("speech", ""):
            reason = str(row.get("reason", ""))
            match = re.search(r"^(?:修改(?:后)?文案|替换文案|最终文案)[：:]([^\n]+)$", reason, re.M)
            if not match:
                match = re.search(r"^(?:请)?(?:把这句话|这句|整句)?(?:直接)?(?:改为|改成|替换为|用)[“「]([^”」]+)[”」][。！]?$", reason)
            value = match.group(1) if match else None
            if value is None:
                continue
        segment_id = row["segmentId"]
        if segment_id in copy and copy[segment_id] != value:
            raise WorkerError(f"同一句收到两份不同的员工成句：{segment_id}", "invalid_output")
        copy[segment_id] = value
    return copy


def _apply_employee_copy(segments: list[dict], copy: dict[str, str]) -> list[dict]:
    return [{**row, "speech": copy[row["id"]]} if row["id"] in copy else row for row in segments]


def _assert_scoped(original: list[dict], segments: list[dict], feedback: list[dict], locks: list[dict]) -> None:
    if [row["id"] for row in original] != [row["id"] for row in segments]:
        raise WorkerError("逐句编号已被增删或调序，已拒绝保存。", "invalid_output")
    targets = _target_ids(feedback)
    locked = {row.get("segmentId") for row in locks or []}
    for before, after in zip(original, segments):
        if before["id"] in locked and after != before:
            raise WorkerError(f"锁定句被改写：{before['id']}", "invalid_output")
        if before["id"] not in targets and after != before:
            raise WorkerError(f"未反馈的句子被改写：{before['id']}", "invalid_output")


def build_material(item: dict) -> dict:
    bundle = item["bundle"]
    script = bundle["script"]
    ids = set(item.get("feedbackIds") or [])
    feedback = [row for row in bundle.get("feedback") or [] if row.get("id") in ids]
    if not feedback:
        raise WorkerError("领取的反馈集合为空。", "invalid_output")
    targets = _target_ids(feedback)
    original = script["segments"]
    references = script.get("references") or []
    ref_urls = {ref.get("url") for ref in references}
    tasks_out = []
    selected = []
    for task in item.get("tasks") or []:
        approved = set(task.get("approvedBenchmarkIds") or [])
        decisions = {row.get("benchmarkId"): row for row in task.get("employeeBenchmarkDecisions") or []}
        benches = [bench for bench in task.get("benchmarks") or [] if bench.get("id") in approved and bench.get("url") in ref_urls]
        if not benches:
            continue
        tasks_out.append(
            {
                "facts": task.get("facts"),
                "writing": task.get("writing"),
                "benchmarks": [
                    {"title": bench.get("title"), "url": bench.get("url"), "reason": decisions.get(bench["id"], {}).get("reason") or bench.get("reason")}
                    for bench in benches
                ],
            }
        )
        selected.extend(
            {"name": bench.get("title"), "url": bench.get("url"), "scope": decisions.get(bench["id"], {}).get("reason") or bench.get("reason")}
            for bench in benches
        )
    if item.get("tasks") and not selected:
        raise WorkerError("当前脚本没有对应的员工已采用对标，先核对来源。", "facts_missing")

    rows = [
        {"id": row["id"], "order": order, "speech": row["speech"], "visual": row["visual"]}
        for order, row in enumerate(original)
        if row["id"] in targets
    ]
    feedback_out = []
    for row in feedback:
        current = next((seg for seg in original if seg["id"] == row.get("segmentId")), None)
        entry = {"feedbackId": row["id"], "segmentId": row.get("segmentId"), "reason": row.get("reason", "")}
        if _rejection_placeholder(row):
            entry["rewriteRequested"] = True
        elif row.get("proposedText") != (current or {}).get("speech"):
            entry["proposedText"] = row.get("proposedText")
        else:
            entry["proposedTextUnchanged"] = True
        if not _rejection_placeholder(row) and row.get("proposedVisual") != (current or {}).get("visual"):
            entry["proposedVisual"] = row.get("proposedVisual")
        feedback_out.append(entry)

    return {
        "product": script.get("product"),
        "creator": script.get("creator"),
        "title": script.get("title"),
        "facts": script.get("facts"),
        "references": selected or references,
        "context": [
            {"id": row["id"], "order": order, "speech": row["speech"], "visual": row["visual"]}
            for order, row in enumerate(original)
            if row["id"] not in targets
        ],
        "originalFieldPresence": [{"id": row["id"], "speech": bool(row["speech"]), "visual": bool(row["visual"])} for row in original if row["id"] in targets],
        "feedback": feedback_out,
        "candidate": rows,
        "tasks": tasks_out,
        "memories": item.get("memories") or [],
        "knowledgeReferences": item.get("knowledgeReferences") or [],
        "rules": item.get("rules") or [],
        "referenceStructure": item.get("referenceStructure") or [],
        "rejectionGuidance": item.get("rejectionGuidance") or [],
    }


def apply_patch(
    original: list[dict],
    locks: list[dict],
    feedback: list[dict],
    feedback_ids: list[str],
    patch: object,
    base: list[dict] | None = None,
    required: list[str] | None = None,
) -> tuple[list[dict] | None, str]:
    if not isinstance(patch, dict):
        raise WorkerError("未收到完整的逐句改稿结果", "invalid_output")
    decision = patch.get("decision")
    summary = patch.get("changeSummary")
    edits = patch.get("edits")
    if decision not in ("revise", "blocked") or not isinstance(summary, str) or not summary.strip():
        raise WorkerError("未收到完整的逐句改稿结果", "invalid_output")
    if decision == "blocked":
        return None, summary.strip()
    if not isinstance(edits, list) or not edits:
        raise WorkerError("未收到逐句编辑", "invalid_output")
    ids = set(feedback_ids)
    targets = _target_ids([row for row in feedback if row.get("id") in ids])
    by_id: dict[str, dict] = {}
    for edit in edits:
        if not isinstance(edit, dict) or edit.get("id") in by_id:
            raise WorkerError("改句编号重复或缺失", "invalid_output")
        if edit.get("id") not in targets:
            raise WorkerError("改句编号与反馈不一致", "invalid_output")
        if not isinstance(edit.get("speech"), str) or not isinstance(edit.get("visual"), str):
            raise WorkerError("改句缺文案或画面", "invalid_output")
        by_id[edit["id"]] = edit
    needed = set(required) if required is not None else targets
    if any(segment_id not in by_id for segment_id in needed):
        raise WorkerError("改句编号与反馈不一致", "invalid_output")

    base_segments = base if base is not None else original
    segments = [{**row, "speech": by_id[row["id"]]["speech"], "visual": by_id[row["id"]]["visual"]} if row["id"] in by_id else row for row in base_segments]
    selected = [row for row in feedback if row.get("id") in ids]
    copy = _employee_copy(selected, original)
    segments = _apply_employee_copy(segments, copy)
    _assert_scoped(original, segments, selected, locks)
    return segments, summary.strip()


class Worker:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.config.runs_dir.mkdir(parents=True, exist_ok=True)
        self.criteria = (HERE / "audit-criteria.txt").read_text(encoding="utf-8")
        self._check_model()
        if PostgresSaver is None or psycopg is None:
            raise SystemExit(
                "PostgresSaver is unavailable: install langgraph-checkpoint-postgres and psycopg. "
                "The worker no longer falls back to SQLite checkpoints."
            )
        self._connection = self._connect_database()
        self.checkpointer = PostgresSaver(self._connection)
        try:
            self.checkpointer.setup()
            with self._connection.cursor() as cursor:
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS audit_cache (
                        key text PRIMARY KEY,
                        value text NOT NULL,
                        created_at text NOT NULL
                    )
                    """
                )
        except Exception as error:  # noqa: BLE001 - checkpoint tables are mandatory
            raise SystemExit(f"Cannot initialise PostgreSQL checkpoint tables: {error}")
        self.graph = self._build_graph()

    def _connect_database(self):
        raw = (self.config.database_url or os.environ.get("DATABASE_URL") or "").strip()
        if not raw:
            raise SystemExit("DATABASE_URL is required for PostgresSaver checkpoints")
        sync_url = (
            raw.replace("postgresql+asyncpg://", "postgresql://")
            .replace("postgresql+psycopg://", "postgresql://")
            .replace("postgres://", "postgresql://")
        )
        try:
            return psycopg.connect(sync_url, autocommit=True, prepare_threshold=0)
        except Exception as error:  # noqa: BLE001 - fail with a clear startup message
            raise SystemExit(f"Cannot connect to the checkpoint database: {error}")

    def _client(self, timeout: float = 35) -> httpx.Client:
        return httpx.Client(base_url=self.config.site, timeout=timeout, trust_env=False)

    def _check_model(self) -> None:
        if not self.config.base_url or not self.config.model:
            log(
                "model_not_configured",
                detail="waiting for claim bundle or MODEL_BASE_URL/CHAT_MODEL environment",
            )

    def _apply_claim_config(self, item: dict) -> None:
        cfg = item.get("modelConfig") or {}
        provider = str(
            cfg.get("provider")
            or os.environ.get("MODEL_PROVIDER")
            or self.config.provider
            or "ollama"
        ).strip()
        if provider not in ("ollama", "openai-compatible"):
            provider = self.config.provider
        base_url = str(
            cfg.get("baseUrl")
            or os.environ.get("MODEL_BASE_URL")
            or self.config.base_url
            or ""
        ).strip().rstrip("/")
        same_endpoint = (provider, base_url) == (self.config.provider, self.config.base_url)
        if "apiKey" in cfg:
            api_key = str(cfg.get("apiKey") or "").strip()
        elif same_endpoint:
            api_key = str(os.environ.get("MODEL_API_KEY") or self.config.api_key or "").strip()
        else:
            api_key = ""
        model = str(
            cfg.get("chatModel") or item.get("model") or self.config.model or ""
        ).strip()
        if not model:
            raise WorkerError("没有配置对话模型", "generation_failed")
        if not base_url:
            raise WorkerError("没有配置模型服务地址", "generation_failed")
        changed = (provider, base_url, model) != (
            self.config.provider,
            self.config.base_url,
            self.config.model,
        )
        self.config.provider = provider
        self.config.base_url = base_url
        self.config.api_key = api_key
        self.config.model = model
        if changed:
            log("model_config_applied", provider=provider, baseUrl=base_url, model=model)

    def request(self, payload: dict, timeout: float = 40) -> dict:
        try:
            with self._client(timeout) as client:
                response = client.post(API_PATH, json=payload, headers={"Authorization": f"Bearer {self.config.token}"})
        except httpx.HTTPError as exc:
            raise WorkerError(f"连接工作台失败：{type(exc).__name__}", "generation_failed") from exc
        try:
            data = response.json() if response.content else {}
        except ValueError as exc:
            raise WorkerError(f"HTTP {response.status_code}: 非 JSON 响应", "generation_failed") from exc
        if not isinstance(data, dict):
            data = {}
        if response.status_code != 200:
            error = WorkerError(
                f"HTTP {response.status_code}: {data.get('error', '')}",
                "version_conflict" if response.status_code == 409 else "generation_failed",
            )
            error.status = response.status_code
            raise error
        return data

    def _api_root(self) -> str:
        base = self.config.base_url.rstrip("/")
        if self.config.provider == "ollama":
            return base.removesuffix("/v1")
        if re.search(r"/(?:v\d+(?:alpha\d*|beta\d*)?|openai)$", base, re.I):
            return base
        return f"{base}/v1"

    def _chat(self, prompt: str, schema: dict) -> tuple[object, dict]:
        if not self.config.model:
            raise WorkerError("没有配置对话模型", "generation_failed")
        if not self.config.base_url:
            raise WorkerError("没有配置模型服务地址", "generation_failed")
        content = ""
        last: dict = {}
        if self.config.provider == "ollama":
            body = {
                "model": self.config.model,
                "messages": [{"role": "user", "content": prompt}],
                "format": schema,
                "stream": True,
                "think": False,
                "keep_alive": "2m",
                "options": {"temperature": 0.3, "num_ctx": 32768, "num_predict": 6000},
            }
            try:
                with httpx.Client(timeout=self.config.timeout, trust_env=False) as client:
                    with client.stream("POST", f"{self._api_root()}/api/chat", json=body) as response:
                        if response.status_code != 200:
                            raise WorkerError("本地模型返回错误", "generation_failed")
                        for line in response.iter_lines():
                            if not line.strip():
                                continue
                            chunk = json.loads(line)
                            if chunk.get("error"):
                                raise WorkerError("本地模型返回错误", "generation_failed")
                            content += (chunk.get("message") or {}).get("content") or ""
                            if chunk.get("done"):
                                last = chunk
            except httpx.HTTPError:
                raise WorkerError("本地模型连接失败", "generation_failed")
        else:
            schema_note = (
                "请只输出严格符合以下 JSON Schema 的合法 JSON 对象，不要包含额外解释：\n"
                + json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
            )
            messages = [
                {"role": "system", "content": schema_note},
                {"role": "user", "content": prompt},
            ]
            body = {
                "model": self.config.model,
                "messages": messages,
                "temperature": 0.3,
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": "rewrite_output", "strict": True, "schema": schema},
                },
                "max_tokens": 6000,
            }
            headers = {"Content-Type": "application/json"}
            if self.config.api_key:
                headers["Authorization"] = f"Bearer {self.config.api_key}"
            try:
                with httpx.Client(timeout=self.config.timeout, trust_env=False) as client:
                    response = client.post(
                        f"{self._api_root()}/chat/completions", json=body, headers=headers
                    )
                    if response.status_code in (400, 422):
                        fallback_body = {**body, "response_format": {"type": "json_object"}}
                        response = client.post(
                            f"{self._api_root()}/chat/completions", json=fallback_body, headers=headers
                        )
                    if response.status_code != 200:
                        raise WorkerError("模型返回错误", "generation_failed")
                    data = response.json()
            except httpx.HTTPError:
                raise WorkerError("模型连接失败", "generation_failed")
            choices = data.get("choices") or []
            if choices:
                raw_content = (choices[0].get("message") or {}).get("content")
                if isinstance(raw_content, list):
                    content = "".join(str(p.get("text") or "") for p in raw_content if isinstance(p, dict))
                else:
                    content = str(raw_content or "")
                usage = data.get("usage") or {}
                last = {
                    "done": True,
                    "done_reason": "length" if choices[0].get("finish_reason") == "length" else "stop",
                    "prompt_eval_count": usage.get("prompt_tokens"),
                    "eval_count": usage.get("completion_tokens"),
                }
        if not last or last.get("done_reason") == "length" or not content.strip():
            raise WorkerError("模型输出不完整", "generation_failed")
        cleaned = re.sub(r"<think>[\s\S]*?</think>", "", content)
        if "</think>" in cleaned:
            cleaned = cleaned.rsplit("</think>", 1)[-1]
        cleaned = cleaned.strip()
        fenced = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned)
        if fenced:
            cleaned = fenced.group(1).strip()
        try:
            value = json.loads(cleaned)
        except json.JSONDecodeError:
            raise WorkerError("模型输出不是有效 JSON", "invalid_output")
        return value, last

    def generate(
        self,
        state: WorkerState,
        correction: dict | None = None,
        base: list[dict] | None = None,
        required: list[str] | None = None,
    ) -> tuple[list[dict] | None, str]:
        prompt = f"{self.criteria}\n{EDIT_INSTRUCTION}\n{json.dumps(state['material'], ensure_ascii=False)}"
        memories = state["material"].get("memories") or []
        if memories:
            prompt += "\n团队记忆（必须遵守；与本次反馈冲突时以反馈为准）：\n" + json.dumps(memories, ensure_ascii=False)
        negative = state["material"].get("negativeConstraints") or []
        if negative:
            prompt += "\n避免重复以下被人工否决的原因：\n" + json.dumps(negative, ensure_ascii=False)
        if correction:
            prompt += "\n核对并修正实际问题：\n" + json.dumps(correction, ensure_ascii=False)
        if required:
            prompt += "\n本轮只输出这些编号：" + "、".join(required)
        value, _ = self._chat(prompt, PATCH_SCHEMA)
        return apply_patch(
            state["originalSegments"],
            state.get("sentenceLocks") or [],
            state["feedback"],
            state["feedbackIds"],
            value,
            base,
            required,
        )

    @staticmethod
    def _review_rows(segments: list[dict], feedback: list[dict]) -> list[dict]:
        return [
            {
                "id": segment["id"],
                "speech": segment["speech"],
                "visual": segment["visual"],
                "feedback": [
                    {"feedbackId": row["id"], "reason": row.get("reason", ""), "proposedText": row.get("proposedText"), "proposedVisual": row.get("proposedVisual")}
                    for row in feedback
                    if row.get("segmentId") == segment["id"]
                ],
            }
            for segment in segments
            if any(row.get("segmentId") == segment["id"] for row in feedback)
        ]

    @staticmethod
    def _feedback_rows(feedback: list[dict]) -> list[dict]:
        return [{"feedbackId": row["id"], "segmentId": row.get("segmentId"), "reason": row.get("reason", "")} for row in feedback]

    def _checked_review(self, prompt: str, segments: list[dict], feedback: list[dict]) -> tuple[dict, str, dict]:
        current = prompt
        for attempt in range(2):
            value, last = self._chat(current, CHECK_SCHEMA)
            try:
                self._validate_review(value, segments, feedback)
                return value, current, last
            except WorkerError as error:
                if attempt or error.reason != "review_evidence_invalid":
                    raise
                current = prompt + (
                    "\n上一次检查的 quote 与候选稿不一致。请重新检查：quote 必须从 rows 对应字段逐字复制；"
                    "字段为空时 quote 留空；met=false 时不要编造引用，只说明还缺什么。"
                )
        raise WorkerError("审核结果格式不正确", "review_evidence_invalid")

    def review(self, segments: list[dict], feedback: list[dict], rules: object) -> tuple[dict, str]:
        prompt = (
            f"{REVIEW_INSTRUCTION}\n规则：{json.dumps(rules, ensure_ascii=False)}\n"
            + json.dumps({"feedback": self._feedback_rows(feedback), "rows": self._review_rows(segments, feedback)}, ensure_ascii=False)
        )
        value, used_prompt, _ = self._checked_review(prompt, segments, feedback)
        return value, used_prompt

    def _audit_prompt(self, material: dict, segments: list[dict], feedback: list[dict], rules: object) -> str:
        payload = {
            "feedback": self._feedback_rows(feedback),
            "rows": self._review_rows(segments, feedback),
            "facts": material.get("facts"),
            "references": material.get("references"),
            "context": material.get("context"),
            "tasks": material.get("tasks"),
            "memories": material.get("memories"),
            "negativeConstraints": material.get("negativeConstraints") or [],
        }
        return (
            f"{AUDIT_INSTRUCTION}\n{self.criteria}\n规则：{json.dumps(rules, ensure_ascii=False)}\n"
            + json.dumps(payload, ensure_ascii=False)
        )

    def _cache_key(self, state: WorkerState, prompt: str) -> str:
        payload = {
            "scriptId": state["scriptId"],
            "version": state["version"],
            "feedbackIds": sorted(state["feedbackIds"]),
            "segments": self._fingerprint(state.get("segments")),
            "prompt": prompt,
        }
        return hashlib.sha256(compact(payload).encode("utf-8")).hexdigest()

    def _cache_read(self, key: str) -> dict | None:
        try:
            with self._connection.cursor() as cursor:
                cursor.execute("SELECT value FROM audit_cache WHERE key = %s", (key,))
                row = cursor.fetchone()
        except Exception as error:  # noqa: BLE001 - missing cache is not fatal
            log("audit_cache_read_failed", detail=str(error)[:200])
            return None
        if not row:
            return None
        try:
            value = json.loads(row[0])
        except (TypeError, json.JSONDecodeError):
            return None
        return value if isinstance(value, dict) else None

    def _cache_write(self, key: str, value: dict) -> None:
        try:
            with self._connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO audit_cache (key, value, created_at)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, created_at = EXCLUDED.created_at
                    """,
                    (key, json.dumps(value, ensure_ascii=False), timestamp()),
                )
                cursor.execute(
                    """
                    DELETE FROM audit_cache
                    WHERE key NOT IN (
                        SELECT key FROM audit_cache ORDER BY created_at DESC LIMIT 500
                    )
                    """
                )
        except Exception as error:  # noqa: BLE001 - cache write failure must not fail the job
            log("audit_cache_write_failed", detail=str(error)[:200])

    def _audit_cached(self, state: WorkerState) -> tuple[dict, str, dict]:
        prompt = self._audit_prompt(state["material"], state["segments"], state["feedback"], state.get("rules"))
        key = self._cache_key(state, prompt)
        cached = self._cache_read(key)
        if cached and (cached.get("audit") or {}).get("verdict") == "pass":
            log("audit_cache_hit", scriptId=state["scriptId"], key=key[:12])
            return cached["audit"], prompt, cached.get("usage") or {}
        value, used_prompt, last = self._checked_review(prompt, state["segments"], state["feedback"])
        usage = {"inputTokens": last.get("prompt_eval_count"), "outputTokens": last.get("eval_count")}
        if value["verdict"] == "pass":
            self._cache_write(key, {"audit": value, "usage": usage, "savedAt": timestamp()})
        return value, used_prompt, usage

    @staticmethod
    def _validate_review(value: object, segments: list[dict], feedback: list[dict]) -> None:
        if not isinstance(value, dict):
            raise WorkerError("审核结果格式不正确", "review_evidence_invalid")
        checks = value.get("checks")
        verdict = value.get("verdict")
        if verdict not in ("pass", "needs_changes") or not isinstance(checks, list) or not isinstance(value.get("summary"), str):
            raise WorkerError("审核结果格式不正确", "review_evidence_invalid")
        by_feedback = {row["id"]: row for row in feedback}
        seen: set[tuple[str, str]] = set()
        for check in checks:
            if not isinstance(check, dict) or check.get("feedbackId") not in by_feedback:
                raise WorkerError("审核检查对应了未知反馈", "review_evidence_invalid")
            row = by_feedback[check["feedbackId"]]
            if check.get("segmentId") != row.get("segmentId") or check.get("field") not in ("speech", "visual"):
                raise WorkerError("审核证据对应错句", "review_evidence_invalid")
            key = (check["feedbackId"], check["field"])
            if key in seen:
                raise WorkerError("审核证据重复", "review_evidence_invalid")
            seen.add(key)
            quote = check.get("quote")
            target = next((segment for segment in segments if segment["id"] == check["segmentId"]), None)
            if not target or not isinstance(quote, str) or not isinstance(check.get("reason"), str):
                raise WorkerError("审核证据格式不正确", "review_evidence_invalid")
            if check.get("met") and quote and quote not in target[check["field"]]:
                raise WorkerError("审核引用不在候选稿中", "review_evidence_invalid")
            if check.get("met") and target[check["field"]] and not quote:
                raise WorkerError("审核通过但缺少原句引用", "review_evidence_invalid")
        missing = set(by_feedback) - {check["feedbackId"] for check in checks}
        if missing:
            raise WorkerError("缺少逐条反馈审核", "review_evidence_invalid")
        unresolved = [check for check in checks if not check.get("met")]
        if verdict == "pass" and unresolved:
            raise WorkerError("审核结论与检查记录矛盾", "review_evidence_invalid")
        if verdict == "needs_changes" and not unresolved:
            raise WorkerError("退稿没有对应的未通过反馈", "review_evidence_invalid")

    # --- LangGraph nodes -------------------------------------------------

    @staticmethod
    def _fingerprint(segments: list[dict] | None) -> str:
        rows = [{field: row.get(field) for field in ("id", "speech", "visual")} for row in segments or []]
        return hashlib.sha256(compact(rows).encode("utf-8")).hexdigest()

    def _progress(self, config: RunnableConfig, phase: str) -> None:
        values = config["configurable"]
        self.request({"action": "progress", "scriptId": values["scriptId"], "leaseToken": values["leaseToken"], "phase": phase})

    def _node_generate(self, state: WorkerState, config: RunnableConfig) -> dict:
        fingerprint = self._fingerprint(state.get("segments"))
        if state.get("segments") and state.get("generatedFingerprint") == fingerprint:
            log("skip_generate", scriptId=state["scriptId"])
            return {}
        self._progress(config, "local_generation")
        segments, summary = self.generate(state)
        if segments is None:
            return {"blocked": summary}
        return {"segments": segments, "summary": summary, "generatedFingerprint": self._fingerprint(segments)}

    @staticmethod
    def _route_generate(state: WorkerState) -> str:
        return "blocked" if state.get("blocked") else "review"

    def _node_review(self, state: WorkerState, config: RunnableConfig) -> dict:
        fingerprint = self._fingerprint(state.get("segments"))
        if (state.get("review") or {}).get("verdict") == "pass" and state.get("reviewFingerprint") == fingerprint:
            log("skip_review", scriptId=state["scriptId"])
            return {}
        self._progress(config, "local_review")
        review, _ = self.review(state["segments"], state["feedback"], state.get("rules"))
        if review["verdict"] == "pass":
            return {"review": review, "reviewFingerprint": fingerprint}
        attempts = int(state.get("reviewAttempts") or 0)
        if attempts >= 1:
            raise WorkerError("本地初审仍未通过：" + "；".join(review.get("issues") or []), "local_review_failed")
        return {"review": review, "reviewAttempts": attempts + 1}

    @staticmethod
    def _route_review(state: WorkerState) -> str:
        return "audit" if (state.get("review") or {}).get("verdict") == "pass" else "repair"

    def _node_repair(self, state: WorkerState, config: RunnableConfig) -> dict:
        self._progress(config, "local_revision")
        review = state.get("review") or {}
        unmet = [check for check in review.get("checks") or [] if not check.get("met")]
        required = sorted({check["segmentId"] for check in unmet})
        segments, summary = self.generate(state, correction={"issues": review.get("issues"), "requiredIds": required}, base=state["segments"], required=required)
        if segments is None:
            raise WorkerError("缺少改稿所需事实：" + summary, "facts_missing")
        return {"segments": segments, "summary": summary, "generatedFingerprint": self._fingerprint(segments)}

    def _node_audit(self, state: WorkerState, config: RunnableConfig) -> dict:
        fingerprint = self._fingerprint(state.get("segments"))
        if (state.get("audit") or {}).get("verdict") == "pass" and state.get("auditFingerprint") == fingerprint:
            log("skip_audit", scriptId=state["scriptId"])
            return {}
        self._progress(config, "local_audit")
        value, prompt, usage = self._audit_cached(state)
        if value["verdict"] == "pass":
            return {"audit": value, "auditFingerprint": fingerprint, "auditPrompt": prompt, "auditUsage": usage}
        rounds = int(state.get("auditRounds") or 0)
        if rounds >= self.config.audit_rounds:
            raise WorkerError("终审仍未通过：" + "；".join(value.get("issues") or []), "audit_failed")
        return {"audit": value, "auditFingerprint": fingerprint, "auditPrompt": prompt, "auditUsage": usage, "auditRounds": rounds + 1, "reviewAttempts": 0}

    @staticmethod
    def _route_audit(state: WorkerState) -> str:
        return "save" if (state.get("audit") or {}).get("verdict") == "pass" else "audit_repair"

    def _node_audit_repair(self, state: WorkerState, config: RunnableConfig) -> dict:
        self._progress(config, "local_revision")
        audit = state.get("audit") or {}
        unmet = [check for check in audit.get("checks") or [] if not check.get("met")]
        required = sorted({check["segmentId"] for check in unmet})
        segments, summary = self.generate(state, correction={"issues": audit.get("issues"), "requiredIds": required}, base=state["segments"], required=required)
        if segments is None:
            raise WorkerError("缺少改稿所需事实：" + summary, "facts_missing")
        return {"segments": segments, "summary": summary, "generatedFingerprint": self._fingerprint(segments)}

    def _node_save(self, state: WorkerState, config: RunnableConfig) -> dict:
        if state.get("receipt"):
            log("skip_save", scriptId=state["scriptId"])
            return {}
        self._progress(config, "saving")
        script_id = state["scriptId"]
        version = state["version"]
        audit = state.get("audit") or {}
        receipt = {
            "provider": "local",
            "model": self.config.model,
            "verdict": "pass",
            "summary": str(audit.get("summary") or "本地终审通过"),
            "reviewedAt": timestamp(),
            "calls": 1,
            "inputHash": hashlib.sha256(str(state.get("auditPrompt") or "").encode("utf-8")).hexdigest(),
            "outputHash": output_hash(script_id, version, state["feedbackIds"], state["segments"]),
            "usage": state.get("auditUsage") or None,
        }
        values = config["configurable"]
        result = self.request(
            {
                "action": "complete",
                "scriptId": script_id,
                "leaseToken": values["leaseToken"],
                "revision": {
                    "scriptId": script_id,
                    "expectedVersion": version,
                    "feedbackIds": state["feedbackIds"],
                    "segments": state["segments"],
                    "changeSummary": state["summary"],
                },
                "audit": receipt,
            },
            timeout=60,
        )
        saved = result.get("script") or {}
        stored = ((saved.get("aiCheck") or {}).get("audit") or {})
        if saved.get("version") != version + 1 or saved.get("id") != script_id or stored.get("outputHash") != receipt["outputHash"]:
            raise WorkerError("回读与送审内容不一致", "save_failed")
        receipt.update({"status": "resolved", "toVersion": saved.get("version"), "completedAt": timestamp()})
        return {"receipt": receipt}

    def _build_graph(self):
        builder = StateGraph(WorkerState)
        builder.add_node("generate", self._node_generate)
        builder.add_node("review", self._node_review)
        builder.add_node("repair", self._node_repair)
        builder.add_node("audit", self._node_audit)
        builder.add_node("audit_repair", self._node_audit_repair)
        builder.add_node("save", self._node_save)
        builder.add_edge(START, "generate")
        builder.add_conditional_edges("generate", self._route_generate, {"review": "review", "blocked": END})
        builder.add_conditional_edges("review", self._route_review, {"audit": "audit", "repair": "repair"})
        builder.add_edge("repair", "review")
        builder.add_conditional_edges("audit", self._route_audit, {"save": "save", "audit_repair": "audit_repair"})
        builder.add_edge("audit_repair", "review")
        builder.add_edge("save", END)
        return builder.compile(checkpointer=self.checkpointer)

    # --- job lifecycle ---------------------------------------------------

    @staticmethod
    def _thread_id(script_id: str, version: int, feedback_ids: list[str]) -> str:
        raw = f"{script_id}|{version}|{','.join(sorted(feedback_ids))}"
        return "wf_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]

    def process(self, item: dict) -> None:
        job = item["job"]
        script_id = job["scriptId"]
        lease = job["leaseToken"]
        script = item["bundle"]["script"]
        version = script["version"]
        feedback_ids = list(item.get("feedbackIds") or [])
        feedback = [row for row in item["bundle"].get("feedback") or [] if row.get("id") in set(feedback_ids)]
        safe_script_id = re.sub(r"[^a-zA-Z0-9._-]", "_", str(script_id))[:80] or "script"
        runs_root = self.config.runs_dir.resolve()
        run_dir = (runs_root / f"{int(time.time())}-{safe_script_id}").resolve()
        if not run_dir.is_relative_to(runs_root):
            raise WorkerError("脚本编号路径无效", "generation_failed")
        run_dir.mkdir(parents=True, exist_ok=True)
        stop = threading.Event()
        saved_model_cfg = (self.config.provider, self.config.base_url, self.config.api_key, self.config.model)

        def heartbeat() -> None:
            while not stop.wait(30):
                try:
                    self.request({"action": "heartbeat", "scriptId": script_id, "leaseToken": lease}, timeout=15)
                except Exception:
                    pass

        thread = threading.Thread(target=heartbeat, daemon=True)
        thread.start()
        config = {"configurable": {"thread_id": self._thread_id(script_id, version, feedback_ids), "scriptId": script_id, "leaseToken": lease}}
        thread_id = config["configurable"]["thread_id"]
        try:
            self._apply_claim_config(item)
            existing = self.graph.get_state(config)
            if existing.values:
                # Replay from START with the saved state; completed nodes skip by fingerprint.
                log("resuming", scriptId=script_id, next=list(existing.next))
                result = self.graph.invoke(dict(existing.values), config)
            else:
                material = build_material(item)
                material["negativeConstraints"] = item.get("negativeConstraints") or []
                result = self.graph.invoke(
                    {
                        "scriptId": script_id,
                        "version": version,
                        "feedbackIds": feedback_ids,
                        "feedback": feedback,
                        "originalSegments": script["segments"],
                        "sentenceLocks": script.get("sentenceLocks") or [],
                        "material": material,
                        "rules": item.get("rules"),
                    },
                    config,
                )
            if result.get("blocked"):
                self.request({"action": "fail", "scriptId": script_id, "leaseToken": lease, "reason": "facts_missing", "detail": result["blocked"], "expectedVersion": version, "feedbackIds": feedback_ids})
                (run_dir / "receipt.json").write_text(json.dumps({"status": "blocked", "reason": result["blocked"]}, ensure_ascii=False), encoding="utf-8")
                self._drop_thread(thread_id)
                return
            receipt = result.get("receipt")
            if not receipt:
                raise WorkerError("没有收到完成回执", "save_failed")
            (run_dir / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
            self._drop_thread(thread_id)
            log("completed", scriptId=script_id, version=receipt.get("toVersion"))
        except Exception as error:
            reason = getattr(error, "reason", "version_conflict" if getattr(error, "status", None) == 409 else "generation_failed")
            detail = str(error)[:2000]
            (run_dir / "failure.json").write_text(json.dumps({"reason": reason, "detail": detail}, ensure_ascii=False), encoding="utf-8")
            payload = {
                "action": "fail",
                "scriptId": script_id,
                "leaseToken": lease,
                "reason": reason,
                "detail": detail,
                "expectedVersion": version,
                "feedbackIds": feedback_ids,
            }
            try:
                state = self.graph.get_state(config)
                if state.values.get("segments"):
                    payload["candidate"] = state.values["segments"]
            except Exception:
                pass
            try:
                self.request(payload)
            except Exception:
                pass
            log("failed", scriptId=script_id, reason=reason)
        finally:
            stop.set()
            self.config.provider, self.config.base_url, self.config.api_key, self.config.model = saved_model_cfg

    def _drop_thread(self, thread_id: str) -> None:
        try:
            self.checkpointer.delete_thread(thread_id)
        except Exception:
            pass

    def run(self) -> None:
        log("worker_online", site=self.config.site, model=self.config.model)
        errors = 0
        while True:
            try:
                item = self.request({"action": "claim", "waitSeconds": 20}, timeout=35)
                errors = 0
                if item.get("job"):
                    self.process(item)
                if self.config.once:
                    return
            except WorkerError as error:
                errors += 1
                if errors == 1 or errors % 10 == 0:
                    log("connection_unavailable", status=getattr(error, "status", None), detail=str(error)[:200])
                if self.config.once:
                    raise
                time.sleep(min(30, 2 ** min(errors, 5)))


def main() -> int:
    worker = Worker(load_config())
    worker.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
