# 技能词表怎么改

词表是数据，不是代码：`core/data/skill_lexicon.json`。加词、删词、加守卫都不用动 Python。

## 结构

```json
{
  "version": 2,
  "categories": {
    "类别名": {
      "标准技能名": ["别名1", "别名2"]
    }
  },
  "guard": {
    "有歧义的别名": {"need": ["佐证词"], "exclude": ["排除词"]}
  }
}
```

- `categories`：类别 → 标准名 → 别名。**命中任一别名即认为该技能出现**，所以别名要写全写法（`mysql`、`MySQL`、`my sql` 都归一化了，不用重复）。
- 别名统一小写比较；含中文的走子串匹配，纯 ASCII 的走词边界匹配（所以 `java` 不会命中 `javascript`）。
- `guard.need`：命中了这个别名还不够，原文必须**同时出现**其中一个佐证词，才算数。用于 `cv`（简历缩写 vs 计算机视觉）、`tf`（TensorFlow vs 其他缩写）。
- `guard.exclude`：原文出现任一词就**否定**这次命中。用于 `js`（`node.js`/`json` 里的 `js` 不算 JavaScript）、`sql`（`sql server` 不算单独 SQL）。

## 常用命令

```bash
python scripts/lexicon.py --stats                     # 类别/技能/别名规模
python scripts/lexicon.py --validate                  # 结构校验 + 歧义别名检查（改完必跑）
python scripts/lexicon.py --find "JD 里的一句要求"      # 看这段文本能抽出什么
python scripts/lexicon.py --add-alias 市场营销 --alias 内容营销 --alias 品牌投放
python scripts/lexicon.py --add-skill 职能技能/内容运营 --alias 内容策划 --alias 选题
```

`--validate` 会报两类问题：

1. **错误**（必须修）：类别空缺、别名列表为空、空别名、guard 没有 need/exclude、单个字母的 ASCII 别名（如 `c`，会命中任何英文词）。
2. **警告**（多数该修）：同一别名挂在两个技能上（如曾经的 `acm` 同属“数据结构与算法”和“竞赛经历”——文本一出现就同时抽出两个，必有一边是假的）。

中文还有一个**字面陷阱**：短别名是长别名的连续子串、但归属不同技能时，短词一定被连坐。比如“报表”⊂“报表编制”——可给“报表”加 `{"exclude": ["报表编制"]}`。但也要认得出误报：“控制造价”四个字里恰好连续含“制造”二字，这不是歧义，可忽略。

## 什么时候该补词

先跑 `--find` 确认，再动手：

```bash
python scripts/lexicon.py --find "熟悉 Figma，能做交互原型，有视觉规范落地经验"
# 设计类词已经内置，这句现在能抽出"UI与交互设计 / 设计工具 / 视觉与平面设计"
# 只有抽不出时，才需要补：
python scripts/lexicon.py --add-alias 交互设计 --alias 新的工具名
```

**判断标准**：JD 里反复出现、且是这道岗真正区分度所在的能力词，才值得进词表。不要把所有名词都塞进去——词表越泛，`skill_cover` 越没信息量，分数越不可信。

## 换行业时

现有 9 类（编程语言/框架与库/数据库/云平台与运维/算法与理论/项目经验/软技能/职能技能/设计）覆盖 IT、通用职能，以及设计、财会、法律、医护四类行业词。碰到更窄的领域（如教育、建筑细分工种）时：

1. `--find` 抽样几条 JD 要求，看命中率；
2. 命中稀疏就先补一个类别（10~20 个别名即可见效）；
3. 补完 `--validate`，再跑一次 `match.py` 对比分数是否合理；
4. 词表改动会改变分数——如果用户在对比历史结果，要说明这一点。

## 用另一份词表

```bash
# Windows PowerShell
$env:RESUME_LEXICON = "D:\my_lexicon.json"
# bash
export RESUME_LEXICON=/path/to/my_lexicon.json
```

整体替换，不与默认词表合并。适合给特定行业维护独立词表。
