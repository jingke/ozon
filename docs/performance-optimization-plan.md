# Ozon Agent 运行时间优化方案

日期：2026-12-04
状态：阶段 0 工具链已实施；真实云端基线待测量，阶段 1 及后续尚未实施
范围：`run` 与 `review` 的完整调用链，不局限于 LangGraph 节点

## 实施进展

阶段 0 已落地以下工具，不改变默认生成、复核或付费行为：

- `run`／`review` 的 `--timing` 输出本地 JSONL，记录 run/span 父子关联、耗时、operation、缓存命中和固定错误类别；`--no-trace` 不影响本地计时。
- 下载、解码、Astra 输入准备、NervGate HTTP/轮询/结果转换、排版、QA、视觉回执和本地 OCR 已接入计时。
- `scripts/perf_ab.py` 支持独立子进程 ABBA、目录快照恢复、正式测量与 pilot 分离汇总及付费保护。
- 两批规划的事实 ID、去重、evidence/omissions 顺序、suggestion 覆盖和 assignments 前缀可见性已有确定性 golden。
- 归档 fingerprint、QA、视觉 verdict、PNG 完整性和云端交付后排版失败的恢复语义已有确定性 golden。
- 离线 WPT 冒烟验证了首次运行 product/plan cache miss、重跑 hit 和完整 span 关联。
- 真实 provider 的场景矩阵、A/A→A/B 顺序、缓存命中向量、付费预算、统计分析及正式阈值登记表已写入第 0.5 节；所有业务数值仍保持待登记。

阶段 0 尚不能标记为完全验收：场景与阈值模板已经就绪，但仍需在明确付费授权和预算后，用代表性样例执行真实 provider pilot，填写实际登记值并确定正式样本量、最小有意义改善及错误不回归阈值。当前没有据此宣称任何云端提速已经实现。

## 1. 结论

现有证据能够确认：**在所观察的历史样本中，6 张卡的云端生图与首次视觉复核采用串行调用，存在明显的并行优化空间。** 本地 WPT 样例也表明，该样例的纯本地生成路径耗时较短。

但目前尚无真实 provider 的完整链路测量，不能据此断定所有 `run`／`review` 任务的主要瓶颈都位于云端生图和视觉复核。本地计时工具链已覆盖素材下载、规划提取、文本审核、来源复核、OCR 和缓存等关键环节；这些环节及 Langfuse 初始化、`flush` 的真实耗时，仍须通过阶段 0 pilot 测量后再确定完整优先级。

默认改造方向是：

1. 并行下载商品素材，但通过 staging 保持原有失败发布语义。
2. 按明确的五阶段 DAG 并行规划请求，保持事实 ID、去重和 `assignments` 的串行前缀语义。
3. 并行执行各卡的云端生图与本地排版。
4. 并行执行各卡的视觉复核、回执 OCR 和数字 OCR。
5. 采用“卡片并行执行、整套按轮次汇合”的 Evaluator-Optimizer，只修正目标卡，并保持未修改卡不新增云端请求的现有行为。
6. 用统一调度、completion journal、generation fencing 和幂等恢复保证并行后的正确性与可恢复性。

对于“每张卡完成后立即进行视觉复核”，默认采用：

> **渲染期间并行进行纯本地复核准备，整套确定性 QA 通过后，再并行执行缺失复核的提交或原操作恢复。**

不建议默认在整套 QA 完成前提交付费复核。提前提交可能进一步重叠云端等待，但会改变现有费用和副作用语义；其收益与额外成本必须通过独立实测和期望成本门槛评估。

第 4 节中的秒数均为基于单次历史样本的情景估算，不是优化承诺、预期收益或验收目标。

## 2. 证据与限制

### 2.1 本地实测

使用 WPT 样例、`--analysis evidence --renderer local --no-trace` 跑完 6 张卡：

| 项目 | 结果 |
| --- | ---: |
| 端到端墙钟时间 | 约 2.24 秒 |
| cProfile 记录时间 | 约 1.98 秒 |
| 模块导入 | 约 1.09 秒 |
| `AGENT.invoke` | 约 0.89 秒 |

这些数据仅说明：**该 WPT 样例、该本地 renderer 和本次运行环境下，纯本地生成路径没有表现出明显长耗时。** 它们不能直接代表云端运行、其他素材规模、成功 OCR 路径或完整 `run`／`review` 链路，也不能单独用于确定全链路优化优先级。

本地归档 OCR 探测中，单张回执读取约 0.14–0.79 秒，含数字卡片的数字 OCR 约 0.19–0.25 秒。该环境未成功读出这些历史回执，因此这些数据只代表本次失败路径，不代表所有 OCR 成功路径的耗时，也不能直接用来证明并行后能够隐藏多少本地准备时间。

### 2.2 历史云端运行时间

以 `outputs/shoot/1075969495096-6293980771313-selected-photos` 的初始生成与首次复核为例：

| 阶段 | 时间窗口 | 跨度 |
| --- | --- | ---: |
| 6 张生图 | 01:20:23–01:23:05 | 约 162 秒 |
| 6 张首次视觉复核 | 01:23:05–01:27:09 | 约 244 秒 |
| 两阶段合计 | 01:20:23–01:27:09 | 约 406 秒 |

操作完成时间依次推进，符合代码中的串行调用方式。单张生图相邻完成间隔约 22–32 秒，单张复核约 29–72 秒。

这些时间来自文件修改时间和相邻操作完成间隔，**不是精确的任务开始/结束 profile**。相邻完成间隔可能同时包含云端处理、轮询周期、本地后处理和任务间隙，因此只能用于识别该样本中的串行等待及构造说明性排程，不能作为独立、同分布的任务服务时长样本。

当前本机 Langfuse 服务未运行，本轮没有读取到完整 span 开始/结束时间。上述数据不得直接作为优化后验收值。

### 2.3 证据边界

当前云端证据只有一个历史输出目录和一个时间窗口。6 张卡是同一次运行内的任务，不是 6 个独立的端到端运行样本；单卡时长差异也不能替代跨运行离散度、P50／P95 或置信区间。

以下步骤必须在阶段 0 补齐计时，不能凭节点名判断耗时：

- Astra 每批素材提取 `EXTRACT`。
- 每批文本审核 `TEXT_AUDIT`。
- 每次来源图复核及其 OCR。
- 商品图片下载、重定向和解码。
- NervGate 提交、provider 排队、轮询、结果下载和 PNG 转换。
- 本地缓存读取、合并和写入。
- Langfuse 冷启动与结束时的 `flush`。

在补齐这些数据前，完整关键路径及各改造项的实际收益仍属待验证假设。

## 3. 完整调用链与并行边界

### 3.1 商品准备：并行处理，统一发布

`prepare_product` 在 `pipeline/product.py` 中逐张处理素材。远程图片依次执行 DNS/地址校验、下载、解码和落盘；本地图片虽无网络等待，也逐张读取和校验。

不同素材的下载和预处理可以并行，但必须保留：

- 每个 URL 的来源限制、SSRF 防护、重定向限制、大小/像素限制和完整解码；
- 最终按原素材顺序生成 `assets`；
- 当前首个素材失败时不发布部分有效商品的语义。

Worker 写入同文件系统内的独立 staging 文件，不直接发布最终 `materials` 路径。全部素材成功后，coordinator 校验摘要和格式，按原顺序原子发布素材、`product.json` 和对应 cache。任一素材失败时清理本次 staging，不发布部分 product。

恢复遗留 staging 前必须重新解码和校验，不能仅凭文件名信任内容。若未来决定保留部分素材作为新恢复能力，必须单独定义为行为变更并补充兼容性测试。

### 3.2 规划与证据审核：五阶段 DAG

规划阶段不能把一个批次的 `EXTRACT`、来源复核和 `TEXT_AUDIT` 封装成完全独立的端到端任务。网络请求可以并行，但事实编号、去重、`assignments` 的可见范围和最终归并必须保持串行语义。

```text
P1：并行 EXTRACT
  ↓
P2：按批次顺序预归并，分配稳定事实 ID
  ↓
P3：并行角色/事实来源复核
  ↓
P4：按串行前缀归并 assignments，确定各批 accepted
  ↓
P5：并行 TEXT_AUDIT，按批次顺序完成最终归并
```

#### P1：并行提取

先完整物化 `_model_batches` 生成的批次。每个 Worker 只接收不可变的 `(batch_index, context, images, ids, anchor)`，返回原始模型响应，不得访问或修改：

- `idx`、`seen`、`covered`；
- `candidates`、`suggestions`、`assignments`；
- `omissions` 或其他批次的结果。

