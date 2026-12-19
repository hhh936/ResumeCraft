# -*- coding: utf-8 -*-
"""事实护栏 CLI：反查改写文本是否"只改说法、没编经历"。

用法：
    echo '{"resume":"...","bullets":[{"after":"..."}],"draft":[{"text":"..."}]}' | python guard.py --stdin
    python guard.py --resume 简历.txt --text "改写后的句子"

两层校验：
  1) 技能层（hard）：改写文本抽取到的技能 - 原文技能 - 原文确实出现的词
     出现 foreign → verified=False + warning。
  2) 措辞层（soft）：技能词查得到的"小升级"——动词强度、新增数字、空话套词。
     只进 style_flags，不改变 verified，但要逐条提示用户确认。

为什么要有第 2 层：把「参与」写成「主导」、把 85% 写成 90%，技能词一个没多，
第 1 层完全查不出，但这比编一个 Kubernetes 更容易在面试追问时露馅。

输出：JSON（stdout），逐条给出 verified / warning / style_flags。
"""
import os
import re
import sys
import json
import argparse

BASE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.join(os.path.dirname(BASE), "core")
sys.path.insert(0, CORE)

from skills import extract_skills, flatten_skills  # noqa: E402

# ---- 措辞层词表 ----

# 动词强度升级对：(原句弱动词, 改写后强动词)。命中即提示"这是不是事实升级"
VERB_ESCALATION = [
    ("参与", "主导"), ("参与", "牵头"), ("参与", "统筹"), ("参与", "负责"),
    ("参与", "推动"), ("参与", "独立"), ("参与", "带领"),
    ("协助", "主导"), ("协助", "负责"), ("协助", "牵头"), ("协助", "统筹"),
    ("配合", "主导"), ("配合", "负责"), ("支持", "主导"), ("支持", "负责"),
    ("了解", "精通"), ("了解", "掌握"), ("熟悉", "精通"),
    ("接触", "负责"), ("接触", "主导"), ("跟进", "主导"),
]

# 空话套词：任何岗位都成立，写进简历等于没写
FLUFF_WORDS = [
    "认真负责", "积极主动", "吃苦耐劳", "团队精神", "团队协作能力强",
    "良好的沟通能力", "沟通能力强", "学习能力强", "抗压能力强",
    "有责任心", "责任心强", "踏实肯干", "热爱学习",
]

# 弱动词开头：简历条目以这些词起手，等于把"我做过"降级成"我参与过"
WEAK_OPENERS = ["负责", "参与", "协助", "配合", "帮助", "支持"]

# 单条改写过长阈值（中文字符）。简历一条 bullet 超过这个长度，
# 招聘方扫读时抓不住结果——不是不能写长，是要能一眼看到数字。
# draft 的 text 是"完整段落"，本来就该比 bullet 长，用同一阈值会 100% 误报，
# 所以分段位：bullet 110，draft 段落 220（超 220 才是真的该拆段）。
MAX_LEN = {"bullet": 110, "draft": 220}


def _numbers(text):
    """抽阿拉伯数字（含小数、百分数）。

    前面紧跟字母的不算：F1、GPT4、P95、ResNet50、Top10 里的数字属于专有名词，
    不是"改写新增的指标"。不加这个负向断言，一条含 F1 的学术简历会被判成
    "出现了原文没有的数字：1"。
    """
    return set(re.findall(r"(?<![A-Za-z])\d+(?:\.\d+)?", str(text or "")))


def _long_lines(a, kind):
    """draft 是一整段多行文本，要按行判断；bullet 直接判断整句。"""
    limit = MAX_LEN.get(kind, 110)
    if kind == "draft":
        lines = [l.strip(" ·-•\t") for l in a.split("\n") if l.strip()]
        bad = [l for l in lines if len(l) > limit]
        return bad
    return [a] if len(a) > limit else []


def style_flags_of(before, after, resume_nums, resume_text, kind="bullet"):
    """措辞层检查：返回 [(code, message), ...]。不影响 verified。"""
    out = []
    a = str(after or "")
    b = str(before or "")

    # 1) 新增数字：改写里出现原文没有的数字
    extra = sorted(_numbers(a) - resume_nums, key=lambda x: (len(x), x))
    if extra:
        out.append((
            "new_number",
            "改写句出现了原文没有的数字：%s。如果这是你估的、或者单位对不上，改回真实数值。"
            % "、".join(extra),
        ))

    # 2) 动词强度升级：原句用弱动词，改写换了强动词
    if b:
        for weak, strong in VERB_ESCALATION:
            if weak in b and strong in a and weak not in a:
                out.append((
                    "verb_upgrade",
                    "原句是「%s」，改写换成了「%s」——这是事实强度升级，请确认你真的到了这个程度，"
                    "否则改回「%s」。" % (weak, strong, weak),
                ))
                break

    # 3) 空话套词（原文没有、改写却加了）
    for w in FLUFF_WORDS:
        if w in a and w not in resume_text:
            out.append(("fluff", "「%s」是任何岗位都成立的空话，写了等于没写，建议换成具体动作。" % w))
            break

    # 4) 弱动词起手：去掉「标签：」前缀后判断
    body = a.split("：", 1)[1].strip() if "：" in a[:12] else a
    for w in WEAK_OPENERS:
        if body.startswith(w):
            out.append((
                "weak_opener",
                "条目以「%s」起手，会被读成「我只打过下手」。换成具体动作（策划/搭建/迭代/定位/压缩…）。" % w,
            ))
            break

    # 5) 过长
    long_ones = _long_lines(a, kind)
    if long_ones:
        out.append((
            "too_long",
            "这条 %d 字，超过 %d 字建议拆成两条或删掉修饰成分，否则 HR 一眼扫过去抓不住结果。"
            % (max(len(x) for x in long_ones), MAX_LEN.get(kind, 110)),
        ))

    return out


