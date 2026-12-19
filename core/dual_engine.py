# -*- coding: utf-8 -*-
"""
双引擎打分器（方案 A 的落地形态）

    匹配引擎  match   —— 回答"人岗配不配"，标签是人工判断（v4 线性模型，见 retrain_match_v4.py）
    成功率引擎 success —— 回答"投了会不会有回音"，标签是 satisfied，CV AUC 0.7417
                         （选填"招聘人数"填写率 20% 的现实预期；全填 0.7514 / 全不填 0.7393）
    综合分    final   —— w × 匹配 + (1-w) × 成功率，w 由 build_composite_calibration.py
                        在人工黄金集上扫出来，**不参与评级**

    为什么现在 w=1.0（综合分＝匹配分）：
        301 条重新标注后，成功率倾向与人工匹配分的 ρ 变成 −0.2305：新标注把
        "配不配"和"岗位会不会回你"彻底分成了两件事。以人工分为目标最优 w=0.95~1.0，
        以 satisfied 为目标最优 w=0，两个目标互斥，不存在能同时讨好的中间权重。
        于是综合分降级为展示用参考值，评级完全由匹配度给出。
        （149 条旧标注时 w=0.75，那是旧口径下的结论，扩标后已被数据推翻。）

为什么拆成两个：
    satisfied 衡量的是企业响应率，与"匹配度"实测零相关（人工黄金集 ρ=-0.018）。
    一个分数没法同时承担两个目标——把匹配做得准，就会牺牲"投得中"的预测；
    拆开之后每个分数都能单独解释，也都对得起自己的标签。

输入是用户自由填写的文本，结构化字段由 extract_engine 抽取（LLM 优先、正则兜底）。
"""
import os
import re
import json
import pickle
import numpy as np

BASE = os.path.dirname(os.path.abspath(__file__))
D = os.path.join(BASE, "data", "天池-人岗匹配")

from extract_engine import extract, edu_level

_MATCH = None
_SUCCESS = None
_META = None


def _load():
    global _MATCH, _SUCCESS, _META
    if _MATCH is None:
        try:
            with open(os.path.join(D, "model_match.pkl"), "rb") as f:
                _MATCH = pickle.load(f)
        except Exception:
            _MATCH = False
    if _SUCCESS is None:
        try:
            with open(os.path.join(D, "model_success.pkl"), "rb") as f:
                _SUCCESS = pickle.load(f)
        except Exception:
            _SUCCESS = False
    if _META is None:
        try:
            with open(os.path.join(D, "match_weights.json"), encoding="utf-8") as f:
                _META = json.load(f)
        except Exception:
            _META = {}
    return _MATCH, _SUCCESS, _META


# ---------------------------------------------------------------------------
# 文本特征（与训练时同一套参数，HashingVectorizer 无状态可精确复现）
# ---------------------------------------------------------------------------
def _text_feats(resume, jd):
    from sklearn.feature_extraction.text import HashingVectorizer
    rh = resume.replace("|", " ")
    jh = jd.replace("|", " ")
    try:
        hv = HashingVectorizer(analyzer="char_wb", ngram_range=(2, 3),
                               n_features=2 ** 18, alternate_sign=False, norm="l2")
        Xe = hv.transform([rh])
        Xd = hv.transform([jh])
        cos = float(Xe.multiply(Xd).sum())
        hw = HashingVectorizer(analyzer="word", token_pattern=r"[^\s|]+",
                               n_features=2 ** 18, alternate_sign=False, norm=None)
        Re = hw.transform([rh]); Re.data[:] = 1
        Rd = hw.transform([jh]); Rd.data[:] = 1
        denom = float(Rd.sum()) or 1.0
        cover = float(Re.multiply(Rd).sum()) / denom
    except Exception:
        cos, cover = 0.0, 0.0
    return cos, min(cover, 1.0)


def _bigram_sim(a, b):
    """类目/标题相似度：期望类目 2-gram 被岗位标题覆盖的比例。"""
    if not a or not b:
        return 0.0
    a, b = str(a), str(b)
    best = 0.0
    for item in re.split(r"[,，/、|\s]+", a):
        if len(item) < 2:
            continue
        gi = {item[i:i + 2] for i in range(len(item) - 1)}
        if not gi:
            continue
        gt = {b[i:i + 2] for i in range(len(b) - 1)}
        best = max(best, len(gi & gt) / len(gi))
    return min(best, 1.0)


