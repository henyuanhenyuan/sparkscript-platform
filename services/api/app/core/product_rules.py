import re
from datetime import date, datetime, timedelta, timezone
from urllib.parse import unquote, urlparse

DAY = 86_400_000
VIDEO_PATH = re.compile(r"^/video/(\d+)$")
FOLLOWERS_MAX = 100_000
REQUIRED_CANDIDATES = 10
CONTENT_TYPE_UGC = "ugc"
KEYWORD_CATEGORIES = ("痛点", "功效", "成分", "场景", "人群", "价格", "感受", "信任", "品类", "其他")


def _require(condition, message: str) -> None:
    if not condition:
        raise ValueError(message)


def parse_day(value: str) -> date:
    _require(isinstance(value, str) and re.match(r"^\d{4}-\d{2}-\d{2}$", value), "日期无效")
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        raise ValueError("日期无效")


def beijing_date(now_ms: int | None = None) -> str:
    moment = datetime.fromtimestamp((now_ms or int(datetime.now().timestamp() * 1000)) / 1000, timezone.utc)
    return (moment + timedelta(hours=8)).date().isoformat()


def month_before(day: str) -> str:
    current = parse_day(day)
    year, month = current.year, current.month - 1
    if month == 0:
        year, month = year - 1, 12
    while True:
        try:
            return date(year, month, current.day).isoformat()
        except ValueError:
            current = date(current.year, current.month, current.day - 1)


def video_id(url: str) -> str:
    return urlparse(url).path.rstrip("/").split("/")[-1]


def _douyin_video(url: str, expected_id: str | None = None) -> tuple[str, str]:
    parsed = urlparse(url)
    match = VIDEO_PATH.match(parsed.path)
    _require(parsed.scheme in ("http", "https") and parsed.hostname is not None, "证据只允许 http(s) 链接")
    _require(parsed.hostname == "www.douyin.com" and match is not None, "视频须保存抖音完整 video 链接，不能用分享页或榜单页代替")
    identifier = match.group(1)
    if expected_id is not None:
        _require(identifier == expected_id, "视频链接与视频编号不一致")
    return parsed.hostname, identifier


def _validate_keywords(value: object, analyzed: list[dict]) -> None:
    _require(isinstance(value, list) and 8 <= len(value) <= 30, "高频词须按频次整理 8—30 条")
    transcripts = {item.get("videoId"): item.get("transcript") or "" for item in analyzed}
    seen: set[str] = set()
    previous = None
    for index, item in enumerate(value):
        _require(isinstance(item, dict), "高频词格式不正确")
        _require(item.get("rank") == index + 1, "高频词须按频次从高到低排序，rank 连续")
        term = str(item.get("term") or "").strip()
        _require(1 <= len(term) <= 30, "高频词长度无效")
        _require(term not in seen, "高频词不能重复")
        seen.add(term)
        count = item.get("count")
        _require(isinstance(count, int) and not isinstance(count, bool) and count >= 1, "高频词频次须为正整数")
        _require(previous is None or count <= previous, "高频词须按频次从高到低排序")
        previous = count
        _require(item.get("category") in KEYWORD_CATEGORIES, "高频词需要归入可识别分类")
        videos = item.get("videos") or []
        _require(bool(videos) and all(video in transcripts for video in videos), "高频词须标注来自哪些已分析视频")
        _require(
            any(term in (transcripts.get(video) or "") for video in videos),
            "高频词须逐字出现在所列视频转写中",
        )
        quotes = item.get("quotes") or []
        _require(isinstance(quotes, list) and bool(quotes), "高频词须附原始话术")
        for quote in quotes:
            _require(isinstance(quote, dict), "高频词原始话术格式不正确")
            quote_video = quote.get("videoId")
            quote_text = str(quote.get("text") or "").strip()
            _require(quote_video in videos, "高频词原始话术须来自所列视频")
            _require(
                bool(quote_text) and quote_text in (transcripts.get(quote_video) or ""),
                "高频词原始话术须逐字出现在视频转写中",
            )


