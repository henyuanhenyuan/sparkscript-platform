"""Adapt the ordered production rows of a selected Word script to verified product evidence."""
import re

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app.core.errors import ApiError
from app.core.research.model import _call, _json, _structured
from app.core.scripts.writing_references import WRITING_GUIDANCE
from app.core.scripts.benchmark import SEGMENTS
from app.core.scripts.standard_quality import ANGLE, MOVE, check_claims, check_sequence, production_prompt, repeats, supplied_speech, supplied_camera
from app.core.scripts.standard_scripts import five_sections, production_rows


class LineCopy(BaseModel):
    speech: str = Field(max_length=1600)
    visual: str = Field(max_length=1000)


class CameraChoice(BaseModel):
    angle: int = Field(ge=1, le=len(ANGLE))
    move: int = Field(ge=1, le=len(MOVE))


class SpokenOptions(BaseModel):
    action: str = Field(min_length=1,max_length=160)
    observation: str = Field(min_length=1,max_length=160)
    transition: str = Field(min_length=1,max_length=160)


def validate_standard_segments(segments, standard, opening, closing, status=502, ranked_labels=None):
    rows, bounds = production_rows(standard)
    if len(rows) != len(segments):
        raise ApiError(status, "成稿行数与选用的标准版本不一致。")
    sections = five_sections(standard) if ranked_labels is not None or any("sectionId" in s for s in segments) else {}
    for part, (line, row) in zip(segments, rows):
        boundary = bounds.get(line)
        speech = part.get("speech") or ""
        if sections:
            section = sections[line]
            if part.get("sectionId") != section:
                raise ApiError(status, "分镜与五段脚本顺序不一致。")
            if ranked_labels is not None:
                expected = [ranked_labels[SEGMENTS.index(section)-1]] if section.startswith("point-") else []
                if part.get("pointLabels") != expected:
                    raise ApiError(status, "分镜的商品证据与所属卖点不一致。")
        if (part.get("id") != f"standard-line-{line}" or part.get("sourceLine") != line
                or part.get("standardScriptId") != standard["id"] or part.get("sourceKind") != row["kind"]
                or part.get("sourceParagraph") != row["paragraph"] or part.get("referenceImages") != row["images"]
                or part.get("benchmarkBoundary") != boundary or bool(speech.strip()) != (row["kind"] == "speech")
                or (row["kind"] != "speech" and not (part.get("visual") or "").strip())
                or (boundary == "opening" and speech != opening) or (boundary == "closing" and speech != closing)):
            raise ApiError(status, f"第 {line} 行的标准来源、声画栏或已确认的首尾原话不一致。")
    if ranked_labels is not None:
        check_sequence(segments)


PRODUCTION_HANDOFF = re.compile(r"补寄|到样补拍|等(?:待)?品牌(?:方)?寄|待补证|待补寄")


def check_copy(copy, standard, product, creator, facts, boundaries, source_terms):
    """Reject observable carry-over; the model sees only this row's verified product material."""
    result = copy.speech + "\n" + copy.visual
    proof = "".join([product, creator, *[q for point in facts for q in point["quotes"]]])
    check_claims(result, proof)
    unsafe_names = [standard.get("product", ""), standard.get("creator", ""), *source_terms]
    if any(name and name.casefold() in result.casefold() and name.casefold() not in proof.casefold() for name in unsafe_names) or PRODUCTION_HANDOFF.search(result):
        raise ApiError(502, "改写带入了样稿中的商品、达人或历史制作待办，请重试。")
    def plain(s):
        return re.sub(r"[\W_]+", "", s)
    spoken = plain(copy.speech)
    for quote in boundaries:
        locked = plain(quote)
        if spoken and locked and (spoken == locked or (min(len(spoken), len(locked)) >= 6
                and (spoken in locked or locked in spoken))):
            raise ApiError(502, "中段重复了已确认的首尾口播，请重试。")