缩略图继续使用原素材序号命名；所有图片在对应批次任务结束前保持可读。

#### P2：稳定 ID 与提取结果预归并

Coordinator 按原批次顺序、批次内原始事实顺序处理 `EXTRACT` 结果，完整复现当前串行逻辑：

1. 按原顺序追加 `suggestions`，保留同 kind 时最后一条生效的行为。
2. 校验角色和事实引用，执行 `source.get("ru")`、`_already_reviewed` 和 `seen` 过滤。
3. 全局 `seen` 必须在 `_fact` 校验前更新；重复候选由串行前缀中的第一条占用签名。
4. 全局 `idx` 只能由 coordinator 分配。即使 `_fact` 随后返回 `None`，已经消耗的序号也不得回收或重新编号。
5. 为每个批次保存带全局事实 ID 的候选记录，供来源复核和文本审核使用。

Worker 不得先分配局部 `fN` 再在末尾重编号，因为这会改变 `TEXT_AUDIT` 的批准对象、冲突归并顺序和最终 evidence 顺序。

#### P3：并行来源复核

对 P2 产生的角色和视觉/OCR 事实构造不可变复核任务。角色复核与事实复核可以一起 fan-out；相同 fingerprint 在入队前去重，同一 operation 仍由独立锁保护。

此阶段只返回复核结果，不判断事实最终是否接受，也不直接修改 `assignments`、事实 evidence 或 `omissions`。

任一来源复核无法交付时，可以保留其他已完成 operation 和回执，但不得把不完整候选集合发布为有效 `plan.json`。

#### P4：保持 assignments 的串行前缀可见性

来源复核完成后，coordinator 按原批次顺序逐批归并。处理第 `i` 批时，事实只能看到：

```text
第 0 ... i-1 批已经发布的 assignments
+ 第 i 批按原角色顺序处理后形成的 assignments
```

不得让第 `i` 批事实看到未来批次的角色结果，也不得仅使用本批角色结果。

每批内部保持以下顺序：

1. 按原角色顺序执行 `seen_roles` 去重和角色结果归并，按原逻辑更新 `assignments[aid]` 与角色 omissions。
2. 再按原事实顺序应用复核结果，更新 evidence 中的 `anchor_id`、`sku_label` 和 `verification`。
3. 使用上述 assignments 前缀判断 `aid in assignments`，结合原素材角色和 `ocr_sku_match` 得出 `accepted`。
4. 按原顺序记录事实 omissions。

全部批次的 `accepted` 确定后，再进入文本审核。这样既允许来源网络请求并行，又保持当前串行前缀可见性和最终 assignments 内容。

#### P5：并行文本审核与最终归并

不同批次的 `TEXT_AUDIT` 可以并行，但请求必须使用 P4 确定的 accepted 和 P2 分配的稳定事实 ID。

审核完成后，coordinator 按原批次顺序：

1. 保留视觉事实及获批的文本/OCR 事实。
2. 按原顺序追加翻译审核 omissions。
3. 按批次顺序扩展 candidates。
4. 最后执行 `_reconcile`、`_suggestions` 和卡片选择。

不得按完成顺序决定事实组顺序、`group[0]`、source ID 顺序、evidence 顺序、suggestion 覆盖关系或 omissions 顺序。

### 3.3 生图与排版：不可变任务，逐项提交

不同卡片的生图与排版可以并行，但不能直接并行调用现有 `_render_next`：

- 当前 `_next_card` 使用 `len(manifest["rendered"])` 选择下一张卡，不能作为并行任务索引；
- 当前 `_render_next` 返回整个 `manifest` 和 `cache`，不能直接作为并行分支结果；
- 当前 `_render` 会修改并写回共享 `cache.json`，直接并行会发生 lost update。

Coordinator 必须预先物化不可变的 `(index, card, asset, planned_asset)` 任务。Worker 只写自己的 operation、原图、staging 或成图，返回局部结果。每份云端原图交付后，coordinator 立即提交对应 cache patch，再允许本地排版结果被视为完成；每张卡完成后立即提交进度，不等全部卡片结束。

最终 `manifest.rendered` 按原计划顺序发布，每张卡继续使用独立的 operation ID、输入摘要、状态目录和输出文件。

### 3.4 确定性 QA 与视觉复核：QA 前纯本地，QA 后访问 provider

默认流程采用“本地准备流水线 + 整套 QA 屏障 + provider 调用 fan-out”。

#### QA 前允许的纯本地工作

每张卡渲染完成后，可以并行执行：

- 单卡文件解码、尺寸、摘要和排版指标检查；
- 视觉复核 fingerprint 和不可变 payload 计算；
- 已有缓存记录、已交付回执和本地 operation 元数据校验；
- 已存在回执的本地 OCR；
- 数字区域裁切和数字 OCR；
- 从已校验的不可变字节快照生成带编号的复核输入图。

这些任务不得调用 `review_card`、`generate_image` 或其他可能访问 provider 的接口。尤其不能为了“准备”而恢复 pending operation，因为恢复路径会发起 GET。

QA 失败时，本次准备阶段的 provider POST 和 GET 都必须为 0。准备结果可以保留为内部缓存，但不得发布新的视觉 verdict 或把不完整结果标记为已通过复核。

#### QA 后允许的 provider 调用

整套证据、单卡输出和整套一致性 QA 全部通过后，再按缓存和 operation 状态分流：

- 有效且可读的缓存回执：不访问 provider。
- 新 fingerprint 且无原 operation：提交新 POST。
- 已存在 pending operation：只 GET 原恢复地址，不生成新 operation ID。
- 已交付 operation：读取并校验本地回执，不重复 POST。
- `request=False`：仅读取已交付的本地结果，不访问 provider。

QA 屏障还应确认最终文件摘要与准备时使用的不可变快照一致，避免 fingerprint 与实际提交图片不一致。

`check_set` 应拆成全局证据检查、单卡输出检查和整套一致性检查。单卡 Worker 不重复执行全量来源回执校验；整套屏障仍必须覆盖所有卡片。

### 3.5 自动修正：只改目标卡，整套按轮汇合

不同目标卡的本地重排、替换原图和新回执准备可以并行，但必须保留：

- 整套 QA 和最终 manifest 汇合；
- 每卡基于同一 attempts 快照准备修正；
- retry journal 先于最终图片替换和任何新 provider 提交发布；
- 累计重试次数取 journal 与 manifest 的较大值；
- `new_receipt` 正确递增 `receipt_attempt`；
- 修正后整套重新 QA；
- 未修改卡继续复用有效回执，不新增云端请求。

最后一项是现有缓存机制已经具备的行为，本方案要求保持，而不是将其视为新增优化。

## 4. 提前视觉复核的收益与边界

### 4.1 两种含义不能混淆

**A. 提前准备，不提前访问 provider**

每张卡渲染完成后，立即执行第 3.4 节列出的纯本地工作。结果进入待提交队列，等所有卡片到齐并通过整套 QA 后，再并行执行缺失复核的 POST 或 pending operation 的 GET。

**B. 提前提交付费复核**

每张卡通过局部 QA 后立即调用 NervGate，不必等待其他卡片。这能重叠生图和复核的云端等待，但如果另一张卡随后未通过 QA，或已提交复核的卡片输入随后失效，本次运行可能产生默认流程不会产生的复核请求和费用。

### 4.2 情景估算及其假设

将上述历史运行的相邻完成间隔粗略当作任务时长：

| 卡片 | 生图近似 `g_i` | 复核近似 `r_i` | 单卡合计 |
| --- | ---: | ---: | ---: |
| hero | 26 秒 | 36 秒 | 62 秒 |
| detail | 32 秒 | 40 秒 | 72 秒 |
| benefit | 26 秒 | 34 秒 | 60 秒 |
| function | 30 秒 | 72 秒 | 102 秒 |
| dimensions | 22 秒 | 33 秒 | 55 秒 |
| scene | 26 秒 | 29 秒 | 55 秒 |

以下结果只是使用同一组近似时长构造的情景估算：

| 情景 | 估算 | 必要假设 |
| --- | ---: | --- |
| 当前串行生图＋串行复核 | 约 406 秒 | 历史观察窗口，不是优化后预测 |
| 生图仍串行，完成后立即提交且复核可并行 | 约 191 秒 | 复核具有足够并发额度，无 QA／调度开销和限流 |
| 无限并发，先生图阶段、再复核阶段 | 约 104 秒以上 | `max(g_i) + max(r_i) = 32 + 72`，另加准备、QA 和调度 |
| 无限并发，生图与付费复核完全流水线化 | 约 102 秒以上 | `max(g_i + r_i) = 102`，另加准备、QA 和调度 |
| 全局并发为 4，两阶段分别调度 | 约 124 秒 | 生图约 52 秒＋复核约 72 秒，无失败、限流和额外开销 |
| 全局并发为 4，完全流水线化 | 理论下界约 102 秒 | 仅证明下界，不证明该排程可达 |

