# Ozon Agent 架构与代码索引

这个 Agent 把一个 1688 SKU 的商品资料做成一套俄语 Ozon 商品图。操作员先用浏览器采集器导出 JSON。Agent 从导出文件选定商品与 SKU，建立文案和图片的证据关系，再把成图、质检结果和逐图复核记录写入 `--out`。批量导出也按每次一个 SKU 运行。仓库里有三款鞋的原始导出，以及可离线重建的 WPT 红色扑克牌样例。[上游采集器说明](https://github.com/ndjefn/-/blob/92b9eb6bf9d5c6934d72b9d86966800f27874316/tests/TECH-001/materials/collector/README.md) · [鞋款采集数据](../samples/shoot) · [WPT 样例输入](../samples/wpt-red/input)

## 两个入口，一张 LangGraph

`python -m pipeline run` 从采集数据开始生成。`python -m pipeline review --out <目录>` 从一次已完成的归档开始，读取当时的商品、实际使用的规划、参考图和最终 PNG。两条路径都进入 `_build_agent` 编译的 `ozon_agent`。图中方框使用代码里的节点名，也是在 Langfuse 中可查的名称。[CLI 入口](../pipeline/__main__.py) · [图定义](../pipeline/run.py#L520) · [节点顺序测试](../tests/test_workflow.py)

```mermaid
flowchart TD
    START([START]) -->|run| load_product
    START -->|review| load_archive
    load_product --> plan_cards
    plan_cards --> select_photos
    select_photos -->|有待渲染的卡片| render_card
    select_photos -->|已处理全部卡片| quality_check
    render_card -->|还有下一张| render_card
    render_card -->|最后一张已落盘| quality_check
    quality_check -->|请求复核或已有复核记录| visual_review
    quality_check -->|仅生成且无复核记录| finish
    load_archive --> visual_review
    visual_review -->|已请求复核、整套为 review 且有自动修正| retry_review
    retry_review --> quality_check
    visual_review -->|本轮结束| finish
    finish --> END([END])
```

`AgentState` 在节点之间传递商品、初始规划、实际规划、已渲染卡片所在的 `manifest` 和复核结果。`RunContext` 提供本次的输出目录、供应商素材目录、推理型号、是否请求复核与重试上限。跨进程恢复依赖输出目录里的文件。生成途中每完成一张图就更新 `manifest.json`，确定性 QA 失败时停止运行。[状态与上下文](../pipeline/run.py#L162) · [逐卡写入](../pipeline/run.py#L340) · [QA 节点](../pipeline/run.py#L364)

归档入口 `load_archive` 要求 `manifest.status=complete`，核对 SKU、参考图及最终图片的摘要，并恢复已登记的修正。较早的归档缺少 `effective-plan.json` 时，会按原规划和已记录的选图参数重建实际规划。执行 `run --visual-review` 或 `review` 会在需要时请求新回执。普通 `run` 发现已有复核记录时会读回可验证的回执。[归档加载](../pipeline/run.py#L466) · [旧归档与摘要测试](../tests/test_review_resume.py#L264)

## 功能对应的实现与测试

| 功能 | 代码如何实现 | 代码与测试 |
| --- | --- | --- |
| 从导出中选择商品与规格 | `_inputs` 校验 `offerId` 与 `sourceUrl`。批量文件用 `--offer` 或 `--url` 选中唯一商品，`--sku` 匹配唯一 ID 或规格名。`prepare_product` 读取 `skuList`、图集与详情图，排除已知的其他 SKU 专图，并将包装规格单列为 `packaging`。 | [输入校验](../pipeline/run.py#L83) · [商品导入](../pipeline/product.py#L212) · [导入测试](../tests/test_product.py) |
| 保存素材和补充证据 | 可选的 `--evidence` 文件按商品和 SKU 绑定本地照片、来源 URL 与已核对的双语观察。读取远程图片时校验来源和可解码性。`product.json` 保存 `assets` 与 `sources`，原始照片按内容摘要写入 `materials/`。 | [素材与来源](../pipeline/product.py#L142) · [采集数据端到端测试](../tests/test_run.py#L57) |
| 提取事实和核对俄语 | `--analysis evidence` 从含 `ru` 和 `fact_kind` 的已核对来源规划。默认的 `model` 模式保留这些来源，将实际图片分批交给 `REASONING_MODEL` 配置的推理模型提取候选事实、素材角色和卡片建议。新提取的文本和 OCR 事实还经过纯文本俄译核对。`chat` 通过流式 Chat Completions 或 Responses API 取得完整答复并核对返回型号。 | [候选事实与模式选择](../pipeline/planning.py#L406) · [俄译核对](../pipeline/planning.py#L281) · [推理客户端](../pipeline/llm.py#L52) · [推理测试](../tests/test_llm.py) |
| 核实候选来源图片 | `verify_source` 用 `REVIEW_IMAGE_MODEL`（缺省沿用 `IMAGE_MODEL`）指定的核验模型比对选中 SKU 的参考图与来源图。缺少参考图时要求从图中读回准确的 SKU 标签。OCR 候选由模型独立抄录，本地读取回执并与候选原文比对。`valid_source_receipt` 将结果绑定到 SKU、两张图片的摘要和具体主张。回执在 `source-visual-evidence/`。 | [来源复核](../pipeline/source_review.py#L183) · [回执校验](../pipeline/source_review.py#L140) · [来源复核测试](../tests/test_source_review.py) |
| 决定做哪些图、写哪些卖点 | `make_plan` 按 `CARD_RULES` 依次考虑主图 `hero`、细节 `detail`、卖点 `benefit`、用途 `function`、尺寸 `dimensions`、场景 `scene`。规则检查原句、数值、单位、测量对象和适用照片，剔除冲突事实。主图缺商品身份或对应照片时停止，其他图缺证据时记入 `plan.json` 的 `omissions`。采纳的事实写入 `facts.json`。 | [卡片规则](../pipeline/planning.py#L16) · [规划实现](../pipeline/planning.py#L520) · [规划测试](../tests/test_planning.py) |
| 选用参考照片与定稿文案 | `--photo-for KIND[=ASSET_ID]` 指定某张卡使用供应商原图排版，替代照片须符合图型和事实绑定。`plan.json` 保留初始规划，`effective-plan.json` 记录实际选图，`copy.json` 记录每张图的俄语标题、正文和 `fact_ids`。 | [选图校验](../pipeline/run.py#L246) · [定稿写入](../pipeline/run.py#L317) · [换图测试](../tests/test_review_resume.py#L204) |
| 生成画面与排版 | 默认 `--renderer nervgate` 按卡片角色和参考图请求云端原图，提供方由 `IMAGE_PROVIDER` 选择（`nervgate` 或 `modelscope`），型号由必填的 `IMAGE_MODEL` 指定。`--renderer local` 直接使用选中的照片。两种路径都由 Pillow 的 `render_card` 排俄语文字，输出 `900 × 1200` 的 PNG，并记录照片边界和文字框。`originals/` 保存原图，`images/` 保存最终成图。 | [渲染方式选择](../pipeline/run.py#L276) · [提供方选择](../pipeline/imagegen.py) · [NervGate 适配器](../pipeline/nervgate.py#L112) · [ModelScope 适配器](../pipeline/modelscope.py) · [本地排版](../pipeline/render.py#L160) · [排版测试](../tests/test_render.py) |
| 确定性 QA | `check_set` 解码最终文件，验证非空白、3∶4 比例、整套尺寸一致、文字排版指标和已记录的摘要，再核对素材、俄语文案、事实和来源。生成或自动修正后的 `quality_check` 将问题写入 `qa.json` 的 `issues`。独立 `review` 在比较图片前也会做这项检查，初检失败时终端报告首个问题，此时目录里的 `qa.json` 仍是上次记录。 | [套图 QA](../pipeline/quality.py#L162) · [归档复查入口](../pipeline/quality.py#L280) · [QA 测试](../tests/test_quality.py) |
| 复核成图与可见数值 | `review_card` 给参考图与成图各加六位编号，Flare 返回 PNG 回执。本地 OCR 读回两个编号及商品、文案、版式三项判定。`check_numbers` 从成图像素独立读取数字与单位，有尺寸示意图时另读横轴和纵轴。即使模型判为 `pass`，数字不符仍会得到 `review`。原始回执在 `visual-evidence/`，逐图结论在 `visual-review.json`。 | [成图回执](../pipeline/image_review.py#L94) · [像素数字核对](../pipeline/caption_ocr.py#L72) · [回执测试](../tests/test_image_review.py) · [数字 OCR 测试](../tests/test_caption_ocr.py) |

### 提示词在哪里

| 要调整的行为 | 使用的提示词 |
| --- | --- |
| 推理模型如何理解 SKU、采信证据、提取事实以及核对俄译 | [总提示词 SYSTEM](../pipeline/planning.py#L48) · [提取模板 EXTRACT](../pipeline/planning.py#L150) · [翻译审核 TEXT_AUDIT](../pipeline/planning.py#L168) |
| 云端如何保留商品外观，为俄语排版留白 | [各图型要求 ROLE_PROMPTS](../pipeline/run.py#L108) · [生图请求 _prompt](../pipeline/run.py#L118) |
| Flare 如何判断来源图的 SKU、测量对象和可支持的主张 | [来源回执模板 SLIP](../pipeline/source_review.py#L23) · [按角色、视觉观察或 OCR 组装提示词](../pipeline/source_review.py#L49) |
| Flare 如何比较参考图与最终成图 | [成图复核 INSTRUCTIONS](../pipeline/image_review.py#L20) |

## 复核状态、重试与中断恢复

交付时同时看 `manifest.json` 的三个字段。`status=complete` 表示本次图流程走到 `finish`，`qa_status=passed` 表示确定性检查通过。整套视觉复核通过看 `visual_review_status=pass`。`pending` 表示尚未复核或仍有图等待结果，`review` 表示有图需处理，`unavailable` 表示本轮获取或验证回执时遇到错误。后两种状态的逐图原因与下一步在 `visual-review.json`。[复核结果汇总](../pipeline/quality.py#L280) · [运行清单写入](../pipeline/run.py#L500)

`review` 和 `run --visual-review` 会为待处理卡片生成 `retry_plan`。当整套状态为 `review` 且计划含 `automatic=true` 的条目时，Agent 执行这些修正，再走 QA 和视觉复核。如果后续卡片领取回执失败使整套变为 `unavailable`，本轮会保存先前判定并结束。恢复原操作后可继续处理。默认每张卡累计最多修正 3 次，`--review-retries N` 可调整上限，`0` 表示只审当前图。首次取回缺失的复核回执仍可能调用图像服务。[重试决策](../pipeline/review_retry.py#L34) · [图中的修正循环](../pipeline/run.py#L434)

| 复核发现 | Agent 的下一步 |
| --- | --- |
| 云端画面与 SKU 原图的商品不符或无法确认 | `source_photo` 用已核实的对应照片重新排版。 |
| 文字、数字或版式仍需修正 | `review_layout` 用原照片留出边距并重排核准文案。修正版仍不合格时，`replace_source` 提示通过 `--photo-for` 人工选择同款素材。 |
| 已交付的回执格式错误或读回编号不符 | `new_receipt` 保留成图像素，换一组编号重新请求回执。本地 OCR 不可用时，`restore_ocr` 提示恢复读取条件。其他无法判读的回执由 `inspect_receipt` 提示人工检查。 |
| 操作未交付，或归档回执的摘要无法核实 | `resume_operation` 提示在同一目录恢复原操作。`restore_receipt` 提示恢复原回执或操作记录。 |

- **恢复商品任务。** `.state/input.json` 绑定采集文件、SKU、分析与渲染模式、补充证据及本地素材摘要。`.state/cache.json` 记录可复用的商品、规划和原图。重跑相同命令会验证这些摘要。输入或已有付费操作对应的推理型号变更时，使用新输出目录。[输入指纹](../pipeline/run.py#L83) · [已有规划的型号检查](../pipeline/run.py#L140) · [恢复测试](../tests/test_run.py#L240)
- **恢复云端请求。** `generate_image` 在首次 POST 前写入操作 ID 和输入摘要，请求携带 `Idempotency-Key`。遇到超时后从同一状态目录以 GET 查询原操作。`.state/` 下的 `operations/`、`source-review-operations/`、`review-operations/` 分别保存生图、来源核验、成图复核的操作，已交付的 PNG 按摘要复用。[请求与轮询](../pipeline/nervgate.py#L112) · [超时恢复测试](../tests/test_nervgate.py#L64)
- **恢复修正中的卡片。** `prepare_attempt` 在 `review-history/` 留存修正前后的图，流程先写 `review-retries.json` 再替换成图。`restore_attempts` 按摘要恢复已登记的版本，`record_outcomes` 回填新的复核结果。同一输出目录上的进程锁和原子文件替换保护这些写入。[重试日志](../pipeline/review_retry.py#L94) · [文件与锁](../pipeline/storage.py) · [中断恢复测试](../tests/test_review_resume.py#L497)

## Langfuse 与本地 OCR

| 调试问题 | 从哪里查 |
| --- | --- |
| 某一次调用慢在哪个节点，使用了哪版提示词？ | 终端给出本次 trace ID，根节点为 `ozon.run` 或 `ozon.review`。`astra.responses` 记录模板摘要、图片数和上游返回的 token 用量。`nervgate.image` 记录用途、提交或恢复、缓存命中、请求次数及 HTTP 状态。相同输出路径的 `archive_id` 可关联多次运行。追踪调用只传选定的诊断字段，商品原图和完整提示词保存在本地或交给对应模型服务。[追踪封装](../pipeline/tracing.py#L82) · [复核节点记录的字段](../pipeline/run.py#L383) · [追踪测试](../tests/test_tracing.py) |
| 谁负责打开追踪和启动本机服务？ | CLI 进入图之前调用 `startup_tracing`。`--trace` / `--no-trace` 优先于环境默认值。本机模式默认访问 `http://127.0.0.1:3000`，先查 `/api/public/ready`，需要时通过 Docker Compose 启动并等待就绪。`prepare_stack` 准备或复用本地配置，默认目录为 `~/.local/share/ozon-langfuse/`。远程模式使用配置好的项目密钥连接相应服务。[启动逻辑](../pipeline/langfuse_startup.py#L110) · [本地配置](../pipeline/langfuse_stack.py#L63) · [Compose 服务与存储](../deploy/langfuse/compose.yaml) · [启动测试](../tests/test_agent_startup.py) · [部署配置测试](../tests/test_langfuse_stack.py) |
| 哪个组件在本机读数字和回执？ | `read_report` 调用 Tesseract，macOS 还支持 Swift 调用 Apple Vision。来源图抄录可用简体中文。成图数字核对使用俄语和英语，读数、裁切区域以及与预期的比较写在逐图记录的 `number_check` 中。[OCR 适配器](../pipeline/report_ocr.py#L25) · [Apple Vision 实现](../pipeline/read_report.swift) · [OCR 测试](../tests/test_report_ocr.py) |

## 沿一张尺寸卡追溯到原始证据

仓库中 WPT 红色一副装的 SKU 为 `5101809700294`。同一张尺寸卡使用了两张不同用途的供应商照片，可以按下列顺序核对。

1. 成图正文是 `Размер карты — 88 × 63 мм`。在 `copy.json` 找到 `kind=dimensions` 的卡片，其 `fact_ids` 指向 `f8`。在 `facts.json` 找到 `id=f8` 的事实，其 `source_ids` 指向 `card-size`。[最终尺寸图](../samples/wpt-red/run/images/dimensions.png) · [逐图文案](../samples/wpt-red/run/copy.json) · [事实索引](../samples/wpt-red/run/facts.json)
2. `product.json` 中 `card-size` 指向 `supplier-table`，记录原文「尺寸 88×63mm。此行描述单张牌。」同一文件把 `sku-_dimensions` 的 `9 × 6.5 × 2 cm` 归在 `packaging`。尺寸事实引用的是单张牌的读数。[商品与来源记录](../samples/wpt-red/run/product.json) · [供应商规格图](../samples/wpt-red/run/materials/supplier-table-9bcc40609fd93a3b.jpg)
3. `effective-plan.json` 为这张卡选用 `single-face` 展示牌面。清单记录使用 `source_photo` 排版、横轴 `63 мм` 和纵轴 `88 мм`。这份归档中尺寸图为 `pass`，细节图为 `review`，因此整套仍为 `review`。[实际规划](../samples/wpt-red/run/effective-plan.json) · [渲染清单](../samples/wpt-red/run/manifest.json) · [逐图判定](../samples/wpt-red/run/visual-review.json)

在仓库根目录激活已安装依赖的 Python 环境后，可用同一 SKU 和随仓库附带的证据重建六张卡。下列命令使用本地素材和排版器。`qa.json` 中应有 `"passed": true`，首次在新目录运行时视觉状态为 `pending`。[环境与安装步骤](../README.md#本地复现)

```bash
python -m pipeline run --no-trace \
  --input samples/wpt-red/input/collector.json --sku 5101809700294 \
  --evidence samples/wpt-red/input/evidence.json \
  --analysis evidence --renderer local --out outputs/architecture-wpt
```

单独复核已生成的目录可运行 `python -m pipeline review --out outputs/architecture-wpt --review-retries 0`。新回执需要生图服务的凭据（`IMAGE_API_KEY`，或 `IMAGE_PROVIDER=modelscope` 时的 `MODELSCOPE_API_KEY`）及本地可用的 OCR。推理服务的文字与图片连通性可用 `python scripts/verify_api.py` 验证。[CLI 参数](../pipeline/run.py#L30) · [Astra 接口验证脚本](../scripts/verify_api.py) · [环境变量示例](../.env.example)
