# -*- coding: utf-8 -*-
"""
技能抽取与归一化模块
作用：从简历 / JD 文本中抽出"技能词"，并把同一个技能的不同写法
      （如 JAVA / Java / 熟练使用 Java）归一化成同一个标准名。
这是本项目"软融合 1：技能归因"的核心。

v2（2026-12-01）：修复纯子串匹配造成的假阳性。ASCII 别名加词边界，
高歧义别名加上下文守卫；新增 explain_skills() 供评测与可解释展示。
"""

import io
import json
import os
import re

# ---------------------------------------------------------------------------
# 技能词典：从 core/data/skill_lexicon.json 载入（可编辑、可扩展）
#
# 旧版把 299 条别名硬编码在本文件里：想给设计/法律/医疗类简历补词，就得改代码，
# 还得担心顺手改坏别处；也没法校验"两个技能共用同一个别名"这类必然误判。
# 外置成 JSON 后，词表变成可校验的数据资产：
#     python scripts/lexicon.py --validate        # 结构校验 + 歧义别名检查
#     python scripts/lexicon.py --stats           # 规模与类别概览
#     python scripts/lexicon.py --add-alias 市场营销 --alias 内容营销
#     python scripts/lexicon.py --find "粘贴一段文本"  # 看这段文本会抽出什么
# 结构：{"categories": {类别: {标准名: [别名...]}},
#        "guard": {别名: {"need": [...], "exclude": [...]}}}
# 环境变量 RESUME_LEXICON 可指向另一份词表（整体替换，便于按行业切换）。
#
# 预编译：标准名 -> (类别, [(归一化别名, ASCII 词边界正则或 None, 上下文守卫), ...])
# v2 的修复必须保留：归一化用哨兵 \x00 保住词边界，ASCII 别名加词边界，
# 高歧义别名（cv/tf/分布式）要求上下文佐证——否则 java⊂javascript、ml⊂html 全是假阳性，
# 而技能覆盖率在评级模型里权重很高，地基脏了上层全在拟合噪声。
# ---------------------------------------------------------------------------
_LEXICON_NAME = "skill_lexicon.json"
_LEXICON_DEFAULT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "data", _LEXICON_NAME)


def lexicon_path():
    """词表路径：环境变量 RESUME_LEXICON 优先，否则用 core/data/skill_lexicon.json。"""
    return os.environ.get("RESUME_LEXICON") or _LEXICON_DEFAULT


