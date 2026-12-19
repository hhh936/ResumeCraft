# -*- coding: utf-8 -*-
"""匹配评分 CLI：输入简历 + JD，输出匹配分、命中/缺失技能、评级证据。

用法：
    python match.py --resume 简历.txt --jd 岗位.txt
    python match.py --resume 简历.txt --jd 岗位.txt --compact
    echo '{"resume":"...","jd":"..."}' | python match.py --stdin
    # 改写后重算：给改写稿，输出 before/after 与逐维变化
    python match.py --resume 简历.txt --jd 岗位.txt --rewrite 改写稿.json --compact

--rewrite 接受两种格式：
    1) JSON {"bullets":[{"before":"原句","after":"改写句"}, ...]}
       —— 在原简历里把 before 替换成 after（找不到的追加到末尾并计入 unmatched）
    2) JSON {"draft":["条目1","条目2"]} 或字符串数组 / 纯文本
       —— 视为追加条目（纯文本则整段替换简历）

输出：JSON（stdout），字段见 references/scoring.md。
纯离线：强制 use_llm=False，不联网、不需要 API key。
"""
import os
import re
import sys
import json
import argparse

BASE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.join(os.path.dirname(BASE), "core")
sys.path.insert(0, CORE)

from dual_engine import score  # noqa: E402
import dual_engine  # noqa: E402
import skills as skill_mod  # noqa: E402

import numpy as np  # noqa: E402

# 档位名称：与 grade_calibration.json 的阈值对齐，仅作展示
GRADE_LABEL = {
    "SSS": "超级优秀", "S": "优秀匹配", "A": "较为匹配",
    "B": "部分匹配", "C": "完全不匹配",
}


def grade_of(match_score):
    """按标定阈值给出档位。阈值文件缺失时回退保守值。"""
    try:
        with open(os.path.join(CORE, "data", "天池-人岗匹配", "grade_calibration.json"),
                  encoding="utf-8") as f:
            th = json.load(f)["thresholds"]
    except Exception:
        th = {"SSS": 90.0, "S": 75.0, "A": 60.0, "B": 40.0}
    for key in ("SSS", "S", "A", "B"):
        if match_score >= th.get(key, 999):
            return key, GRADE_LABEL.get(key, key)
    return "C", GRADE_LABEL["C"]


def read_text(path_or_text):
    """参数既可以是文件路径，也可以直接是文本内容。"""
    if not path_or_text:
        return ""
    if os.path.isfile(path_or_text):
        with open(path_or_text, encoding="utf-8") as f:
            return f.read()
    return path_or_text


def _loads_maybe(text):
    """是 JSON 就解析，否则原样返回（方便直接传一段改写文本）。"""
    s = (text or "").strip()
    if s.startswith("{") or s.startswith("["):
        try:
            return json.loads(s)
        except ValueError:
            return None
    return None


# 标点变体归一：PDF/DOCX 抽出来的引号、破折号常与改写稿不一致
# （原文 “学术编辑助手” vs 简历 "学术编辑助手"）。这里全部映射成 ASCII，
# 每个字符仍然只映射成一个字符，所以归一化后的偏移量可以直接用回原文。
_PUNCT_MAP = str.maketrans({
    "\u201c": '"', "\u201d": '"', "\u2018": "'", "\u2019": "'",
    "\u300c": '"', "\u300d": '"', "\u300e": '"', "\u300f": '"',
    "\uff08": "(", "\uff09": ")", "\uff0c": ",", "\u3002": ".",
    "\uff1a": ":", "\uff1b": ";", "\uff01": "!", "\uff1f": "?",
    "\u3001": ",", "\u2014": "-", "\uff0d": "-", "\uff5e": "~", "\uff05": "%",
})


def _ws_pattern(old):
    """忽略空白与标点变体的匹配正则。"""
    chars = [c for c in old.translate(_PUNCT_MAP) if not c.isspace()]
    return r"\s*".join(re.escape(c) for c in chars) if chars else None


def _ws_replace(text, old, new):
    """把 text 里的 old 换成 new，返回 (新文本, 是否替换成功)。

    三级尝试，避免 PDF 抽取的排版噪声让替换假性失败（失败会被当成"追加"，
    进而让 before/after 的分数变化失真）：
      1) 精确匹配；
      2) 忽略空白匹配（"5 套" vs "5套"）；
      3) 忽略空白 + 标点变体（弯引号/全角括号等）。
    """
    if not old:
        return text, False
    if old in text:
        return text.replace(old, new, 1), True

    pat = _ws_pattern(old)
    if not pat:
        return text, False
    m = re.search(pat, text)
    if not m:
        m = re.search(pat, text.translate(_PUNCT_MAP))
    if m:
        return text[:m.start()] + new + text[m.end():], True
    return text, False