def validate_selling_search_basis(value: dict, product_url: str, now_ms: int | None = None) -> dict:
    _require(isinstance(value, dict), "卖点依据格式不正确")
    _require(value.get("productUrl") == product_url, "卖点搜索依据不属于当前商品")
    observed = parse_day(value.get("observedOn", ""))
    _require(observed.isoformat() <= beijing_date(now_ms), "卖点观察日期无效")
    if (value.get("source") or "") == "selling_points":
        points = value.get("points") or []
        _require(isinstance(points, list) and 3 <= len(points) <= 4, "需要1主卖点及2—3辅助卖点")
        _require(sum(1 for point in points if point.get("kind") == "main") == 1, "需要1主卖点及2—3辅助卖点")
        _require(points[0].get("kind") == "main", "主卖点必须排在第一条")
        _require(sum(1 for point in points if point.get("kind") == "support") >= 2, "需要2—3辅助卖点")
        _require(len({point.get("id") for point in points}) == len(points), "卖点编号不能重复")
        _require(bool(str(value.get("category") or "").strip()), "卖点依据缺少搜索品类")
        return value
    top10 = value.get("top10") or []
    _require(len(top10) == 10, "保留原Top10排名的10条记录")
    for index, item in enumerate(top10):
        _require(item.get("rank") == index + 1, "保留原Top10排名；串品须明确排除，不能删行或凑数")
        _douyin_video(item.get("url", ""), item.get("videoId", ""))
        _require(bool(item.get("matched")) or bool((item.get("exclusionReason") or "").strip()), "串品须明确排除")
    _require(len({item.get("videoId") for item in top10}) == 10, "Top10视频不能重复凑数")
    analyzed = value.get("analyzed") or []
    _require(3 <= len(analyzed) <= 4, "只能选Top10中核实同品的3—4条")
    _require(len({item.get("videoId") for item in analyzed}) == len(analyzed), "分析视频不能重复")
    _require(
        all(any(source.get("videoId") == item.get("videoId") and source.get("matched") for source in top10) for item in analyzed),
        "只能选Top10中核实同品的3—4条",
    )
    points = value.get("points") or []
    _require(3 <= len(points) <= 4, "需要1主卖点及2—3辅助卖点")
    _require(sum(1 for point in points if point.get("kind") == "main") == 1, "需要1主卖点及2—3辅助卖点")
    _require(points[0].get("kind") == "main", "主卖点必须排在第一条，副卖点可以调整顺序")
    _require(sum(1 for point in points if point.get("kind") == "support") >= 2, "需要2—3辅助卖点")
    _require(len({point.get("id") for point in points}) == len(points), "卖点编号不能重复")
    used: set[str] = set()
    for point in points:
        quotes = point.get("quotes") or []
        for quote in quotes:
            source = next((item for item in analyzed if item.get("videoId") == quote.get("videoId")), None)
            _require(
                source is not None and quote.get("text", "") in source.get("transcript", ""),
                "原话必须逐字来自所选平台转写",
            )
            used.add(quote.get("videoId"))
        if point.get("kind") == "main":
            _require(len({quote.get("videoId") for quote in quotes}) >= 2, "主卖点至少两条来源支撑")
    _require(all(item.get("videoId") in used for item in analyzed), "每条分析来源都须参与提炼")
    _validate_keywords(value.get("keywords"), analyzed)
    return value


