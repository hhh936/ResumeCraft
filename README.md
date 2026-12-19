# ResumeCraft: Resume & Interview Coach

招聘方扫一份简历通常只有几秒，很多人却把最做过的写成了最不起眼的。这个工具做两件事：先看清楚一份简历离某个岗位到底差多少，再把已经做过的事改写成对方看得懂的样子——不改经历，只改说法。

它是一套可以直接装进 WorkBuddy / CodeBuddy 的技能包（内部名 `resume-match-coach`），也能当普通 Python 脚本跑。给一份简历和一个岗位 JD，它返回匹配分、命中与缺失的技能、逐条改写意见和一份能用的人才草稿；改写完还能重算一遍分数，看变化来自哪里。全部离线运行，不联网，不需要 API key。

## 能做什么

- **匹配诊断**：离线模型给出 0-100 的匹配分和档位，列出命中、缺失的技能和对应的证据。分怎么来的、哪一维拉高拉低都会说明，不会只甩一个数字。
- **针对性改写**：按 JD 逐条给改写意见（原文 → 改写句 → 为什么这么改），再拼成一份可直接复制的完整草稿。技能词前置、结果带数字、笼统的地方补具体，都按 JD 真正要求的东西来。
- **改写前后回算**：把改写稿拼回原简历重算分，输出“改前 X → 改后 Y”和变化来自哪一维。只对真正参与打分的技能覆盖、文本相似归因，学历、年限这类硬条件不冒充加分项；分数没动也会如实说明原因。
- **可编辑技能词表**：`core/data/skill_lexicon.json`，现在收了 9 类 / 98 技能 / 441 别名 / 9 组歧义守卫（准确数跑 `--stats` 看）。覆盖 IT、通用职能，以及设计、财会、法律、医护四类行业词。换行业直接加词不用改代码，附带的校验器能抓出“同一个别名挂在两个技能上”这类必然误判。
- **事实护栏（两层）**：
  - 技能层：反查改写文本，标出原文没写过的技能（比如简历里没有、改写却冒出个 Kubernetes）；
  - 措辞层：抓技能词查不出来的“说大”——动词强度升级（参与→主导）、编造数字（82%→94%）、空话套词（沟通能力强）、弱动词起手、单条过长。

改写的分寸由一条红线管着：只重组和强调原文已有的事实，JD 要求但简历没有的东西只能进补强方向，绝不写进草稿当成经历。这件事脚本负责兜底，具体怎么改由调用它的大模型来写。

## 安装

先安装 Python 3 与依赖：

```bash
pip install -r requirements.txt
```

然后把本目录整个放到你的 skills 目录：

- **从 GitHub 安装**：`git clone https://github.com/hhh936/ResumeCraft.git`，把克隆得到的目录（含 `SKILL.md` / `scripts/` / `core/` / `references/`）放到 `~/.workbuddy/skills/resume-match-coach/`。
- WorkBuddy / CodeBuddy 用户级：`~/.workbuddy/skills/resume-match-coach/`
- 项目级：`<项目>/.workbuddy/skills/resume-match-coach/`

重启后即可通过自然语言触发（“帮我看看这份简历和这个岗位匹配吗”“针对这个 JD 改简历”）。

命令行脚本也可直接用 Python 运行，与 Skill 宿主无关：

```bash
python scripts/match.py --resume 简历.txt --jd 岗位.txt --compact
python scripts/guard.py --stdin < guard_input.json
python scripts/lexicon.py --stats
python scripts/selftest.py
```

## 依赖

- Python 3，需 `numpy`、`sklearn`：`pip install numpy scikit-learn`
- 无需联网、无需 API key。所有模型和校准数据已随包附带（约 1MB）。

## 目录结构

```
resume-match-coach/
├── SKILL.md              触发词、四步工作流、agent 改写纪律
├── README.md
├── LICENSE               MIT 许可证
├── requirements.txt      Python 依赖（numpy、scikit-learn）
├── scripts/
│   ├── match.py          匹配评分 CLI（JSON in/out），支持 --rewrite 前后回算
│   ├── guard.py          事实护栏 CLI（技能层 + 措辞层）
│   ├── lexicon.py        技能词表维护（校验/统计/试抽/加词）
│   └── selftest.py       自检：词表、匹配、护栏、回算四块一次跑完
├── core/                 纯计算模块（从简历匹配项目抽取）
│   ├── skills.py         技能抽取（词表从 JSON 载入）
│   ├── extract_engine.py 结构化字段正则抽取（离线）
│   ├── match_engine.py   岗位质量判定
│   ├── dual_engine.py    双引擎评分主逻辑
│   ├── train_dual.py     仅含 SUCCESS_FEATS 常量的轻量替身
│   └── data/
│       ├── skill_lexicon.json   技能词表（可编辑）
│       └── 天池-人岗匹配/        pkl 模型 + 校准表
└── references/
    ├── scoring.md        评分口径、回算字段与解释纪律
    ├── coach_method.md   逐条改写方法论（agent 生成前必读）
    └── lexicon.md        词表结构与扩词方法
```

