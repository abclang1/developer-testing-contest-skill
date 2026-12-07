# 交付验收

先核对当题规则。2026 国赛两题以最后一次提交的独立 Java 判分，项目 ZIP 用于异议复核。ZIP 顶层直接放置 `pom.xml`、`开发者测试比赛要求.md`、`src/` 和 `target/`，保留完整的两套报告及各自的 `index.html`。其他题目按实际要求调整。

## 1. 打包后先做静态核对

下面从仓库根目录执行，适用于 PowerShell 和常见 shell。安装后将脚本路径换成本技能的实际位置。`rail-original` 指原题解压目录，`rail-source` 指保留打包时报告的工程。两者都应直接含有 POM。

```text
python skills/developer-testing-contest/scripts/verify_submission.py --project local/rail-source --original-project local/rail-original --java local/StudentTest.java --zip local/rail-booking.zip --test-path src/test/java/net/mooctest/StudentTest.java --require 开发者测试比赛要求.md --require target/pit-reports/index.html --require target/site/jacoco/index.html --match-dir target/pit-reports --match-dir target/site/jacoco --only-test
```

| 检查项 | 脚本能确认的范围 |
| --- | --- |
| 独立 Java | UTF-8 无 BOM、非空、路径对应的包名与类声明，独立文件、工程、ZIP 三方内容一致 |
| 受保护文件 | POM 和 src/main 在工程与 ZIP 中一致。提供原题时也与原题核对。原题自带的必需文件同样受保护，两个可再生成的报告目录除外 |
| 报告 | `--require` 要求 ZIP 存在该文件，工程有同名文件时还比对内容。`--match-dir` 比对非空目录的全部文件路径和字节。原题的示例报告可以更新，提交报告仍须与打包工程一致 |
| ZIP | 检查路径、文件与目录冲突、符号链接、重名、CRC 和多套一层目录。默认拒绝常见 IDE、版本库文件及嵌套压缩包。`--only-test` 同时检查工程与 ZIP 的 src/test 下有无其他 Java |
| 静态筛查 | 默认检查 main、@Disabled 和常见字节码干预 API。按题面选用 `--forbid-nested`、`--forbid-mockito`、`--forbid-reflection`、`--max-java-bytes`、`--max-zip-bytes`。正则筛查不能证明代码完全合规 |

若当题允许 main、@Disabled 或额外归档文件，按需使用 `--allow-main`、`--allow-disabled`、`--allow-junk`。静态成功输出 `STATIC`。核实工程与 ZIP 同一版本后才解压可信题包。脚本不执行构建。报告与最终 Java 的对应证据按[候选交接与复核](handoff.md)记录。

## 2. 在两个全新目录复跑

1. 留好打包工程和报告。A 复制最终源码及必要构建文件，B 解压待交 ZIP。两边使用相同 JDK、Maven、插件与参数，按题面执行全量命令，例如 `mvn clean test`。去掉定向测试过滤，不能沿用 ZIP 自带的 Surefire 结果。
2. 两边退出码都为 0 后，用原静态命令追加下列参数。这里假设已有独立记录证明这个铁路题完整版本应发现 1,297 条测试。其他版本换成实际数目，未知时省略最后一项，说明两次一致仍可能同时漏测。

```text
--source-reports local/A/target/surefire-reports --extracted-reports local/B/target/surefire-reports --expected-tests 1297
```

3. 输出 `WITH_TEST_REPORTS` 表示已核对两份非空报告的套件、测试类、用例名及重复次数，且无失败、错误、跳过或失败后重试记录。参数错误或校验失败返回 2。失败时先检查测试发现规则、隐藏依赖、静态状态及执行顺序。必要时按环境增加乱序或禁动态 Agent 复跑。
4. 保存两次退出码、测试总数、工具版本、分支与变异报告、Java 和 ZIP 的体积与 SHA-256。若再修改测试，替换对应报告、重新打包并复验。平台结果以实际回执为准。
