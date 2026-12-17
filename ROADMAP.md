# LeanMem 开发路线图

[总任务与进度](https://github.com/goldbach-proofs-resources/leanmem/issues/21) · [全部里程碑](https://github.com/goldbach-proofs-resources/leanmem/milestones) · [入门任务](https://github.com/goldbach-proofs-resources/leanmem/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22good%20first%20issue%22)

首版要回答一个问题。在相同的 Lean 4.36 工具链、输入和验证要求下，哪些证明可以通过分块或提供见证降低编译峰值，代价是多少？

[初始实现](https://github.com/goldbach-proofs-resources/leanmem/tree/22eabe3) 在新 Lean 进程中比较 `Whole` 和 `Split`。它检查一个有限布尔谓词。单次 Windows 测量只能用来验证工具可运行，实际收益需由配对实验确定。首个例子中，`Whole` 没有公理依赖，`Split` 使用了 `propext`。请先确认目标和公理策略，再解释性能差异。

## 从哪里开始

| 如果你擅长 | 先认领 | 后续协作 |
| --- | --- | --- |
| Python 测试 | [#1 区间覆盖](https://github.com/goldbach-proofs-resources/leanmem/issues/1) | 和 #13 共用边界样例 |
| Lean 元编程 | [#2 命题与公理审计](https://github.com/goldbach-proofs-resources/leanmem/issues/2) | 为 #5、#14、#15 提供检查入口 |
| Python 运行器 | [#3 分轮报告](https://github.com/goldbach-proofs-resources/leanmem/issues/3) | 先贴最小 JSON 示例，让 #4、#8、#9、#11 并行开发 |
| 性能测量 | [#7 导入开销](https://github.com/goldbach-proofs-resources/leanmem/issues/7) | 给 #10 提供对照输入 |
| Lean 定理证明 | [#12 区间语义](https://github.com/goldbach-proofs-resources/leanmem/issues/12) | 给 #14 和 #15 提供合并依据 |

在子任务下留言认领，说明准备修改的文件。需要改同一段代码时，先约定接口。PR 用 `Closes #编号` 关联任务，并附命令、工具链版本和可以分享的测试输出。任务状态以 GitHub Issues 为准。

## 依赖与交付顺序

每个里程碑代表一个可检验的结果。无前置任务的条目可以跨阶段启动。P0 优先保证结论可信，P1 交付核心试验，P2 根据数据决定是否继续。S、M、L 表示相对工作量。

### [M1 · 可信的编译基线](https://github.com/goldbach-proofs-resources/leanmem/milestone/1)

在同一 Lean 版本上复现实验，核对命题与公理，保留每轮峰值、日志和失败样本。

| 任务 | 优先级 | 方向与规模 | 依赖 |
| --- | --- | --- | --- |
| [#1 固定分块生成器的区间覆盖和边界行为](https://github.com/goldbach-proofs-resources/leanmem/issues/1) | P0 | Python · S | 可认领 |
| [#2 用 Lean 验证最终命题并审计公理差异](https://github.com/goldbach-proofs-resources/leanmem/issues/2) | P0 | Lean · M | 可认领 |
| [#3 给每轮编译独立保存产物和结构化报告](https://github.com/goldbach-proofs-resources/leanmem/issues/3) | P0 | Python · M | 可认领 |
| [#4 为超时、编译失败和内存不足保留诊断记录](https://github.com/goldbach-proofs-resources/leanmem/issues/4) | P0 | Python / 系统 · M | [#3](https://github.com/goldbach-proofs-resources/leanmem/issues/3) |
| [#5 建立 Lean 4.36 的跨平台冒烟测试](https://github.com/goldbach-proofs-resources/leanmem/issues/5) | P0 | CI / Lean · S | [#1](https://github.com/goldbach-proofs-resources/leanmem/issues/1)、[#2](https://github.com/goldbach-proofs-resources/leanmem/issues/2) |
| [#6 建立可公开复现的基准集与配对统计](https://github.com/goldbach-proofs-resources/leanmem/issues/6) | P1 | 性能分析 · M | [#2](https://github.com/goldbach-proofs-resources/leanmem/issues/2)、[#3](https://github.com/goldbach-proofs-resources/leanmem/issues/3)、[#4](https://github.com/goldbach-proofs-resources/leanmem/issues/4) |

### [M2 · 找出内存峰值来源](https://github.com/goldbach-proofs-resources/leanmem/milestone/2)

区分导入、单个声明、整个进程与并发任务的内存成本，产出可复现的诊断报告。

| 任务 | 优先级 | 方向与规模 | 依赖 |
| --- | --- | --- | --- |
| [#7 测量相同导入下的空文件内存基线](https://github.com/goldbach-proofs-resources/leanmem/issues/7) | P1 | Python · S | 可认领 |
| [#8 采集 Linux cgroup v2 内存、交换和压力数据](https://github.com/goldbach-proofs-resources/leanmem/issues/8) | P0 | Linux · M | [#3](https://github.com/goldbach-proofs-resources/leanmem/issues/3) |
| [#9 校准 Windows、Linux 和 macOS 的峰值统计](https://github.com/goldbach-proofs-resources/leanmem/issues/9) | P1 | 系统 / Python · M | [#3](https://github.com/goldbach-proofs-resources/leanmem/issues/3) |
| [#10 定位使内存跃升的 Lean 声明](https://github.com/goldbach-proofs-resources/leanmem/issues/10) | P1 | Lean / 性能分析 · L | [#3](https://github.com/goldbach-proofs-resources/leanmem/issues/3)、[#7](https://github.com/goldbach-proofs-resources/leanmem/issues/7) |
| [#11 把 CI 编译日志与回放记录分开统计](https://github.com/goldbach-proofs-resources/leanmem/issues/11) | P1 | 数据分析 · M | [#3](https://github.com/goldbach-proofs-resources/leanmem/issues/3) |

### [M3 · 降低单个证明的编译峰值](https://github.com/goldbach-proofs-resources/leanmem/milestone/3)

比较不同分块、独立模块和证书检查策略，记录适用范围及时间代价。

| 任务 | 优先级 | 方向与规模 | 依赖 |
| --- | --- | --- | --- |
| [#12 证明 check 对应半开区间上的逐点检查](https://github.com/goldbach-proofs-resources/leanmem/issues/12) | P1 | Lean · S | 可认领 |
| [#13 扫描分块大小并报告内存与时间的取舍](https://github.com/goldbach-proofs-resources/leanmem/issues/13) | P1 | Python / 实验 · M | [#1](https://github.com/goldbach-proofs-resources/leanmem/issues/1)、[#6](https://github.com/goldbach-proofs-resources/leanmem/issues/6) |
| [#14 将独立证明块编译成模块并验证汇总定理](https://github.com/goldbach-proofs-resources/leanmem/issues/14) | P1 | Lean / 构建 · L | [#2](https://github.com/goldbach-proofs-resources/leanmem/issues/2)、[#4](https://github.com/goldbach-proofs-resources/leanmem/issues/4)、[#12](https://github.com/goldbach-proofs-resources/leanmem/issues/12) |
| [#15 用外部候选数对替代内核中的重复搜索](https://github.com/goldbach-proofs-resources/leanmem/issues/15) | P1 | 数论 / Lean · L | [#2](https://github.com/goldbach-proofs-resources/leanmem/issues/2)、[#12](https://github.com/goldbach-proofs-resources/leanmem/issues/12) |
| [#16 调查单次内核归约的缓存驻留成本](https://github.com/goldbach-proofs-resources/leanmem/issues/16) | P2 | Lean C++ / 性能分析 · L | [#6](https://github.com/goldbach-proofs-resources/leanmem/issues/6)、[#10](https://github.com/goldbach-proofs-resources/leanmem/issues/10) |

### [M4 · 在 CI 中验证收益](https://github.com/goldbach-proofs-resources/leanmem/milestone/4)

离线模拟调度，在隔离环境中对照复测，形成带回退条件的试用结论。

| 任务 | 优先级 | 方向与规模 | 依赖 |
| --- | --- | --- | --- |
| [#17 用历史任务轨迹离线模拟内存预算调度](https://github.com/goldbach-proofs-resources/leanmem/issues/17) | P1 | 调度 / Python · L | [#8](https://github.com/goldbach-proofs-resources/leanmem/issues/8)、[#11](https://github.com/goldbach-proofs-resources/leanmem/issues/11) |
| [#18 生成 Worker 只读调度建议并支持关闭](https://github.com/goldbach-proofs-resources/leanmem/issues/18) | P1 | Linux / CI · M | [#8](https://github.com/goldbach-proofs-resources/leanmem/issues/8)、[#17](https://github.com/goldbach-proofs-resources/leanmem/issues/17) |
| [#19 在隔离环境对比真实重型证明与合成样本](https://github.com/goldbach-proofs-resources/leanmem/issues/19) | P1 | 性能分析 / Lean · L | [#6](https://github.com/goldbach-proofs-resources/leanmem/issues/6)、[#8](https://github.com/goldbach-proofs-resources/leanmem/issues/8)、[#13](https://github.com/goldbach-proofs-resources/leanmem/issues/13)、[#14](https://github.com/goldbach-proofs-resources/leanmem/issues/14)、[#15](https://github.com/goldbach-proofs-resources/leanmem/issues/15) |
| [#20 整理首版试用说明、停止条件与回退流程](https://github.com/goldbach-proofs-resources/leanmem/issues/20) | P1 | 维护 / 发布 · M | [#5](https://github.com/goldbach-proofs-resources/leanmem/issues/5)、[#18](https://github.com/goldbach-proofs-resources/leanmem/issues/18)、[#19](https://github.com/goldbach-proofs-resources/leanmem/issues/19) |

## 第一次复现

在仓库根目录准备 Python 3.9+ 与 `lean-toolchain` 指定的 Lean。为每次实验指定一个新的空输出目录。

```sh
lean --version
python leanmem.py --start 7 --count 17 --chunk 4 --runs 1 --out out/smoke-17
python leanmem.py --count 64 --chunk 8 --runs 5 --out out/baseline-64
```

查看两份生成的 Lean 源码、日志末尾的公理清单及 `report.json`。初版的同名日志会逐轮覆盖，保留每轮原始文件由 #3 解决。

## 什么结果值得进入试用

1. **正确性。** 对同一输入先核对目标、公理和回放。遇到审计失败就停止该变体的试用，保留反例。
2. **资源。** 分开报告单个 Lean 进程峰值与 Worker 同时刻用量。单列交换量、编译耗时、重试和失败。比较相同输入下的配对变化，保留变慢或内存上升的样本。
3. **适用范围。** 在隔离环境验证真实样本前，所有结论只覆盖所测样例。没有授权的数据留在原环境，仓库仅接收可分享的输入和摘要。
4. **回退。** 保留原始整段编译路径。#16 的内核观测属于可选研究，#18 的调度建议只读。首版交付到试用决策和回退演练，生产部署单独评审。