def validate_buyin(value: dict, product_url: str, now_ms: int | None = None) -> dict:
    _require(isinstance(value, dict), "百应材料格式不正确")
    _require(value.get("productUrl") == product_url, "百应材料不属于当前任务商品链接，不能跨商品复用。")
    window = value.get("window") or {}
    observed = parse_day(value.get("observedOn", ""))
    window_from = parse_day(window.get("from", ""))
    window_to = parse_day(window.get("to", ""))
    _require(
        window_to <= observed
        and (observed - window_to).days <= 1
        and observed.isoformat() <= beijing_date(now_ms),
        "近30天榜单统计截止日应为观察当天或前一天，且不能是未来日期。",
    )
    _require((window_to - window_from).days == 29, "必须使用含首尾的近30天结算统计窗口。")
    _require(window.get("metric") == "settlement_amount", "百应榜单须按近30天结算金额降序，不能改用销量或其他指标。")
    top10 = value.get("top10") or []
    _require(len(top10) == 10, "Top10必须按原始结算排名记录")
    for index, item in enumerate(top10):
        _require(item.get("rank") == index + 1, "Top10必须按原始结算排名记录")
        _require(
            item.get("productId") == value.get("productId") or bool((item.get("exclusionReason") or "").strip()),
            "不同商品须标明排除原因，不能冒充本商品。",
        )
        _douyin_video(item.get("url", ""), item.get("videoId", ""))
    _require(len({item.get("videoId") for item in top10}) == 10, "Top10视频不能重复凑数。")
    analyzed = value.get("analyzed") or []
    _require(3 <= len(analyzed) <= 4, "须从本次Top10选择3—4条同商品且未排除的视频提炼")
    _require(len({item.get("videoId") for item in analyzed}) == len(analyzed), "分析视频不能重复")
    _require(
        all(
            any(
                source.get("videoId") == item.get("videoId")
                and source.get("productId") == value.get("productId")
                and not (source.get("exclusionReason") or "").strip()
                for source in top10
            )
            for item in analyzed
        ),
        "须从本次Top10选择3—4条同商品且未排除的视频提炼，不能用串品或榜外视频替代。",
    )
    points = value.get("points") or []
    _require(sum(1 for point in points if point.get("kind") == "main") == 1, "需要一个主卖点与2—3个辅助卖点。")
    _require(sum(1 for point in points if point.get("kind") == "support") >= 2, "需要2—3个辅助卖点。")
    _require(points[0].get("kind") == "main", "主卖点必须排在第一条，副卖点可以调整顺序。")
    _require(len({point.get("id") for point in points}) == len(points), "卖点编号不能重复。")
    used: set[str] = set()
    for point in points:
        for quote in point.get("quotes") or []:
            source = next((item for item in analyzed if item.get("videoId") == quote.get("videoId")), None)
            _require(
                source is not None
                and quote.get("text", "") in source.get("transcript", "")
                and float(quote.get("endSeconds", 0)) <= float(source.get("durationSeconds", 0)),
                "达人原话必须逐字来自所选视频转写，时间必须位于原片内。",
            )
            used.add(quote.get("videoId"))
        if point.get("kind") == "main":
            _require(len({quote.get("videoId") for quote in point.get("quotes") or []}) >= 2, "主卖点至少有两条所选视频的原话支撑")
    _require(all(item.get("videoId") in used for item in analyzed), "每条已分析视频都要参与卖点提炼")
    _validate_keywords(value.get("keywords"), analyzed)
    return value


def _basis(task: dict) -> dict | None:
    pipeline = task.get("pipeline") or {}
    return pipeline.get("buyin") or pipeline.get("searchBasis")


CATEGORY_RULES = (
    ("唇膜", "唇膜", ("唇膜", "唇部护理", "唇膏")),
    ("唇膏", "唇膏", ("唇膏", "唇部护理", "唇膜")),
    ("唇釉", "唇釉", ("唇釉", "唇部护理", "唇膜")),
    ("眼膜", "眼膜", ("眼膜", "眼部护理")),
    ("眼霜", "眼霜", ("眼膜", "眼部护理")),
    ("面霜", "面霜", ("面霜", "秋冬护肤")),
    ("面膜", "面膜", ("面膜", "涂抹面膜", "秋冬护肤")),
    ("定妆", "定妆喷雾", ("定妆喷雾", "定妆", "底妆")),
    ("高光", "高光", ("高光", "提亮", "底妆")),
    ("提亮", "提亮", ("高光", "提亮", "底妆")),
    ("遮瑕", "遮瑕", ("遮瑕", "遮瑕液", "底妆")),
)


def search_queries(basis: dict) -> list[str]:
    """按大品类及相关品类搜索；不把卖点短语硬拼成搜索词。"""
    category = (basis.get("category") or "").strip()
    base, related = category, ()
    for keyword, name, terms in CATEGORY_RULES:
        if keyword in category:
            base, related = name, terms
            break
    return list(dict.fromkeys(query for query in [base, *related] if query))