## 自检

```bash
python scripts/selftest.py
```

24 项检查，覆盖词表校验、匹配评分、护栏放行/拦截、回算归因自洽（含非零涨分）、封顶场景识别、措辞层边界（draft 长段落、F1/GPT4 类数字）、单句模式动词升级、`--path` 词表切换。全绿退出码 0。

## 已知边界（用它之前先知道）

- **词表有覆盖边界**：9 类 / 98 技能 / 441 别名，含 IT、通用职能和设计、财会、法律、医护四类常见行业词。碰到更窄的领域（比如某个冷门工种），先用 `python scripts/lexicon.py --find "JD 里的一句要求"` 试抽一下；抽不出再按 `references/lexicon.md` 补词，别硬解释一个空结果。词表抽不出技能时，分数基本只剩学历和年限在动。
- **软性岗位分数不可当结论**：JD 全是职责描述 + 责任心/沟通/抗压时抽不出硬技能，分数接近“学历是否达标”。报告里必须降权，结论靠逐条语义对照。
- **封顶会吃掉涨幅**：学历/年限/城市不达标时分数有上限，改写让两维都上升，`delta` 仍可能是 0。这时输出会标 `capped_or_adjusted=true` 并说明原因——不要读成“改写无效”。
- **跨 JD 分数不能比大小**：文本相似度依赖 JD 措辞本身，多岗位只能各自给档位和缺口。
- **机器只兜确定性部分**：“这句话像不像真做过”仍需 agent 自己过一遍。

## 常用命令

```bash
# 匹配
python scripts/match.py --resume 简历.txt --jd 岗位.txt --compact
# 改写后回算
python scripts/match.py --resume 简历.txt --jd 岗位.txt --rewrite 改写稿.json --compact
# 事实护栏（长文本走文件重定向，别用 echo）
python scripts/guard.py --stdin < guard_input.json
# 单句快查（--before 必带，否则查不出“参与→主导”）
python scripts/guard.py --resume 简历.txt --before "原句" --text "改写句"
# 词表
python scripts/lexicon.py --validate
python scripts/lexicon.py --find "熟悉 Figma，能做交互原型"
python scripts/lexicon.py --path 另一份词表.json --find "同一句话"
```

## 输入输出示例

输入：一份简历文本和一个岗位 JD 文本（可用 `--resume` / `--jd` 传文件路径，或用 `--stdin` 传 JSON）。

```bash
python scripts/match.py --stdin --compact <<'EOF'
{"resume": "本科，计算机科学与技术，2019 年毕业。5 年 Java 后端开发经验，熟悉 Spring Boot、MySQL、Redis、Docker，主导过订单系统重构，把支付成功率从 82% 优化到 94%。期望杭州。", "jd": "招聘后端开发工程师，本科及以上学历，3-5 年经验，熟悉 Java、Spring Cloud、MySQL，有分布式系统经验优先，工作地点杭州。"}
EOF
```

输出（精简 JSON，字段含义见 `references/scoring.md`）：

```json
{
  "match_score": 96.0,
  "grade": "SSS",
  "grade_label": "超级优秀",
  "skills": {"matched": ["Java", "MySQL", "Spring"], "missing": []},
  "reasons": ["已具备：Java、MySQL、Spring"],
  "confidence": "low",
  "success_reference": {"score": 50.0, "baseline": 46.7}
}
```

说明：`match_score` 是评级依据；`confidence=low` 表示字段靠正则抽取（未上大模型），分数只作相对参考；`success_reference` 是历史被响应倾向估值，**不参与评级**。改写前后回算用 `--rewrite`，输出 `before` / `after` / `delta` / `drivers`，见 `references/scoring.md`。

## 设计原则

改写由 agent 本身完成（它就是大模型，写得比模板降级好），脚本只负责确定性的部分：精确计算匹配分、确定性校验改写是否编造。产品的游戏化外壳（Flask 路由、模板、剧情、存档）不带入本 skill。

三道防线：
1. **提示词层**（SKILL.md + coach_method.md）——告诉 agent 怎么读简历、怎么判岗位、什么算好改写；
2. **自查清单**——六条面试会被追问的措辞问题，写之前先过一遍；
3. **脚本兜底**（guard.py）——技能词、动词强度、数字、空话，机器逐条复核。

机器只能兜住确定性的部分，“这句话像不像真做过”还得靠 agent 自己对一遍。

## 许可与数据来源

匹配模型基于天池人岗匹配数据集训练，随包附带用于离线推理。
