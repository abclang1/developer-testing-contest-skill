# 全国大学生软件测试大赛 · 开发者测试 Skill

**2026 国赛三等奖实战复盘** · Java / JUnit 5 · JaCoCo · PIT

为 Java/JUnit 开发者测试竞赛编写和补强测试。用 JaCoCo 和 PIT 找到具体缺口，逐个检查新增和丢失的变异检出，再核对独立 Java、项目 ZIP 和两次完整测试记录。

从[两道 2026 国赛真题](examples/2026-finals.md)开始。铁路订座演示如何避免遗漏时间交集，订单退款演示如何抓出总额正确、分摊错误的情况。每题都有可放进自备题包的 JUnit 5 示例。

## 安装与使用

使用 Codex 时，可以直接发送这条安装请求。

```text
请用 $skill-installer 安装 https://github.com/abclang1/developer-testing-contest-skill/tree/main/skills/developer-testing-contest
```

手动安装时，将 [developer-testing-contest](skills/developer-testing-contest) 整个目录放到工具的技能目录中，保留 `SKILL.md`、`references/` 和 `scripts/`。支持项目级技能的工具可使用 `.agents/skills/developer-testing-contest/`。安装后重新打开工具，进入题目工程。

三个分析脚本仅依赖 Python 3.10+ 标准库。运行 Java 测试所需的 JDK、Maven 和插件版本以当题要求为准。示例使用自备题包，仓库不包含原题工程、个人提交包或官方评分器。

### 可以直接使用的提示词

- 「用 `$developer-testing-contest` 审计当前 `jacoco.xml` 和 `mutations.xml`，按行列出优先验证的业务场景」
- 「用 `$developer-testing-contest` 比较这两份 PIT XML，检查新增、丢失检出和 `RUN_ERROR`」
- 「按题面验收我的 `StudentTest.java` 和 ZIP，复跑后比对两份 Surefire 报告」

### 核心文档与示例

- [Skill 入口](skills/developer-testing-contest/SKILL.md)
- [补强与复测手册](skills/developer-testing-contest/references/workflow.md)
- [多模型接力与候选复核（含 DeepSeek / Gemini 实战经验）](skills/developer-testing-contest/references/handoff.md)
- [交付验收操作](skills/developer-testing-contest/references/delivery.md)
- [2026 开发者国赛真题演示](examples/2026-finals.md)

### 脚本快速示例

以下命令从仓库根目录执行。安装时复制完整技能目录，保留三个脚本的相对位置。运行时将示例中的报告路径换成自己的文件位置。

1. 审计缺口。输出中的 `SAME LINE` 标出同一文件同一行的缺口。

```text
python skills/developer-testing-contest/scripts/audit_gaps.py --jacoco target/site/jacoco/jacoco.xml --pit target/pit-reports/mutations.xml --src-root src/main/java
```

2. 比较同环境下的基线与候选，要求严格变异检出提升。

```text
python skills/developer-testing-contest/scripts/compare_pit.py local/baseline/mutations.xml local/candidate/mutations.xml --format summary --require-improvement
```

仅查看变化时去掉 `--require-improvement`。只拦截旧检出丢失和新增运行或内存错误时改用 `--fail-on-regression`。退出码 2 表示输入无效，3 表示变异集合不可比，4 表示未满足所选条件。完整决策见[补强手册](skills/developer-testing-contest/references/workflow.md)。

3. 按[交付验收步骤](skills/developer-testing-contest/references/delivery.md)检查 Java、ZIP 和两份 Surefire 报告。有独立全量记录时用 `--expected-tests` 防止两次同时漏测。

4. 在仓库中运行工具回归测试。

```text
python -m unittest discover -s tests -v
```