def independent_search_queries(basis: dict) -> list[str]:
    category = basis.get("category") or ""
    related = ["遮瑕", "遮瑕液", "遮瑕盘", "液体腮红"] if re.search("提亮液|高光", category) else []
    return list(dict.fromkeys([*search_queries(basis), *related]))


def _legacy_point_queries(basis: dict) -> list[str]:
    category = basis.get("category") or ""
    return [
        point.get("searchTerm") if (point.get("searchTerm") or "").endswith(category) else f"{point.get('searchTerm')}{category}"
        for point in basis.get("points") or []
    ]


def validate_douyin(value: dict, pipeline: dict, now_ms: int | None = None) -> dict:
    _require(isinstance(value, dict), "抖音材料格式不正确")
    basis = pipeline.get("buyin") or pipeline.get("searchBasis")
    _require(bool(basis), "先完成百应Top10卖点提炼，再搜索抖音。")
    if not pipeline.get("buyin") and (basis.get("source") or "") != "selling_points":
        validate_selling_search_basis(basis, basis.get("productUrl", ""), now_ms)
    _require(value.get("sellingRevision") == pipeline.get("sellingRevision"), "搜索结果基于旧版卖点，必须按当前卖点重新检索。")
    observed = parse_day(value.get("observedOn", ""))
    _require(
        observed >= parse_day(basis.get("observedOn", "")) and observed.isoformat() <= beijing_date(now_ms),
        "搜索日期不能早于本轮卖点提炼或晚于今天。",
    )
    related = ["泪沟遮瑕", "高光液", "妆前乳"] if re.search("提亮液|高光", basis.get("category", "")) else []
    queries = [*independent_search_queries(basis), *_legacy_point_queries(basis), *related]
    searches = value.get("searches") or []
    _require(len(searches) >= 1, "至少一条搜索记录")
    for run in searches:
        parsed = urlparse(run.get("searchUrl", ""))
        compact_query = re.sub(r"\s+", "", run.get("query", ""))
        same_terms = any(re.sub(r"\s+", "", query) == compact_query for query in queries)
        _require(
            same_terms
            and parsed.hostname is not None
            and parsed.hostname.endswith("douyin.com")
            and parsed.path.startswith("/search/")
            and unquote(parsed.path[8:]) == run.get("query"),
            "必须使用本轮大品类或相关品类在抖音真实搜索，再依据卖点筛选；不能用百应榜单或历史库替代。",
        )
        run_day = parse_day(run.get("observedOn", ""))
        retained = (
            run_day >= parse_day(basis.get("observedOn", ""))
            and run_day < observed
            and (pipeline.get("douyin") or {}).get("sellingRevision") == value.get("sellingRevision")
            and any(
                prior.get("query") == run.get("query")
                and prior.get("searchUrl") == run.get("searchUrl")
                and prior.get("evidenceUrl") == run.get("evidenceUrl")
                and prior.get("observedOn") == run.get("observedOn")
                for prior in (pipeline.get("douyin") or {}).get("searches") or []
            )
        )
        _require(run_day == observed or retained, "新增搜索记录须为本批采集日期；跨天续采只复用同轮已保存的原始搜索记录。")
    results = value.get("results") or []
    _require(len({item.get("videoId") for item in results}) == len(results), "抖音候选视频不能重复凑数。")
    top10 = basis.get("top10") or []
    for item in results:
        _require(not any(source.get("videoId") == item.get("videoId") for source in top10), "百应Top10卖点来源不能作为第二阶段跨品对标补入。")
        _douyin_video(item.get("url", ""), item.get("videoId", ""))
        _require(any(run.get("query") == item.get("query") for run in searches), "每条候选须有本轮搜索词和对应搜索页记录。")
        published = parse_day(item.get("publishedOn", ""))
        _require(
            published >= parse_day(month_before(value.get("observedOn", ""))) and published <= observed,
            "抖音候选须在本轮近一个月发布窗口内；百应30天结算窗口不能代替发布日期。",
        )
        followers = item.get("followers")
        _require(
            isinstance(followers, int) and not isinstance(followers, bool) and 0 < followers <= FOLLOWERS_MAX,
            "候选达人粉丝数须为真实整数且不超过10万，未知不能留空或填0。",
        )
        _require(
            item.get("contentType") == CONTENT_TYPE_UGC,
            "剔除直播切片与信息流素材，只保留普通原创短视频（contentType=ugc）。",
        )
        _require(item.get("shoppingCart") is True, "候选须有挂小黄车的证据。")
        structure = item.get("structure")
        _require(
            isinstance(structure, list) and bool(structure) and len(structure) <= 30,
            "候选须标注逐段结构，说明哪些保留、哪些丢弃。",
        )
        _require(
            all(isinstance(segment, dict) and isinstance(segment.get("keep"), bool) for segment in structure),
            "结构段需要标明保留或丢弃。",
        )
    ordered = dict(value)
    ordered["results"] = sorted(results, key=lambda item: -int(item.get("likes", 0)))
    return ordered


