"""Match observable benchmark expression to public creator style labels."""
import re

from app.core.creator_styles import payload, public_tags


STYLE_CUES = (
    ("使用场景", r"上班|早八|出门|通勤|约会|上学|[春夏秋冬]天|秋冬妆|春夏妆|化妆前|妆前|赶时间", r"场景|通勤|生活|实用|日常"),
    ("问题切入", r"怎么办|是不是|有没有|为啥|为什么|还在|救命|别再|不好画|容易.{0,5}[脏晕]", r"痛点|问题|钩子|开场|直切|干货"),
    ("动作演示", r"给你们看|看这一|给你看|这样画|上脸|上手|试色|点涂|晕开|拍开|涂一|扫一|擦一|按压|转一下", r"演示|展示|实拍|动作|上脸|实测|试色|教程|实用|手把手"),
    ("并排对比", r"对比|一边.{0,18}一边|半边|左右脸|前后|有.{0,8}没[有用]", r"对比|实测|测评|前后|对照"),
    ("第一人称体验", r"我用|我试|我平时|我自己|我发现|我一般|我觉得|我喜欢|我买", r"体验|分享|亲测|朋友|闺蜜|第一人称|种草|测评"),
    ("对话式口播", r"你们看|跟你说|姐妹|宝宝们|你看|咱们|我跟你|给大家", r"对话|口语|口播|闺蜜|亲和|朋友|自然|轻松"),
    ("结尾引导", r"小黄车|评论区|链接|赶紧入|一定要试|可以去看|点这里|你们可以", r"引导|转化|促单|互动|带货"),
)


def matches(videos, creators):
    evidence = []
    for feature, video_pattern, profile_pattern in STYLE_CUES:
        examples = []
        for video in videos:
            transcript = video.get("transcript") or "\n".join(
                video.get(field) or "" for field in ("openingText", "closingText"))
            for sentence in re.split(r"[。！？!?\n]", transcript):
                cue = re.search(video_pattern, sentence)
                if cue:
                    quote = sentence[max(0, cue.start() - 12):cue.end() + 20].strip()
                    examples.append({"videoId": video["id"], "title": video["title"], "url": video.get("url", ""), "quote": quote})
                    break
        if examples:
            evidence.append((feature, profile_pattern, examples))

    recommendations = []
    for row in creators:
        profile = payload(row["payload"])
        tags = public_tags(profile)
        features = []
        used_tags = set()
        for feature, pattern, examples in evidence:
            labels = [tag["label"] for tag in tags if re.search(pattern, tag["label"])]
            if labels:
                used_tags.update(labels)
                features.append({"name": feature, "tags": labels, "examples": examples})
        if features:
            recommendations.append({"creatorId": row["id"], "name": row["name"], "features": features,
                                    "tags": [tag for tag in tags if tag["label"] in used_tags]})
    ranked = sorted(recommendations, key=lambda item: (-len(item["features"]), -len(item["tags"]), item["name"], item["creatorId"]))
    return {"features": [{"name": name, "examples": examples} for name, _, examples in evidence],
            "recommendations": ranked[:3]}