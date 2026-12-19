# -*- coding: utf-8 -*-
"""技能词表维护 CLI：校验、查看规模、试抽取、加技能/别名。

用法：
    python scripts/lexicon.py --validate          # 结构校验 + 歧义别名检查（改完词表先跑这个）
    python scripts/lexicon.py --stats             # 类别/技能/别名规模
    python scripts/lexicon.py --find "一段文本"    # 看这段文本会抽出哪些技能
    python scripts/lexicon.py --add-alias 市场营销 --alias 内容营销
    python scripts/lexicon.py --add-skill 职能技能/运营增长 --alias 内容运营 --alias 用户增长
    python scripts/lexicon.py --validate --strict # 把警告也当失败（CI 用）

退出码：0 通过 / 1 有错误（--strict 时警告也算错误）。
"""
import os
import sys
import json
import argparse

BASE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.join(os.path.dirname(BASE), "core")
sys.path.insert(0, CORE)

# skills 延迟加载：--path 指定另一份词表时，必须先把它写进 RESUME_LEXICON
# 再 import，否则 import 阶段就会加载默认词表，--path 对 --find 静默失效。
skills = None


def init_skills(path=None):
    """把 --path / RESUME_LEXICON 落实后再加载抽取模块。"""
    global skills
    if path:
        os.environ["RESUME_LEXICON"] = os.path.abspath(path)
    import skills as _s
    skills = _s
    return _s

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def load_raw(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_raw(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def norm(a):
    return skills._normalize_alias(a)


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------
def validate(data):
    """返回 (errors, warnings)。错误=一定导致抽取错误；警告=可能误判，建议复核。"""
    errors, warnings = [], []
    cats = data.get("categories")
    if not isinstance(cats, dict) or not cats:
        return ["categories 缺失或为空"], []

    alias_owner = {}          # 归一化别名 -> [(类别, 标准名)]
    alias_raw = {}            # 归一化别名 -> 原始写法（报错时好定位）

    for cat, mp in cats.items():
        if not isinstance(mp, dict) or not mp:
            errors.append("类别「%s」下没有任何技能" % cat)
            continue
        for std, aliases in mp.items():
            if not isinstance(aliases, list) or not aliases:
                errors.append("技能「%s/%s」的别名列表为空" % (cat, std))
                continue
            for a in aliases:
                if not isinstance(a, str) or not a.strip():
                    errors.append("技能「%s/%s」含空别名" % (cat, std))
                    continue
                na = norm(a)
                alias_raw.setdefault(na, a)
                alias_owner.setdefault(na, []).append((cat, std))

    # 1) 同一别名挂在多个技能上：两边会同时命中，必然有一边是假的
    for na, owners in sorted(alias_owner.items()):
        if len(owners) > 1:
            uniq = sorted(set(owners))
            if len(uniq) > 1:
                warnings.append(
                    "别名「%s」同时属于 %s——同一段文字会同时抽出这几个技能；"
                    "若其中一个只是另一技能的写法，请删掉这条或加 guard 守卫。"
                    % (alias_raw[na], "、".join("%s/%s" % o for o in uniq)))

    # 2) 中文别名互为子串且属于不同技能：中文走子串匹配，短词一定被长词连坐。
    #    纯字面判定，中文分词歧义会造成误报（如"控制造价"里恰好连续含"制造"二字），
    #    所以这类只作提示，并且若短词已有 exclude 守卫覆盖长词，就不算问题。
    guards0 = data.get("guard") or {}
    chinese = [(na, alias_raw[na], set(alias_owner[na])) for na in alias_owner
               if any("\u4e00" <= ch <= "\u9fa5" for ch in na)]
    chinese.sort(key=lambda x: len(x[0]))
    for i, (na, raw, owners1) in enumerate(chinese):
        for nb, rawb, owners2 in chinese[i + 1:]:
            if na in nb and owners1 != owners2 and not (owners1 & owners2):
                g = guards0.get(raw) or guards0.get(na) or {}
                if any(norm(x) == norm(rawb) for x in (g.get("exclude") or ())):
                    continue          # 已有守卫排除长词，重复命中不成立
                warnings.append(
                    "「%s」是「%s」的连续子串，但分属不同技能（%s vs %s）——"
                    "含「%s」的文本会把两者一起抽出。若是中文分词造成的巧合（如"
                    "「控制造价」里含「制造」二字），可忽略；若真是重复含义，"
                    "请删掉短词或给它加 exclude 守卫。"
                    % (raw, rawb,
                       "、".join("%s/%s" % o for o in sorted(owners1)),
                       "、".join("%s/%s" % o for o in sorted(owners2)), raw))

    # 3) guard 指向了不存在的别名：守卫永远不生效，等于白写
    guards = data.get("guard") or {}
    for gk, gv in guards.items():
        ngk = norm(gk)
        if ngk not in alias_owner:
            warnings.append("guard「%s」没有对应的别名，守卫不会生效（拼写错误？）" % gk)
        if not isinstance(gv, dict) or not (gv.get("need") or gv.get("exclude")):
            errors.append("guard「%s」既没有 need 也没有 exclude，等于空守卫" % gk)

    # 4) ASCII 单字符/极性别名（如 "c"、"r"）几乎必误判
    for na, raw in alias_raw.items():
        if len(na) == 1 and na.isascii() and na.isalpha():
            errors.append("别名「%s」是单个字母，会命中任何含该字母的英文词，请删除或加长" % raw)

    return errors, warnings


def cmd_validate(path, strict):
    data = load_raw(path)
    errors, warnings = validate(data)
    print("词表：%s" % path)
    if errors:
        print("\n[错误 %d]" % len(errors))
        for e in errors:
            print("  ✗", e)
    if warnings:
        print("\n[警告 %d]" % len(warnings))
        for w in warnings:
            print("  ! ", w)
    if not errors and not warnings:
        print("✓ 通过：结构完整，未发现歧义别名")
    elif not errors:
        print("\n✓ 无错误；有 %d 条警告建议逐条复核（不阻断使用，--strict 才判失败）" % len(warnings))
    fail = bool(errors) or (strict and bool(warnings))
    return 0 if not fail else 1


# ---------------------------------------------------------------------------
# 其他子命令
# ---------------------------------------------------------------------------
def cmd_stats(path):
    data = load_raw(path)
    cats = data["categories"]
    n_alias = sum(len(a) for m in cats.values() for a in m.values())
    print("词表：%s" % path)
    print("类别 %d / 技能 %d / 别名 %d / 守卫 %d"
          % (len(cats), sum(len(m) for m in cats.values()), n_alias,
             len(data.get("guard") or {})))
    print()
    for cat, mp in cats.items():
        print("  %-10s %2d 个技能  %3d 别名   %s"
              % (cat, len(mp), sum(len(a) for a in mp.values()),
                 "、".join(list(mp)[:6]) + ("…" if len(mp) > 6 else "")))
    return 0


def cmd_find(text):
    got = skills.extract_skills(text)
    flat = sorted(skills.flatten_skills(got))
    print("抽到 %d 个技能：%s" % (len(flat), "、".join(flat) if flat else "（无）"))
    for cat, lst in got.items():
        print("  [%s] %s" % (cat, "、".join(lst)))
    return 0


def cmd_add_alias(path, std, aliases):
    data = load_raw(path)
    hit = None
    for cat, mp in data["categories"].items():
        if std in mp:
            hit = (cat, mp[std])
            break
    if not hit:
        print("找不到技能「%s」。先用 --stats 看现有技能名，或用 --add-skill 新建。" % std)
        return 1
    existing = {norm(a) for a in hit[1]}
    added = []
    for a in aliases:
        if norm(a) in existing:
            print("跳过（已存在）：%s" % a)
            continue
        hit[1].append(a)
        existing.add(norm(a))
        added.append(a)
    if added:
        save_raw(path, data)
    print("技能「%s」[%s] 新增 %d 个别名：%s（现有 %d 个）"
          % (std, hit[0], len(added), "、".join(added) or "-", len(hit[1])))
    errs, warns = validate(data)
    print("自检：错误 %d / 警告 %d%s"
          % (len(errs), len(warns), "" if not (errs or warns) else "（跑 --validate 看详情）"))
    return 0


def cmd_add_skill(path, cat_std, aliases):
    if "/" not in cat_std:
        print("格式应为 类别/标准名，例如 职能技能/运营增长")
        return 1
    cat, std = cat_std.split("/", 1)
    data = load_raw(path)
    data["categories"].setdefault(cat, {})
    if std in data["categories"][cat]:
        print("技能「%s」已存在，改用 --add-alias 追加别名" % std)
        return 1
    data["categories"][cat][std] = list(aliases or [])
    save_raw(path, data)
    print("已新建技能 %s/%s，别名：%s" % (cat, std, "、".join(aliases or []) or "（空，请补）"))
    errs, warns = validate(data)
    print("自检：错误 %d / 警告 %d" % (len(errs), len(warns)))
    return 0


def main():
    ap = argparse.ArgumentParser(description="技能词表维护（core/data/skill_lexicon.json）")
    ap.add_argument("--path", default=None, help="词表路径（默认 core/data/skill_lexicon.json）")
    ap.add_argument("--validate", action="store_true", help="校验结构与歧义别名")
    ap.add_argument("--strict", action="store_true", help="警告也判失败")
    ap.add_argument("--stats", action="store_true", help="规模统计")
    ap.add_argument("--find", metavar="TEXT", help="试抽取一段文本")
    ap.add_argument("--add-alias", metavar="SKILL", help="给已有技能追加别名")
    ap.add_argument("--alias", action="append", default=[], help="别名，可重复")
    ap.add_argument("--add-skill", metavar="CAT/SKILL", help="新建技能，格式 类别/标准名")
    args = ap.parse_args()

    path = os.path.abspath(args.path) if args.path else None
    if path and not os.path.isfile(path):
        print("词表不存在：%s" % path)
        return 1
    init_skills(path)
    path = path or skills.lexicon_path()
    if not os.path.isfile(path):
        print("词表不存在：%s" % path)
        return 1

    if args.validate:
        return cmd_validate(path, args.strict)
    if args.stats:
        return cmd_stats(path)
    if args.find:
        return cmd_find(args.find)
    if args.add_alias:
        if not args.alias:
            print("--add-alias 需要至少一个 --alias")
            return 1
        return cmd_add_alias(path, args.add_alias, args.alias)
    if args.add_skill:
        return cmd_add_skill(path, args.add_skill, args.alias)

    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