def validate_selling_media(value: object, basis: dict | None, product_url: str) -> dict:
    if not basis:
        raise ValueError("请先保存本工单的百应卖点依据。")
    original = validate_selling_search_basis(basis, product_url)
    if not isinstance(value, dict):
        raise ValueError("声画材料格式不正确")
    if value.get("productUrl") != product_url or value.get("productId") != original.get("productId"):
        raise ValueError("补录只接受同一批榜单、逐字转写和卖点；原工单资料已保留。")
    if value.get("observedOn") != original.get("observedOn"):
        raise ValueError("补录只接受同一批榜单、逐字转写和卖点；原工单资料已保留。")
    for key in ("rankingEvidence", "top10", "keywords", "transitionNotes"):
        if value.get(key) != original.get(key):
            raise ValueError("补录只接受同一批榜单、逐字转写和卖点；原工单资料已保留。")
    analyzed = value.get("analyzed") or []
    if len(analyzed) != len(original.get("analyzed") or []):
        raise ValueError("补录只接受同一批榜单、逐字转写和卖点；原工单资料已保留。")
    durations: dict[str, float] = {}
    for source, base in zip(analyzed, original.get("analyzed") or []):
        if (
            source.get("videoId") != base.get("videoId")
            or source.get("transcript") != base.get("transcript")
            or not (source.get("localTimedTranscript") or "").strip()
        ):
            raise ValueError("补录只接受同一批榜单、逐字转写和卖点；原工单资料已保留。")
        duration = float(source.get("durationSeconds") or 0)
        frames = source.get("frameTimes") or []
        if duration <= 0 or not frames or any(
            float(frame) > duration or (index and float(frame) <= float(frames[index - 1]))
            for index, frame in enumerate(frames)
        ):
            raise ValueError("关键帧时间超出原片或顺序错误。")
        durations[source.get("videoId")] = duration
    points = value.get("points") or []
    if len(points) != len(original.get("points") or []):
        raise ValueError("补录只接受同一批榜单、逐字转写和卖点；原工单资料已保留。")
    for point, base in zip(points, original.get("points") or []):
        if (
            point.get("id") != base.get("id")
            or point.get("kind") != base.get("kind")
            or point.get("name") != base.get("name")
            or point.get("searchTerm") != base.get("searchTerm")
            or point.get("rationale") != base.get("rationale")
            or len(point.get("quotes") or []) != len(base.get("quotes") or [])
        ):
            raise ValueError("补录只接受同一批榜单、逐字转写和卖点；原工单资料已保留。")
        for quote, base_quote in zip(point.get("quotes") or [], base.get("quotes") or []):
            if (
                quote.get("videoId") != base_quote.get("videoId")
                or quote.get("text") != base_quote.get("text")
                or quote.get("context") != base_quote.get("context")
            ):
                raise ValueError("补录只接受同一批榜单、逐字转写和卖点；原工单资料已保留。")
            start = float(quote.get("startSeconds") or 0)
            end = float(quote.get("endSeconds") or 0)
            if start >= end or end > durations.get(quote.get("videoId"), 0):
                raise ValueError("卖点原话的声画时段与该原片时长不符。")
    if not (value.get("coverage") or "").strip():
        raise ValueError("补录需要填写本次核听核看覆盖说明。")
    return value


