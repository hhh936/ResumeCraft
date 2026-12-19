# -*- coding: utf-8 -*-
"""自检：验证词表、匹配、护栏、回算四块是否都正常。

    python scripts/selftest.py        # 全绿退出码 0，否则 1

不需要任何外部文件，全部用内置样例，适合 clone 后先跑一遍。
"""
import io
import json
import os
import subprocess
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(BASE)
PY = sys.executable
MATCH = os.path.join(BASE, "match.py")
GUARD = os.path.join(BASE, "guard.py")
LEX = os.path.join(BASE, "lexicon.py")

RESUME = ("本科，计算机科学与技术，2019 年毕业。5 年 Java 后端开发经验，"
          "熟悉 Spring Boot、MySQL、Redis、Docker，主导过订单系统重构，"
          "把支付成功率从 82% 优化到 94%。期望杭州，期望薪资 20-30K。")
JD = ("招聘后端开发工程师，本科及以上学历，3-5 年经验，"
      "熟悉 Java、Spring Cloud、MySQL，有分布式系统经验优先，工作地点杭州。")

fails = []


def ck(name, ok, detail=""):
    print(("PASS  " if ok else "FAIL  ") + name + (("  | " + str(detail)[:200]) if detail else ""))
    if not ok:
        fails.append(name)


def run(script, args, stdin=None):
    return subprocess.run([PY, script] + args, capture_output=True, text=True,
                          encoding="utf-8", input=stdin)