def build_after(resume, rewrite_text):
    """把改写稿拼回简历，返回 (after_text, applied)。

    接受三种形态：已解析的 dict/list（来自 stdin）、JSON 字符串、纯文本。
    applied 说明实际做了什么，避免 agent 误以为全部替换成功：
      mode        replace / append / whole
      replaced    成功替换的条数
      appended    追加的条数
      unmatched   给了 before 但在原文里找不到的（这些会按追加处理）
    """
    if isinstance(rewrite_text, (dict, list)):
        data = rewrite_text
    else:
        data = _loads_maybe(rewrite_text)
    info = {"mode": None, "replaced": 0, "appended": 0, "unmatched": []}
    after = resume

    if isinstance(data, dict) and isinstance(data.get("bullets"), list):
        info["mode"] = "replace"
        leftovers = []
        for b in data["bullets"]:
            if not isinstance(b, dict):
                continue
            new = str(b.get("after") or "").strip()
            if not new:
                continue
            old = str(b.get("before") or "").strip()
            if old:
                after, ok = _ws_replace(after, old, new)
                if ok:
                    info["replaced"] += 1
                    continue
                info["unmatched"].append(old[:40])
            leftovers.append(new)
        if leftovers:
            after = after + "\n" + "\n".join(leftovers)
            info["appended"] = len(leftovers)
        return after, info

    items = None
    if isinstance(data, dict) and isinstance(data.get("draft"), list):
        items = [str(x) for x in data["draft"] if str(x).strip()]
    elif isinstance(data, list):
        items = [str(x) for x in data if str(x).strip()]

    if items:
        info["mode"] = "append"
        info["appended"] = len(items)
        return resume + "\n" + "\n".join(items), info

    # 纯文本：整段替换
    info["mode"] = "whole"
    if isinstance(rewrite_text, (dict, list)):
        info["error"] = "改写稿结构无法识别：需要 {bullets:[{before,after}]}、{draft:[...]} 或纯文本"
        return resume, info
    return (rewrite_text or "").strip(), info


def _parts(result):
    return {p["key"]: p for p in result["match"]["parts"]}


def _model_p(cover, cos):
    """按 dual_engine 的同口径算模型输出 p（只吃 skill_cover 与 text_cos 两维）。

    归因必须用这个函数，不能拿 parts 里展示用的 weight 去乘——那些 weight 只是
    历史重要度元信息，真实打分是 p * 质量系数 * 100，硬条件/岗位类目并未进入模型
    （它们只通过封顶规则起作用）。
    """
    cos = min(float(cos), 0.20)
    model, _, _ = dual_engine._load()
    if model:
        try:
            X = np.array([[float(cover), cos]], dtype=float)
            p = float(model["model"].predict(X)[0])
            return min(max(p, 0.02), 0.96)
        except Exception:
            pass
    return 0.412 * float(cover) + 0.588 * (cos / 0.2)