def selling_ready(task: dict) -> bool:
    pipeline = task.get("pipeline") or {}
    try:
        if pipeline.get("buyin"):
            validate_buyin(pipeline["buyin"], task.get("productUrl", ""))
        else:
            validate_selling_media(
                pipeline.get("media"), pipeline.get("searchBasis"), task.get("productUrl", "")
            )
        return True
    except ValueError:
        return False


def search_basis_ready(task: dict) -> bool:
    pipeline = task.get("pipeline") or {}
    try:
        if selling_ready(task):
            return True
        validate_selling_search_basis(pipeline.get("searchBasis") or {}, task.get("productUrl", ""))
        return True
    except ValueError:
        return False


def candidate_target(task: dict) -> int:
    try:
        value = int(task.get("candidateTarget") or REQUIRED_CANDIDATES)
    except (TypeError, ValueError):
        value = REQUIRED_CANDIDATES
    return max(1, min(200, value))


def search_ready(task: dict) -> bool:
    pipeline = task.get("pipeline") or {}
    if not search_basis_ready(task):
        return False
    try:
        return len(validate_douyin(pipeline.get("douyin") or {}, pipeline).get("results") or []) >= candidate_target(task)
    except ValueError:
        return False


def candidate_has_search(task: dict, candidate: dict) -> bool:
    if candidate.get("source") != "douyin":
        return False
    imported = (task.get("importedBenchmarks") or {}).get("candidates") or []
    if any(item == candidate for item in imported):
        return True
    batches = list(task.get("searchBatches") or [])
    pipeline = task.get("pipeline") or {}
    if pipeline.get("douyin"):
        batches.append(pipeline["douyin"])
    for batch in batches:
        for item in batch.get("results") or []:
            if (
                item.get("url") == candidate.get("url")
                and item.get("reason") == candidate.get("reason")
                and item.get("role") == candidate.get("role")
                and item.get("title") == candidate.get("title")
            ):
                return True
    return False


def can_select_benchmarks(task: dict) -> bool:
    candidates = [item for item in task.get("benchmarks") or [] if candidate_has_search(task, item)]
    if not candidates:
        return False
    if search_ready(task):
        return True
    imported = (task.get("importedBenchmarks") or {}).get("candidates") or []
    if (task.get("importedBenchmarks") or {}).get("source") == "feishu" and any(
        any(old.get("id") == candidate.get("id") and old.get("url") == candidate.get("url") for old in imported)
        for candidate in candidates
    ):
        return True
    return any(
        batch.get("sellingRevision") == (task.get("pipeline") or {}).get("sellingRevision")
        and len(batch.get("results") or []) >= candidate_target(task)
        for batch in task.get("searchBatches") or []
    )


def research_blocker(task: dict) -> str:
    if not search_basis_ready(task):
        return "缺第一步材料：近30天结算Top10、其中3—4条原文，以及主辅卖点和达人原话。"
    if not search_ready(task):
        count = len(((task.get("pipeline") or {}).get("douyin") or {}).get("results") or [])
        target = candidate_target(task)
        return f"缺第二步材料：按大品类及相关品类搜索、依据本轮卖点筛选{target}条合格候选，当前{count}/{target}条。百应Top10不能代替搜索结果。"
    return ""


def search_candidates(research: dict) -> list[dict]:
    return [
        {
            "id": f"search_{item.get('videoId')}",
            "title": item.get("title"),
            "url": item.get("url"),
            "source": "douyin",
            "role": item.get("role"),
            "reason": item.get("reason"),
        }
        for item in research.get("results") or []
    ]


