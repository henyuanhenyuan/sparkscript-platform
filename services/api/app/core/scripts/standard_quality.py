"""Keep consecutive storyboard lines distinct while retaining the original shot order."""
import re
import unicodedata
from difflib import SequenceMatcher

from app.core.errors import ApiError


def _spoken_key(value):
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"[\W_]+", "", normalized)


EDITORIAL = re.compile(r"邀请(?:观众|大家)|引导观众|提醒观众|自然转入|转入下一镜|切换镜头|镜头切(?:至|向|到)|"
                       r"呈现.{0,6}效果|(?:达人|用户|观众)(?:使用|展示)|本产品|"
                       r"(?:观众|大家)(?:都)?(?:可以|能|会)?看(?:到|见)|"
                       r"^\s*[（(]|^(?:动作|口播|观察|过渡)[：:]")
PLACEHOLDER = re.compile(r"(?:(?:本镜|本行|本句|这一镜|这个镜头|我)(?:现在|正在|在)?(?:要)?做什么|"
                         r"(?:(?:要|该|请)(?:观众|你)|(?:我|你|观众)(?:要|该)?)看哪里|"
                         r"本镜功能|分镜功能|原稿功能|拍摄依据|提出一个问题|待写分镜|口播文本|口播内容)")


def production_prompt(speech):
    return bool(EDITORIAL.search(speech) or PLACEHOLDER.fullmatch(_spoken_key(speech)))


def repeats(line, others):
    spoken = _spoken_key(line)
    if not spoken:
        return False
    for old in others:
        previous = _spoken_key(old)
        if spoken == previous:
            return True
        shorter = min(len(spoken),len(previous))
        if shorter >= 8 and min(len(spoken),len(previous))/max(len(spoken),len(previous)) >= .72:
            if spoken in previous or previous in spoken or SequenceMatcher(None,spoken,previous,autojunk=False).ratio() >= .88:
                return True
    return False


def _longest_common_run(left, right):
    if not left or not right:
        return 0
    previous = [0] * (len(right) + 1)
    best = 0
    for char in left:
        current = [0] * (len(right) + 1)
        for index, other in enumerate(right, 1):
            if char == other:
                value = previous[index - 1] + 1
                current[index] = value
                if value > best:
                    best = value
        previous = current
    return best


def repeated_phrase(line, others, minimum=11):
    """A long fragment reused between two spoken lines reads as copy-paste filler."""
    spoken = _spoken_key(line)
    if len(spoken) < minimum:
        return False
    for old in others:
        previous = _spoken_key(old)
        if len(previous) >= minimum and _longest_common_run(spoken, previous) >= minimum:
            return True
    return False


def writing_context(before, after, labels):
    def speech(parts):
        return [p["speech"] for p in parts if (p.get("speech") or "").strip()]
    same = [p for p in [*before,*after] if set(p.get("pointLabels") or []).intersection(labels)]
    return {"前面已经写好的口播":speech(before)[-2:],"后面已保留的口播":speech(after)[:2],
            "本卖点在其他行已经说过":speech(same)}


SHOT_LINE = re.compile(r"(?m)^\s*第\s*(\d+)\s*(?:分镜|镜头|镜)(?=\s|[：:，,])\s*[：:]?\s*")
FIELD = re.compile(r"(?:^|\s)(口播|画面)\s*[：:]\s*")


def shot_feedback(text, number):
    marks=list(SHOT_LINE.finditer(text))
    matches=[i for i,match in enumerate(marks) if int(match[1])==number]
    if len(matches)!=1:
        return text,{}
    i=matches[0]
    body=text[marks[i].end():marks[i+1].start() if i+1<len(marks) else len(text)].strip()
    common=text[:marks[0].start()].strip()
    fields=list(FIELD.finditer(body))
    if len({m[1] for m in fields})!=len(fields):
        return text,{}
    instructions={m[1]:body[m.end():fields[j+1].start() if j+1<len(fields) else len(body)].strip()
                  for j,m in enumerate(fields)}
    return "\n".join(filter(None,(common,f"第{number}镜 {body}"))), instructions


def supplied_speech(instruction, previous):
    if re.match(r"^保留(?:本镜|原句|本句|原口播)",instruction):
        return previous["speech"]
    # A labeled spoken line may contain finished dialogue or an editorial request.
    # Only the former is used verbatim; prose instructions still go to the model.
    replacement=re.fullmatch(r"(?:(?:改为|改成|替换为)[：:\s]*)?(?:「([^」]+)」|『([^』]+)』|“([^”]+)”|\"([^\"]+)\")[。.]?",instruction)
    if replacement:
        return next(value for value in replacement.groups() if value is not None)
    return None


