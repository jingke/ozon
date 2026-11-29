# 红色 WPT 扑克牌套图验收

选定 SKU 为 `5101809700294`，一副红色 WPT 扑克牌。程序读取 5 份图片素材、9 条经核实的商品事实，规划了六类卡片。NervGate 的 `GPT-Image-2.5-Flare` 对六份带参考图的生成请求均返回 HTTP 200，六张原图已解码保存。最终 PNG 均为 900 × 1200。重排沿用了原运行目录中已经交付的云端原图。[输入与事实来源](SOURCES.md) · [生成记录](run/manifest.json) · [首版总览](first-pass.webp) · [最终总览](preview.webp)

| 图 | 首次输出与原素材对照 | 最终处理 |
| --- | --- | --- |
| 主图 | 红色牌背、黑桃 A 与包装正面均可见。标题和张数清楚，首版顶部留白有明显色带。 | 缩小照片边缘的填充，保留云端画面。副文案明确 55 张已经包含切牌卡。[主图](run/images/hero.png) |
| 细节 | 生图把裁切处的两块图案补成了两张有完整下缘的窄卡，右下出现额外斜纹。 | 采用实拍纹样裁切，保留牌背红线和角标原有的相对位置。[细节图](run/images/detail.png) |
| 卖点 | 云端正面可见方向相反的两个大号角标，符合“大字”和原图观察。这张图用来读牌值。 | 保留云端画面及简短俄语，核对上下两个 A 和黑桃花色。[卖点图](run/images/benefit.png) |
| 功能 | 首版使用握牌图，与紧随其后的使用场景重复。文案“Для техасского холдема”说明的是商品用途。 | 改用红色单副的实拍全貌，标题调整为“Назначение”。牌盒和单副组合在同一画面内可辨。[用途图](run/images/function.png) |
| 尺寸 | 首版照片下缘被文案区遮住，单位被拆行。图上的测量对象是单张牌。 | 换回完整牌面实拍，独立示意图按 63∶88 绘制。竖边标 88 мм、横边标 63 мм，正文完整保留“88 × 63 мм”。[尺寸图](run/images/dimensions.png) |
| 场景 | 红桃 A、黑桃 A、握牌动作与蓝色桌面均可在供应商实拍中核对。画面后方可见筹码。 | 保留云端场景。文案只描述手中两张牌，筹码作为场景道具。[场景图](run/images/scene.png) |

## 怎样复查

1. 查看采集 JSON 及证据文件。红色单副与蓝色单副有独立的 SKU 记录。供应商规格图的“尺寸 88×63mm”和“牌数 55 张（含一张切牌卡）”对应牌身与每副张数。包装字段“9 × 6.50 × 2 cm”保留在输入中。[原始商品规格图](input/media/supplier-specs.jpg) · [采集记录](input/collector.json)
2. 从每张图的 `fact_ids` 追溯至 `source_ids`。初次模型规划、最终采用的分图和文案各有记录。素材裁切坐标、图片角色与可用范围见样例来源说明。[首次规划](run/plan.json) · [最终规划](run/effective-plan.json) · [俄语文案](run/copy.json) · [商品事实](run/facts.json)
3. 核对成图是否可解码、分辨率是否一致、文字是否落在排版区域、文件摘要及事实来源能否对应。样例自动质检的 `passed` 为 `true`，`issues` 为空。[自动质检](run/qa.json)
4. 逐张打开最终图片对照参考照片。另在 macOS 上用 Vision 对最终 PNG 执行俄语 OCR，六个标题与全部正文均可从画面读回。尺寸图识别到了正文的 88 和 63，以及两条尺寸线的标签；OCR 会把乘号读作西里尔字母 х，也会把小字号的“мм”识别为拉丁字母 MM，已结合成图与文案核对。小字号产品商标同样需要看原图。

## GPT-Image-2.5-Flare 成图复核

六张成图逐张与对应参考图一起送审，六份 PNG 回执均由 Apple Vision 读回。主图、卖点、用途、尺寸和场景五张为 `pass`。细节图的商品主体和文案为 `pass`，版式因右边和下边裁切为 `flag`，单图及整组均保留 `review`。归档中待交付清单为空，可用 `python -m pipeline review --out samples/wpt-red/run` 复用现有回执。[复核汇总](run/visual-review.json)

| 成图 | 复核结论 | 回执 PNG |
| --- | --- | --- |
| 主图 | `pass`，成图 OCR 读回 55 张 | [主图回执](run/visual-evidence/hero-f4f68d3cc237abca0bd011d46e7b402551154f44978f19947907a8e4b6ff582f.png) |
| 细节 | `review`，右边和下边裁切 | [细节回执](run/visual-evidence/detail-dd66390e5e8564e910a46333f1f992f0381c1af7aeae3773fdaecb81ec185bb4.png) |
| 卖点 | `pass` | [卖点回执](run/visual-evidence/benefit-1a68f1791d1c9c19716feb5921ef858baf91f4032afeaa35addb23b417e0d45a.png) |
| 用途 | `pass` | [用途回执](run/visual-evidence/function-98a1a4a7bd447b7c0ce92590a2bd5e4ecd736fe4b074e34c02605836cbb2f888.png) |
| 尺寸 | `pass`，正文和图示两轴的读数均相符 | [尺寸回执](run/visual-evidence/dimensions-e551fbcafbb078356b7f19c855b0538572e14f8c4bd3c55d86718e43d15cc23e.png) |
| 场景 | `pass` | [场景回执](run/visual-evidence/scene-9d81e0a166743f99e57047de3a2ef80e3cf76fd0ca613faea58471298da68d95.png) |

程序从成图像素的三个区域分别核对尺寸正文 `88 × 63 мм`、图示横轴 `63 мм` 和纵轴 `88 мм`。在另一次真实对照中，正文首个数值从 `88` 改为 `98`，Flare 仍给文案 `PASS` 并复述 `88 × 63 мм`。本地 OCR 从修改后的 PNG 读回 `98 × 63 мм`，数字核对将该图置为 `review`。回归测试覆盖模型漏报、实际 PNG 读数和两轴核对。[成图数字回归测试](../../tests/test_caption_ocr.py)

来源图片另做了一次商品图角色对照。两份附件都使用已确认的红色 SKU 原图，以不同编号分别作为参考与候选。Flare 回执读回两个编号、牌面设计和商标，商品图角色核验通过。这次对照的范围限于同图角色验证，跨 SKU 区分能力仍待测试。[原图](input/media/red-sku.jpg) · [来源核验记录](source-check/result.json) · [来源核验回执](source-check/source-visual-evidence/e8c056781f4fef4c3c2cb02c440dc3f56f5859dd5b3f7ffbf56b4c5b2f52a269.png)

归档中的首版规划使用 Kimi。新运行的初提取、规划和纯文本译文核对使用 `gpt-6.2-astra`。视觉核验由 `GPT-Image-2.5-Flare` 和本地 OCR 完成。[首版规划](run/plan.json) · [当前推理配置](../../README.md#使用模型理解商品与生成图片)

## 与 Ozon 参考的差距

两套替代图廊共有 17 张。HONOR 案例通过正面、背面和两个斜向视角连续补充信息，iPhone 案例从整机切换到镜头和按键局部。本套图沿用了从主体到局部的顺序，并将角标、牌背纹样、尺寸和用法分开。一张红款 SKU 照承担了多个观察视角，局部原始像素有限，印刷细纹的清晰度仍受素材限制。两套替代参考均未展示长宽尺寸线，本样例的尺寸示意依据供应商牌身参数独立绘制。[逐图参考分析与原链接访问记录](../../docs/ozon-references.md)