def pipeline_plan(task: dict) -> dict:
    from urllib.parse import quote

    adopted = bool(task.get("benchmarksApproved") and task.get("approvedBenchmarkIds"))
    if task.get("scriptIds"):
        step = "scripts"
    elif adopted:
        step = "creator"
    elif can_select_benchmarks(task):
        step = "benchmarks"
    elif not search_basis_ready(task):
        step = "selling_points"
    else:
        step = "douyin_search"
    basis = _basis(task)
    return {
        "taskId": task.get("id"),
        "expectedRevision": task.get("revision"),
        "step": step,
        "blocker": research_blocker(task),
        "owner": "employee" if step == "benchmarks" else "agent",
        "nextAction": {
            "selling_points": "collect_buyin_top10_and_extract",
            "douyin_search": "search_douyin_using_generated_queries",
            "benchmarks": "wait_for_employee_selection",
            "creator": "adapt_to_creator",
            "scripts": "rewrite_selected_sources",
        }[step],
        "queries": [
            {"query": query, "url": "https://www.douyin.com/search/" + quote(query, safe="")}
            for query in (search_queries(basis) if basis else [])
        ],
        "constraints": {
            "buyin": {"days": 30, "metric": "settlement_amount", "order": "desc", "top": 10, "analyze": [3, 4]},
            "douyin": {
                "platform": "douyin_web",
                "window": "近1个月发布",
                "sort": "likes_desc",
                "followersMax": FOLLOWERS_MAX,
                "shoppingEvidenceRequired": True,
                "excludedContentTypes": ["live_slice", "feed_ad", "other"],
                "target": 10,
            },
        },
        "executionPolicy": {
            "model": "local_only",
            "finalAudit": {"provider": "codex", "maxCallsPerFeedback": 1, "requiresLocalPass": True},
            "cloudFallback": False,
            "reuseExistingEvidence": True,
            "gpuConcurrency": 1,
            "onFailure": "record_blocker_no_skip",
            "paidDataAPIs": "only_within_explicit_authorization",
        },
        "automaticCollection": False,
        "instruction": "这是按证据推进的执行计划，不表示已自动搜索。AI负责采集和提炼并提交真实材料；员工只在第三阶段判断采用。缺连接或证据时记录research_progress阻断，不伪造结果或跳步。",
    }


RESEARCH_CONTRACTS = {
    "research_buyin": {
        "productUrl": "当前任务商品链接，必须完全一致",
        "productId": "百应核实的商品ID",
        "category": "基础产品类目，例如面霜",
        "observedOn": "YYYY-MM-DD",
        "window": {"from": "统计首日", "to": "统计末日", "days": 30, "metric": "settlement_amount（按结算金额降序）", "order": "desc", "evidenceUrl": "实际榜单证据链接"},
        "top10": "恰好10项，依原榜1至10顺序；每项{rank,videoId,url,creator,productId}，url为https://www.douyin.com/video/实际ID",
        "analyzed": "从Top10选3至4项，每项{videoId,transcript:完整原文,transcriptEvidenceUrl:转写证据链接,durationSeconds:原片时长,reviewNote:实际核听核看范围与缺口}",
        "points": "1主+2至3辅；每项{id,kind:main或support,name:卖点,searchTerm:搜索用卖点或问题短语,rationale:结合频次篇幅和作用的判断,quotes:[{videoId,text:原文中的完整语义段,startSeconds,endSeconds,visual,context:前后承接}]}。每条分析视频须参与，主卖点至少2条来源支撑；单条补充不能冒充共同卖点。",
        "keywords": "按频次从高到低整理8—30条；每项{rank,term,count,videos,category}，rank连续且频次不递增；category∈痛点/功效/成分/场景/人群/价格/感受/信任/品类/其他；term须逐字出现在所列视频转写中。",
        "transitionNotes": "主卖点与辅助卖点如何递进，原片位置用于内部结构参考",
    },
    "research_douyin": {
        "sellingRevision": "当前task.pipeline.sellingRevision",
        "observedOn": "YYYY-MM-DD",
        "platform": "douyin_web",
        "sort": "likes_desc",
        "searches": "每项{query:程序生成的搜索词,searchUrl:抖音/search/编码后的关键词,evidenceUrl:实际搜索页面证据链接,observedOn}；不能用榜单或历史库充当搜索。",
        "results": "1至10项可分批保存；目标10项，已提交真实候选可先由员工选择；每项{videoId,url,title,creator,query,likes:真实整数,publishedOn:YYYY-MM-DD,followers:真实正整数且不超过100000,contentType:必须为ugc,shoppingEvidenceUrl:同视频商品绑定证据,metricsEvidenceUrl:互动证据,openingText:原片开头或音乐演绎标注,visual:关键画面,reason:具体借鉴理由,role:hook或selling,duplicateNote:重复关系}。剔除直播切片(live_slice)、信息流(feed_ad)、游戏/影视/电竞噪音、目标商品或品牌素材与粉丝超过10万的达人；只提交符合近1个月发布与挂车条件的样本，未知不填0。",
    },
    "research_progress": {
        "step": "selling_points或douyin_search，必须为当前未完成步",
        "state": "running或blocked",
        "message": "实际进度或具体缺口，不代替采集完成",
    },
}


