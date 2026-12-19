# -*- coding: utf-8 -*-
"""
结构化画像抽取（方案 B）—— 把人写的简历 / JD 变成可计算的字段。

为什么需要它：
    数据集里有学历、年限、城市、岗位类目、薪资区间等 11 个结构化字段，
    但产品里用户是自由填写文本的，这些字段并不存在。
    直接让大模型"给个匹配分"实测很差（黄金集 ρ 仅 0.20，且从不给 0 分），
    所以改成"让大模型做信息抽取，把主观判断换成可核对的字段"，
    再由确定性规则做匹配——大模型负责读，规则负责算。

设计：
    1. 有 API 且抽取成功 → source="glm"，字段带 evidence（原文片段）
    2. 无 API / 抽取失败 / JSON 不合法 → 正则降级，source="rule"
    3. 结果按 (kind + 文本 hash) 缓存到 data/extract_cache.json，避免重复计费
"""

import os
import re
import json
import hashlib

BASE = os.path.dirname(os.path.abspath(__file__))
CACHE_PATH = os.path.join(BASE, "data", "天池-人岗匹配", "extract_cache.json")

# 学历等级：与数据集 cur_degree_id / min_edu_level 对齐
EDU_LEVEL = {
    "初中": 1, "中技": 2, "高中": 3, "中专": 4, "大专": 5, "专科": 5,
    "本科": 6, "MBA": 6, "EMBA": 6, "硕士": 7, "研究生": 7, "博士": 8,
}

# 正则降级用：常见城市（地级市以上，够覆盖绝大多数简历/JD）
# 岗位类目兜底词典：规则模式（无 API）下从 JD/简历文本识别岗位类目，
# 用于给 dual_engine 的 type_sim 因子提供非零输入，消除 train/serve skew。
# 顺序：越具体的模式放前面，避免"工程师"泛化吞掉"Java开发工程师"。
JOB_TYPE_PATTERNS = [
    ("Java开发", r"java\s*(?:开发|后端|工程师|程序员)|java开发工程师"),
    ("前端开发", r"前端(?:开发|工程师)|web前端|vue开发|react开发"),
    ("后端开发", r"后端(?:开发|工程师)|服务端开发|后台开发"),
    ("算法工程师", r"算法工程师|机器学习工程师|nlp工程师|推荐算法"),
    ("数据分析", r"数据分析(?:师|工程师)?|数据挖掘工程师|商业分析"),
    ("测试工程师", r"测试工程师|软件测试|qa工程师"),
    ("运维工程师", r"运维工程师|系统运维|devops工程师"),
    ("产品经理", r"产品经理|产品专员"),
    ("UI设计", r"ui设计|视觉设计|平面设计|交互设计"),
    ("工程造价", r"工程造价|造价工程师|预算员|土建预算"),
    ("工程管理", r"工程管理|项目经理|施工管理|工程监理"),
    ("财务会计", r"会计|财务(?:专员|主管|经理|助理)|出纳|总账|财务核算"),
    ("人力资源", r"人力资源|hr\b|招聘专员|薪酬专员|人事专员"),
    ("行政管理", r"行政(?:专员|助理|主管|经理)|前台文员|档案管理"),
    ("销售", r"销售(?:代表|专员|经理|顾问)?|业务拓展|客户经理"),
    ("市场营销", r"市场(?:营销|推广|策划|专员)|品牌专员|新媒体运营"),
    ("教师", r"教师|老师|讲师|教务|培训师"),
    ("医护", r"医生|医师|护士|护理|临床|药师"),
    ("餐饮酒店", r"厨师|餐饮服务|酒店管理|前厅|客房服务"),
    ("物流供应链", r"物流|仓储|供应链|采购专员|库存管理"),
    ("法务", r"法务|律师|合同审核|合规专员"),
    ("通用岗", r"客服|文员|助理|店员|服务员|保安|司机|普工|操作工"),
]

