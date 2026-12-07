# 2026 开发者国赛真题演示

两题使用 JDK 21、Maven 3.9.6 及以上、JUnit 5。请自备题包，在各自的**练习副本**中单独使用对应示例，保留现有提交。把一个 Java 代码块保存到该题的 `src/test/java/net/mooctest/StudentTest.java`，从含 `pom.xml` 的目录执行 `mvn clean test`。每段应发现并通过 1 条测试。仓库不分发原工程或完整参赛答案。

## rail-booking · 两个日历何时都有空

把时间换算成相对分钟。左侧有三个窗口，右侧有两个。第一个接触点 10 不能产生零长度窗口。右侧的长窗口必须保留到与第三个左侧窗口完成比较。交换参数再测一次，能发现只推进一侧游标造成的遗漏。

```java
package net.mooctest;

import java.time.LocalDateTime;
import java.util.List;
import net.mooctest.calendar.ServiceCalendar;
import net.mooctest.calendar.ServiceCalendar.Window;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;

public class StudentTest {
    private Window window(int start, int end) {
        var day = LocalDateTime.of(2026, 12, 1, 8, 0);
        return new Window(day.plusMinutes(start), day.plusMinutes(end));
    }

    @Test
    void intersectionKeepsBothPiecesAndOmitsTouchingEndpoints() {
        var left = List.of(window(0, 10), window(30, 55), window(65, 80));
        var right = List.of(window(10, 20), window(40, 70));
        var expected = List.of(window(40, 55), window(65, 70));
        assertEquals(expected, ServiceCalendar.intersect(left, right));
        assertEquals(expected, ServiceCalendar.intersect(right, left));
    }
}
```

**复盘**　Gemini 接力时，单补日历交集曾新增 2 个严格检出、丢失 1 个。追查丢失项后又补了免费换座时仍优先全程同座的断言。完整候选最终新增 2、丢失 0。新增项在基线中是 `TIMED_OUT`，所以严格 `KILLED` 增加 2，`detected` 仍为 2,624。

## order-refund · 余下的两分钱给谁

故意把行号按 3、1、2 输入。三行各 100 分，优惠 5 分时，每行先减 1 分，剩余 2 分应给行号最小的两行。只检查实付合计 295 分，无法识别按输入顺序分配尾差的错误。再对同一请求重试，检查历史记录是否重复入账。

```java
package net.mooctest;

import java.util.List;
import java.util.Map;
import java.util.Set;
import net.mooctest.checkout.CheckoutOrder;
import net.mooctest.checkout.Discount;
import net.mooctest.checkout.OrderLine;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;

public class StudentTest {
    @Test
    void remainderUsesLineNumbersAndRetryDoesNotPayTwice() {
        var items = List.of(new OrderLine(3, "A", 100, 1),
                            new OrderLine(1, "A", 100, 1),
                            new OrderLine(2, "A", 100, 1));
        var coupon = new Discount("OFF", Discount.Kind.FIXED, 5, 0, 0, Set.of());
        var order = new CheckoutOrder(items, List.of(coupon));
        assertEquals(Map.of(1, 2L, 2, 2L, 3, 1L), order.allocation("OFF"));
        var first = order.refund("R3", Map.of(3, 1));
        assertEquals(99L, first.total());
        assertEquals(first, order.refund("R3", Map.of(3, 1)));
        assertEquals(List.of(first), order.history());
        assertEquals(196L, order.refundable());
    }
}
```

**复盘**　两份 DeepSeek 候选中，一份多了 4 条通过用例，全部变异状态不变。另一份通过 410 条，但有一个旧 `KILLED` 变成 `RUN_ERROR`。两份均未替换已验证版本。

## 如何核对完整候选

下表是赛时完整工程的本地记录。两个单测只演示如何构造输入和断言，无法单独复现整套结果。两题的基线分别取自日历接力前和订单题 Gemini 补强前，与上述两份被退回的候选分开比较。

| 完整工程 | 通过用例 | 分支覆盖 | 严格 KILLED | 新增 / 丢失 | 其他状态 |
| --- | ---: | ---: | ---: | ---: | --- |
| rail-booking | 1,297 | 3,018/3,027 | 2,624/2,666 | +2 / 0 | 40 存活，2 未覆盖 |
| order-refund | 405 | 3,291/3,297 | 2,757/2,811 | +23 / 0 | 49 存活，5 超时 |

把同环境导出的报告放在仓库的 `local/` 下。以下以铁路题为例，先定位基线缺口，再核对完整候选。

```text
python skills/developer-testing-contest/scripts/audit_gaps.py --jacoco local/rail-baseline/jacoco.xml --pit local/rail-baseline/mutations.xml --src-root local/rail-source/src/main/java --filter net.mooctest.calendar.ServiceCalendar
python skills/developer-testing-contest/scripts/compare_pit.py local/rail-baseline/mutations.xml local/rail-candidate/mutations.xml --format summary --require-improvement
```

接力时可用[候选交接与复核](../skills/developer-testing-contest/references/handoff.md)追查丢失项和其他候选独有的检出。候选通过 PIT 检查后，核对分支变化并按[交付验收](../skills/developer-testing-contest/references/delivery.md)检查实际 Java 和 ZIP。只有复跑同一份完整版本时才使用表中测试数。计分以当题正式规则和平台记录为准。