191 秒的具体推导为：串行生图完成点依次是 26、58、84、114、136、162 秒，因此：

```text
T = max(各卡生图完成点 + 该卡复核近似时长)
  = max(62, 98, 118, 186, 169, 191)
  = 191 秒
```

该情景隐含复核已经 fan-out；如果复核仍由单个串行 Worker 执行，就不能使用 191 秒。

### 4.3 有限并发下界

对同一阶段的一组非抢占任务，若有效并发为 `C_eff`，则：

```text
T_stage >= max(
  最长单个任务时长,
  该阶段全部任务时长之和 / C_eff
)
```

对包含多个串行依赖阶段的完整流水线，则至少有：

```text
T_pipeline >= max(
  最长单任务链关键路径,
  全部任务链工作量之和 / C_eff
)
```

对于两阶段之间存在屏障的方案，各阶段还应分别计算排程下界和实际排程，再叠加屏障、QA 及汇合开销。任务装箱、依赖、本地资源竞争和优先级可能使实际时间高于上述下界。

以全局并发为 4 的完整生图＋复核流水线为例：

```text
最长单卡关键路径 = 30 + 72 = 102 秒
总工作量 / 4      = 406 / 4 = 101.5 秒

因此 T_pipeline >= max(102, 101.5) = 102 秒
```

这里的 102 秒只是下界，不是可达性证明，也不是预期完成时间。

`C_eff` 不一定等于本地 Worker 配置数。provider 的账号／API key／模型级在途限制、提交速率、轮询和下载速率、429 退避及其他运行对共享额度的占用，都可能进一步降低有效吞吐。因此，所有情景估算都不得写成性能承诺；实际收益必须通过第 7、8 节的基线与交错 A/B 验证。

### 4.4 推荐默认流程

```text
每张卡并行 render
  -> 局部确定性 QA
  -> 并行纯本地 review 准备、已有回执 OCR、数字 OCR
  -> 等待其他卡片

所有卡片到齐
  -> 合并局部 QA，执行全局证据与整套一致性检查
  -> QA 失败：provider GET/POST 均为 0，保留已有准备结果
  -> QA 通过：并行提交缺失 review 或恢复 pending operation
  -> 并行 OCR、汇总 verdict
```

该方案旨在重叠可重叠的本地准备和云端等待，同时保持现有 QA 失败时不发起视觉复核 provider 调用的语义。是否能够隐藏大部分本地准备和 OCR 时间，必须以成功路径计时及端到端关键路径为准，不能由失败路径 OCR 数据直接推断。

### 4.5 可选的推测执行模式

只有安全的“准备流水线＋两阶段 fan-out”已经完成交错 A/B，并证明仍存在具有实际意义的可缩短关键路径时，才评估显式开启的 speculative 模式。

对第 `j` 次准备提前提交的付费复核，定义：

- `F_j`：该请求最终成为默认流程不会产生的额外请求，例如随后整套 QA 失败，或对应卡片输入失效；
- `p_j = P(F_j)`：根据代表性历史运行和当前任务状态估计的概率；
- `c_j`：该请求的完整单位成本；若成本无法可靠折算，则改用额外付费请求数预算。

期望额外请求数和期望额外成本分别为：

```text
E[N_extra] = Σ p_j
E[C_extra] = Σ p_j × c_j
```

启用前必须同时满足：

- 在正式实验前定义最小有意义时间收益，不能用事后观察到的微小波动作为启用理由；
- 交错 A/B 的 P50／P95 结果表明该收益确实存在，且不是以增加 429、超时或其他失败为代价；
- `E[N_extra]` 或 `E[C_extra]` 不超过事先批准的预算；预算未定义、历史 QA 失败率不足或收益不确定时保持关闭；
- 单独报告实际额外付费请求数、实际额外成本及其与估算的偏差；
- 默认关闭，并在配置、trace 和最终报告中明确标记；
- 不重复提交已有 operation，不改变幂等键，不作为默认“语义和请求数不回归”验收的一部分。

## 5. 推荐架构与状态机

### 5.1 Orchestrator-Workers + Map-Reduce

Orchestrator 只负责：

- 构造不可变任务；
- 按依赖关系调度；
- 控制并发、速率、优先级、背压和取消；
- 汇总结果、错误与耗时；
- 提交 completion journal，并统一发布共享状态。

Worker 负责单张素材、单个候选事实或单张卡片，不读写其他任务的状态，不直接发布共享 JSON。

Map-Reduce 的 Reduce 必须按原始计划顺序或规范 task ID 排序，不能按完成顺序决定最终输出。需要逐项即时 checkpoint 的任务不得退化为全部结束后一次性 Reduce。

### 5.2 按轮次汇合的 Evaluator-Optimizer

默认不采用每张卡完全独立的修正循环，而采用**卡片并行执行、整套按轮次汇合**的状态机。每一轮 `r` 对应一套确定的当前成图和 generation；跨轮任务不得直接修改后续轮次状态。

```text
ROUND_PREPARED
  -> 并行 render/restore/prepare
  -> 整套 deterministic QA
  -> QA 失败：禁止本轮任何视觉复核 provider 调用，保留结果并结束
  -> QA 通过：并行获取当前 fingerprint 的缺失复核
  -> 并行回执 OCR、数字 OCR
  -> 按原计划顺序归并
       -> unavailable：保存结果，不执行自动修正，结束本轮
       -> pending：保留待恢复操作，结束本轮
       -> pass：提交整套结果
       -> review 且存在 automatic：准备下一轮修正
       -> review 且无 automatic：提交整套结果并结束
  -> 并行准备目标卡修正
  -> 校验 expected base、累计重试上限和每卡唯一 active attempt
  -> 先持久化 retry-intent，再原子替换目标卡成图
  -> generation 递增，进入 ROUND_PREPARED(r + 1)
```

每轮必须遵守以下不变量：

- 所有当前卡到齐并通过整套 QA 后，才能执行本轮视觉复核的 provider 调用；
- 任一当前 generation 的复核错误使整套成为 `unavailable` 时，保留其他卡已完成的 verdict，但不执行自动修正；
- 自动修正只改变目标卡，未修改卡复用当前成图和有效回执；
- 同一轮内每张卡最多一个 active attempt；
- 修正必须绑定修正前图片摘要、当前 `review_retry_id` 和触发它的 review fingerprint；
- 下一轮开始前的整套 QA 仍覆盖全部卡片；
- 跨进程恢复从最后提交的轮次和 generation 继续，不混合不同轮次的成图、回执或错误。

### 5.3 LangGraph `Send` 与节点内 executor 的边界

以下任务需要逐项即时 checkpoint，默认保留一个 LangGraph 节点，在节点内部使用有界 executor 和 coordinator：

- 卡片生图与排版；
- 视觉复核、回执 OCR 和数字 OCR；
- 自动修正准备。

满足以下条件时，可以使用 `Send`：

- 分支只返回独立的不可变结果；
- 不直接更新 `manifest`、`cache` 或其他共享字段；
- operation 和独立产物足以支持崩溃恢复；
- 不需要分支中途发布共享 JSON；
- join 后可以按稳定顺序完成归并。

规划阶段的 `EXTRACT`、来源复核和 `TEXT_AUDIT` 适合按上述 DAG 使用 `Send`。素材下载也可使用 `Send`，但必须配合 staging 和 join 后统一发布。

若采用卡片级 `Send`，必须预先物化任务，新增带 reducer 的独立 `CardResult` 通道。Reducer 只做纯内存收集，join 按 task ID 去重、检测冲突并规范排序；文件提交放在独立 join/commit 节点，不在 reducer 内写文件。

## 6. 并行正确性设计

### 6.1 Completion journal、单一提交点与共享状态发布

单写入者只是共享 JSON 的写入约束，不是崩溃一致性协议。所有任务结果必须经过同一个 coordinator 提交，Worker 不得直接发布共享 JSON，也不得在 LangGraph reducer 中执行文件写入。

每个 `TaskResult` 至少包含：

- `run_id`、轮次、generation、purpose、task ID 和 attempt；
- operation 或 planning-call 的恢复身份；
- 输入、fingerprint 和 expected base；
- 不可变产物路径及内容摘要；
- 成功结果或可重试、不可重试的结构化错误。

提交顺序固定为：