CITIES = """北京 上海 广州 深圳 杭州 南京 苏州 成都 重庆 武汉 西安 天津 长沙 郑州 青岛
济南 合肥 福州 厦门 宁波 无锡 东莞 佛山 昆明 沈阳 大连 哈尔滨 长春 石家庄 太原
南昌 贵阳 南宁 海口 兰州 西宁 银川 乌鲁木齐 呼和浩特 拉萨 温州 嘉兴 绍兴 金华
台州 常州 南通 徐州 扬州 镇江 泰州 盐城 淮安 连云港 宿迁 湖州 衢州 丽水 舟山
芜湖 蚌埠 安庆 泉州 漳州 莆田 三明 南平 龙岩 宁德 景德镇 九江 赣州 上饶 宜春
淄博 烟台 潍坊 济宁 临沂 德州 聊城 滨州 菏泽 洛阳 开封 新乡 焦作 许昌 南阳
宜昌 襄阳 荆州 黄石 十堰 株洲 湘潭 衡阳 岳阳 常德 郴州 珠海 中山 惠州 江门
湛江 茂名 肇庆 汕头 韶关 梅州 汕尾 河源 阳江 清远 潮州 揭阳 云浮 桂林 柳州
北海 三亚 绵阳 德阳 宜宾 泸州 遵义 曲靖 大理 丽江 咸阳 宝鸡 渭南 延安 榆林
唐山 保定 廊坊 秦皇岛 邯郸 邢台 沧州 承德 张家口 衡水 大同 临汾 运城 包头
鄂尔多斯 鞍山 抚顺 本溪 丹东 锦州 营口 盘锦 吉林 齐齐哈尔 大庆 牡丹江
香港 澳门 台北 高雄 台中""".split()

RESUME_SCHEMA = {
    "highest_degree": "初中/中技/高中/中专/大专/本科/硕士/博士，未提及填 null",
    "work_years": "累计工作年限，整数；应届生填 0；未提及填 null",
    "city": "现居或期望工作城市名，未提及填 null",
    "expect_job_type": "期望/当前岗位类目，如 Java开发、会计、工程造价，未提及填 null",
    "expect_salary_min": "期望月薪下限（元），未提及填 null",
    "expect_salary_max": "期望月薪上限（元），未提及填 null",
    "skills": ["简历中明确写到的技能名词，只取原文出现过的"],
}

JD_SCHEMA = {
    "job_title": "岗位名称，未提及填 null",
    "job_type": "岗位类目，如 后端开发、会计、工程造价、行政专员",
    "city": "工作城市名，未提及填 null",
    "min_degree": "最低学历要求，未提及或不限填 null",
    "min_years": "最低工作年限，整数；经验不限填 0；未提及填 null",
    "salary_min": "月薪下限（元），未提及填 null",
    "salary_max": "月薪上限（元），未提及填 null",
    "required_skills": ["硬性要求具备的技能，只取 JD 原文出现过的"],
    "bonus_skills": ["优先/加分的技能"],
    "is_managerial": "是否管理岗，true/false，未提及填 null",
}

PROMPT = """你是招聘信息结构化抽取器。请从下面这段{kind}文本中抽取字段。

【文本】
{text}

【输出要求】
只输出一个 JSON 对象，不要输出任何解释。字段定义：
{schema}

规则：
1. 只依据原文，原文没写就填 null 或空数组，绝对不要推测。
2. 薪资统一换算成"元/月"：8k→8000，1.5万→15000，15-20K→15000 和 20000。
3. 年限只填最小要求（"3年以上"→3，"1-3年"→1，"经验不限"→0）。
4. skills 只取原文出现过的技能名词，不要泛化成"编程能力"这类描述。"""


# ---------------------------------------------------------------------------
# 缓存
# ---------------------------------------------------------------------------
_cache = None


def _load_cache():
    global _cache
    if _cache is None:
        try:
            with open(CACHE_PATH, "r", encoding="utf-8") as f:
                _cache = json.load(f)
        except Exception:
            _cache = {}
    return _cache