def _hard_pass(sr, sj):
    """硬条件达标：学历 / 年限 / 城市。返回 (比例, 明细)"""
    checks = []
    detail = {}

    ru, rr = edu_level(sr.get("highest_degree")), edu_level(sj.get("min_degree"))
    if ru is not None and rr is not None:
        ok = ru >= rr
        checks.append(1.0 if ok else 0.0)
        detail["学历"] = {"ok": ok, "need": sj.get("min_degree"), "have": sr.get("highest_degree")}

    wy, ny = sr.get("work_years"), sj.get("min_years")
    if wy is not None and ny is not None:
        ok = wy >= ny
        checks.append(1.0 if ok else 0.0)
        detail["年限"] = {"ok": ok, "need": ny, "have": wy}

    cy, cj = sr.get("city"), sj.get("city")
    if cy and cj:
        ok = cj in cy or cy in cj
        checks.append(1.0 if ok else 0.0)
        detail["城市"] = {"ok": ok, "need": cj, "have": cy}

    return (float(np.mean(checks)) if checks else 0.5), detail


def _skill_cover(resume, jd, sj):
    """技能覆盖：JD 要求技能里，简历具备的比例。
    优先用 LLM 抽的技能，再并上词典抽取。
    返回 (覆盖率, 命中, 缺失, JD要求数, 简历技能数)"""
    from skills import extract_skills, flatten_skills
    r_set = set(flatten_skills(extract_skills(resume)))
    j_set = set(flatten_skills(extract_skills(jd)))

    for s in (sj.get("required_skills") or []):
        j_set.add(str(s))
    r_low = resume.lower()
    # LLM 抽的必需技能，若简历原文出现即算命中（关键词袋简历常抽不到完整技能）
    for s in (sj.get("required_skills") or []):
        if str(s).lower() in r_low:
            r_set.add(str(s))

    n_resume = len(r_set)
    if not j_set:
        return 0.0, [], [], 0, n_resume
    hit = sorted(j_set & r_set)
    miss = sorted(j_set - r_set)
    return len(hit) / len(j_set), hit[:12], miss[:12], len(j_set), n_resume


# ---------------------------------------------------------------------------
# 招聘人数字段：线上选填输入框 + JD 文本正则兜底
#
# 训练时该字段来自 table2_jd.csv.require_nums（1~1000，覆盖 100%）；
# 线上用户粘贴的 JD 里"招X人"出现率只有 0.66%，所以大多数请求拿不到该字段。
# -9 是"未知"哨兵值：训练时显式加入了一批被屏蔽成 -9 的增广样本，
# 模型学会两种输入模式，用户不填时不会劣化（见 exp_success_req_deploy.py）。
# ---------------------------------------------------------------------------
REQ_MISSING = -9.0
_REQ_PATTERNS = (
    re.compile(r"(?:招聘|招|急招|急聘|招募|诚聘|招收)\s*(\d{1,4})\s*(?:名|人|位)"),
    re.compile(r"(\d{1,4})\s*(?:名|人|位)\s*(?:岗位|职位|名额)"),
    re.compile(r"(?:人数|名额)\s*[:：为]?\s*(\d{1,4})"),
)


def _extract_require_nums(raw, jd_text=""):
    """优先用表单输入，其次从 JD 文本正则抽取，都没有返回 -9（未知）。

    与 train_dual._parse_require_nums 的口径一致：只要 1~1000 的整数，
    "3人""约5名"这类用户输入也能解析出来。越界值一律视为未知。
    """
    if raw is not None and str(raw).strip():
        m = re.search(r"\d+", str(raw).strip())
        if m:
            v = int(m.group())
            if 1 <= v <= 1000:
                return float(v)
    if jd_text:
        for pat in _REQ_PATTERNS:
            m = pat.search(str(jd_text))
            if m:
                v = int(m.group(1))
                if 1 <= v <= 1000:
                    return float(v)
    return REQ_MISSING