def compare(resume, jd, rewrite_text):
    """算 before/after，并给出逐维变化与技能增减。

    分数的真实构成：score = p(skill_cover, text_cos) * 质量系数 * 100，再受封顶规则约束。
    所以只对这两维做归因；硬条件/岗位类目单列为"证据"，它们只在触发封顶时改变分数。

    points 用「模型系数 × 质量系数」折算，**不吸收封顶**：
    一旦把封顶吸收进系数，归因之和就会被人为拉成恰好等于 delta，
    capped_or_adjusted 永远为 False——封顶时脚本会误报成"两维都没变"。
    """
    before = score(resume, jd, use_llm=False)
    after_text, applied = build_after(resume, rewrite_text)
    after = score(after_text, jd, use_llm=False)

    pb, pa = _parts(before), _parts(after)
    s_b, s_a = before["match"]["score"], after["match"]["score"]

    cover_b, cover_a = pb["skill_cover"]["raw"], pa["skill_cover"]["raw"]
    cos_b, cos_a = pb["text_cos"]["raw"], pa["text_cos"]["raw"]

    p_b, p_a = _model_p(cover_b, cos_b), _model_p(cover_a, cos_a)
    p_after_skill = _model_p(cover_a, cos_b)
    # 线性模型下两项贡献之和 == p_a - p_b，与顺序无关
    d_skill = p_after_skill - p_b
    d_text = p_a - p_after_skill

    # 理论换算系数：score = p * (0.55 + 0.45*quality) * 100
    # 不含封顶项，所以封顶介入时 sum(points) != delta，可被检测出来。
    quality = float(before.get("quality", 1.0))
    k = (0.55 + 0.45 * quality) * 100.0

    drivers = [
        {"key": "skill_cover", "label": "技能覆盖",
         "before": round(cover_b, 4), "after": round(cover_a, 4),
         "text_before": pb["skill_cover"]["text"], "text_after": pa["skill_cover"]["text"],
         "points": round(d_skill * k, 2)},
        {"key": "text_cos", "label": "文本相似",
         "before": round(cos_b, 4), "after": round(cos_a, 4),
         "text_before": pb["text_cos"]["text"], "text_after": pa["text_cos"]["text"],
         "points": round(d_text * k, 2)},
    ]
    drivers.sort(key=lambda x: abs(x["points"]), reverse=True)

    # 不参与打分、只作证据（触发封顶时才影响分数）
    evidence = []
    for key in ("hard_pass", "type_sim"):
        if key in pb:
            evidence.append({
                "key": key, "label": pb[key]["label"],
                "before": round(pb[key]["raw"], 4), "after": round(pa.get(key, pb[key])["raw"], 4),
                "text_before": pb[key]["text"], "text_after": pa.get(key, pb[key])["text"],
            })

    # 分项之和与总分对不上 = 有封顶规则介入，必须说出来
    explained = round(sum(d["points"] for d in drivers), 2)
    capped = abs(explained - round(s_a - s_b, 2)) > 0.5

    sb_all = skill_mod.flatten_skills(skill_mod.extract_skills(resume))
    sa_all = skill_mod.flatten_skills(skill_mod.extract_skills(after_text))

    return before, after, after_text, applied, {
        "drivers": drivers,
        "evidence": evidence,
        "explained_points": explained,
        "capped_or_adjusted": capped,
    }, {
        "gained": sorted(sa_all - sb_all),
        "lost": sorted(sb_all - sa_all),
    }


def slim(result):
    """裁出 agent 真正需要的字段，避免把训练元信息灌进上下文。"""
    code, label = grade_of(result["match"]["score"])
    return {
        "match_score": result["match"]["score"],
        "grade": code,
        "grade_label": label,
        "success_reference": {
            "score": result["success"]["score"],
            "baseline": result["success"]["baseline"],
            "note": result["success"]["note"],
        },
        "skills": result["skills"],
        "reasons": result["reasons"],
        "quality": result["quality"],
        "structured": result.get("structured", {}),
        "source": result["source"],
        "confidence": result["confidence"],
        "caveat": result.get("caveat"),
        "disclaimer": (
            "匹配分由离线规则/模型给出，仅作相对参考；"
            "成功率是被响应倾向的估计，不参与评级。"
        ),
    }


def slim_compare(before, after, applied, diff, skill_delta):
    """before/after 精简输出（给 agent 用，字段尽量少但够解释）。"""
    b_code, _ = grade_of(before["match"]["score"])
    a_code, _ = grade_of(after["match"]["score"])
    delta = round(after["match"]["score"] - before["match"]["score"], 2)
    return {
        "before": {"match_score": before["match"]["score"], "grade": b_code},
        "after": {"match_score": after["match"]["score"], "grade": a_code},
        "delta": delta,
        "grade_change": ("%s→%s" % (b_code, a_code)) if b_code != a_code else b_code,
        "drivers": diff["drivers"],
        "evidence": diff["evidence"],
        "capped_or_adjusted": diff["capped_or_adjusted"],
        "skills": skill_delta,
        "applied": applied,
        "confidence": after["confidence"],
        "note": _delta_note(delta, diff, applied),
    }


