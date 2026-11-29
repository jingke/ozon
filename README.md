# 从 1688 商品到 Ozon 俄语套图

输入一个 1688 商品及其具体 SKU，程序读取文字与图片、核对卖点、规划每张图的内容，用俄语排版，并把每条文案关联到商品证据。示例选择 WPT 红色一副装扑克牌，牌身的 **88 × 63 毫米** 可从供应商规格图核实，红背与蓝背在 SKU 表中有独立记录。[1688 商品](https://detail.1688.com/offer/739997259706.html) · [样例与选品依据](samples/wpt-red/SOURCES.md)

![红色 WPT 扑克牌最终六图，含商品主图、牌背细节、角标、用途、牌身尺寸和握牌场景](samples/wpt-red/preview.webp)

真实运行得到六张 NervGate 原图。最终样例中，主图、卖点和场景使用云端画面，细节、用途和尺寸使用供应商照片重新排版。可从以下入口逐图比较成品与原稿。[最终 PNG](samples/wpt-red/run/images) · [六张云端原图](samples/wpt-red/run/originals) · [逐图质检与修正](samples/wpt-red/REVIEW.md)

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

## 使用模型理解商品与生成图片

将 `.env.example` 复制为项目根目录的 `.env`。在 `REASONING_BASE_URL`、`REASONING_API_KEY`、`REASONING_MODEL` 填入支持图像输入的聊天服务配置。在 `IMAGE_API_KEY` 填入拥有生图权限的 NervGate Key，默认精确型号为 `GPT-Image-2.5-Flare`。每张规划图第一次调用生图服务时会提交一个生成请求，可能产生费用。[出题方接口说明](https://github.com/ndjefn/-/blob/92b9eb6bf9d5c6934d72b9d86966800f27874316/tests/TECH-001/materials/api-access.md)

```bash
python -m pipeline run \
  --input samples/wpt-red/input/collector.json --sku 5101809700294 \
  --evidence samples/wpt-red/input/evidence.json \
  --analysis model --renderer nervgate --visual-review --out outputs/wpt-cloud
```

模型会看到商品材料和实际图片。普通采集导出由模型提取俄语事实，再独立核对译文与原文。输入包含已核对的双语事实时，程序保留对应译文，并让模型按事实和图片规划套图。生图服务接收商品参考图，俄语标题、数字与单位由本地排版绘制。

遇到中断，在同一目录重跑同一命令。同一张图通过原操作编号恢复。新商品、新 SKU 或改变输入时请使用新目录。若比对发现某张云端图改变了商品细节，可给同一命令加 `--photo-for detail`，按选定角色改用原始素材排版；也可明确指定经核对的同款素材。完整保留每次重跑需要的修正参数，样例使用 `--photo-for detail --photo-for dimensions --photo-for function=red-deck`。首次自动规划保存在 `plan.json`，采用修正后的规划在 `effective-plan.json`，全部云端原图在 `originals/`。

可选模型复核遇到配额或网络问题时，`visual-review.json` 记录状态、原因和待核对图。用同一参数加 `--visual-review` 重跑可继续未完成的复核；生成和自动质检有各自的结果。样例的逐图对照和最终文字识别见[质检记录](samples/wpt-red/REVIEW.md)。

## 换成自己的 1688 商品

1. 在正常浏览器打开选定的 1688 商品，按站点提示登录或完成验证。按出题方说明加载 Chrome / Edge 采集器，触发采集并导出 JSON。记录商品链接、选品理由、要展示的 SKU ID 或唯一规格名。[采集器与安装说明](https://github.com/ndjefn/-/tree/92b9eb6bf9d5c6934d72b9d86966800f27874316/tests/TECH-001/materials/collector)
2. 用导出文件替换 `--input`，通过 `--sku` 指定规格。批量文件还可用 `--url` 指定原商品链接。直接使用原始导出时可省略 `--evidence`，选择 `--analysis model`。如需确认图库中特定图片的 SKU、用途、图中的本体尺寸或已核对的译文，可按样例提供证据文件。[证据文件示例](samples/wpt-red/input/evidence.json)
3. 核对最终图片和原始素材，尤其关注尺寸的测量对象、颜色、结构、配件和数量。详情页中的包装字段单独保留。缺少可靠依据的图及其原因会写入规划。自动检查包含像素、文字边界和证据关联，视觉复核及人工结论另有记录。

## 代码与成果对照

| 想检查的功能 | 代码入口 | 运行后查看 |
| --- | --- | --- |
| 某张照片或某项规格来自哪个 SKU | [商品导入](pipeline/product.py) | `product.json`、本地素材 |
| 哪些事实可用，哪些卖点或图型被省略 | [事实与套图规划](pipeline/planning.py) · [视觉模型客户端](pipeline/llm.py) | `facts.json`、`plan.json` |
| 一段俄语对应哪条证据 | [文案与分图](pipeline/planning.py) | `copy.json` 的事实 ID 对照 `facts.json` 中的来源 ID |
| 每张云端图如何提交、领取与恢复 | [NervGate 调用](pipeline/nervgate.py) | `originals/`、运行目录中的私有状态 |
| 商品主体、俄语和尺寸如何排版 | [图片渲染](pipeline/render.py) | `images/` 下的最终 PNG |
| 哪些检查可自动下结论，哪些需要看图 | [质检](pipeline/quality.py) | `qa.json`、启用模型复核时的 `visual-review.json` |
| 从命令行如何贯通这些步骤 | [运行流程](pipeline/run.py) · [命令入口](pipeline/__main__.py) | `manifest.json` |

面试时可以从尺寸图的数值入手。最终文案通过 `f8` 找到事实，再按来源 ID 回到供应商参数图。将输入中的本体尺寸与包装字段作对照，可解释规划器为何只接受牌身数值。图片恢复、错误输入、俄语排版等行为都有独立测试，可按功能单独运行，例如 `python -m unittest discover -s tests -p 'test_nervgate.py' -v`。[尺寸图](samples/wpt-red/run/images/dimensions.png) · [文案](samples/wpt-red/run/copy.json) · [事实](samples/wpt-red/run/facts.json) · [来源](samples/wpt-red/input/evidence.json)

原题及提交要求见[面试题阅读笔记](docs/reading-notes.md)。开发取舍、验证方式和参考案例见[开发方案](docs/superpowers/plans/2026-11-29-tech-001.md)和[Ozon 套图分析](docs/ozon-references.md)。