# ---------------------------------------------------------------------------
# 成功率特征向量（20 维，顺序必须与 train_dual.SUCCESS_FEATS 一致）
# ---------------------------------------------------------------------------
def _success_vector(sr, sj, cos, cover, exp_len, desc_len, require_nums=None, jd_text=""):
    from train_dual import SUCCESS_FEATS
    edu_u, edu_r = edu_level(sr.get("highest_degree")), edu_level(sj.get("min_degree"))
    work_y, need_y = sr.get("work_years"), sj.get("min_years")
    city_hit = 1.0 if (sr.get("city") and sj.get("city") and
                       (sj["city"] in sr["city"] or sr["city"] in sj["city"])) else 0.0
    type_sim = _bigram_sim(sr.get("expect_job_type"), "%s %s" % (sj.get("job_title") or "", sj.get("job_type") or ""))

    vals = {
        "edu_gap": (edu_u - edu_r) if (edu_u is not None and edu_r is not None) else None,
        "edu_u": edu_u,
        "edu_r": edu_r,
        "year_gap": (work_y - need_y) if (work_y is not None and need_y is not None) else None,
        "work_y": work_y,
        "need_y": need_y,
        "city_hit": city_hit,
        "live_hit": 0.0,          # 产品端没有现居城市，与期望城市同源
        "type_hit": type_sim,
        "title_hit": type_sim,
        "want_min": sr.get("expect_salary_min"),
        "want_max": sr.get("expect_salary_max"),
        "jd_min": sj.get("salary_min"),
        "jd_max": sj.get("salary_max"),
        "is_managerial_num": (1.0 if sj.get("is_managerial") else 0.0) if sj.get("is_managerial") is not None else None,
        "cos": cos,
        "word_cover": cover,
        "exp_len": float(exp_len),
        "desc_len": float(desc_len),
        "require_nums": _extract_require_nums(require_nums, jd_text),
    }
    return [(-1.0 if vals[c] is None else float(vals[c])) for c in SUCCESS_FEATS], vals


def _grade_lines():
    """评级线，由 build_grade_calibration.py 在人工黄金集上标定。
    文件缺失时回退旧手工阈值——宁可分数偏保守，也不能让服务起不来。"""
    try:
        with open(os.path.join(D, "grade_calibration.json"), encoding="utf-8") as f:
            return json.load(f)["thresholds"]
    except Exception:
        return {"SSS": 90.0, "S": 75.0, "A": 60.0, "B": 40.0}


_COMPOSITE = None
_SUCCESS_BASE = None


def _success_base():
    """历史投递的基准率与预测分位表（build_success_diagnosis.py 产出）。
    缺文件时返回空字典，线上退化成只显示原始概率，不报错。"""
    global _SUCCESS_BASE
    if _SUCCESS_BASE is None:
        try:
            with open(os.path.join(D, "success_baseline.json"), encoding="utf-8") as f:
                _SUCCESS_BASE = json.load(f)
        except Exception:
            _SUCCESS_BASE = {}
    return _SUCCESS_BASE


def _success_relative(prob_pct):
    """把"模型概率"翻译成用户能判断的三件事：相对位置、基准、同分段实际回应率。

    为什么必须翻译：成功率引擎的标签是 satisfied（企业是否回应），消融显示它的信号
    有相当一部分来自岗位侧属性/竞争强度，而不是人岗匹配。直接把 0.52 说成"成功率 52%"
    会让用户以为这是对他个人的预测。改成"高于历史投递的百分之多少 + 该分段实际回应率"，
    叙述才和证据一致。
    """
    cfg = _success_base()
    out = {"percentile": None, "base_rate": 46.6, "band_rate": None, "band": None,
           "n_history": None}
    if not cfg:
        return out
    out["base_rate"] = round(float(cfg.get("overall_base_rate", 0.466)) * 100, 1)
    out["n_history"] = cfg.get("n_delivered")
    grid = cfg.get("quantile_grid") or []
    if grid:
        import bisect
        # grid 存的是概率（0~1），传进来的是百分数——不换量纲会让所有人都排到 100 分位
        i = bisect.bisect_right(grid, float(prob_pct) / 100.0) - 1
        out["percentile"] = int(max(0, min(100, round(100.0 * i / (len(grid) - 1)))))
    for c in (cfg.get("calibration_curve") or []):
        lo, hi = float(c.get("lo", 0)), float(c.get("hi", 100))
        if lo <= prob_pct <= hi:
            out["band_rate"] = c.get("actual_rate")
            out["band"] = "%g~%g%%" % (lo, hi)
            break
    return out