def _delta_note(delta, diff, applied):
    """对分数变化给出诚实的解读，不粉饰、不为涨分找理由。

    最容易讲错的场景：两维都真实上升，但学历/年限/城市不达标把分数封死了，
    delta=0。这时若照抄"两维都不变"，就是把封顶说成了"改写无效"。
    """
    head = ""
    if applied.get("unmatched"):
        head = ("有 %d 条 before 在原文里没找到（已按追加处理），"
                "替换没生效会让分数变化失真，先核对这几条。" % len(applied["unmatched"]))
    if applied.get("error"):
        head = (head + " " + applied["error"]).strip()

    drivers = [d for d in diff.get("drivers", []) if abs(d.get("points", 0)) >= 0.05]
    top = drivers[0] if drivers else None
    capped = bool(diff.get("capped_or_adjusted"))
    changed = [d for d in diff.get("drivers", [])
               if abs(d.get("after", 0) - d.get("before", 0)) >= 1e-4]
    changed_txt = "、".join("%s %.3f→%.3f" % (d["label"], d["before"], d["after"])
                           for d in changed)

    if abs(delta) < 0.05:
        if capped and changed:
            tail = ("分数没动，但不是改写无效：%s 已经变了，只是该岗位的硬条件不达标"
                    "（学历/年限/城市之一），分数被业务封顶规则压在档位线下。"
                    "档位由硬条件决定，措辞改不动它——该补的是硬条件或换岗位，不是继续改句子。"
                    % changed_txt)
        elif changed:
            tail = ("分数没动：%s 有变化，但两维互相抵消（一涨一跌），净效果为零。"
                    "看 drivers 里谁涨谁跌。" % changed_txt)
        else:
            tail = ("分数没动。措辞改写不新增事实，技能覆盖与文本相似都不变时总分必然不动——"
                    "这正常，改写的价值在可读性和关键词显性化，不该拿分数验证。")
    elif delta > 0:
        if top and top["key"] == "skill_cover":
            # 技能覆盖上升 = JD 要求的技能词在改写后变得可见。
            # 这与"用词贴近"是两件事，不能混着说：技能词新增必须过护栏确认原文真有。
            tail = ("涨 %.1f 分，主要来自「技能覆盖」（%+.2f 分，%.2f→%.2f）："
                    "改写让 JD 要求的技能在简历里变得可见了。"
                    "但要先确认这些技能原文真的写过——用 guard.py 核一遍，"
                    "只是把 JD 的词搬进来不算。"
                    % (delta, top["points"], top["before"], top["after"]))
        elif top:
            tail = ("涨 %.1f 分，主要来自「%s」（%+.2f 分）。注意这可能只是改写句更贴近 JD 的用词，"
                    "不代表能力变化；若该维原本就是短板，别把它当成绩。"
                    % (delta, top["label"], top["points"]))
        else:
            tail = "涨 %.1f 分，但没有单一维度解释。" % delta
        if capped:
            tail += " 另外检测到封顶规则介入：理论涨幅比实际更大，实际涨幅被硬条件截断了。"
    else:
        tail = ("降 %.1f 分，主要来自「%s」（%+.2f 分）。常见原因是改写把句子拉长、"
                "稀释了与 JD 的字面重合——不一定是改得差，但要回看这一维。"
                % (abs(delta), top["label"], top["points"])
                if top else "降 %.1f 分，但没有单一维度解释。" % abs(delta))
    return (head + " " + tail).strip()


def main():
    ap = argparse.ArgumentParser(description="简历-JD 匹配评分（离线）")
    ap.add_argument("--resume", help="简历文本或 txt 文件路径")
    ap.add_argument("--jd", help="岗位 JD 文本或 txt 文件路径")
    ap.add_argument("--stdin", action="store_true",
                    help="从 stdin 读 JSON {resume, jd, rewrite?}")
    ap.add_argument("--rewrite", help="改写稿：JSON（bullets/draft）或纯文本")
    ap.add_argument("--compact", action="store_true", help="输出精简结果（推荐给 agent）")
    args = ap.parse_args()

    rewrite = args.rewrite
    if args.stdin:
        payload = json.load(sys.stdin)
        resume, jd = payload.get("resume", ""), payload.get("jd", "")
        rewrite = rewrite or payload.get("rewrite")
    else:
        resume, jd = read_text(args.resume), read_text(args.jd)

    if not resume.strip() or not jd.strip():
        print(json.dumps({"error": "简历和 JD 都不能为空"}, ensure_ascii=False))
        sys.exit(2)

    if rewrite:
        # stdin 里传过来的可能已经是 dict/list，只有字符串才当路径/文本读
        rw = rewrite if isinstance(rewrite, (dict, list)) else read_text(rewrite)
        before, after, after_text, applied, diff, skill_delta = compare(resume, jd, rw)
        delta = round(after["match"]["score"] - before["match"]["score"], 2)
        if args.compact:
            out = slim_compare(before, after, applied, diff, skill_delta)
        else:
            out = {
                "before": slim(before),
                "after": slim(after),
                "after_text": after_text,
                "delta": delta,
                "drivers": diff["drivers"],
                "evidence": diff["evidence"],
                "explained_points": diff["explained_points"],
                "capped_or_adjusted": diff["capped_or_adjusted"],
                "skills": skill_delta,
                "applied": applied,
                "note": _delta_note(delta, diff, applied),
            }
        print(json.dumps(out, ensure_ascii=False, indent=None if args.compact else 2))
        return

    result = score(resume, jd, use_llm=False)
    out = slim(result) if args.compact else result
    print(json.dumps(out, ensure_ascii=False, indent=None if args.compact else 2))


if __name__ == "__main__":
    main()