def main():
    # 1) 词表结构
    r = run(LEX, ["--validate"])
    ck("词表校验无错误", "[错误" not in r.stdout and r.returncode == 0,
       (r.stdout or r.stderr)[:140])
    ck("词表可被加载", "类别" in run(LEX, ["--stats"]).stdout)

    # 2) 匹配
    r = run(MATCH, ["--resume", RESUME, "--jd", JD, "--compact"])
    ck("匹配脚本可运行", r.returncode == 0, r.stderr[:160])
    if r.returncode == 0:
        d = json.loads(r.stdout)
        ck("匹配分在合理区间", 50 <= d["match_score"] <= 100, d["match_score"])
        matched = d["skills"]["matched"]
        flat = matched if isinstance(matched, list) else [
            s for lst in matched.values() for s in lst]
        ck("命中 Java 类技能", any(("Spring" in s) or ("MySQL" in s) for s in flat), flat)
        ck("低置信度有标注", d["confidence"] in ("low", "high"), d["confidence"])

    # 3) 事实护栏：诚实改写通过、编造技能被拦
    honest = json.dumps({
        "resume": "5 年 Java 后端，熟悉 Spring Boot、MySQL、Redis，把支付成功率从 82% 优化到 94%",
        "bullets": [{"after": "用 Redis 缓存热点数据并优化索引，把支付成功率从 82% 提升到 94%"}],
    }, ensure_ascii=False)
    r = run(GUARD, ["--stdin"], stdin=honest)
    d = json.loads(r.stdout) if r.returncode == 0 else {}
    ck("护栏放行诚实改写", d.get("all_verified") is True, r.stderr[:160])

    cheat = json.dumps({
        "resume": "5 年 Java 后端，熟悉 MySQL",
        "bullets": [{"after": "主导 Kubernetes 集群迁移，落地 Service Mesh 灰度发布"}],
    }, ensure_ascii=False)
    r = run(GUARD, ["--stdin"], stdin=cheat)
    d = json.loads(r.stdout) if r.returncode == 0 else {}
    ck("护栏拦住编造技能", d.get("all_verified") is False, d.get("need_confirm", "")[:120])

    # 4) 改写前后回算：替换生效、归因自洽、delta=0 时诚实说明
    import tempfile
    tmp = tempfile.mkdtemp()
    rw = os.path.join(tmp, "rw.json")
    io.open(rw, "w", encoding="utf-8").write(json.dumps({
        "bullets": [{"before": "把支付成功率从 82% 优化到 94%",
                     "after": "通过缓存与索引优化，把支付成功率从 82% 提升到 94%"}]
    }, ensure_ascii=False))
    r = run(MATCH, ["--resume", RESUME, "--jd", JD, "--rewrite", rw, "--compact"])
    ck("回算脚本可运行", r.returncode == 0, r.stderr[:200])
    if r.returncode == 0:
        d = json.loads(r.stdout)
        ck("回算替换生效", d["applied"]["replaced"] == 1 and not d["applied"]["unmatched"],
           d["applied"])
        s = sum(x["points"] for x in d["drivers"])
        ck("归因之和等于分差", abs(s - d["delta"]) < 0.06, "sum=%s delta=%s" % (s, d["delta"]))
        ck("驱动项只有两维", {x["key"] for x in d["drivers"]} == {"skill_cover", "text_cos"},
           [x["key"] for x in d["drivers"]])

    same = os.path.join(tmp, "same.json")
    io.open(same, "w", encoding="utf-8").write(json.dumps({
        "bullets": [{"before": "Redis", "after": "Redis"}]
    }, ensure_ascii=False))
    r = run(MATCH, ["--resume", RESUME, "--jd", JD, "--rewrite", same, "--compact"])
    if r.returncode == 0:
        d = json.loads(r.stdout)
        ck("同文改写 delta=0", abs(d["delta"]) < 0.05, d["delta"])
        ck("delta=0 时如实说明", "分数没动" in d.get("note", ""), d.get("note", "")[:100])

    # 5) 非零涨分：归因必须自洽，且涨分原因要按维度分开说
    RES3 = "5 年 Java 后端，熟悉 MySQL，做过订单系统。"
    JD3 = "招聘 Java 工程师，熟悉 Spring Cloud、Kafka、Redis、MySQL，负责高并发交易链路。"
    gain = os.path.join(tmp, "gain.json")
    io.open(gain, "w", encoding="utf-8").write(json.dumps({
        "bullets": [{"before": "做过订单系统",
                     "after": "用 Spring Cloud、Kafka、Redis 搭建订单交易链路，支撑高并发场景"}]
    }, ensure_ascii=False))
    r = run(MATCH, ["--resume", RES3, "--jd", JD3, "--rewrite", gain, "--compact"])
    if r.returncode == 0:
        d = json.loads(r.stdout)
        s = sum(x["points"] for x in d["drivers"])
        ck("非零涨分归因之和等于分差", abs(s - d["delta"]) < 0.06,
           "sum=%s delta=%s" % (round(s, 2), d["delta"]))
        ck("未封顶时 capped=False", d["capped_or_adjusted"] is False, d["capped_or_adjusted"])
        ck("技能覆盖驱动的涨分不误说成'用词贴近'",
           "技能覆盖" in d["note"] and "用词" not in d["note"], d["note"][:100])

    # 6) 封顶场景：两维真实上升但被学历封顶压住，必须标记 capped 而不是说"两维没变"
    RES2 = ("本科，计算机科学与技术，3 年 Java 开发经验，熟悉 Spring Boot、MySQL。"
            "参与订单系统开发，把接口响应时间从 800ms 降到 300ms。")
    JD2 = ("招聘高级后端工程师，硕士及以上学历，5 年以上经验，"
           "熟悉 Java、Spring Cloud、Kafka、Redis、分布式系统，负责高并发交易链路设计。")
    cap = os.path.join(tmp, "cap.json")
    io.open(cap, "w", encoding="utf-8").write(json.dumps({
        "bullets": [{"before": "参与订单系统开发",
                     "after": "负责订单系统核心链路开发，用 Spring Cloud、Kafka、Redis 做分布式改造"}]
    }, ensure_ascii=False))
    r = run(MATCH, ["--resume", RES2, "--jd", JD2, "--rewrite", cap, "--compact"])
    if r.returncode == 0:
        d = json.loads(r.stdout)
        ck("封顶场景被标记", d.get("capped_or_adjusted") is True, d.get("capped_or_adjusted"))
        ck("封顶时不误报'两维不变'",
           ("封顶" in d.get("note", "")) and ("都不变" not in d.get("note", "")),
           d.get("note", "")[:160])

    # 7) 措辞层回归：draft 段落不误报过长、F1 不误报新数字
    long_para = ("教育背景：智能科学与技术专业本科，GPA 3.6/4.0，主修机器学习、数据结构与算法、"
                 "自然语言处理等课程，毕业设计为基于预训练模型的文本分类系统，独立完成数据清洗、"
                 "特征构造与模型调优全流程，最终在自建测试集上把 F1 从 0.72 提升到 0.86。")
    r = run(GUARD, ["--stdin"], json.dumps(
        {"resume": "GPA 3.6/4.0，F1 从 0.72 提升到 0.86",
         "draft": [{"section": "教育背景", "text": long_para}]}, ensure_ascii=False))
    d = json.loads(r.stdout) if r.returncode == 0 else {}
    codes = [f["code"] for f in d.get("style_flags", [])]
    ck("draft 长段落不误报过长", "too_long" not in codes, codes)
    ck("F1/GPT4 类不误报新数字", "new_number" not in codes, codes)

    # 8) 单句模式带 before 必须抓出动词强度升级
    rp = os.path.join(tmp, "r.txt")
    io.open(rp, "w", encoding="utf-8").write("参与竞品分析并产出周报，协助优化 badcase 流程")
    r = run(GUARD, ["--resume", rp, "--before", "参与竞品分析并产出周报",
                    "--text", "主导竞品分析并产出周报"])
    d = json.loads(r.stdout) if r.returncode == 0 else {}
    ck("单句模式抓出动词升级",
       "verb_upgrade" in [f["code"] for f in d.get("style_flags", [])],
       [f["code"] for f in d.get("style_flags", [])])

    # 9) 没传简历原文时必须明说"没法校验"，而不是判一堆造假
    r = run(GUARD, ["--stdin"], json.dumps(
        {"draft": [{"text": "熟悉 Java 与 MySQL"}]}, ensure_ascii=False))
    d = json.loads(r.stdout) if r.returncode == 0 else {}
    ck("缺简历时给出 resume_empty 提示",
       d.get("resume_empty") is True and "没收到简历原文" in d.get("need_confirm", ""),
       d.get("need_confirm", "")[:80])

    # 10) --path 指定的词表要对 --find 生效
    lex = os.path.join(tmp, "lex.json")
    io.open(lex, "w", encoding="utf-8").write(json.dumps(
        {"version": 2, "categories": {"测试类": {"量子纠缠工程": ["量子纠缠"]}}, "guard": {}},
        ensure_ascii=False))
    r = run(LEX, ["--path", lex, "--find", "做过量子纠缠相关项目"])
    ck("--path 对 --find 生效", "量子纠缠工程" in r.stdout, (r.stdout or r.stderr)[:100])

    print("\n%s（%d 项失败）" % ("全绿" if not fails else "有失败", len(fails)))
    if fails:
        print("失败项：" + "、".join(fails))
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