def _composite_weight():
    """综合分权重，由 build_composite_calibration.py 标定（网格 + 5 折 + bootstrap）。
    缺文件时回退 0.6/0.4（旧手感值），保证服务可用。"""
    global _COMPOSITE
    if _COMPOSITE is None:
        try:
            with open(os.path.join(D, "composite_calibration.json"), encoding="utf-8") as f:
                cfg = json.load(f)
            w = float(cfg["final_weight"]["w_match"])
            _COMPOSITE = (w, "calibrated(n=%s)" % cfg.get("n", "?"))
        except Exception:
            _COMPOSITE = (0.60, "default")
    return _COMPOSITE


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------
def score(resume, jd, use_llm=True, top_reasons=4, require_nums=None):
    """返回双引擎结果。任何模型缺失时自动降级到规则，不抛异常。

    require_nums：产品端选填的"招聘人数"。不填时先尝试从 JD 文本正则抽取，
    都没有则传 -9（未知）给模型——训练时已显式见过该哨兵值，不会劣化。
    """
    match_model, success_model, meta = _load()

    sr = extract(resume, "resume", use_llm=use_llm)
    sj = extract(jd, "jd", use_llm=use_llm)
    src = "glm" if (sr.get("source") == "glm" and sj.get("source") == "glm") else "rule"

    cos, cover = _text_feats(resume, jd)
    hard, hard_detail = _hard_pass(sr, sj)
    type_sim = _bigram_sim(sr.get("expect_job_type"), "%s %s" % (sj.get("job_title") or "", sj.get("job_type") or ""))
    skill_cov, hit_skills, miss_skills, n_req, n_res_skill = _skill_cover(resume, jd, sj)

    from match_engine import _job_low_quality
    quality = 1.0 - _job_low_quality(jd)

    # ---- 匹配引擎 ----
    # 训练时 cos 是原始值（黄金集范围 0~0.19），推理必须同口径，不能归一化后再喂模型
    cos_for_model = min(cos, 0.20)
    parts = [
        {"key": "hard_pass", "label": "硬条件", "raw": hard,
         "text": _hard_text(hard_detail), "weight": meta.get("importance", {}).get("hard_pass", 0.15)},
        {"key": "skill_cover", "label": "技能覆盖", "raw": skill_cov,
         "text": "命中 %d 项 / 缺失 %d 项" % (len(hit_skills), len(miss_skills)),
         "weight": meta.get("importance", {}).get("skill_cover", 0.35)},
        {"key": "text_cos", "label": "文本相似", "raw": cos_for_model,
         "text": "字符相似度 %.2f" % cos_for_model,
         "weight": meta.get("importance", {}).get("text_cos", 0.35)},
        {"key": "type_sim", "label": "岗位类目", "raw": type_sim,
         "text": "%s → %s" % (sr.get("expect_job_type") or "未填写", sj.get("job_type") or "未知"),
         "weight": meta.get("importance", {}).get("type_sim", 0.15)},
    ]

    # 特征筛选（exp_feature_diag.py）：留一法显示 hard_pass 去掉后 +0.0100、
    #   type_sim 去掉后 +0.0164，均为噪声；只保留 text_cos + skill_cover。
    #   v3 用 GBR 无偏 5 折 CV 0.4817 → 0.5084；v4 换线性模型后 → 0.5413。
    #   顺序必须与 retrain_match_v4.py 的 FEATS = ["skill_cover", "text_cos"] 一致。
    #   hard_pass / type_sim 仍计算并展示给用户作为证据，但不再进入模型输入。
    if match_model:
        X = np.array([[skill_cov, cos_for_model]], dtype=float)
        try:
            p = float(match_model["model"].predict(X)[0])
            # 上限 0.96：避免线性外推给出"满分"（业务上意味着无可改进，不真实）。
            p = min(max(p, 0.02), 0.96)
        except Exception:
            p = 0.412 * skill_cov + 0.588 * (cos_for_model / 0.2)
        match_how = "线性(人工%s条, 2维, OOF ρ %.3f)" % (meta.get("n", "?"), meta.get("cv_rho") or 0)
    else:
        p = 0.412 * skill_cov + 0.588 * (cos_for_model / 0.2)
        match_how = "规则加权(模型缺失, 2维)"

    # 线性模型在黄金集上的输出单调且分层清晰，直接乘 100（与训练标定时同口径）
    match_score = p * (0.55 + 0.45 * quality) * 100
    # 封顶前的原始分：只给阈值标定脚本用。封顶值 = 目标档线下 1 分，
    # 若标定也用封顶后的分，被压到 B-1 的样本会把下一轮的 B 线再往下拖 1 分，
    # 形成"每跑一次阈值降 1 分"的反馈环。线上评级仍用封顶后的 match.score。
    match_score_raw = match_score

    # ---- 业务封顶规则：值由评级线推导，不再硬编码 ----
    # 三条封顶都封到"目标档的顶部（下一档线下 1 分）"，语义是：
    #   "这一项不满足，最多只能拿到某一档的最高分"，而不是拍一个绝对数字。
    # 好处是重新标定阈值时规则自动跟随，不会出现 38 分正好卡在 B 区这样的错配。
    gl = _grade_lines()

    # 业务规则一：JD 明确要求 3 项以上技能，简历一项都没命中 → 最多 C 档
    # 没有这条，硬条件过了的错配简历（如英语老师投后端岗）也能拿“部分匹配”，
    # 而"学历年限够"不等于"能干活"。
    # 额外要求简历里至少抽到 1 项技能：简历原文压根没写技能时，
    # "没命中"是抽取能力的问题，不是候选人的问题，不该按错配处理（会误伤简略简历）。
    if n_req >= 3 and skill_cov <= 0.0 and n_res_skill >= 1:
        match_score = min(match_score, gl["B"] - 1.0)

    # 业务规则二：硬条件不达标要封顶。
    # 模型只学到"硬条件占比越高分越高"，2 年经验投 3-5 年岗位时仍可能给 90+，
    # 但现实中年限/学历卡住就是卡住——这是招聘的第一道闸。
    if hard_detail.get("学历", {}).get("ok") is False:
        match_score = min(match_score, gl["A"] - 1.0)     # 学历不足 → 最多 B 档
    if hard_detail.get("年限", {}).get("ok") is False:
        match_score = min(match_score, gl["S"] - 1.0)     # 年限不足 → 最多 A 档
    if hard_detail.get("城市", {}).get("ok") is False:
        match_score = min(match_score, gl["S"] - 1.0)     # 城市不符 → 最多 A 档

    # ---- 成功率引擎 ----
    vec, raw_vals = _success_vector(sr, sj, cos, cover, len(resume), len(jd),
                                    require_nums=require_nums, jd_text=jd)
    if success_model:
        try:
            Xs = np.array([vec], dtype=np.float32)
            prob = float(success_model["clf"].predict_proba(Xs)[0][1])
            mtr = success_model.get("metrics", {})
            auc_real = float(mtr.get("auc_cv", 0.0))
            auc_full = float(mtr.get("auc_full", auc_real))
            n_wan = mtr.get("n_train", 61000) / 10000.0
            success_how = "HistGB(%.1f万条, AUC %.3f / 填人数 %.3f)" % (n_wan, auc_real, auc_full)
        except Exception:
            prob, success_how = 0.5, "降级为基准值"
    else:
        prob, success_how = 0.5, "模型缺失"

    match_score = round(float(np.clip(match_score, 0, 100)), 1)
    success_pct = round(prob * 100, 1)
    success_rel = _success_relative(success_pct)
    w_match, w_src = _composite_weight()
    final = round(w_match * match_score + (1.0 - w_match) * success_pct, 1)

    reasons = []
    # 硬条件全过、但内容零交集 → 不封顶，只提示。
    # 为什么不像另外几条那样直接封顶：黄金集里满足这个条件的只有 1 条（G007，
    # 人工判 1 分而系统给 64.4），方向是对的；但 n=1 立不住一条业务规则，
    # 而且放宽条件（去掉"硬条件全过"）会误伤 5 条人工判 3 分的真实匹配样本。
    # 所以这里只把风险说出来，不动分数。
    low_overlap = (hard >= 0.999 and skill_cov <= 0.0 and n_req >= 1 and cos < 0.05)
    if low_overlap:
        reasons.append("硬条件都过了，但简历与该岗位几乎没有重合的关键词（技能 0 命中），"
                       "评级可能偏乐观——建议先核对是不是投错了类目")
    if hard_detail.get("学历", {}).get("ok") is False:
        reasons.append("学历未达门槛：岗位要求%s，你填写的是%s" % (
            hard_detail["学历"]["need"], hard_detail["学历"]["have"]))
    if hard_detail.get("年限", {}).get("ok") is False:
        reasons.append("工作年限未达门槛：要求 %s 年，你填写的是 %s 年" % (
            hard_detail["年限"]["need"], hard_detail["年限"]["have"]))
    if hard_detail.get("城市", {}).get("ok") is False:
        reasons.append("城市不一致：岗位在%s，你的期望城市是%s" % (
            hard_detail["城市"]["need"], hard_detail["城市"]["have"]))
    if miss_skills:
        if skill_cov >= 0.75:
            # 命中率已经很高时，剩下的多半是 JD 里的“优先/加分”项，说成"还差"会显得苛刻
            reasons.append("可再加分：" + "、".join(miss_skills[:5]) + "（非硬性要求）")
        else:
            reasons.append("还差这几项技能：" + "、".join(miss_skills[:5]))
    if hit_skills:
        reasons.append("已具备：" + "、".join(hit_skills[:5]))
    if quality < 0.6:
        reasons.append("该岗位含较多“经验不限/包食宿”类描述，可能门槛偏低")

    return {
        "final": final,
        "composite": {"w_match": round(w_match, 2), "w_success": round(1 - w_match, 2),
                      "source": w_src,
                      "note": "综合分仅作展示，不参与评级；权重由 %s 条人工黄金集网格标定。" %
                              (str(w_src).split("n=")[-1].rstrip(")") if w_src else "?")},
        "match": {"score": match_score, "raw_score": round(float(np.clip(match_score_raw, 0, 100)), 1),
                  "how": match_how, "parts": parts,
                  "rho": (meta or {}).get("cv_rho"), "pair_acc": (meta or {}).get("cv_pair_acc")},
        "success": {"score": success_pct, "how": success_how,
                    "baseline": success_rel["base_rate"],
                    "relative": success_rel,
                    "label": "被响应倾向（参考）",
                    "note": ("学的是历史投递中企业是否回应（基准 %.1f%%），"
                             "受岗位热度/竞争强度影响，只作参考，不参与评级。"
                             % success_rel["base_rate"])},
        "structured": {"resume": sr, "jd": sj},
        "source": src,
        "confidence": "high" if src == "glm" else "low",
        "reasons": reasons[:top_reasons + 2],
        "skills": {"matched": hit_skills, "missing": miss_skills},
        "quality": round(quality, 2),
        "caveat": "low_overlap" if low_overlap else None,
    }