def _save_cache():
    if _cache is None:
        return
    try:
        os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)
        # 只保留最近 800 条，避免缓存文件无限膨胀
        if len(_cache) > 800:
            for k in list(_cache.keys())[: len(_cache) - 800]:
                _cache.pop(k, None)
        with open(CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump(_cache, f, ensure_ascii=False)
    except Exception:
        pass


def _key(kind, text):
    return kind + ":" + hashlib.md5(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 正则降级
# ---------------------------------------------------------------------------
def _find_degree(text):
    for name in ("博士", "硕士", "研究生", "本科", "大专", "专科", "中专", "高中", "中技", "初中"):
        if name in text:
            return name
    return None


def _find_years(text):
    m = re.search(r"(\d{1,2})\s*(?:-|~|至)\s*(\d{1,2})\s*年", text)
    if m:
        return int(m.group(1))
    m = re.search(r"(\d{1,2})\s*年(?:以上|及以上|\+|以上经验)", text)
    if m:
        return int(m.group(1))
    if re.search(r"经验不限|不限经验|无经验|应届", text):
        return 0
    # "5年Java后端开发经验" / "3年以上相关工作经验" 这类带修饰的写法
    m = re.search(r"(\d{1,2})\s*年[^。；\n\d]{0,10}?经验", text)
    if m and int(m.group(1)) <= 40:
        return int(m.group(1))
    # 由毕业年份倒推（数据年份按 2026 算）
    m = re.search(r"(\d{4})\s*年\s*(?:毕业|参加工作|开始工作|入职)", text)
    if m:
        y = 2026 - int(m.group(1))
        if 0 <= y <= 45:
            return y
    return None


def _find_salary(text):
    """返回 (min, max)，单位元/月。"""
    m = re.search(r"(\d{1,2}(?:\.\d)?)\s*[-~到至]\s*(\d{1,2}(?:\.\d)?)\s*[kK千]", text)
    if m:
        return int(float(m.group(1)) * 1000), int(float(m.group(2)) * 1000)
    m = re.search(r"(\d{1,2}(?:\.\d)?)\s*[-~到至]\s*(\d{1,2}(?:\.\d)?)\s*万", text)
    if m:
        return int(float(m.group(1)) * 10000), int(float(m.group(2)) * 10000)
    m = re.search(r"(\d{4,6})\s*[-~到至]\s*(\d{4,6})\s*元?", text)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.search(r"(\d{1,2}(?:\.\d)?)\s*[kK千]", text)
    if m:
        v = int(float(m.group(1)) * 1000)
        return v, v
    return None, None


def _find_city(text):
    """
    按文本中出现的位置取城市，而不是按预定义列表顺序。

    旧版 `hits = [c for c in CITIES if c in text]; return hits[0]` 有两处错：
      1. 列表顺序优先于文本顺序——"期望杭州、曾在北京" 会返回列表里靠前的北京，
         触发城市封顶，把"想去杭州"误判成"人在北京"；
      2. 无法区分"现居"与"曾住"。
    新版：所有命中按出现位置排序，并优先选择带"期望/现居/目前/工作地"等
    正向语境的城市；"曾在/原籍/老家"等过去语境降权。
    """
    POS = ("期望", "意向", "目标", "现居", "现住", "目前", "现工作", "工作地", "所在地", "落户", "去")
    PAST = ("曾在", "原籍", "老家", "之前在", "曾于", "过去在", " Previously")
    hits = []
    for c in CITIES:
        start = 0
        while True:
            i = text.find(c, start)
            if i < 0:
                break
            ctx = text[max(0, i - 8):i]
            score = 2 if any(k in ctx for k in POS) else (-1 if any(k in ctx for k in PAST) else 0)
            hits.append((-score, i, c))  # 主排序：语境分；次排序：文本位置
            start = i + len(c)
    if not hits:
        return None
    hits.sort()
    return hits[0][2]


def _find_job_type(text, kind="jd"):
    """规则模式岗位类目兜底：JD 取"招聘/岗位：X"后的片段，简历全文找岗位词。"""
    if not text:
        return None
    low = text.lower()
    # JD 常见写法："招聘Java开发工程师"、"岗位：会计"、"职位名称：工程造价"
    m = re.search(r"(?:招聘|岗位名称|职位名称|岗位|职位)\s*[:：是为]?\s*([\u4e00-\u9fa5a-zA-Z0-9+/ ]{2,20})", text)
    head = m.group(1) if m else ""
    for label, pat in JOB_TYPE_PATTERNS:
        if re.search(pat, low):
            return label
    if head:
        for label, pat in JOB_TYPE_PATTERNS:
            if re.search(pat, head.lower()):
                return label
    return None


def rule_extract_resume(text):
    smin, smax = _find_salary(text)
    return {
        "highest_degree": _find_degree(text),
        "work_years": _find_years(text),
        "city": _find_city(text),
        "expect_job_type": _find_job_type(text, "resume"),
        "expect_salary_min": smin,
        "expect_salary_max": smax,
        "skills": [],
        "source": "rule",
    }


def rule_extract_jd(text):
    smin, smax = _find_salary(text)
    return {
        "job_title": None,
        "job_type": _find_job_type(text, "jd"),
        "city": _find_city(text),
        "min_degree": _find_degree(text),
        "min_years": _find_years(text),
        "salary_min": smin,
        "salary_max": smax,
        "required_skills": [],
        "bonus_skills": [],
        "is_managerial": None,
        "source": "rule",
    }


# ---------------------------------------------------------------------------
# 归一化
# ---------------------------------------------------------------------------
def _to_int(v, lo=None, hi=None):
    if v is None:
        return None
    try:
        if isinstance(v, str):
            v = v.strip().replace("年", "").replace("元", "").replace(",", "")
            if not v or v in ("null", "无", "不限", "-"):
                return None
        n = int(float(v))
        if lo is not None and n < lo:
            return None
        if hi is not None and n > hi:
            return None
        return n
    except Exception:
        return None


def _clean_str(v):
    if v is None:
        return None
    s = str(v).strip()
    if not s or s.lower() in ("null", "none", "nan", "未提及", "不限", "-"):
        return None
    return s[:40]


def _norm(kind, d):
    out = dict(d or {})
    if kind == "resume":
        out["highest_degree"] = _clean_str(out.get("highest_degree"))
        out["work_years"] = _to_int(out.get("work_years"), 0, 60)
        out["city"] = _clean_str(out.get("city"))
        out["expect_job_type"] = _clean_str(out.get("expect_job_type"))
        out["expect_salary_min"] = _to_int(out.get("expect_salary_min"), 0, 200000)
        out["expect_salary_max"] = _to_int(out.get("expect_salary_max"), 0, 200000)
        out["skills"] = [str(s)[:24] for s in (out.get("skills") or []) if s][:30]
    else:
        out["job_title"] = _clean_str(out.get("job_title"))
        out["job_type"] = _clean_str(out.get("job_type"))
        out["city"] = _clean_str(out.get("city"))
        out["min_degree"] = _clean_str(out.get("min_degree"))
        out["min_years"] = _to_int(out.get("min_years"), 0, 30)
        out["salary_min"] = _to_int(out.get("salary_min"), 0, 200000)
        out["salary_max"] = _to_int(out.get("salary_max"), 0, 200000)
        out["required_skills"] = [str(s)[:24] for s in (out.get("required_skills") or []) if s][:30]
        out["bonus_skills"] = [str(s)[:24] for s in (out.get("bonus_skills") or []) if s][:20]
        im = out.get("is_managerial")
        out["is_managerial"] = im if isinstance(im, bool) else None
    return out


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------
def extract(text, kind="jd", use_llm=True):
    """kind = 'resume' | 'jd'。返回结构化 dict，永不为 None。"""
    text = (text or "").strip()
    fallback = rule_extract_resume(text) if kind == "resume" else rule_extract_jd(text)
    if len(text) < 8:
        return fallback

    if not use_llm:
        return fallback

    cache = _load_cache()
    k = _key(kind, text)
    if k in cache:
        return cache[k]

    try:
        from llm_client import get_api_key, _call_zhipu, _extract_json
    except Exception:
        return fallback

    api_key = get_api_key()
    if not api_key:
        return fallback

    schema = RESUME_SCHEMA if kind == "resume" else JD_SCHEMA
    schema_txt = json.dumps(schema, ensure_ascii=False, indent=1)
    prompt = PROMPT.format(kind="简历" if kind == "resume" else "岗位 JD",
                           text=text[:2500], schema=schema_txt)
    try:
        raw = _call_zhipu(prompt, api_key, timeout=25)
        d = _extract_json(raw)
        d["source"] = "glm"
        # LLM 漏字段时，用正则补齐（比 null 更有用）
        for key, val in fallback.items():
            if key == "source":
                continue
            if d.get(key) in (None, [], ""):
                if val not in (None, [], ""):
                    d[key] = val
        out = _norm(kind, d)
        cache[k] = out
        _save_cache()
        return out
    except Exception:
        fallback["fallback_reason"] = "大模型抽取失败，已用正则降级"
        return fallback


def edu_level(name):
    """学历名 → 等级数字，未知返回 None。"""
    if not name:
        return None
    name = str(name)
    for k, v in EDU_LEVEL.items():
        if k in name:
            return v
    return None


if __name__ == "__main__":
    r = "本科，计算机科学与技术，2019年毕业，5年Java后端开发经验，熟悉Spring Boot、MySQL、Redis、Docker，期望在杭州工作，期望薪资20-30K。"
    j = "招聘后端开发工程师，本科及以上学历，3-5年经验，熟悉Java、Spring Cloud、MySQL，有分布式系统经验优先，薪资15-25K，工作地点杭州。"
    print(json.dumps(extract(r, "resume", use_llm=False), ensure_ascii=False, indent=2))
    print(json.dumps(extract(j, "jd", use_llm=False), ensure_ascii=False, indent=2))