1. Worker 原子发布自己独有的产物，并验证内容和摘要。
2. Coordinator 校验任务属于当前 generation，且 expected base 仍与当前状态一致。
3. Coordinator 将结果写入持久化 **completion journal**。该记录成功持久化是任务结果的唯一提交点；此后结果视为 `committed`。
4. Coordinator 按原计划顺序或规范 task ID 顺序合并 patch，更新 `cache.json`、`.state/visual-reviews.json`、`visual-review.json` 等投影。
5. 当前阶段或轮次的归约完成后，最后发布 `manifest.json`。逐任务进度以 journal 为准，不要求为了表示进度而提前公开不完整的整套 manifest。

`cache.json`、视觉复核缓存和聚合结果都是可验证、可重建的投影，不得反过来覆盖已提交的 journal。`manifest.json` 是最后发布的对外快照，不是任务完成记录。

恢复时按以下规则处理：

- operation 或 planning-call 已完成，但 completion 未提交：恢复原操作或已保存响应，再重新提交结果，不创建新的逻辑任务；
- completion 已提交、投影未更新：重放 completion patch；
- 投影已更新、manifest 未发布：重建并验证投影后重新归约，最后发布 manifest；
- 产物缺失或摘要不符：该 completion 不得继续视为有效交付；恢复原 operation，不得换 operation ID 盲目重新付费；
- 同一 task ID 的重复 completion 内容一致时幂等忽略；内容不一致时停止发布并报告状态冲突，不能采用 last-write-wins。

自动修正还需要 `retry-intent` 记录。该记录必须先于任何最终图片替换持久化，并包含 expected base、修正后产物摘要和 attempt 身份。恢复时先重放已提交 intent，再判断最终图片处于修正前还是修正后状态。

异常和取消的最终共享状态也由同一 coordinator 发布。必须等已启动 Worker 已收拢或明确转入可恢复状态后，才能写最终 manifest，避免后台任务在最终快照之后继续改变状态。

### 6.2 Generation fencing

所有异步结果都必须携带 generation 和 attempt。Coordinator 在提交前执行 compare-and-swap 式校验，至少核对：

- 当前轮次和 generation；
- 当前最终图片摘要；
- 当前 `review_retry_id`；
- 触发修正的 previous review fingerprint；
- 每卡 active attempt 身份。

过期任务已经取得的不可变产物和 operation state 可以保留用于审计，但其 patch 必须标记为 `superseded`，不得：

- 覆盖当前 manifest 或当前聚合 verdict；
- 增加重试计数或创建新的自动修正；
- 将当前 generation 标记为失败或不可用；
- 触发下一轮付费请求。

单写入者不能替代 generation fencing：串行处理过期写入，仍然会向新状态写入过期结果。

### 6.3 进程崩溃与断电持久性的保证边界

**进程崩溃一致性**由不可变产物、原子文件替换、completion journal 和恢复重放共同保证。单个 JSON 的原子替换只保证读者看到旧文件或新文件，不代表多个 JSON 作为一个事务同时生效；跨文件一致性必须依赖 journal 提交点和重放，而不能依赖写入顺序本身。

**断电或内核崩溃持久性**需要额外保证：

- 临时文件在替换前完成必要的数据同步；
- 文件替换后同步父目录，确保目录项持久化；
- completion 只有在规定同步完成后才能被报告为 `committed`；
- 对用户报告最终完成前，manifest 及其依赖产物也必须满足同样的持久性要求。

如果目标平台无法提供等价的目录同步语义，必须明确降低为“进程崩溃可恢复”，不得宣称已保证断电后不丢失已确认提交。测试中的函数异常注入只能验证进程级恢复，不能替代真实或模拟的断电持久性验证。

### 6.4 NervGate operation 状态机

NervGate 操作采用显式状态机，operation ID、规范化输入摘要、服务端地址、模型和恢复地址必须在首次 POST 前持久化：

```text
prepared
  -> submission_unknown（首次 POST 前持久化）
  -> submitted / processing
  -> delivered
  -> committed

submitted/processing 或传输中断
  -> submission_unknown
  -> 恢复原 operation

任意非终态
  -> failed（仅服务端明确终态失败）
```

各状态和恢复规则如下：

- `prepared`：本地恢复身份已保存，但没有可靠证据表明服务商接受了请求。恢复时使用原 Idempotency-Key 完成提交，不得生成新 operation ID。
- `submission_unknown`：请求可能已经到达服务商。优先查询原 operation；只有服务商明确、权威地证明该 operation 未创建时，才允许使用**同一个 Idempotency-Key**再次提交。响应仍不确定时保持待恢复状态。
- `submitted/processing`：服务商已明确接受或已给出可查询凭据。后续通过原恢复地址查询，不重新创建任务。
- `delivered`：产物已原子发布且摘要验证通过。若进程在产物落盘后、状态更新前崩溃，恢复时重新查询并领取同一 operation 的结果。
- `committed`：对应 completion journal 已提交；这是逻辑结果提交，不要求通过再次付费请求推进。
- `failed`：仅用于服务商明确返回的终态失败。429、超时、连接中断、可重试 5xx 和仍未交付不得写成终态失败。

同一 Idempotency-Key 的多个 HTTP POST attempt 必须计为传输尝试，不得直接计为多个逻辑付费 operation。监控同时报告 HTTP 尝试数、逻辑 operation 数和结果未知数。

旧版 state 若无法判断是否曾提交，按结果未知处理，不得仅因 state 文件存在就断言已提交，也不得直接换新 key。迁移逻辑必须保留原输入摘要和恢复身份。

### 6.5 Astra planning-call journal 与保证边界

每批 `EXTRACT` 和 `TEXT_AUDIT` 都必须有本地 planning-call 记录。其身份至少绑定：

- 服务端、模型和调用类型；
- system 与 instruction 模板摘要；
- 规范化输入，包括稳定 fact ID；
- 输入图片的实际内容摘要。

响应在进入后续来源复核、归约或重试之前先持久化；只有通过结构和业务校验的响应才能标记为 `validated` 并在恢复时复用。失败响应和传输未知不得缓存为成功。稳定 fact ID 是 `TEXT_AUDIT` 输入的一部分，因此文本审核必须等待规范排序、去重和 ID 分配完成。

保证边界必须明确：

- 已持久化且验证通过的响应，在后续崩溃和重放中不得重复请求；
- 响应已到达进程但尚未持久化时发生崩溃，仍可能产生重复请求；
- 如果服务商不提供幂等键或原请求查询能力，传输结果未知时无法保证 exactly-once；
- “无重复付费 operation”的强验收仅适用于具备原操作恢复能力的调用；Astra 必须分别报告已保存响应复用次数和 submission-unknown 次数，不得作超出服务商能力的零重复承诺。

### 6.6 幂等、指纹与数字 OCR 独立缓存

继续以输入摘要和 operation ID 恢复云端操作，并遵守：

- 同一 fingerprint 在任务入队前去重；
- 同一 operation 的恢复不能并发生成第二个 POST；
- 每个 operation 目录继续使用独立锁，全局运行锁继续保护同一输出目录；
- 既有视觉、来源复核和 NervGate operation 的 fingerprint、幂等键及 JSON 序列化方式保持不变；
- `receipt_attempt == 0` 的历史 fingerprint 行为保持不变。

数字 OCR 不得直接复用视觉复核 fingerprint。视觉 fingerprint 不包含 `rendered.metrics`，而数字 OCR 的裁切区域和尺寸线检查依赖 `text_runs`、`schematic` 等排版数据。

新增独立的数字 OCR 缓存命名空间：

```text
number_ocr_key = SHA256(canonical_json({
  "version": NUMBER_OCR_CACHE_VERSION,
  "final_sha256": ...,
  "card": ...,
  "metrics": ...,
  "languages": ["ru", "en"],
  "reader_pipeline": ...
}))
```

缓存键至少覆盖最终成图字节摘要、完整卡片文案、数字 OCR 实际使用的完整 metrics、OCR 语言及区域生成和比较逻辑版本。

`metrics` 变化必须使数字 OCR 缓存失效，但不得因此改变现有视觉 fingerprint 或触发新的付费视觉复核。只缓存已经成功运行本地 OCR 得到的可重放结果；`ocr_unavailable`、reader 缺失、超时等环境性失败不得长期缓存。

### 6.7 取消语义与错误归并

取消采用协作式协议，并作用于整个运行、当前轮次和 provider 调度范围：

