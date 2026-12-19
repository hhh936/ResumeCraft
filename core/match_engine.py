# -*- coding: utf-8 -*-
"""
确定性岗位匹配引擎 —— 产品内"批量投递 / 岗位推荐"专用的可信打分器。

为什么需要它：
    原来用天池数据训练的 TF-IDF + 逻辑回归模型（准确率约 60%）直接给岗位
    打"匹配概率"，结果出现了“熟悉 Java/Spring 的简历，Top1 推荐图书管理员
    80.7%”这种明显失真。根因是数据集标签 satisfied 噪声大，模型学到的
    是“JD 里有'五险一金 / 工作认真 / 学习能力强'就算匹配”，而不是技能匹配。

本模块的做法（可解释、可复现、无随机性）：
    1. 用 skills.py 的技能词典从 JD / 简历中抽取结构化技能；
    2. 按技能类别加权计算 JD 技能覆盖率（硬技能权重高、软技能权重低）；
    3. 叠加去噪后的关键词重合度；
    4. 对“经验不限 / 包食宿 / 看书提升自己”等低质通用岗做降权过滤；
    5. 返回命中技能，作为推荐理由展示给用户。

模型仍在结果页的“四种挑战方式对比”里出现——那是工作量与对比实验的证明，
但不再用它决定给用户看的岗位推荐。
"""
import re

from skills import extract_skills, flatten_skills

# ---------------------------------------------------------------------------
# 噪声词典：在大量低质 JD 里反复出现、对区分岗位没有价值的福利套话
# ---------------------------------------------------------------------------
NOISE_WORDS = set("""
五险一金 员工宿舍 包食宿 包吃住 餐补 交通补助 通讯补贴 年底双薪 带薪年假
法定节假日 周末双休 朝九晚六 节日福利 定期体检 带薪培训 员工旅游 旅游
提成 补助 奖金 底薪 薪资 工资 待遇 福利 假期 年假 婚假 产假 保险
""".split())

# 低质岗位信号：命中越多，越可能是“谁都能投”的通用岗，而非技能岗
LOW_SIGNALS = [
    "经验不限", "无需经验", "有无经验均可", "学历不限", "专业不限", "专业不限制",
    "男女不限", "年龄18", "18-27", "18-30", "18-35", "20-28", "转正",
    "名额有限", "先到先得", "不忙时", "可以看书", "看书提升", "直接上岗",
    "公司同事带领", "应届往届均可", "想转行人士", "长期稳定",
]

# 技能类别权重：硬技能主导匹配，软技能只做微弱加成
CATEGORY_WEIGHT = {
    "编程语言": 1.8,
    "框架与库": 1.6,
    "数据库": 1.4,
    "云平台与运维": 1.3,
    "算法与理论": 1.2,
    "项目经验": 1.0,
    "软技能": 0.25,
}
HARD_CATEGORIES = {"编程语言", "框架与库", "数据库", "云平台与运维", "算法与理论", "项目经验"}

# 中文停用词（匹配关键词时用，比 app.py 的停用词更严，额外去掉福利套话）
STOP = set("""
的 了 和 是 在 我 有 也 就 不 人 都 一 一个 上 中 大 为 与 及 或 这 那 其 之
以 于 对 能 会 要 可 从 等 被 把 并 更 很 最 无 需 熟练 掌握 了解 熟悉 精通
要求 优先 负责 参与 完成 具备 良好 优秀 相关 工作 经验 能力 技能 岗位 职位
公司 年 以上 以下 以及 通过 使用 进行 能够 具有 包括 例如 任职 职责 描述
学历 本科 大专 中专 专科 硕士 年龄 周岁 待遇 薪资 福利 五险一金 员工 法定
""".split())


def _tokens(text: str) -> set:
    """轻量中文分词：2-4 字滑窗 + 英文单词，去停用词与福利词。"""
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[^0-9a-zA-Z\u4e00-\u9fa5]+", " ", text)
    toks = set()
    for seg in text.lower().split():
        if re.fullmatch(r"[a-z0-9+#.]{2,}", seg):
            toks.add(seg)
        for n in (2, 3, 4):
            for i in range(len(seg) - n + 1):
                piece = seg[i:i + n]
                if re.fullmatch(r"[\u4e00-\u9fa5]{2,4}", piece) and piece not in STOP:
                    toks.add(piece)
    return toks - NOISE_WORDS


def _job_low_quality(jd: str) -> float:
    """返回低质程度 0~1，越大越像通用岗。"""
    hits = sum(1 for s in LOW_SIGNALS if s in jd)
    return min(1.0, hits * 0.16)