def supplied_camera(instruction):
    if not instruction:
        return None
    # Explicit deletion notes often quote the exact disallowed claim. Those notes are
    # editing history, not part of the shooter's final direction.
    clauses=re.split(r"(?<=[。；;])",instruction)
    kept=[clause.strip() for clause in clauses if clause.strip() and not re.match(
        r"^(?:删|去掉|去除|删除|不要|勿|不再|模板.{0,14}不构成)",clause.strip())]
    result="".join(kept).strip("；; ")
    if re.search(r"镜头|近景|特写|机位|入镜|画面|切到|切回|拍|定格|固定|回放|指腹|刷头|两侧",result):
        return result if not re.search(r"删|原文改成|改写|「[^」]*(?:删除|去掉)",result) else None
    return None


def check_sequence(segments):
    seen = {}
    for part in segments:
        if not part.get("speech") or part.get("benchmarkBoundary"):
            continue
        if production_prompt(part["speech"]):
            raise ApiError(502,f"原稿第 {part['sourceParagraph']} 段生成了制作提示，请重新写成可直接念出的口播。本稿未保存。")
        for label in part.get("pointLabels") or []:
            earlier=seen.setdefault(label,[])
            if repeats(part["speech"],earlier):
                raise ApiError(502,f"卖点「{label}」在第 {part['sourceParagraph']} 段重复了其他口播，本稿未保存。")
            earlier.append(part["speech"])


# Only the controlled shot description is rendered when a frame has no product evidence.
ANGLE = ("正面中景", "面部近景", "侧面近景", "手部特写", "实物特写", "俯拍", "全景")
MOVE = ("固定机位拍摄", "从人物切到实物", "从实物切回人物", "镜头跟随手部动作", "缓慢拉近镜头",
        "从局部拉回全景", "对准手中的实物", "保持同一机位作前后对照")

# Observable assertions that the reference shots frequently make. Showing a face, skin or
# product is permitted. Claiming an outcome needs explicit evidence for this product.
EFFECT = re.compile(r"(?:不显|不留|没有)(?:痕迹|痕|毛孔|纹理)|不显色|不掉色|不脱妆|不脱色|水润(?:透亮)?|透亮|"
                    r"最(?:轻薄|薄|显色|持久|便宜|好用)|不(?:粘|黏|拔干|拔|结块|斑驳|厚重)|无明显(?:边界|痕迹)|"
                    r"(?:呈现|形成|突出)(?:轻雾|雾面)(?:效果|感)|显白|隐形毛孔|隐匿毛孔|零毛孔|一整天不|全天持妆|"
                    r"防水防汗|零色差|完全不挑肤色|一直保持|(?:无须|无需|不用)更换|浮粉|(?:不怕|不|无)暗沉|护理|"
                    r"(?:不易|不)(?:变钝|钝|磨损|变形)|持久耐用|一体式")
SHADE = re.compile(r"(?:浅|深|淡|嫩|亮|暗|正|裸|冷|暖)(?:粉|红|黄|橙|棕|紫|蓝|绿)(?:色)?|"
                   r"(?:多深|多浅|偏深|偏浅)的(?:粉|红|黄|橙|棕|紫|蓝|绿)(?:色)?|"
                   r"(?:粉|红|橙|紫|白|黑|黄|蓝|绿|棕|豆沙|玫瑰|珊瑚|奶茶)色")
SET_OBJECT = r"(?:背景(?:板|纸|布)?|布景|灯光|滤镜|字幕|文字|标记|箭头|衣服|服装|相机|桌布|台面|色卡)"
MEASURE = re.compile(r"(?<![\d.])(?:\d+(?:[.,]\d+)?|[零〇一二两三四五六七八九十百千万亿]+)\s*"
                     r"(?:毫米|厘米|公分|毫升|毫克|克|千克|分钟|小时|天见效|元|块钱|折|包邮|赠|"
                     r"(?:ml|mg|kg|g|mm|cm)(?![A-Za-z])|%|件(?:已售|销量)?|人(?:付款|购买)|单(?:成交)?|号色)", re.I)


def unverified_shade(text, proof):
    for match in SHADE.finditer(text):
        stem=match[0].removesuffix("色")
        if match[0] in proof or len(stem)>1 and stem in proof:
            continue
        before, after = text[:match.start()], text[match.end():]
        if re.search(SET_OBJECT+r"(?:选择|使用|换成|用|为|是|选)?$",before) or re.match(r"(?:的)?"+SET_OBJECT,after):
            continue
        return True
    return False


def check_effects(text, proof):
    if unverified_shade(text,proof):
        raise ApiError(502,"本行给商品增加了原文未证实的具体颜色。请只写实际用量、操作或同光位对照。")
    if any(match[0] not in proof for match in EFFECT.finditer(text)):
        raise ApiError(502,"本行写入依据未证实的妆效或商品表现。请改写成拍摄动作或可观察的问题。")


def check_claims(text, proof):
    check_effects(text, proof)

    def measurements(value):
        return {re.sub(r"\s+", "", item.group()).casefold()
                for item in MEASURE.finditer(unicodedata.normalize("NFKC", value))}

    if measurements(text) - measurements(proof):
        raise ApiError(502, "改写出现本行商品依据未包含的数值或价格，请重试。", {"code": "unsupported_measurement"})