- 一旦观察到取消或 QA 失败，立即停止启动新的付费 POST；
- 尚未开始的任务标记为 cancelled，不计为 provider failure，也不写入成功缓存；
- 已经发出的请求不能假定被本地取消，保留其 operation state，并按 `submitted` 或 `submission_unknown` 处理；
- 已开始任务可以收拢至明确状态，或保留为可恢复状态；其已完成且验证通过的结果仍应提交；
- 轮询等待、`Retry-After` 等待、结果下载和本地 OCR 必须有可取消等待或明确的超时边界；
- Coordinator 收拢 Worker 后才能发布最终快照；取消的运行不得被报告为成功完成；
- 如果运行环境无法强制中断阻塞中的本地计算，只能承诺协作式取消。

每个当前 generation 的任务错误独立保存，至少包含 task ID、卡片 kind、错误类别、是否可重试和 operation 恢复身份。错误文本必须经过脱敏，不直接保存密钥、完整提示词或服务商私密响应。

归约按原计划顺序排序，不能按完成顺序决定主错误或最终输出：

1. 任一当前任务因错误而未解决时，整套为 `unavailable`，并列出规范顺序的 pending；保留其他卡的 verdict，不执行自动修正。
2. 没有错误、但存在未请求或尚未提交的复核时，状态为 `pending`。
3. 所有任务均已解决且至少一张卡需要修正时，状态为 `review`。
4. 所有任务均接受且数字检查通过时，状态才为 `pass`。

主错误取规范顺序的第一个错误，其余错误保留在结构化错误集合中。过期 generation 的错误不得参与当前归约。

并行后的失败副作用采用以下验收口径：

- **成功路径**：最终计划、成图摘要、QA、视觉 verdict，以及逻辑 operation 集合应与串行版本一致。
- **失败路径**：不要求付费 HTTP 请求数或实际提交先后与串行完全一致。并行 fan-out 后，后续请求可能在首个错误被观察到之前已经开始。
- 失败路径必须保证：不创建重复逻辑 operation；所有已开始 operation 可恢复；所有已验证成功结果不丢失；错误归并确定化；观察到错误或取消后不再启动新的非必要付费提交。
- 因并行时序造成的额外已启动 operation 必须计入 trace 和验收报告，不能隐藏为“与串行完全相同”。

### 6.8 Provider 限流、重试、背压与公平性

所有云端任务进入统一调度，不允许生图、来源复核和成图复核分别设置额度后简单叠加。

限流至少区分两个维度：

- HTTP 在途请求数，包括提交、查询和结果下载；
- Provider 活跃逻辑 operation 数，包括已提交但仍在轮询的任务。

Astra 与 NervGate 使用各自额度；NervGate 的生图、来源复核和成图复核共享同一额度。默认“全局”指同一运行及其 coordinator 范围。多个输出目录的独立进程不会被同一运行锁自动限流；若要求 provider 账号级上限，必须使用跨进程共享的限额协调，否则只能明确保证单运行或单进程上限。

重试策略必须满足：

- 区分永久错误、限流、可重试服务错误和传输结果未知；
- 429 和可重试服务错误遵守 `Retry-After`，采用有上限的指数退避和抖动；
- 设置每轮及跨进程恢复可累计的重试预算，避免每次重启重新获得无限重试次数；
- NervGate 重试始终沿用原 operation 和 Idempotency-Key；
- SDK 隐式重试必须禁用并交由统一调度，或纳入统一的尝试计数、限流和追踪；
- 校验失败、无权限及其他明确不可重试错误不得盲目重试。

调度队列必须有界：

- ready queue 和 result queue 均设置容量；
- 达到容量时暂停生成新任务或读取更多输入，而不是继续无限创建 Future、`Send` 或大型图片 payload；
- 已完成结果必须及时写入 completion journal；
- 队列满、取消和 provider 限流时不得绕过调度器直接提交。

公平性采用带 aging 的优先级或等价的防饿死机制：

- 默认优先保障正式生图、首次必需复核和已提交 operation 的恢复；
- 推测复核不得挤占必需任务；
- 大量来源复核不得无限推迟正式生图；
- 自动修正不得长期饿死首次生成。

Trace 和验收指标至少报告队列等待时间、最大 ready/result 队列长度、HTTP 最大在途数、活跃 operation 峰值、429 次数、退避时间、各阶段实际额度占用，以及最长饥饿等待时间。

### 6.9 字体缓存与 tracing 上下文

不得让多个渲染线程无验证地共享 `_font` LRU 中的同一个 `FreeTypeFont` 对象。优先改为 Worker/thread-local 字体缓存；也可以采用进程池，或在验证前用锁保护字体测量和绘制。

无论采用哪种方式，并行渲染的 PNG 摘要、文字坐标、尺寸线 metrics 都必须与串行结果一致。不得在 Worker 运行期间清空共享字体缓存。

使用线程池时，每个任务必须显式传播独立上下文，例如为每次提交重新执行 `contextvars.copy_context()`，再通过该上下文的 `run` 调用 Worker。不得在线程间复用同一个 context 或 ContextVar token。

每个 Astra/NervGate span 必须属于正确的 root trace，挂在对应规划、渲染或复核父节点下，不接收其他卡片的 `annotate`，并在线程结束和异常路径正确关闭。

## 7. 分阶段实施计划

### 阶段 0：建立语义与性能基线

#### 0.1 固定语义基线

先固定串行 golden 基线：

- plan、稳定事实 ID、omissions 和 evidence 顺序；
- 成图摘要与排版 metrics；
- QA、视觉 verdict、pending 和 retry plan；
- POST/GET 次数、operation ID、fingerprint 和缓存命中；
- 失败时已经发布的文件、部分结果和 provider 调用。

既有 fingerprint、幂等键和归档恢复行为必须有已知输入 golden tests，后续阶段不得无意修改。

#### 0.2 固定测量对象

- 固定基线 commit、依赖版本、provider／模型配置、超时与轮询参数、运行主机和样例输入；
- 选择覆盖不同素材数量、规划批次和卡片组合的代表性样例集；
- 分别测量完整冷运行、独立 `review`、部分缓存命中和热缓存恢复；
- 每次运行记录 commit、配置、样例 ID、缓存快照 ID、开始时间、错误和重试情况。

#### 0.3 补齐关键路径计时

为下载、EXTRACT、TEXT_AUDIT、来源复核、提交、limiter 等待、provider 排队、轮询、结果下载、OCR、排版、QA、缓存读写以及 Langfuse 初始化和 `flush` 添加 `perf_counter` 墙钟 span。

记录 run／card／operation／parent 关联 ID，以及入队、获得并发额度、提交、provider 接受、完成等时间，使 trace 能区分：

```text
本地调度等待 / provider 限流等待 / 云端处理 / 轮询间隔 / 本地下载与后处理
```

输出本地结构化 timing JSON，同时保留 Langfuse span；不记录密钥或隐私 payload。

#### 0.4 定义缓存状态

- **冷运行：** 使用新的独立输出目录，无可命中的结果缓存，也无已存在可恢复 operation。
- **部分命中：** 从固定缓存快照启动，逐阶段记录实际命中／未命中向量。
- **热缓存：** 从固定缓存快照启动，明确哪些目标结果全部命中，哪些本地 QA、OCR 和 manifest 工作仍需执行。

A/B 两侧必须恢复逻辑等价的缓存快照。不得把优化后的热缓存运行与基线冷运行直接比较，也不得为制造冷运行而删除已有 operation 后盲目重复付费提交。

#### 0.5 Pilot、正式样本量与交错 ABBA

实验单元是一次独立子进程运行。一个 ABBA 区块按 `A → B → B → A` 串行执行，A、B 各观测两次；`pilot` 和 `repetitions` 均表示**区块数**，不是单方案运行次数。pilot 只用于估计自然波动、异常比例、provider 限流、测量成本和正式样本量，不与正式数据合并，也不用于宣布优化有效。

先在相同 commit、相同命令和逻辑等价快照上做 A/A pilot，测量 provider 自然波动和工具测量误差；A/A 结果不得命名为优化收益。候选方案实验再让 `a.cwd`、`b.cwd` 分别指向固定的基线和候选工作副本。正式比较必须满足：

- 使用相同样例、provider／模型配置和逻辑等价的缓存快照，不在真实 provider 上并行执行 A、B；
- 按固定 `ABBA` 区块交错执行；固定 ABBA 不是随机分配，不能据此声称支持随机化检验；
- pilot 的观测数、区块对比值、异常和成本只进入 `pilot_variants` 及 pilot 分析；
- 正式 `repetitions=K` 的样本量、主要指标、最小有意义改善和请求／错误／语义界限，在查看正式结果前冻结；
- 不根据正式结果事后缩小样本量、排除不利区块、替换主要指标或放宽不回归界限。

##### 0.5.1 真实 provider 场景清单

