# LeanMem · 线上内存治理路线图

[进度与认领](https://github.com/goldbach-proofs-resources/leanmem/issues/21) · [里程碑](https://github.com/goldbach-proofs-resources/leanmem/milestones) · [CI 实现清单](docs/CI-TASKS.md)

**先保全样本，再减少重复失败，同时调查单声明峰值。** 首次派工从 [#19](https://github.com/goldbach-proofs-resources/leanmem/issues/19) 开始。样本有过期窗口，逐对象核实剩余时间。保全第一份 Quote2 后即可复现，不必等所有样本齐备。

## 现在就能并行的工作

| 负责人方向 | 首次交付 |
| --- | --- |
| 样本保全与复现 · [#19](https://github.com/goldbach-proofs-resources/leanmem/issues/19) | 仅在获准的 XUPT 私有环境留存，逐项回填到期、保全、可读性和复现状态。缺件立即报告。 |
| Lean 诊断 · [#10](https://github.com/goldbach-proofs-resources/leanmem/issues/10) [#16](https://github.com/goldbach-proofs-resources/leanmem/issues/16) | Quote2 同输入 1j/1t 对照，分离 imports、MetaM、内核与分配器开销。先测默认，再单独改变异步和分配器选项。 |
| Worker 遥测 · [#8](https://github.com/goldbach-proofs-resources/leanmem/issues/8) [#11](https://github.com/goldbach-proofs-resources/leanmem/issues/11) | 扩充已有 sandbox 采样，复用 metrics API，按失败阶段、尝试次数和唯一任务三种口径回算。 |
| 调度和运维 · [#17](https://github.com/goldbach-proofs-resources/leanmem/issues/17) [#18](https://github.com/goldbach-proofs-resources/leanmem/issues/18) | 在 [goldbach-ci](https://github.com/Goldbach-Proofs/goldbach-ci) 端接入 [单跑超限冷却与早停](docs/CI-TASKS.md#ci-2) 与 [主机准入与取消范围](docs/CI-TASKS.md#ci-1)。先验证暂停补位和恢复，再独立评估 [冻结、回收与恢复](docs/CI-TASKS.md#ci-3)。 |

### 为什么改顺序

按 2026-12-18 值班摘要，最近 1,000 条 rejected 里有 16 条标为 OOM，涉及 5 个 task_id，其中 11 条来自同一任务，14 条来自至多 12 个文件的 standard 提交。这里的分母是拒绝记录，且 OOM 标签可能包含主动抖动中止。上述数字等待结构化记录复核。旧表中的模块数分桶仅用于历史对照，不作为当前分流规则。

单个 Worker 的限额之和不能代表物理占用。调度以主机父组当前用量和在途增长预留为依据，区分进程 RSS、组内 RAM 与逻辑交换量。不要把总峰值解释为纯 RAM，也不要把回放超时直接归因为内存。

## 六类现场与交付

| 现场线索 | 首先要区分的原因 | 交付 |
| --- | --- | --- |
| TwinPrimes · Quote2 高峰和 Quote1/5 失败 | 同一任务的不同提交，先比较原输入摘要、1j/1t 与声明边界，再查 MetaM 和内核 | [#19](https://github.com/goldbach-proofs-resources/leanmem/issues/19) [#10](https://github.com/goldbach-proofs-resources/leanmem/issues/10) [#16](https://github.com/goldbach-proofs-resources/leanmem/issues/16) |
| gn38 · 短文件超限 | RSS 早停是否来得及，心跳、展开与换页哪个先失控 | [#4](https://github.com/goldbach-proofs-resources/leanmem/issues/4) [单跑超限冷却与早停](docs/CI-TASKS.md#ci-2) |
| D000 · 多次降档后仍失败 | 把并发竞争损失与单跑仍然超限分开计量 | [#17](https://github.com/goldbach-proofs-resources/leanmem/issues/17) [主机准入与取消范围](docs/CI-TASKS.md#ci-1) |
| ZwsAll · Proof009/063 | 区分换页停顿、编译超时和取消；对照跨阶段争用与历史峰值遗失 | [#8](https://github.com/goldbach-proofs-resources/leanmem/issues/8) [#18](https://github.com/goldbach-proofs-resources/leanmem/issues/18) [冻结、回收与恢复](docs/CI-TASKS.md#ci-3) |
| OEIS A234360 · 单文件抖动中止 | 查最重声明，交付作者可复现的局部改写与自检方法 | [#10](https://github.com/goldbach-proofs-resources/leanmem/issues/10) [#14](https://github.com/goldbach-proofs-resources/leanmem/issues/14) |
| Landau · 回放升峰，P1045 · 回放超时 | 分开统计编译、正式与影子回放，核查 P1045 是否有内存压力证据 | [#11](https://github.com/goldbach-proofs-resources/leanmem/issues/11) [#18](https://github.com/goldbach-proofs-resources/leanmem/issues/18) |

## 分工与依赖

里程碑按交付类型划分，可以并行。前置只约束结项。P0 为紧急任务，P1 为诊断及试点交付，P2 为独立维护。请在子任务留言认领，注明修改仓库。跨仓 PR 附完整 Issue 链接。

### [M1 · 保全样本与复现故障](https://github.com/goldbach-proofs-resources/leanmem/milestone/1)

先保全获准留存的故障现场，按任务、阶段和资源证据复现。优先排查单文件峰值，并独立观察回放。

- P0 [#19](https://github.com/goldbach-proofs-resources/leanmem/issues/19) 优先保全临期样本，在 XUPT 私有环境复现六类线上故障
- P0 [#10](https://github.com/goldbach-proofs-resources/leanmem/issues/10) 定位 Quote2、gn38 与 D000 的声明级峰值，实测异步与分配器参数
- P0 [#8](https://github.com/goldbach-proofs-resources/leanmem/issues/8) 在 goldbach-ci 现有 sandbox 采样中补足驻留与换页证据
- P0 [#11](https://github.com/goldbach-proofs-resources/leanmem/issues/11) 直接读取 metrics API，分开编译、Leck 回放与异常终止

### [M2 · 限制重复损失与宿主机争用](https://github.com/goldbach-proofs-resources/leanmem/milestone/2)

在 goldbach-ci 落地跨档位预算、回放准入和重复超限处置。在小范围运行中验证收益和回退。

- P0 [#17](https://github.com/goldbach-proofs-resources/leanmem/issues/17) 在真实并发轨迹上验证跨档位的主机预算与公平性
- P0 [#18](https://github.com/goldbach-proofs-resources/leanmem/issues/18) 让宿主机预算真正控制启动，覆盖正式与影子 Leck 回放
- P1 [#4](https://github.com/goldbach-proofs-resources/leanmem/issues/4) 区分单跑 OOM、压力中止、Lean 主动退出与超时
- P1 [#3](https://github.com/goldbach-proofs-resources/leanmem/issues/3) 在重放实验中保留每轮编译与回放的独立证据
- P1 [#20](https://github.com/goldbach-proofs-resources/leanmem/issues/20) 完成受控灰度、回退演练和上线决策（依赖 [#18](https://github.com/goldbach-proofs-resources/leanmem/issues/18)）

### [M3 · 降低单声明峰值与作者自检](https://github.com/goldbach-proofs-resources/leanmem/milestone/3)

定位 MetaM 与内核的驻留成本，为提交者提供本地限额复现、分段和续接证明模板。

- P1 [#16](https://github.com/goldbach-proofs-resources/leanmem/issues/16) 解剖 Quote2 的 MetaM、内核检查与分配器驻留
- P1 [#14](https://github.com/goldbach-proofs-resources/leanmem/issues/14) 给提交者提供分段、续接证明模板和本地限额复现脚本
- P1 [#2](https://github.com/goldbach-proofs-resources/leanmem/issues/2) 对齐 goldbach-ci 的目标、公理与禁用项检查
- P1 [#7](https://github.com/goldbach-proofs-resources/leanmem/issues/7) 用相同 imports 给真实重声明建立空主体基线

### [M4 · 可选实验与跨平台维护](https://github.com/goldbach-proofs-resources/leanmem/milestone/4)

保留合成样例、统计与平台适配。它们独立开展，不阻塞真实样本诊断或受控试点。

- P2 [#1](https://github.com/goldbach-proofs-resources/leanmem/issues/1) 固定分块生成器的区间覆盖和边界行为
- P2 [#5](https://github.com/goldbach-proofs-resources/leanmem/issues/5) 建立 Lean 4.36 的跨平台冒烟测试（依赖 [#1](https://github.com/goldbach-proofs-resources/leanmem/issues/1)、[#2](https://github.com/goldbach-proofs-resources/leanmem/issues/2)）
- P2 [#6](https://github.com/goldbach-proofs-resources/leanmem/issues/6) 建立可公开复现的基准集与配对统计（依赖 [#2](https://github.com/goldbach-proofs-resources/leanmem/issues/2)、[#3](https://github.com/goldbach-proofs-resources/leanmem/issues/3)、[#4](https://github.com/goldbach-proofs-resources/leanmem/issues/4)）
- P2 [#9](https://github.com/goldbach-proofs-resources/leanmem/issues/9) 校准 Windows、Linux 和 macOS 的峰值统计（依赖 [#3](https://github.com/goldbach-proofs-resources/leanmem/issues/3)）
- P2 [#12](https://github.com/goldbach-proofs-resources/leanmem/issues/12) 证明 check 对应半开区间上的逐点检查
- P2 [#13](https://github.com/goldbach-proofs-resources/leanmem/issues/13) 扫描分块大小并报告内存与时间的取舍（依赖 [#1](https://github.com/goldbach-proofs-resources/leanmem/issues/1)、[#6](https://github.com/goldbach-proofs-resources/leanmem/issues/6)）
- P2 [#15](https://github.com/goldbach-proofs-resources/leanmem/issues/15) 用外部候选数对替代内核中的重复搜索（依赖 [#2](https://github.com/goldbach-proofs-resources/leanmem/issues/2)、[#12](https://github.com/goldbach-proofs-resources/leanmem/issues/12)）

## 怎样判断有用

- 事先固定观察窗、任务组合、硬限额、超时和正常任务对照。按 task_id 与输入摘要报告首次、重复和被拦截次数，区分成功恢复、转派、冷却与最终失败。
- 同时比较单跑超限、重复占用时长、父组压力停顿、换页、退避重算、Leck 超时、最长等待、P95 排队、每小时成功数和误拒。把失败改成超时或排队不计为改善。
- 合格试点要有实际拦截、恢复与回退记录。目标、公理策略或回放结论变化时立即停止。明确解冻、释放预留和恢复参数的责任人。授权前不动生产环境。
- CI 保持原始提交。作者可自行使用 [#14](https://github.com/goldbach-proofs-resources/leanmem/issues/14) 的拆分模板。仓库里的 `exampleAt` 是合成回归用例，其结果只覆盖所测样本。