def _hard_text(detail):
    if not detail:
        return "未抽取到学历/年限/城市信息"
    bits = []
    for name, d in detail.items():
        bits.append("%s%s" % (name, "✓" if d.get("ok") else "✗"))
    return " · ".join(bits)


if __name__ == "__main__":
    r = "本科，计算机科学与技术，2019年毕业，5年Java后端开发经验，熟悉Spring Boot、MySQL、Redis、Docker，期望在杭州工作，期望薪资20-30K。"
    jd_good = "招聘后端开发工程师，本科及以上学历，3-5年经验，熟悉Java、Spring Cloud、MySQL，有分布式系统经验优先，薪资15-25K，工作地点杭州。"
    jd_bad = "招聘图书管理员，经验不限，学历不限，负责图书分类摆放，不忙时可以看书提升自己，薪资4000-5000，包食宿。"
    for name, j in (("对口岗位", jd_good), ("无关岗位", jd_bad)):
        r1 = score(r, j, use_llm=False)
        print("\n[%s] final=%.1f  匹配=%.1f  成功率=%.1f%%  src=%s" % (
            name, r1["final"], r1["match"]["score"], r1["success"]["score"], r1["source"]))
        for p in r1["match"]["parts"]:
            print("   %-6s %.2f  %s" % (p["label"], p["raw"], p["text"]))
        for s in r1["reasons"]:
            print("   -", s)