首轮 `run` 基线固定使用 `--analysis model --renderer nervgate --visual-review --review-retries 0`，独立复核固定使用 `review --review-retries 0`。自动修正、推测复核和其他可能新增 operation 的模式另立实验，不混入首轮基线。

| 场景 | 输入与缓存快照 | 预期实际路径 | 主要测量及比较边界 |
| --- | --- | --- | --- |
| **C0 完整冷 run** | 固定 collector／evidence；`snapshot=null`；全新输出目录 | product、plan、来源复核、生图和最终复核均 miss | 端到端、各阶段、规划批次、逐用途 operation、POST／GET、429、成本及实际 plan／卡组；包含全部工作，不能与 review 或命中组合并 |
| **R0 独立冷 review** | 固定 QA 已通过的 complete 归档；在快照副本中移除最终复核回执、cache 和 review operations | 不规划、不生图；每卡提交新的 final-review operation | `ozon.review`、逐卡复核、回执与数字 OCR、POST／GET 和 verdict；只能与相同归档、卡组的 review 比较 |
| **P0 product 命中** | 仅保留匹配的输入、product、素材及 product cache；plan、生图和复核未命中 | product hit，其余 miss | 分离素材准备与后续关键路径；端到端时间不得称为“纯 planning 时间” |
| **P1 部分生图命中** | 固定 product／plan／来源回执；仅为指定卡保留有效 originals、cache 和 operations；最终复核全 miss | product／plan hit，指定卡 original hit，其余 original miss | 命中卡与 miss 卡分开报告；本地排版和最终复核仍覆盖全部卡，不同命中卡集合不得直接比较 |
| **P2 部分 review 命中** | 固定 complete 归档；仅为指定卡保留匹配回执和 cache | 指定卡 review hit，其余卡 submit | 逐卡 fingerprint、POST、回执 OCR 和数字 OCR；不得与全冷或全热 review 混合 |
| **H-run／H-review 全热** | 完整一致且全部 fingerprint 有效的已交付归档 | **0 次 provider HTTP**；仍有本地排版、QA、OCR 或 manifest 工作 | 验证本地缓存与本地关键路径；任何 provider 请求都视为协议偏离，不能用冷运行收益解释热缓存结果 |
| **X-resume 原操作恢复** | 从真实中断取得的 pending operation，或已交付 operation 缺本地产物的快照 | `operation_mode=resume`，沿用原 operation ID，仅 GET，禁止新 POST | 首轮只做单侧身份、恢复和成本基线；不能与 0-HTTP 热缓存混为一类 |

样例集至少登记以下覆盖，具体代表样例在付费运行前冻结：

| 样例 ID | 覆盖目的 | 使用限制 |
| --- | --- | --- |
| `wpt-mixed` | WPT 输入和归档中的三个 `--photo-for`，覆盖六卡、云端与 `source_photo` 混合、尺寸数字 OCR | 与全云端版本分开统计 |
| `wpt-all-cloud` | 同一输入但不加 `--photo-for`，覆盖六张云端生图和六张视觉复核 | 请求数和关键路径与 mixed 不同，不得合并 |
| `<multi-batch-real>` | 真实多素材、多规划批次商品；实际批次数以冻结的 product／plan 为准 | 不使用 planning golden 的伪造商品代替真实 provider 样例 |
| `<sparse-real>` | 真实 2–4 卡商品，避免结论只适用于六卡任务 | 卡组、输入和证据须单独冻结 |

远程素材主实验优先使用内容固定、带 SHA-256 清单的本地镜像；保留原 URL 的运行作为独立下载覆盖组，不与本地镜像组直接比较。

每次运行都保存**预期和实际命中向量**：product、plan、每张卡的 cloud original、每张卡的 final review。实际向量偏离预期时标为协议偏离，不得悄悄并入目标场景。冷 run 的 provider 输出具有随机性，独立运行之间不要求 plan／PNG 字节一致，但必须报告实际卡组、业务不变量和 operation 数；固定归档上的 R／P／H 场景才执行严格语义等价检查。

`perf_ab.py` 会把同一静态快照复制给每轮运行。若快照包含真实 pending operation，A、B 将查询同一个云端 operation，先运行的一侧会改变后运行一侧的起点。因此 X-resume 不得直接用同一 pending 快照做 ABBA 时间比较；未来若做恢复 A/B，必须为每次运行准备独立且状态匹配的 operation，并扩展逐运行快照映射。

##### 0.5.2 执行与付费保护登记

所有真实 provider 场景，包括 partial、hot 和 review，都在场景 JSON 中显式写 `paid=true`。关键词检查不能发现热缓存失效后的付费调用，`--allow-paid` 也只是授权，不是预算控制。

| 登记项 | 登记值 |
| --- | --- |
| 实验、场景和样例 ID | `<待登记>` |
| A／B commit、dirty、依赖和运行主机 | `<待登记>` |
| provider、模型、endpoint、账号标签、超时和轮询配置 | `<待登记；不得记录密钥>` |
| 缓存快照 ID、SHA-256 清单及预期命中向量 | `<待登记>` |
| OCR reader／语言包、`photo_for`、trace 和 timing metadata | `<待登记>` |
| 付费冒烟及 pilot ABBA 区块数 `M` | `<待登记>` |
| 每区块及总 Astra 调用、各用途逻辑 operation、费用上限 | `<待登记>` |
| 低额度账号／key、外部配额和人工停止条件 | `<待登记>` |
| 正式区块数 `K` | `<pilot 后、正式测量前登记>` |

获得明确付费授权后，先执行 1 个 ABBA 区块作为付费冒烟，确认命中向量、请求数、费用和错误，再进入 pilot。若采用“每侧约 5–10 次”的经验 pilot 预算，工具需要 3–5 个区块，对应每侧实际 6–10 次；这不是统计充分性的替代条件。子进程失败后工具仍可能继续后续区块，因此真实付费运行必须配合外部配额和逐区块人工检查。

热缓存场景还应在隔离环境中取消 provider 凭据，并确认 `.env` 不会重新注入 key，使意外调用失效即失败。不得为制造冷运行而删除已有 operation，也不得把 `cache_snapshot_id` 标签当作快照内容校验。

##### 0.5.3 统计分析与正式样本量

冷运行、独立 review、部分命中和热缓存恢复分别登记、分别判定。每个场景只指定一个主要耗时指标；默认候选为完整子进程 `wall_seconds`，`root_duration_seconds` 用于核对应用内根 span，不能替代包含进程启动和收尾的端到端墙钟时间。

若预登记采用相对改善，对正式区块 `k` 计算：

```text
d_k = mean(log(T_B,k,1), log(T_B,k,2))
      - mean(log(T_A,k,1), log(T_A,k,2))
```

`d_k < 0` 表示 B 更快。所有正式区块等权，报告 `mean(d_k)`、预登记类型的置信区间、`exp(mean(d_k))` 几何平均耗时比及 `1-exp(mean(d_k))` 相对改善。ABBA 可平衡一阶位置趋势，但不能自动消除非线性漂移、位置与方案交互、缓存残留或 provider 突发拥塞。

主要判定采用最小有意义改善检验。若最小有意义相对改善为 `r_min`，定义 `δ_log=-log(1-r_min)`；只有 `d` 的预登记单侧置信区间上界小于 `-δ_log`，主要耗时条件才通过。若改用绝对秒数尺度，则预先登记 `Δ_min` 和相应区块差值规则，两种尺度只能选一种作为主要检验。

以 pilot 区块对比值标准差 `s_d` 做正态近似时，正式区块数可初步估算为：

```text
K >= ceil(((z_(1-α) + z_(1-β)) * s_d / δ)^2)
```

其中 `δ` 按所选尺度取 `δ_log` 或 `Δ_min`，每个正式区块包含 A、B 各两次观测。小样本时应使用预登记的 t／非中心 t 方法重新核算，并对保守方差上界做敏感性分析；pilot 偶然低方差不得直接产生乐观样本量。若估算成本超过预算，应继续改进测量或把结论限定为“不确定”，不得把样本量设为零或降低门槛。

P50／P95 与主要区块效应同时报告，但不得混为同一个估计量。当前工具使用 nearest-rank，单方案样本量小于 20 时 P95 就是最大值；这只是算法性质，不是充分样本量标准。若 P95 是硬性验收指标，必须另行登记尾部效应、允许回归量、区间方法和足以支持判定的样本量，否则写“尾部效果不确定”。

非零退出、语义失败或无效 timing 不得被静默删除。它们仍进入全部计划运行的失败与安全分析；若区块退出耗时主分析，必须报告区块完整性和剩余功效。只有预登记的、尚未访问 provider 的基础设施故障才允许补跑，原记录仍须保留。