def check(resume, bullets, draft, ats_keywords=None):
    """对 bullets[].after 与 draft[].text 做事实校验，原地标注后返回。"""
    resume_empty = not str(resume or "").strip()
    owned = set(flatten_skills(extract_skills(resume)))
    verified_words = set()
    for k in (ats_keywords or []):
        if isinstance(k, dict) and k.get("verify") and k.get("word"):
            word = str(k["word"]).strip()
            # verify 只是建议标记，只有该词确实出现在原文才算用户真有
            if word and word.lower() in resume.lower():
                verified_words.add(word)

    resume_nums = _numbers(resume)

    def foreign_of(text):
        found = set(flatten_skills(extract_skills(str(text or ""))))
        return sorted(found - owned - verified_words)

    flags = []
    style_all = []
    for kind, items, field, before_field in (
        ("bullet", bullets, "after", "before"),
        ("draft", draft, "text", "before"),
    ):
        for i, item in enumerate(items or []):
            if not isinstance(item, dict):
                continue
            foreign = foreign_of(item.get(field))
            ok = not foreign
            if not ok:
                item["warning"] = (
                    "改写%s出现了原文未写过的技能：%s。请确认是否真做过，否则删掉，不要照抄。"
                    % ("句" if kind == "bullet" else "草稿", "、".join(foreign))
                )
            item["verified"] = ok

            styles = style_flags_of(item.get(before_field), item.get(field),
                                    resume_nums, resume, kind)
            if styles:
                item["style_flags"] = [m for _, m in styles]
            style_all.extend({
                "kind": kind, "index": i, "code": c, "message": m,
            } for c, m in styles)

            flags.append({
                "kind": kind, "index": i, "verified": ok,
                "foreign_skills": foreign,
                "warning": item.get("warning", ""),
            })

    out = {
        "all_verified": all(f["verified"] for f in flags) if flags else True,
        "style_clean": not style_all,
        "resume_empty": resume_empty,
        "owned_skills": sorted(owned),
        "checked": len(flags),
        "flags": flags,
        "style_flags": style_all,
        "need_confirm": _need_confirm(flags, style_all, resume_empty),
        "bullets": bullets or [],
        "draft": draft or [],
    }
    # bullets 全部没给 before = 查不了「参与→主导」这类强度升级。
    # 这层最容易在面试露馅，所以必须明确提示，而不是静默返回 style_clean=true。
    bs = [b for b in (bullets or []) if isinstance(b, dict)]
    if bs and all(not str(b.get("before") or "").strip() for b in bs):
        out["hint"] = ("这批 bullet 都没提供 before，动词强度升级（参与→主导/协助→负责）"
                       "查不了。补上原句再跑一次，或人工核对这一项。")
    return out


def _need_confirm(flags, style_all, resume_empty):
    """把两层结果翻译成一句能直接贴进报告的话。"""
    bad = [f for f in flags if not f["verified"]]
    parts = []
    if resume_empty:
        # 没有简历原文时 skills 全为空，任何技能词都会被判 foreign。
        # 这是"没法校验"，不是"你在造假"，必须说清楚，否则会全线误报。
        parts.append("没收到简历原文，技能层无法校验（所有技能都会被当成原文未出现），"
                     "这次结果只能当对照参考——请把简历原文一起传进来。")
    elif bad:
        parts.append("事实层有 %d 条涉及原文未出现的技能，需逐条确认。" % len(bad))
    else:
        parts.append("事实层通过。")
    if style_all:
        parts.append("措辞层有 %d 处待确认（动词强度/新增数字/空话/过长）。" % len(style_all))
    return "".join(parts)


def main():
    ap = argparse.ArgumentParser(description="简历改写事实护栏（只改说法不编经历）")
    ap.add_argument("--stdin", action="store_true", help="从 stdin 读 JSON")
    ap.add_argument("--resume", help="简历文本或 txt 文件路径（非 stdin 模式）")
    ap.add_argument("--text", help="单句改写文本（非 stdin 模式，快速检查）")
    ap.add_argument("--before", help="对应的简历原句；不传则查不出动词强度升级")
    args = ap.parse_args()

    if args.stdin:
        payload = json.load(sys.stdin)
        resume = payload.get("resume", "")
        out = check(resume, payload.get("bullets"), payload.get("draft"),
                    payload.get("ats_keywords"))
    else:
        resume = ""
        if args.resume and os.path.isfile(args.resume):
            with open(args.resume, encoding="utf-8") as f:
                resume = f.read()
        else:
            resume = args.resume or ""
        bullet = {}
        if args.text:
            bullet["after"] = args.text
        if args.before:
            bullet["before"] = args.before
        out = check(resume, [bullet] if bullet else [], [])

    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