def score_one(resume: str, jd: str) -> dict:
    """
    对单份简历 + 单条 JD 打分。
    返回 dict：score(0-100) / matched / missing / reason / hard_hit / quality
    """
    r_map = extract_skills(resume)
    j_map = extract_skills(jd)

    # 技能命中复核：某些宽泛别名会产生假阳性（例如"分布式系统设计"的别名
    # 含"分布式"，会把“分布式能源/分布式光伏”误判成分布式系统经验）。
    # 这里对高风险技能做上下文校验，避免把无关岗位推荐给技术简历。
    AMBIGUOUS_CONTEXT = {
        "分布式系统设计": ["分布式系统", "微服务", "distributed", "分布式架构", "分布式集群"],
        "高并发经验": ["高并发", "高吞吐", "性能优化", "qps", "并发量"],
    }
    for _m, _j in ((r_map, resume), (j_map, jd)):
        for cat, names in list(_m.items()):
            for name in list(names):
                needed = AMBIGUOUS_CONTEXT.get(name)
                if needed and not any(k in (_j or "").lower() for k in needed):
                    names.remove(name)
            if not names:
                del _m[cat]

    r_all = flatten_skills(r_map)
    j_all = flatten_skills(j_map)

    # 1) 按类别加权的技能覆盖率
    total_w = 0.0
    hit_w = 0.0
    matched, missing = [], []
    for cat, names in j_map.items():
        w = CATEGORY_WEIGHT.get(cat, 1.0)
        for name in names:
            total_w += w
            if name in r_all:
                hit_w += w
                matched.append(name)
            else:
                missing.append(name)
    coverage = (hit_w / total_w) if total_w else 0.0

    # 2) 关键词重合（仅在技能信号不足时起作用，避免通用词主导）
    r_tok, j_tok = _tokens(resume), _tokens(jd)
    overlap = len(r_tok & j_tok) / max(len(j_tok), 1)
    overlap = min(overlap, 1.0)

    # 3) 硬技能 / 软技能分离——修复"只靠英语六级冲上榜首"的关键
    j_hard, j_soft = set(), set()
    for cat, names in j_map.items():
        (j_hard if cat in HARD_CATEGORIES else j_soft).update(names)
    hard_hit = sorted(j_hard & r_all)
    hard_coverage = (len(hard_hit) / len(j_hard)) if j_hard else None

    if j_hard:
        # 有技术要求：硬技能覆盖率主导(70)，关键词辅助(15)，命中绝对数加成(15)
        # 命中绝对数加成保证"命中5项硬技能"即使覆盖率不是100也能排在只命中1项的前面
        soft_bonus = min(len(j_soft & r_all) * 2, 6)
        hit_bonus = min(len(hard_hit), 5) * 3  # 最多 +15
        base = hard_coverage * 70 + overlap * 15 + hit_bonus + soft_bonus
    else:
        # 只有软技能的岗位（英语/沟通/学习）对技术简历参考价值低
        # 分数封顶 45，绝不允许靠一个"英语六级"冲到推荐前列
        base = min(coverage * 28 + overlap * 17, 45.0)

    # 4) 低质岗位降权
    low = _job_low_quality(jd)
    score = base * (1.0 - 0.55 * low)

    # 没有任何结构化技能命中 → 封顶 35
    if not matched:
        score = min(score, 35.0)

    score = round(max(0.0, min(100.0, score)), 1)

    if score >= 70:
        reason = "技能高度契合：命中 %d 项岗位要求技能" % len(matched)
    elif score >= 50:
        reason = "技能较匹配：命中 %d 项，仍有 %d 项可补强" % (len(matched), len(missing))
    elif score >= 30:
        reason = "部分匹配：核心技术栈重合较少"
    else:
        reason = "技能匹配度低：岗位要求与简历技术栈差异较大"

    return {
        "score": score,
        "matched": sorted(set(matched)),
        "missing": sorted(set(missing)),
        "reason": reason,
        "hard_hit": sorted(set(hard_hit)),
        "quality": round(1.0 - low, 2),
        "coverage": round(coverage, 3),
    }


def rank_jobs(resume: str, jd_list: list, top_k: int = 10) -> list:
    """
    对岗位库逐条打分排序，返回 Top-K。
    过滤掉低质通用岗（quality < 0.5 且无硬技能命中），保证推荐结果专业可信。
    """
    scored = []
    for jd in jd_list:
        if not jd or len(jd) < 30:
            continue
        r = score_one(resume, jd)
        # 低质岗且没有任何硬技能命中 → 不进入推荐
        if r["quality"] < 0.5 and not r["hard_hit"]:
            continue
        scored.append((r, jd))

    scored.sort(key=lambda x: (-x[0]["score"], x[0]["quality"]))
    top = []
    for i, (r, jd) in enumerate(scored[:top_k], 1):
        top.append({
            "rank": i,
            "score": round(r["score"] / 100.0, 3),
            "jd_preview": re.sub(r"\s+", " ", jd)[:160],
            "jd_full": jd,
            "reason": r["reason"],
            "matched": r["matched"][:8],
            "missing": r["missing"][:8],
            "quality": r["quality"],
        })
    return {"top": top, "n_scored": len(scored), "n_total": len(jd_list)}


if __name__ == "__main__":
    resume = "熟悉Java、Spring Boot、MySQL、Redis，有分布式系统和高并发项目经验，熟悉Docker，本科计算机专业，英语六级。"
    demo = [
        "后端开发工程师。精通 Java，熟悉 Spring Cloud 微服务架构，掌握 MySQL/Redis，有分布式系统设计经验。",
        "本图书馆属于公司员工生活广场，福利好，不忙时可以看书提升自己！薪资5000-6500，五险一金，包食宿。负责图书分类摆放。经验不限。",
    ]
    for d in demo:
        print(score_one(resume, d))