##### 0.5.4 正式测量前阈值登记表

所有界限须在查看正式 A/B 结果前冻结。pilot 用于了解事件量级和可行性，不得把 pilot 中观察到的最大值自动变成容许回归。

| 类别 | 指标与分母 | 预登记判定规则 |
| --- | --- | --- |
| 主要性能 | 区块对数耗时比或区块秒数差 | `r_min／Δ_min=<待登记>`；置信区间规则 `<待登记>` |
| 尾部 | 单方案 P95 及预登记尾部对比 | 允许回归量、区间方法和最低信息量 `<待登记>`；不足则不确定 |
| 数据质量 | 实际命中向量、有效 root、协议偏离数 | 命中向量必须匹配；有效样本及偏离处理 `<待登记>` |
| 逻辑请求 | 按 EXTRACT、TEXT_AUDIT、生图、视觉复核等分类的逻辑 operation 签名 | 无故障成功路径与基线一致；重复付费 operation 为 0；适用例外 `<待登记>` |
| HTTP 尝试 | 每次运行的 POST、GET、轮询、下载及重试次数 | 每类允许差值／比率及区间规则 `<待登记>` |
| 429 | `429 数／可观测 NervGate HTTP 尝试数`，同时保留每运行计数 | B 的绝对上限及 B−A 非劣界限 `<待登记>` |
| HTTP 错误 | 明确 4xx、5xx、传输错误各自分子和分母 | B 的绝对上限及 B−A 非劣界限 `<待登记>` |
| 超时 | 每运行是否超时，以及每逻辑 operation 超时率 | 上限、非劣界限和聚类区间方法 `<待登记>` |
| 失败运行 | 非零退出或预登记语义失败的运行数／全部计划运行数 | 上限、非劣界限和区间方法 `<待登记>` |
| 结果未知 | submission-unknown 等每运行计数 | 允许增量及恢复要求 `<待登记>` |
| 语义 | 每运行 golden／等价性检查 | 必过字段、容许差异及非劣规则 `<待登记>` |
| 成本 | 每区块及总逻辑 operation 和实际费用 | 硬上限及停止规则 `<待登记>` |
| 多重性 | 多场景、多指标和敏感性分析 | 主要场景／指标及多重性处理 `<待登记>` |

零次观察到 429、错误或失败不代表真实风险为零，必须报告置信上界和暴露量。分母为零、timing 缺失或计数不可观测时结果为“不可估计”，不得写成零率。同一 provider 运行内的多次 HTTP 尝试可能相关，不能未经说明就当作独立 Bernoulli 观测。

确定性离线 golden 中的稳定事实 ID、归并顺序、evidence／omissions、PNG 摘要、metrics、QA、verdict 和恢复投影必须精确通过，不能用性能收益抵消。真实 provider 的非确定性输出不要求独立运行字节一致，但须在正式测量前冻结规范化字段、业务不变量、等价性 rubric、盲评和仲裁规则。每次正式运行都产生可审计的 `semantic_pass／semantic_fail` 及差异清单，子进程返回码为 0 不能替代语义通过。

##### 0.5.5 当前工具与后续分析边界

`scripts/perf_ab.py` 当前是实验执行器和描述性汇总器，不是完整统计分析器。`summary.json` 提供样本数、墙钟／根耗时 P50／P95、失败数、`timing_n`、NervGate HTTP 尝试、429 和错误 span；区块差值、离散度、置信区间、样本量、非劣检验、多重性控制和语义 diff 必须读取 `raw.json`、逐运行 timing JSONL 及语义产物另行计算，不能只对两个 P50／P95 作差后宣布通过。

还应保留以下口径边界：

- `wall_seconds` 对成功和失败子进程均记录，summary 的墙钟分位数不会自动排除失败运行；
- `timing_n` 只表示 timing 文件存在，有效根耗时须看 `root_duration_n` 并检查 `timing_error`；
- timing 缺失或 legacy JSON 时，HTTP／错误计数的零可能是“未观测”，不是实测零；
- `http_attempts` 和 `http_429` 只统计带有效 `http_status` 的 `nervgate.http` span，不包含 Astra，无状态传输失败也可能不进入分母；
- `error_spans` 是所有被追踪 span 的错误计数，不是纯 HTTP 错误数，不能除以 `http_attempts` 后称为 HTTP 错误率；
- 逻辑 operation、重复付费、结果未知、超时、缓存向量和逐用途请求数仍须从原始 trace／产物汇总；
- 工具记录 commit／dirty，但不强制 A、B 配置等价；`cache_snapshot_id` 只是标签，快照 SHA-256、模型／依赖、环境及 `--timing-metadata` 均由实验登记和命令显式固定。

**阶段 0 验收：** 能还原每次运行的完整关键路径；具有原始 trace、语义 golden、缓存状态、请求与错误基线、pilot 离散度、正式样本量及预先登记的 A/B 判定规则。上述模板已经给出，但真实场景登记值、预算、阈值和样本量必须在实际 pilot 前后按顺序填写，不能由离线冒烟结果代替。

### 阶段 1：先落协调器，不改变并发

在不引入并行的情况下完成：

- 不可变任务结构；
- coordinator 单写入者；
- completion journal 和局部 patch；
- 逐项即时 checkpoint；
- generation fencing；
- 下载 staging 的发布协议；
- NervGate 显式状态机和 Astra planning-call journal；
- 既有 fingerprint 和幂等键 golden tests。

**验收：** 与当前串行版本输出和恢复行为一致；在 operation 交付后、cache 发布前，cache 发布后、manifest 发布前，以及 retry journal 发布后等窗口中断，均可恢复且不创建重复逻辑 operation。

### 阶段 2：素材下载与卡片渲染并行

先完成下载 staging、字体隔离和 ContextVar 传播，再启用素材下载及六卡渲染 fan-out。云端原图 cache 和已完成卡片进度必须逐项提交，单卡失败不得丢失其他成功结果。

**验收：** 输出顺序、PNG 摘要、metrics 和最终 verdict 与串行一致；无 lost update；完成顺序打乱不改变结果；性能按第 8 节判定。

### 阶段 3：按五阶段 DAG 改造 planning

依次落地并行 `EXTRACT`、稳定 ID 预归并、来源复核 fan-out、assignments 串行前缀归并和并行文本审核。不得通过最终重编号或按 fingerprint 排序替代串行前缀语义。

**验收：** 计划、事实 ID、evidence、omissions 和 suggestions 与串行 golden 一致；来源失败时不发布不完整有效 plan；已验证 planning 响应可恢复复用。

### 阶段 4：视觉复核 fan-out

在保留整套 QA 门控的前提下并行新 POST、原 operation GET、回执 OCR 和数字 OCR。明确失败前已入队操作允许完成；出错后停止继续 dequeue，并按计划顺序聚合错误和结果。

**验收：** 成功路径逻辑 operation 集合和最终 verdict 与串行一致；失败路径满足第 6.7 节恢复与错误归约要求；共享 provider 额度不被各 Worker 池叠加突破。

### 阶段 5：QA 前纯本地准备流水线

加入不可变输入快照、提前回执读取、数字 OCR 独立缓存和 QA 后统一 provider 调度。避免 QA、复核准备和复核执行重复读取相同图片。

**验收：** QA 失败时 provider GET/POST 均为 0；QA 通过后复核请求并行；准备时间与渲染时间确有重叠，且端到端关键路径达到预先登记的改善条件。

### 阶段 6：并行自动修正与恢复

只并行准备需要修正的目标卡，保持现有行为：**未修改卡不新增云端请求**。继续保持累计重试上限、retry journal 先发布、`new_receipt` 的 receipt attempt 递增，以及修正后整套重新 QA。

**验收：** 仅目标卡产生新 fingerprint 和必要的新请求；重试历史与串行版本一致；任意 operation 后中断均可恢复；过期 generation 不影响当前状态。

### 阶段 7：根据 trace 决定是否做推测复核

- 比较阶段 5 的云端 Worker 空闲时间、排队时间和关键路径；
- 按第 4.5 节估计期望额外请求数和期望额外成本，并事先批准预算；
- 只有时间收益和成本门槛同时满足时才启用，否则保持关闭；
- speculative 模式不改变默认行为，也不豁免正确性、幂等和错误不回归要求。

## 8. 测试与验收

### 8.1 不用墙钟时间做脆弱单元测试

使用受控 fake clock、event/barrier 和模拟 provider：