def prepare_collected_task(task: dict, basis_input: dict, search_input: dict, now_ms: int | None = None) -> dict:
    basis = validate_selling_search_basis(basis_input, task.get("productUrl", ""), now_ms)
    _require(basis.get("observedOn") == beijing_date(now_ms), "需要当期百应结算榜")
    _require(
        not (task.get("approvedBenchmarkIds") or task.get("scriptIds") or task.get("benchmarksApproved")),
        "员工已采用或工单已写稿",
    )
    earlier = task.get("pipeline") or {}
    earlier_basis = earlier.get("buyin") or earlier.get("searchBasis") or {}
    if earlier_basis.get("productId") and earlier_basis.get("productId") != basis.get("productId"):
        _require(False, "商品标识不一致")
    pipeline = {"version": 1, "sellingRevision": int(earlier.get("sellingRevision") or 0) + 1, "searchBasis": basis}
    search = validate_douyin(search_input, pipeline, now_ms)
    target = candidate_target(task)
    _require(
        len(search.get("results") or []) >= target
        and search.get("observedOn") == basis.get("observedOn"),
        f"须提交同批至少 {target} 条候选",
    )
    by_url = {item.get("url") for item in task.get("benchmarks") or []}
    for judgment in task.get("benchmarkJudgments") or []:
        by_url.add((judgment.get("candidate") or {}).get("url"))
    for item in search.get("results") or []:
        evidence = urlparse(item.get("shoppingEvidenceUrl", ""))
        _require(
            item.get("url") not in by_url
            and evidence.hostname == "www.douyin.com"
            and _query_value(item.get("shoppingEvidenceUrl", ""), "modal_id") == item.get("videoId"),
            "旧视频或同视频购物卡证据不匹配",
        )
    added = search_candidates(search)
    replacements = dict(task.get("replacementLinks") or {})
    decisions = {judgment.get("benchmarkId"): judgment for judgment in task.get("benchmarkJudgments") or []}
    rejected = [
        judgment
        for judgment in decisions.values()
        if judgment.get("verdict") == "rejected"
        and (judgment.get("candidate") or {}).get("source") != "buyin"
        and not replacements.get(judgment.get("benchmarkId"))
    ]
    for judgment, candidate in zip(rejected, added):
        replacements[judgment.get("benchmarkId")] = candidate["id"]
    updated = dict(task)
    updated["stage"] = "benchmarks"
    updated["benchmarks"] = [*(task.get("benchmarks") or []), *added]
    updated["replacementLinks"] = replacements
    updated["collectionHistory"] = [*(task.get("collectionHistory") or []), *([earlier] if earlier else [])]
    updated["searchBatches"] = [
        *(task.get("searchBatches") or []),
        *(([earlier["douyin"]] if earlier.get("douyin") else [])),
    ]
    updated["pipeline"] = {**pipeline, "douyin": search}
    return updated


def _query_value(url: str, key: str) -> str | None:
    from urllib.parse import parse_qs

    return (parse_qs(urlparse(url).query).get(key) or [None])[0]