def load_lexicon(path=None):
    """读取并做最小校验。文件缺失或损坏直接报错——静默降级会让匹配分悄悄算错。"""
    p = path or lexicon_path()
    try:
        with io.open(p, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        raise RuntimeError(
            "找不到技能词表 %s。\n"
            "请确认 core/data/%s 存在，或用环境变量 RESUME_LEXICON 指向自定义词表。"
            % (p, _LEXICON_NAME))
    except ValueError as e:
        raise RuntimeError("技能词表 JSON 解析失败：%s（%s）" % (p, e))
    cats = data.get("categories")
    if not isinstance(cats, dict) or not cats:
        raise RuntimeError("技能词表缺少非空 categories 字段：%s" % p)
    return data


_LEX_RAW = load_lexicon()
SKILL_DICT = _LEX_RAW["categories"]
_ALIAS_GUARD_RAW = _LEX_RAW.get("guard") or {}

_COMPILED = {}
_STD_TO_CAT = {}
_SEP = "\x00"


def _normalize_alias(alias: str) -> str:
    """别名归一化：小写、去首尾空白，分隔符替换为哨兵（不删除，保边界）。"""
    a = str(alias).lower().strip()
    return re.sub(r"[\s\-_/·]+", _SEP, a)


# 守卫的键也要归一化：词表里写 "node.js"，别名归一化后是 "node\x00js"，否则对不上
_ALIAS_GUARD = {_normalize_alias(k): v for k, v in _ALIAS_GUARD_RAW.items()}


def _guard_pass(guard, low_text: str) -> bool:
    """判断一条别名守卫是否放行。guard 为 None / dict / 旧式 tuple。"""
    if not guard:
        return True
    if isinstance(guard, dict):
        need = guard.get("need") or ()
        exclude = guard.get("exclude") or ()
        if need and not any(g in low_text for g in need):
            return False
        if exclude and any(g in low_text for g in exclude):
            return False
        return True
    # 兼容旧式元组：全部当作 need
    return not guard or any(g in low_text for g in guard)


for _cat, _skills in SKILL_DICT.items():
    for _std, _aliases in _skills.items():
        _entries = []
        for _a in _aliases:
            _na = _normalize_alias(_a)
            _guard = _ALIAS_GUARD.get(_na)
            # 只有"不含中文"的别名才用词边界正则（如 java/javascript/cv）；
            # 含中文的别名（如 go语言、机器学习）走紧凑版子串，容忍中英之间的空格。
            if re.search(r"[\u4e00-\u9fa5]", _na):
                _pat = None
            else:
                _pat = re.compile(r"(?<![a-z0-9])" + re.escape(_na) + r"(?![a-z0-9])")
            _entries.append((_na, _pat, _guard))
        _COMPILED[_std] = (_cat, _entries)
        _STD_TO_CAT[_std] = _cat


def _normalize_text(text: str) -> str:
    """归一化：小写；空白/分隔符替换为哨兵，保留词边界供 ASCII 别名判定。"""
    text = (text or "").lower()
    text = re.sub(r"[\s\-_/·、，,;；()（）]+", _SEP, text)
    return text


def extract_skills(text: str) -> dict:
    """
    从一段文本中抽取技能，返回 { 类别: [标准技能名, ...] }。

    命中规则：
      1. ASCII 别名用词边界匹配，前后不得是字母/数字（消除 java⊂javascript 类假阳性）；
      2. 中文别名按子串匹配；
      3. 高歧义别名额外要求原文出现上下文佐证词（消除 CV→计算机视觉、分布式光伏→分布式系统）。
    """
    if not text:
        return {}
    norm = _normalize_text(text)
    compact = norm.replace(_SEP, "")  # 中文别名用紧凑版，容忍 "Go 语言" 这类空格写法
    low = text.lower()
    result = {}
    for std, (cat, entries) in _COMPILED.items():
        for norm_a, pat, guard in entries:
            # ASCII 别名用词边界版（保住 java⊂javascript 的区分力）；
            # 中文/中英混合别名用紧凑版（容忍 "Go 语言" vs "go语言" 的空格差异）
            hit = (pat.search(norm) is not None) if pat else (norm_a.replace(_SEP, "") in compact)
            if not hit:
                continue
            if not _guard_pass(guard, low):
                continue
            result.setdefault(cat, []).append(std)
            break
    return result


def explain_skills(text: str) -> dict:
    """
    可解释性辅助：返回接受/拒绝的命中及原因，供评测脚本与论文方法章节引用。
    """
    if not text:
        return {"accepted": {}, "rejected": []}
    norm = _normalize_text(text)
    compact = norm.replace(_SEP, "")
    low = text.lower()
    accepted, rejected = {}, []
    for std, (cat, entries) in _COMPILED.items():
        for norm_a, pat, guard in entries:
            hit = (pat.search(norm) is not None) if pat else (norm_a.replace(_SEP, "") in compact)
            if not hit:
                continue
            if not _guard_pass(guard, low):
                rejected.append({"skill": std, "alias": norm_a,
                                 "reason": "上下文守卫未通过", "guard": guard})
                continue
            accepted.setdefault(cat, []).append(std)
            break
    return {"accepted": accepted, "rejected": rejected}


def flatten_skills(skill_map: dict) -> set:
    """把 {类别: [技能]} 拍平成技能集合。"""
    s = set()
    for skills in skill_map.values():
        s.update(skills)
    return s


def skill_diff(jd_skills: dict, resume_skills: dict) -> dict:
    """
    计算技能差集归因：返回按类别组织的 { 'matched': {...}, 'missing': {...} }。
    matched = 简历和 JD 都具备；missing = JD 要求但简历没写。
    """
    matched, missing = {}, {}
    for cat, jd_list in jd_skills.items():
        r_set = set(resume_skills.get(cat, []))
        m = [s for s in jd_list if s in r_set]
        miss = [s for s in jd_list if s not in r_set]
        if m:
            matched[cat] = m
        if miss:
            missing[cat] = miss
    return {"matched": matched, "missing": missing}


if __name__ == "__main__":
    demo = "熟悉 Java、Spring Boot 和 MySQL，了解 python 数据分析，有分布式系统经验"
    print("抽取结果：", extract_skills(demo))