- 若所有任务串行，测试会超时或无法通过 barrier；
- 验证不同 Worker 确实同时处于等待状态；
- 验证完成顺序打乱后，输出顺序仍稳定；
- 验证 limiter 的最大在途请求数和单位时间请求速率；
- 注入 429、`Retry-After`、5xx、超时和慢任务，验证退避、恢复、优先级及无盲目重复 POST。

现有顺序敏感 mock 应改为按 kind、fingerprint、call_kind 或请求内容分派，不依赖 `next(iterator)`、`len(calls)` 或完成顺序。图结构测试验证依赖和状态，不再硬编码串行节点序列。

确定性模拟用于验证排程和上限；真实 provider 的重复交错 A/B 用于验证实际性能，二者不得互相替代。

### 8.2 正确性与恢复测试矩阵

| 范围 | 必测场景 | 核心断言 |
| --- | --- | --- |
| EXTRACT | 多批并行、乱序完成 | 请求输入不变，最终计划与串行 golden 一致 |
| 稳定 ID | 跨批重复、无效首候选、无效重复候选 | `seen`、序号消耗和最终 ID 与串行一致 |
| Suggestions | 同 kind 出现在多个批次 | 串行前缀最后一条生效，与完成顺序无关 |
| Assignments | 前批、本批和未来批角色影响同一事实 | 未来批角色不可提前可见，前缀语义与串行一致 |
| 角色归并 | 同 asset 多角色和重复 signature | `seen_roles`、覆盖顺序和 omissions 稳定 |
| TEXT_AUDIT | 多批并行、批准 ID 交叉 | 使用稳定全局 ID，不误批准其他候选 |
| 最终归并 | 冲突事实、多来源 evidence | facts、`group[0]`、source IDs、evidence 和 omissions 顺序稳定 |
| 来源失败 | 一个复核 unavailable，其他已完成 | 保留独立 operation/回执，不发布不完整有效 plan |
| 下载 | 多素材并行、乱序完成 | assets 顺序不变，所有安全限制保留 |
| 下载失败 | 一个素材失败，其他已成功或在途 | 不发布部分 product，staging 可安全清理或恢复 |
| Staging 恢复 | 遗留文件被篡改或只写一半 | 重新解码校验，不按文件名直接信任 |
| 六卡渲染 | 云端和本地混合、乱序完成 | manifest 按计划顺序，无 lost update，路径独立 |
| 字体并发 | 多卡重复渲染和长俄文 | PNG 摘要、文字框和 metrics 与串行一致 |
| Tracing | 多线程异常和正常结束 | trace ID、父子 span、annotate 隔离和 end 均正确 |
| NervGate 去重 | 同 fingerprint 同时入队、同 operation 并发恢复 | 最多一个逻辑 operation，网络不确定时恢复原身份 |
| NervGate 状态 | prepared 后未 POST、POST 结果未知、delivered 后中断 | 使用同一幂等身份恢复，不盲目新建或重复提交 |
| Astra 恢复 | 响应已保存、响应未保存、传输未知 | 已验证响应复用；未知次数单列，不作 exactly-once 假承诺 |
| 统一限流 | render、source review、final review 同时排队 | 合计在途不超过共享额度，队列有界且无永久饿死 |
| QA 门控 | 任一全局、单卡或整套一致性检查失败 | 准备阶段 provider GET/POST 均为 0 |
| QA 后分流 | 新任务、pending、delivered、有效缓存 | 分别 POST、原 GET、本地读取、无网络 |
| 数字 OCR 键 | final 不变但 metrics 改变 | 数字 OCR 重算，视觉 fingerprint 不变，无新增视觉 POST |
| 数字 OCR 恢复 | reader 缺失后安装语言包 | 环境性失败未被永久缓存，恢复后可重新读取 |
| 视觉缓存兼容 | 旧 fingerprint、receipt attempt 0、旧归档 | 旧回执继续复用，不因摘要算法变化重复付费 |
| 复核错误 | 多卡同时失败、部分在途成功 | `unavailable` 优先级和 cards/pending 顺序确定，成功结果保存 |
| 失败调度 | 首错时仍有排队任务 | 出错后不再 dequeue，已完成或在途结果不丢失 |
| 即时 checkpoint | delivered 后 cache 前、cache 后 manifest 前崩溃 | 恢复不重复付费，成功进度可重建 |
| 复核 checkpoint | 单卡回执已接受、其他卡失败或中断 | 已接受回执和 cache patch 不丢失 |
| 重试 checkpoint | journal 后 manifest 前、outcomes 后 summary 前中断 | 恢复不重复修正或提交，状态可重放 |
| Generation fencing | 旧 review 晚于新成图完成 | 旧 patch 标为 superseded，不覆盖当前 verdict 或计数 |
| 自动修正 | 多目标卡并行、非目标卡已完成复核 | 仅目标卡产生新 fingerprint/请求 |
| Receipt attempt | malformed receipt 触发 `new_receipt` | attempt 正确递增，新旧回执均保留 |
| 重试限额 | journal 与 manifest 计数不同、手工换图后重试 | 累计次数取现有规则较大值，不被并行或换图重置 |
| OCR 并发 | 回执与数字 OCR 同时运行、fallback/timeout | 临时目录不冲突，错误分类不变 |
| 归档兼容 | 旧 manifest、缺 reference、缺 effective plan、无 `.state` | 仍能 review 和恢复，不重新规划或生成成图 |
| 全量回归 | `python -m unittest discover -s tests -v` | 全部通过 |

### 8.3 性能测量与报告

优化前后按阶段 0 执行交错 A/B，并分别报告：

- 冷运行端到端 P50／P95、离散度和置信区间；
- 独立 `review` 的 P50／P95；
- 部分命中与热缓存恢复的 P50／P95，以及逐阶段缓存命中率；
- 各阶段关键路径、本地调度等待、provider 限流等待和本地资源等待；
- 按 EXTRACT、TEXT_AUDIT、生图、视觉复核、轮询和下载分类的云端请求数；
- HTTP 尝试数、逻辑 operation 数、重复付费 operation 数、结果未知数；
- 最大在途数、请求速率、429／HTTP 错误率、超时和失败运行比例；
- 计划、成图摘要、QA 和视觉 verdict 的语义差异；
- speculative 模式如开启，另报实际额外付费请求数、实际成本及期望成本偏差。

P50 与 P95 必须同时观察：P50 改善不能掩盖明显尾部回归；样本不足或区间过宽时应报告“不确定”，不得宣称收益已经成立。

### 8.4 不回归与性能通过条件

默认非 speculative 方案必须满足：

- 在无故障、相同输入和相同缓存状态的验收运行中，云端逻辑 operation 集合与串行基线一致，重复付费 operation 数为 0；
- 故障注入下满足第 6.7 节的失败副作用口径，不承诺实际 HTTP 请求数与串行完全相同；
- QA 失败时视觉复核 provider GET/POST 数为 0；
- 429 率、HTTP 错误率、超时率和失败运行比例不得越过根据 pilot 在正式 A/B 前冻结的容许界限；
- 计划、QA、最终 verdict、缓存正确性和恢复语义不回归；
- 冷运行、`review` 和热缓存恢复分别判定，不用其中一项收益抵消另一项回归；
- P50／P95 的最小有意义改善及允许的调度开销，应在正式 A/B 前登记；本文不预设未经验证的固定提升百分比。

有限并发下，不以“所有任务耗时之和”作为唯一基线，也不要求并行阶段必然接近“最慢任务”。性能判断应结合第 4.3 节的工作量／关键路径下界、实际排程、provider 限流和调度开销。

只有在请求、错误、语义和恢复能力均不回归，且预先登记的性能条件得到满足时，才能宣布对应阶段通过性能验收。

## 9. 实施边界

- 不通过跳过来源复核、数字 OCR 或 QA 来换速度。
- 不降低图片质量、证据要求或 SKU 校验强度。
- 不改变默认的视觉复核 QA 门控；QA 失败时 provider GET/POST 均为 0。
- 不把未验证的理论加速写成已达成结果。
- 不让 Worker 并行写入共享 JSON，不以单写入者替代 completion journal。
- 不把不同 generation 的成图、回执、错误或重试计数混合。
- 不因一个卡片失败而重复提交其他卡片已完成的云端操作。
- 不承诺失败路径的实际提交先后和 HTTP 请求数与串行完全一致，但必须保证无重复逻辑 operation、结果可恢复和错误归并确定化。
- 不对不具备服务端幂等或恢复能力的 Astra 调用承诺绝对 exactly-once。
- 不改变既有 fingerprint、幂等键和归档格式来换取实现便利；确需变更时必须单独设计迁移与兼容验收。

推荐按阶段 0–6 顺序实施。推测复核仅在默认方案完成实测、收益和期望成本门槛均满足后单独评估。