async def write_line(model, standard, row, assignment, product, creator, tags, points, boundaries, boundary=None,
                     previous=None, feedback="", neighbors=(), source_terms=(), continuity=None, voice_position=None,
                     shot_number=None, total_shots=None, field_feedback=None, material=()):
    labels = assignment["pointLabels"]
    if any(label not in points or not points[label]["quotes"] for label in labels):
        raise ApiError(409, "这一行缺少生成时保存的商品依据。")
    facts = [points[label] for label in labels]
    voiced = row["kind"] == "speech" and not boundary
    location = {"本稿分镜序号":shot_number,"本稿分镜总数":total_shots,"标准原稿段号":row["paragraph"]}
    directions=field_feedback or {}
    direct_voice=supplied_speech(directions.get("口播",""),previous) if voiced and previous else None
    direct_visual=supplied_camera(directions.get("画面",""))
    if not voiced and not labels:
        if direct_visual:
            written=LineCopy(speech="",visual=direct_visual)
            check_copy(written,standard,product,creator,facts,boundaries,source_terms)
            return written
        # Opening/closing reference images have no current-product claim. Render the camera
        # decision from controlled shot vocabulary, even when historical copy contained a claim.
        camera = {**location, "功能": assignment["function"], "制作反馈": feedback,
                  "机位": dict(enumerate(ANGLE, 1)), "镜头动作": dict(enumerate(MOVE, 1))}
        if material:
            camera["写稿参考"] = material
        choice=await _call(_structured(model,CameraChoice),[
            SystemMessage(content="依据当前分镜序号和编辑反馈，分别选择机位及镜头动作的序号。意见中指定其他分镜的要求只供辨认。"
                          + WRITING_GUIDANCE), HumanMessage(content=_json(camera))])
        return LineCopy(speech="",visual=ANGLE[choice.angle-1]+"，"+MOVE[choice.move-1]+"。")
    # The drafting model receives editorial functions, never the example's old spoken claims or production notes.
    brief = {**location,"当前商品": product, "当前达人": creator, "风格": tags, "本行功能": assignment["function"],
             "段落": row["section"], "本行应写口播": voiced, "原行附有动作或图片": bool(row["direction"] or row["images"]),
             "本行可用商品证据": facts, "前后行功能": neighbors, "已确认首尾，勿在其他行重复": boundaries}
    if material:
        brief["写稿参考"] = material
    if previous is not None:
        brief.update(原口播=previous["speech"], 原画面=previous["visual"], 本次反馈=feedback)
    if continuity:
        brief.update(continuity)
    if voice_position:
        brief["同一卖点内的口播行次"] = voice_position
    guide = standard.get("shootingGuide", {})
    frames = [frame["caption"] for frame in guide.get("frames", []) if frame["paragraph"] == row["paragraph"]]
    if frames:
        brief["该原分镜的拍法图注（仅参考机位与取景）"] = frames
    messages = [SystemMessage(content=(
        "按本行功能为当前商品写自然、可拍的中文稿。商品、价格、赠品、功效、具体数据及个人经历只能使用本行证据。"
        "没有支持时保留衔接、动作或观察方式。不要移植其他品牌、样稿历史活动、送样补拍待办或声称证书已核验。"
        "有口播的行才写 speech；动作、道具、制作说明放 visual，纯画面行的 speech 返回空串。"
        "首尾原话另由系统保留，勿在中段重复。原行含动作或参考图时写与当前商品相容的画面，不推测图中内容。"
        "拍法图注只供机位参考，不得把图中的商品或作用写入当期口播。"
        "这是一段连续口播中的一行，只推进当前镜头。已说完的卖点不必再解释。可依次引出观察、"
        "跟着动作说一句、指明观察位置、提出具体问题或转入下一镜头，不得每行复述完整引文。"
        "前后口播和原稿只用于承接，本行商品事实只能取自本行可用商品证据。"
        "按本稿分镜序号定位反馈，执行本镜指定的编辑意见和适用的全稿意见。原口播和原画面中的旧说法需要重新核对。"
        + WRITING_GUIDANCE
    )), HumanMessage(content=_json(brief))]
    for attempt in range(3):
        copy = await _call(_structured(model, LineCopy), messages)
        if direct_voice is not None:
            copy.speech=direct_voice
        if direct_visual:
            copy.visual=direct_visual
        if not voiced:
            copy.speech=""
        try:
            if (voiced and not copy.speech.strip()) or (not voiced and copy.speech.strip()):
                raise ApiError(502, "模型未按标准行区分口播与画面。")
            if (row["kind"] != "speech" or row["direction"] or row["images"]) and not copy.visual.strip():
                raise ApiError(502, "标准成稿的镜头或制作行缺少对应画面。")
            previous_voice=(continuity or {}).get("本卖点在其他行已经说过",[])
            if voiced and direct_voice is None and repeats(copy.speech,previous_voice):
                options=await _call(_structured(model,SpokenOptions),[SystemMessage(content=(
                    "为这一镜写三个不同的短句备选：action 说具体操作，observation 邀请观众看一个位置，"
                    "transition 自然转入下一镜。只写能说出口的短句，约六到十五个字，不重述商品利益，不用括号写动作，不承诺新功效。")),
                    HumanMessage(content=_json({**location,"商品":product,"镜头功能":assignment["function"],
                        "拍摄动作":copy.visual,"不要重复这些已说的话":previous_voice,"本镜反馈":feedback}))])
                for option in options.model_dump().values():
                    if option.strip() and not repeats(option,previous_voice):
                        copy.speech=option.strip()
                        break
            check_copy(copy, standard, product, creator, facts, boundaries, source_terms)
            if voiced and repeats(copy.speech,previous_voice):
                raise ApiError(502,f"成稿第 {shot_number} 镜（原稿第 {row['paragraph']} 段）与同一卖点的其他口播重复，本稿未保存。")
            if voiced and production_prompt(copy.speech):
                raise ApiError(502,"口播包含制作提示或未填的占位语，请写成出镜人可直接念出的短句。")
            if not voiced and repeats(copy.visual,previous_voice):
                raise ApiError(502,"纯画面行复述了口播，请只给机位和实际动作。")
            return copy
        except ApiError as exc:
            if attempt == 2:
                raise
            messages.append(AIMessage(content=_json(copy.model_dump())))
            messages.append(HumanMessage(content="请重新写这一行。上次未通过的原因是"+exc.message+
                "请改为本行镜头的动作提示或观察问题，接着上文向前推进；不重复上次答案，也不增加商品承诺。"+
                ("本行需要口播。" if voiced else "本行仅写画面，speech 必须是空字符串。")))
