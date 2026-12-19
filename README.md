# ResumeCraft: Resume & Interview Coach

招聘方浏览一份简历往往只有短短数秒，不少求职者却把自己最有分量的经历写得平淡不起眼，无法吸引hr的兴趣，从而错失机会。这套工具核心解决两个个问题：一是评估简历与目标岗位的匹配程度，二是把求职者已有的经历转化为招聘方看得懂、抓得住的表述（不编造新经历，只优化表达方式）。
它是一套可直接集成进agent应用的技能包，也可以作为独立 Python 脚本本地运行。输入简历和岗位 JD，工具会输出匹配得分、已命中与缺失的技能清单、逐条改写建议，以及一份可直接复用的简历草稿；改写完成后还能重新测算匹配分数，清晰展示分数变动的来源。整套流程离线运行，无需联网，也不需要 API Key。
核心能力
匹配诊断：依托离线模型输出 0–100 分的匹配结果与评级，列明命中、缺失的技能以及对应的简历佐证。分数附带明细说明，清晰展示各项维度对得分的影响，而非只给出一个孤立数字。
定向改写优化：对照 JD 逐条给出修改方案，包含原文、改写后内容、修改逻辑。遵循技能关键词前置、成果量化、模糊描述具象化的原则，对齐岗位真实需求。
改写效果复盘：将改写后的简历重新打分，输出分数变化（改前 X → 改后 Y），定位得分变动对应的维度。打分仅依据技能覆盖度与文本匹配情况，学历、工作年限这类硬性门槛不会虚增加分；分数无变化时也会如实说明原因。
可自定义技能词库：配置文件为 core/data/skill_lexicon.json，目前收录 9 大类、98 项技能、441 个别名以及 9 组歧义校验规则（准确数量可执行 --stats 查看），覆盖 IT、通用职能，同时包含设计、财会、法律、医护四大行业专业词汇。更换行业场景时，只需新增词条，无需修改代码；配套校验工具可提前发现别名重复绑定等容易造成误判的问题。
双层事实校验护栏
技能校验：反向核查改写内容，标记简历原文不存在、却在改写结果里新增的技能（例如原文未提及 Kubernetes，改写后凭空出现）；
措辞校验：识别技能词校验无法覆盖的夸大问题，包括动词拔高（参与→主导）、篡改数据、空洞自评、弱动词开头、单条描述冗长等情况。
改写严格守住一条底线：只重新组织、突出简历中已经存在的事实。对于 JD 要求、但简历本身没有对应的经历，工具只会给出补充方向，不会把不存在的内容写入简历草稿。事实兜底由脚本保障，具体措辞优化交由调用的大模型完成。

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
