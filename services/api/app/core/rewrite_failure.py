FAILURE_REASONS = [
    "generation_failed",
    "invalid_output",
    "version_conflict",
    "facts_missing",
    "local_review_failed",
    "local_review_unavailable",
    "review_evidence_invalid",
    "audit_failed",
    "save_failed",
]

FAILURE_MESSAGES = {
    "generation_failed": "本地生成未完成，反馈已保留。",
    "invalid_output": "本地生成格式不完整，反馈已保留。",
    "version_conflict": "稿件已更新，正在按新版本接续。",
    "facts_missing": "缺少必要商品依据，反馈已保留；补充依据后继续。",
    "local_review_unavailable": "本地初审调用未完成，候选稿已保留；尚未进行终审。",
    "local_review_failed": "本地初审仍有未落实意见，候选稿已保留；尚未进行终审。",
    "review_evidence_invalid": "本地审核引用与候选稿不一致，已停止返修并保留候选稿；尚未进行终审。",
    "audit_failed": "终审未通过或未完成，候选稿和反馈已保留；不会自动重复调用。",
    "save_failed": "审核已通过，但保存核对未完成；继续时复用审核结果，不重新生成或审核。",
}

MANUALLY_RETRYABLE = {
    "generation_failed",
    "invalid_output",
    "local_review_unavailable",
    "review_evidence_invalid",
    "save_failed",
}

STOPS_IMMEDIATELY = {
    "facts_missing",
    "local_review_failed",
    "local_review_unavailable",
    "review_evidence_invalid",
    "audit_failed",
    "save_failed",
}
