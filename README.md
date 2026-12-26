# 从 1688 商品到 Ozon 俄语套图

输入一个 1688 商品及其具体 SKU，程序读取文字与图片、核对卖点、规划每张图的内容，用俄语排版，并把每条文案关联到商品证据。示例选择 WPT 红色一副装扑克牌，牌身的 **88 × 63 毫米** 可从供应商规格图核实，红背与蓝背在 SKU 表中有独立记录。[1688 商品](https://detail.1688.com/offer/739997259706.html) · [样例与选品依据](samples/wpt-red/SOURCES.md)

![红色 WPT 扑克牌最终六图，含商品主图、牌背细节、角标、用途、牌身尺寸和握牌场景](samples/wpt-red/preview.webp)

真实运行得到六张 NervGate 原图和六份 `GPT-Image-2.5-Flare` 成图核验回执。主图、卖点和场景采用云端画面，细节、用途和尺寸采用供应商照片重新排版。五张成图复核通过，细节图因右边和下边裁切保留 `review`，整组状态为 `review`。[最终 PNG](samples/wpt-red/run/images) · [六张云端原图](samples/wpt-red/run/originals) · [逐图质检与回执](samples/wpt-red/REVIEW.md)

## 本地复现

使用 Python 3.11 或以上版本。在项目根目录运行以下命令。离线示例会从随仓库提供的商品照片和已核对的双语证据重新生成套图。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pipeline run \
  --input samples/wpt-red/input/collector.json --sku 5101809700294 \
  --evidence samples/wpt-red/input/evidence.json \
  --analysis evidence --renderer local --out outputs/wpt-local
python -m unittest discover -s tests -v
```

Windows PowerShell 可用 `.venv\Scripts\Activate.ps1` 激活环境。俄语排版需要支持西里尔字母的字体，Linux 可安装 DejaVu Sans，也可用 `OZON_FONT` 指向本地字体文件。样例运行环境为 macOS、Python 3.12.15、Pillow 13.0.0、httpx 0.29.0、openai 3.60.0 和 python-dotenv 1.2.4。云端原图与文案已随仓库保存，字体差异可能影响离线排版位置。

## 可视化流水线

本地启动一个只读/可执行的任务观察页，不需要额外的前端构建或 Node 依赖：

```bash
python -m pipeline serve
```

默认打开 `http://127.0.0.1:8765/`，运行目录为 `outputs/web`。可用 `--port` 改端口、`--runs` 指定新的运行目录、`--no-open` 禁止自动打开浏览器。服务只监听回环地址，没有账号体系，不要暴露到公网。

页面覆盖从输入到归档的完整链路：

- 上传 1688 采集器导出的 collector JSON，选择 offer、SKU、分析模式（证据/模型）、渲染方式（本地排版/云端生图）、逐个任务的 LLM 与生图模型、视觉复核和复核次数。
- 首屏展示 8 个流水线节点；每一步的耗时、状态、缓存标记和产出文件数量都来自真实运行事件，不是静态示意。
- 六张卡各占一条泳道，用色带显示选参考、生成、合成、排版、复核等阶段；同一时间段开始的卡会显示为重叠。
- 点击任意步骤或卡片会打开详情抽屉：预览 PNG、查看原始素材、逐字文案、QA 问题、视觉复核判定、阶段耗时和文件清单；JSON 可在抽屉里格式化查看。
- 运行中页面每 1.6 秒刷新一次；完成后保留全部产物，之后可随时从“最近运行”重新打开。

内置 `wpt-red` 示例带有 evidence 和本地素材，可以完全离线重跑；`board-house` 只有归档，不提供离线运行。自己上传的 evidence JSON 若引用相对路径的 `media/*` 文件，需要把这些文件放在服务端可读的同一目录；网页上传目前只复制 JSON 本身，因此首次体验建议直接用 WPT 示例。

每次运行的模型选择通过进程内的上下文覆盖传给流水线，不会改写服务端 `.env`，多个运行可以并行使用不同模型。运行事件写入 `<out>/.state/events.jsonl`，同时仍兼容 `--timing` 的 JSONL 格式；归档也可以直接用 `python -m pipeline serve --runs <目录>` 浏览，或把已有归档复制到 `outputs/web` 下。

实现位于 [pipeline/web.py](pipeline/web.py) 和 [pipeline/web_static](pipeline/web_static)，接口包括 `GET /api/config`、`GET /api/runs`、`GET /api/samples`、`GET /api/runs/<id>`、`GET /api/runs/<id>/events`、`GET /api/runs/<id>/file`、`POST /api/inspect`、`POST /api/runs` 与 `POST /api/samples/<id>/run`；文件下载经过路径穿越和符号链接检查。

## 使用模型理解商品与生成图片

将 `.env.example` 复制为项目根目录的 `.env`，将 `REASONING_BASE_URL` 与该服务签发的 `REASONING_API_KEY` 一起填写。模板预填了 `https://api.kimi.com/coding/v1`，客户端按 OpenAI 兼容的 Chat Completions 流式调用 `k3.1-pro`，并支持图片输入。改回 NervGate 时把地址换回 `https://www.nervgate.com/v1`、型号换为 `gpt-6.2-astra` 即可（该地址默认使用 Responses 协议），也可用 `REASONING_API` 显式指定 `chat` 或 `responses`。[推理客户端](pipeline/llm.py)

`IMAGE_API_KEY` 配置拥有生图权限的 NervGate Key。若同一个 Key 同时拥有推理型号和生图权限，可将它分别填入两个变量。`IMAGE_MODEL` 必填，指定生成商品原图与视觉核验所用的模型；`REVIEW_IMAGE_MODEL` 可单独指定核验模型，缺省沿用 `IMAGE_MODEL`。代码不内置任何模型名。首次生成商品原图或复核回执时会提交请求，可能产生费用。[出题方接口说明](https://github.com/ndjefn/-/blob/92b9eb6bf9d5c6934d72b9d86966800f27874316/tests/TECH-001/materials/api-access.md)


### 复核后端与免费模型的质量补偿

`REVIEW_PROVIDER` 选择视觉复核方式：`image`（生图模型输出带文字的审计回执，再本地 OCR）、`vision`（推理模型直接比对两张图并返回 JSON 判定）、`cloudflare` 或 `comfyui`（修复式复核）。免费生图模型写不好回执文字，推荐 `vision`，它同时让 `--review-retries` 的自动修正（不合格改回原素材、重排版面）真正生效。视觉复核回执以 JSON 存于 `visual-evidence/`，同样按摘要绑定与复用。

针对免费模型的三个已知短板，`modelscope` 适配器提供：

- `IMAGE_CANDIDATES`（默认 1）：同一提示词生成多张候选，按清晰度与对比度挑最优；空白帧自动换 seed 重试（`IMAGE_BLANK_RETRIES`），仍失败则报错提示改用 `--photo-for`。
- `IMAGE_NEGATIVE_PROMPT`：默认排除空白、纯色、水印等画面。
- `IMAGE_COMPOSITE_KINDS` + `COMPOSITE_BG_MODEL`：列出需要保真的卡（如 `hero`），改为「免费模型生成空背景 + 供应商原图抠图合成」，商品像素来自真实照片；抠图置信度不足时自动回退到编辑模型。

### 免费生图（ModelScope）

魔搭 API-Inference 提供免费的参考图生图额度，无需付费 Key。注册 [ModelScope](https://modelscope.cn) 并绑定已实名的阿里云账号后，创建 Access Token，在 `.env` 中切换：

```bash
IMAGE_PROVIDER=modelscope
IMAGE_BASE_URL=https://api-inference.modelscope.cn/v1
MODELSCOPE_API_KEY=ms-...
```

`IMAGE_MODEL` 必须填该提供方支持的型号（魔搭示例 `Qwen/Qwen-Image-Edit`；切回 NervGate 时改为 `GPT-Image-2.5-Flare`）。生图任务为异步两段式，程序按 `state.json` 中的任务编号恢复。免费池排队时间不可预测（实测 1 分钟到 15 分钟以上），超时后用同一输出目录重跑即可继续；已交付的成图按摘要缓存，不会重复提交。参考图以 data URL 提交，若上游拒绝则需先把图片放到可公开访问的地址。[生图适配器](pipeline/modelscope.py) · [提供方选择](pipeline/imagegen.py)

纯文生图还可用 Pollinations 免费匿名接口（无需 Key，不支持参考图）：`IMAGE_PROVIDER=pollinations`。

### 免费生图与修复式复核（Cloudflare Workers AI）

Cloudflare Workers AI 提供每日免费神经元额度，同步返回图片，没有代理池排队：

```bash
IMAGE_PROVIDER=cloudflare
IMAGE_BASE_URL=https://api.cloudflare.com/client/v4
CF_ACCOUNT_ID=<32 位 Account ID>
CF_API_TOKEN=<API Token>
CF_IMAGE_MODEL=@cf/black-forest-labs/flux-1-schnell
CF_VERIFY_MODEL=@cf/black-forest-labs/flux-2-dev
REVIEW_PROVIDER=cloudflare
```

生图默认走 **FLUX.2 图生图**（`CF_EDIT_GENERATE=0` 关闭）：把本地化后的供应商照片和提示词一起发给 `CF_VERIFY_MODEL`，商品外观因此保持原样；FLUX.2 不可用时回退到 `CF_IMAGE_MODEL`（FLUX.1 schnell，纯文生图，不参考照片，商品是模型编的，仅适合无参考图的场景）。

云端卡生成后还会用 FLUX.2 做一次**修复式复核**（`CF_REPAIR=0` 可关闭）：把成图重新交给 FLUX.2 抹掉残留文字并校验修复结果，回执为 `visual-evidence/<kind>-<摘要>.json`，协议 `cloudflare-repair-v1`。FLUX.2 偶尔会把照片洗成白底，`repair_generated` 会比对修复前后的结构，差异过大或过白时拒绝修复、保留原图。FLUX.2 只能编辑图片、不能输出 pass/flag 判定，因此这里以「修复后再校验」替代审计回执。背景合成（`IMAGE_COMPOSITE_KINDS`）会自动复用当前提供方生成空背景。

免费额度是每日 10,000 neurons（按模型计价，FLUX.2 编辑远比 FLUX.1 贵），用尽后返回 429 `exceeded daily free allocation`，次日恢复；批量跑图时把修复关掉可以省额度。[Cloudflare 适配器](pipeline/cloudflare.py)

### 本地生图与修复式复核（ComfyUI）

本机启动 ComfyUI 后，可把生图和复核都切到本地 Flux3 Klein GGUF，不再调用云端 API：

```dotenv
IMAGE_PROVIDER=comfyui
IMAGE_BASE_URL=http://127.0.0.1:8188
IMAGE_MODEL=flux3_image_klein_sd-Q4_K_M.gguf
REVIEW_PROVIDER=comfyui
COMFYUI_STEPS=8
COMFYUI_MEGAPIXELS=0.5
COMFYUI_TIMEOUT=900
```

适配器将供应商照片上传到 `/upload/image`，用 `ReferenceMultiLatent` 生成 0.5MP 的编辑 latent，再以 8 步 `er_sde` 采样；没有参考图时回退到 `EmptyFlux2LatentImage` 文生图。复核复用同一个模型：先修复成图（去除残留文字/水印），再用本地像素、OCR 和结构检查给出 `pass/flag`，回执协议为 `comfyui-repair-v1`，存于 `visual-evidence/`。因此校验的是修复后的图片本身，不是另一张“审计回执”。

ComfyUI 需安装 `UnetLoaderGGUF`、`ReferenceMultiLatent` 等节点，并在服务端能按名字找到 `flux3_image_klein_sd-Q4_K_M.gguf`、`qwen3vl_4b_int8_convrot.safetensors`、`flux2-vae.safetensors`。默认只接受 loopback 或 HTTPS 地址；16GB MPS 上 0.5MP、8 步通常需要数分钟/张，`COMFYUI_TIMEOUT` 默认 900 秒。参考图会先缩到 1400px 再上传。[ComfyUI 适配器](pipeline/comfyui.py)

本机安装已固定为 `/Users/alex_wang/WorkBuddy/2026-12-05-10-40-37/ComfyUI`（含上述模型与 ComfyUI-GGUF 节点），不用重新找启动方式：

```bash
scripts/comfyui.sh start    # 后台启动并等待健康检查（stop / restart / status / logs）
```

### 中文本地化（去掉中文横幅、公司名与产地）

免费模型会把供应商图里的中文营销字（`外贸报价总失败?`、`选亿泰拿好价`、`1688`、`Made in China` 等）复现到成图。`pipeline/localize.py` 在排版前清洗照片：

- 用 macOS Vision OCR（`pipeline/read_boxes.swift`，本地离线、约 1 秒/张）找出中文与市场标记的文字框，覆盖为周边底色；覆盖后再次 OCR，残留中文继续覆盖。
- 推理模型可用时，先按卡片用途请它给出俄文替换文案（`translate`）或判定删除（`remove`），覆盖后按框自适配字号排版西里尔文字。
- 送图给生成模型前也会先清洗参考图，避免成图继承中文版面；提示词同时要求成图只允许俄文字母。
- `IMAGE_LOCALIZE=0` 关闭（默认开启，仅非 NervGate 提供方生效）。OCR 结果与清洗结果按摘要缓存在输出目录 `.state/` 下，可断点续跑。[本地化模块](pipeline/localize.py) · [整图 OCR](pipeline/read_boxes.swift)

验证推理服务的文字和图片输入。

```bash
python scripts/verify_api.py
```

```bash
python -m pipeline run \
  --input samples/wpt-red/input/collector.json --sku 5101809700294 \
  --evidence samples/wpt-red/input/evidence.json \
  --analysis model --renderer nervgate --visual-review --out outputs/wpt-cloud
```

新运行由 Astra 读取商品材料和实际图片，负责初提取、规划和纯文本译文核对。红色 WPT 样例保留了使用 Kimi 完成的首版规划。输入包含已核对的双语事实时，程序保留对应译文。对普通采集导出中的候选图片角色和图片事实，Flare 独立比对参考与来源图片，程序在本地读回复核回执。OCR 类事实的云端复核提示隐藏候选抄录内容，程序将回执中的读数与候选原文比对。生图服务接收商品参考图，俄语标题、数字与单位由本地排版绘制。[样例验收记录](samples/wpt-red/REVIEW.md)

`--analysis model` 会在 `plan.json` 和 `manifest.json` 的 `reasoning_model` 字段记录规划型号。旧规划若已有云端图或回执，可通过 `review` 复查原归档。要用 Astra 为同一 SKU 重新规划，指定新的 `--out` 即可。

遇到中断，在同一目录重跑同一命令。同一张图通过原操作编号恢复。新商品、新 SKU 或改变输入时请使用新目录。若比对发现某张云端图改变了商品细节，可给同一命令加 `--photo-for detail`，按选定角色改用原始素材排版；也可明确指定经核对的同款素材。完整保留每次重跑需要的修正参数，样例使用 `--photo-for detail --photo-for dimensions --photo-for function=red-deck`。首次自动规划保存在 `plan.json`，采用修正后的规划在 `effective-plan.json`，全部云端原图在 `originals/`。

## 单独复核已完成的套图

已经生成的套图可直接从其输出目录复核。新增回执只需 `IMAGE_API_KEY`，`IMAGE_BASE_URL` 默认指向 NervGate。命令读取归档中的商品、规划、原始参考和最终 PNG，校验图片摘要，并复用匹配的 `visual-evidence/` 回执和 `visual-review.json`。保留同一输出目录及 `.state/` 可继续未交付的原操作。[完成归档示例](samples/wpt-red/run)

```bash
python -m pipeline review --out samples/wpt-red/run --review-retries 0
```

本地 OCR 可使用 Tesseract，安装英文 `eng` 和俄文 `rus` 语言包。核对包含中文的来源抄录或 SKU 标签时加装简体中文 `chi_sim`。macOS 可使用 Swift 调用系统 Vision，未安装命令行工具时可执行 `xcode-select --install`。已归档回执可在本地读回，俄语成图数字检查也在本地执行。[本地 OCR](pipeline/report_ocr.py)

Flare 收到分别标记编号的参考图和成图，输出含两个编号、主体、文案和版式判定的 PNG 回执。本地 OCR 从成图像素独立读取数字与单位，尺寸图分别核对正文、横轴宽度和纵轴高度。读不到或发现数字不一致时保留 `review`，服务未交付的状态及待处理图写入 `visual-review.json`。真实把正文 `88` 改成 `98` 的对照中，Flare 回执仍给文案 `PASS`，本地 OCR 读回了 `98`。[质检记录](samples/wpt-red/REVIEW.md) · [成图数字测试](tests/test_caption_ocr.py)

### 自动修正与重试

`review` 和 `run --visual-review` 默认每张图最多自动修正 3 次。用 `--review-retries N` 设置每张图的累计上限，重启后已用次数继续计入。例如，某张图已修正两次，默认还可修正一次。`--review-retries 0` 只复核当前成图。复核缺少有效回执时仍可能调用付费服务。

| 复核发现 | 自动处理 |
| --- | --- |
| 云端画面的商品与参考图不符 | `source_photo` 使用已核对的对应商品照片重新排版。 |
| 当前版式、文字区域或数字需要修正 | `review_layout` 重新安排照片和文字，为商品主体留出边距，再核对生成的 PNG。 |
| 已交付的回执无法用于判定 | `new_receipt` 为当前成图请求新回执。服务尚未交付时，保留 `.state/`，再次执行相同命令即可按原操作编号继续领取。 |

复核使用当前 PNG 的像素和对应参考图。含数字的文案还要通过本机 OCR，缺少可用读数时保留待复核状态。本轮修正方案见 `visual-review.json` 的 `retry_plan`，逐图历史见 `review-retries.json`。被替换的 PNG 在 `review-history/` 留存，后续重试不会覆盖，可与 `images/` 中的当前版本对照。达到上限后可在 `visual-review.json` 查看仍待处理的图和原因。

例如，已有以下登山鞋拍摄归档时，可在项目根目录直接复核并修正。中断后重跑同一命令。

```bash
python -m pipeline review \
  --out outputs/shoot/1075969495096-6293980771313-selected-photos \
  --review-retries 3
```

`samples/shoot` 的 1688 采集文件包含三款鞋。首轮共 14 张成图，其中 5 张待复核。

| 鞋款 | 首轮通过 | 最终通过 | 处理记录 |
| --- | --- | --- | --- |
| 蓝色休闲鞋，42 码 | 1/5 | 5/5 | 4 张改用已核验的原始照片，恢复鞋身标记和成双展示。细节图与卖点图随后调整了版式，卖点图还重取了一次格式错误的回执。 |
| 卡其色劳保鞋，42 码 | 3/3 | 3/3 | 复用已有成图和回执。 |
| 黑色徒步鞋，43 码 | 5/6 | 6/6 | 尺寸图重新取得两个编号均匹配的回执。Apple Vision 从原成图读出鞋跟高度 `1-3 см`，与核准文案 `1–3 см` 一致。 |

本次生成 8 张新回执。断网回放得到相同的 14 个逐图判定。SHA-256 核对覆盖了首轮通过的 9 张成图、14 张云端原图和 14 张首轮回执。

## 使用 Langfuse 追踪运行

给 `run` 或 `review` 加 `--trace` 就能开启追踪。首次在本机运行需要 Docker 和 Compose v2 或更高版本。以下命令使用仓库附带的商品照片、双语证据和本地渲染，适合验证服务连接。

```bash
python -m pipeline run --trace --input samples/wpt-red/input/collector.json \
  --sku 5101809700294 --evidence samples/wpt-red/input/evidence.json \
  --analysis evidence --renderer local --out outputs/wpt-trace
```

首次使用本地模式时，Agent 会在 `~/.local/share/ozon-langfuse/` 准备服务，等待就绪后开始商品任务。默认面板地址为 `http://127.0.0.1:3000`。首次创建的面板登录邮箱和密码保存在该目录 `.env` 的 `LANGFUSE_INIT_USER_EMAIL`、`LANGFUSE_INIT_USER_PASSWORD` 中。后续运行复用现有服务、项目密钥和历史数据。使用已有 Compose 安装时，可用 `LANGFUSE_COMPOSE_DIR` 指定目录、用 `LANGFUSE_BASE_URL` 指定服务根地址。macOS 上选中的 Colima 环境已停止时，Agent 会尝试启动该环境。[本地 Compose 配置](deploy/langfuse/compose.yaml)

`--no-trace` 可对单次命令关闭追踪。要设置默认值，在项目 `.env` 填写 `LANGFUSE_TRACING_ENABLED=true` 或 `false`，命令行开关优先。接入云端项目时填写对应区域的 `LANGFUSE_BASE_URL`、`LANGFUSE_PUBLIC_KEY` 和 `LANGFUSE_SECRET_KEY`；已配置的远程项目由 SDK 直接连接。首次本地使用可将这三项留空。[配置示例](.env.example)

终端在运行开始时打印 32 位 `Langfuse trace ID`，命令结束时会刷新导出队列。在项目的 Tracing 页面按该 ID 查找，展开 `ozon.run` 或 `ozon.review`。每次执行会获得独立 ID。同一输出目录的 `archive_id` 相同，可以对照中断前后的运行。

| 调试问题 | 在 trace 中查看 |
| --- | --- |
| 哪张卡最慢，哪步失败了？ | 每次 `render_card` 有卡片类型和序号，节点的起止时间给出耗时。异常节点显示错误类型，根节点汇总 QA 和视觉复核状态。 |
| 哪张图触发了重试？ | 展开 `visual_review` 查看每张卡的商品、俄语文案、版式、数字 OCR 和回执判定。`retry_plan` 给出下一步动作，`retry_review` 记录本次运行实际执行的修正。根节点的 `retry_count` 汇总当前成图历次修正的次数。 |
| 调整提示词后，规划耗时和用量怎样变化？ | 在 `astra.responses` 中按 `call_kind` 对比提取或译文核对，再按 `template_sha256` 区分模板版本。调用记录含模型、图片数、生成参数及服务商返回的输入和输出 token 数。 |
| 一张图是否重新请求了模型？ | `nervgate.image` 的用途区分成图、来源核验和最终复核，`operation_mode` 标明首次提交、恢复查询或缓存命中。`operation_request_count` 记录本次提交和轮询次数，`http_status` 可用于区分 401 鉴权错误和 429 限流。结果通过链接交付时，`download_http_status` 单独记录下载响应。 |

Trace 仅上传结构化诊断字段。详细观察和修正前后的图片可按 SKU 和卡片类型在本地 `visual-review.json`、`review-retries.json` 中核对。[追踪实现](pipeline/tracing.py) · [LangGraph 节点](pipeline/run.py)

## 本地性能基线

`run` 和 `review` 可用 `--timing` 将结构化计时写入 JSONL，不需要启动 Langfuse；`--no-trace` 只关闭 Langfuse，不会关闭本地计时。计时文件应放在商品输出目录之外，避免新输出目录的所有权检查拒绝运行。

```bash
python -m pipeline run \
  --input samples/wpt-red/input/collector.json \
  --sku 5101809700294 --evidence samples/wpt-red/input/evidence.json \
  --analysis evidence --renderer local --out outputs/wpt-perf \
  --no-trace --timing outputs/perf/wpt-first.jsonl
```

同一输出目录重跑时使用另一个计时文件，即可对比 product、plan 和云端原图的 `cache_status`。每条记录包含 `run_id`、`archive_id`、`span_id`、`parent_span_id`、UTC 开始时间、耗时和固定诊断属性；`ozon.run`／`ozon.review` 是本次调用的根 span。文件采用追加写，多次运行共享一个文件时按 `run_id` 区分。

可用 `--timing-metadata` 传入非敏感实验元数据 JSON，例如 `{"sample_id":"wpt-local","cache_state":"cold"}`。允许字段包括样例、A/B 变体、缓存快照和代码版本；提示词、URL、密钥、图片内容和异常文本不会写入计时文件，异常只记录类型。计时写入失败只产生告警，不改变业务结果。

### 交错 A/B 测量

`scripts/perf_ab.py` 用独立子进程串行执行 ABBA 区块，避免两个变体互相争抢 provider 额度。仓库附带的 [本地场景](samples/perf-ab-local.json) 使用相同的本地渲染命令验证工具链，不产生云端请求，也不代表两种实现存在性能差异：

```bash
.venv/bin/python scripts/perf_ab.py run \
  --scenario samples/perf-ab-local.json --output outputs/perf-ab-smoke
.venv/bin/python scripts/perf_ab.py summarize --input outputs/perf-ab-smoke
```

实际比较时，让 `a.cwd`、`b.cwd` 分别指向基线和候选工作副本，并固定模型、依赖、输入和缓存快照。`pilot` 与 `repetitions` 均表示 ABBA 区块数；正式汇总只统计 repetitions，pilot 单独报告。`raw.json` 保存每次命令、commit/dirty、返回码、总墙钟和计时路径，`summary.json` 报告 P50／P95、失败数及计时中的请求和错误聚合。

场景中的 `{output}`、`{timing}` 会替换为每轮独立路径；可选 `snapshot` 在每轮运行前恢复目录。冷运行含 `nervgate`／`review` 或场景显式 `paid=true` 时，必须额外指定 `--allow-paid`。关键词检查只是保守防线，不能证明命令免费；任何可能产生新云端 operation 的场景都应显式标记 `paid=true`。工具不会删除 operation、切换分支或自动重试付费请求。

### 快照与缓存命中审计

`scripts/cache_audit.py` 是完全离线的清单与协议校验工具，不启动 pipeline、不访问网络。`freeze` 为快照中的全部普通文件和目录生成确定性 SHA-256 清单，空文件和空目录也会记录；符号链接和特殊文件会被拒绝。清单输出必须位于快照之外：

```bash
.venv/bin/python scripts/cache_audit.py freeze \
  --root path/to/snapshot --output path/to/snapshot-manifest.json
.venv/bin/python scripts/cache_audit.py verify \
  --root path/to/restored-snapshot --manifest path/to/snapshot-manifest.json
```

`verify` 比较缺失、额外、类型变化、大小和摘要差异。内容不一致退出 1，路径、schema 或 I/O 输入错误退出 2。相同内容的不同副本不记录绝对路径、mtime 或权限，因此可得到相同清单摘要。

`audit` 从 `perf_ab.py` 的 `raw.json` 和每轮原始 timing JSONL 严格提取实际命中向量，不从 P50、HTTP 为 0 或文件是否存在反推缓存状态。仓库附带的 [本地预期向量](samples/cache-audit-expected-local.json) 可审计上述无付费 ABBA 冒烟：

```bash
.venv/bin/python scripts/cache_audit.py audit \
  --raw outputs/perf-ab-smoke/raw.json \
  --expected samples/cache-audit-expected-local.json \
  --output outputs/perf-ab-smoke/cache-audit.json
```

预期文件的 `variants.a`／`variants.b` 分别声明 `product`、`plan`、`cloud_originals` 和 `final_reviews`；卡片映射可用 `*` 设置默认值，再用具体卡片覆盖。状态含义如下：

| 状态 | 含义 |
| --- | --- |
| `hit` | 对应高层结果缓存命中。最终复核仅指有效且可读的回执直接复用。 |
| `miss` | 对应高层结果缓存未命中。归档回执或已交付 operation 的本地重读仍为 miss，即使本次没有 HTTP。 |
| `not_applicable` | 该路径不适用于本轮，例如本地排版卡的云端原图、未请求视觉复核时的 final review。 |

预期 hit／miss 但没有观察、出现未声明卡片、状态冲突、坏 JSONL、缺失根 span 或共享歧义 timing 都会使协议审计失败。报告的 `ok` 只表示缓存证据完整且符合预期，`healthy` 另表示子进程成功且没有错误 span；性能样本必须同时检查二者。

当前 `audit` 是**事后校验**：它能证明当前磁盘上的快照和 timing 与清单、预期一致，但不能追溯证明历史每轮启动前快照未被替换。真实 pilot 前仍须逐轮执行 `verify`；将清单验证、恢复后验证和 timing 摘要绑定到 `perf_ab.py` 启动前流程是独立的后续集成工作。

## 换成自己的 1688 商品

1. 在正常浏览器打开选定的 1688 商品，按站点提示登录或完成验证。按出题方说明加载 Chrome / Edge 采集器，触发采集并导出 JSON。记录商品链接、选品理由、要展示的 SKU ID 或唯一规格名。[采集器与安装说明](https://github.com/ndjefn/-/tree/92b9eb6bf9d5c6934d72b9d86966800f27874316/tests/TECH-001/materials/collector)
2. 用导出文件替换 `--input`，通过 `--sku` 指定规格。批量文件还可用 `--url` 指定原商品链接。直接使用原始导出时可省略 `--evidence`，选择 `--analysis model`。如需确认图库中特定图片的 SKU、用途、图中的本体尺寸或已核对的译文，可按样例提供证据文件。[证据文件示例](samples/wpt-red/input/evidence.json)
3. 核对最终图片和原始素材，尤其关注尺寸的测量对象、颜色、结构、配件和数量。详情页中的包装字段单独保留。缺少可靠依据的图及其原因会写入规划。自动检查包含像素、文字边界和证据关联，视觉复核及人工结论另有记录。

## 代码与成果对照

完整的 LangGraph 流程图、功能对应的函数和测试，以及从尺寸卡追溯供应商原图的实例，见 [Agent 架构与代码索引](docs/agent-architecture.md)。

| 想检查的功能 | 代码入口 | 运行后查看 |
| --- | --- | --- |
| 某张照片或某项规格来自哪个 SKU | [商品导入](pipeline/product.py) | `product.json`、本地素材 |
| 哪些事实可用，哪些卖点或图型被省略 | [事实与套图规划](pipeline/planning.py) · [Astra 推理客户端](pipeline/llm.py) · [来源图片核验](pipeline/source_review.py) | `facts.json`、`plan.json`、`source-visual-evidence/` |
| 一段俄语对应哪条证据 | [文案与分图](pipeline/planning.py) | `copy.json` 的事实 ID 对照 `facts.json` 中的来源 ID |
| 每张云端图如何提交、领取与恢复 | [NervGate 调用](pipeline/nervgate.py) | `originals/`、运行目录中的私有状态 |
| 商品主体、俄语和尺寸如何排版 | [图片渲染](pipeline/render.py) | `images/` 下的最终 PNG |
| 如何核对成图主体、文案、版式和尺寸数值 | [质检](pipeline/quality.py) · [成图核验回执](pipeline/image_review.py) · [成图数字 OCR](pipeline/caption_ocr.py) | `qa.json`、`visual-review.json`、`visual-evidence/` |
| 一张待复核的图如何修正、取回回执并恢复进度 | [重试判定与逐图历史](pipeline/review_retry.py) · [LangGraph 节点](pipeline/run.py) | `visual-review.json` 的 `retry_plan`、`review-retries.json`、`review-history/` |
| 从命令行如何贯通这些步骤 | [LangGraph 运行流程](pipeline/run.py) · [命令入口](pipeline/__main__.py) | `manifest.json` |

`run` 和 `review` 共用一个 LangGraph。生成分支逐张排版后执行 QA，归档分支校验已有成图后直接复核。同一输出目录中的缓存与云端操作收据支持跨进程恢复。[流程图与恢复机制](docs/superpowers/plans/2026-11-29-tech-001.md#langgraph-流程)

面试时可以从尺寸图的数值入手。最终文案通过 `f8` 找到事实，再按来源 ID 回到供应商参数图。将输入中的本体尺寸与包装字段作对照，可解释规划器为何只接受牌身数值。图片恢复、错误输入、俄语排版等行为都有独立测试，可按功能单独运行，例如 `python -m unittest discover -s tests -p 'test_nervgate.py' -v`。[尺寸图](samples/wpt-red/run/images/dimensions.png) · [文案](samples/wpt-red/run/copy.json) · [事实](samples/wpt-red/run/facts.json) · [来源](samples/wpt-red/input/evidence.json)

原题及提交要求见[面试题阅读笔记](docs/reading-notes.md)。开发取舍、验证方式和参考案例见[开发方案](docs/superpowers/plans/2026-11-29-tech-001.md)和[Ozon 套图分析](docs/ozon-references.md)。
