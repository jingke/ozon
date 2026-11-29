# TECH-001 面试题阅读笔记

2026 年 11 月 29 日核对了 `ndjefn/-` 的 `7e09740` 版本，共 23 个文件。仓库只有一道题「1688 商品理解与 Ozon 俄语电商套图 Agent」。候选人要从自行选择的 1688 商品链接出发，为一个具体 SKU 生成一套俄语商品图，并能把图上每个卖点和数字追溯到原始素材。[仓库快照][snapshot] · [完整题面][task]

## 要实现的功能

| 环节 | 题目要求 |
| --- | --- |
| 选品与采集 | 至少选择一款 1688 商品，记录链接、选品理由及具体款式、颜色、尺寸、数量。允许人工安装插件、登录、完成页面验证、触发采集和确认 SKU。插件导出 JSON 和图片 URL，后续程序负责获取图片。 |
| 商品理解与卖点 | 程序结合标题、属性、SKU、详情文案和图片提取事实。材质、规格、功能、数量及配件均需保留字段、原文或图片依据。记录缺失和冲突，成图只使用能核实的信息。 |
| 套图规划与生成 | 从采集数据出发，用程序完成商品理解、卖点提炼、套图规划、俄语文案和图像生成。主图突出商品及 1–2 个核心卖点，其余图片按需要展示细节、卖点、功能、本体尺寸和使用场景。说明每张图的分工、张数和取舍。 |
| 成图检查 | 逐张核对商品事实、主体与所选 SKU 的一致性、俄语拼写与可读性，以及画面质量。保留程序原图，披露人工编辑、修正和遗留问题，并与实际查看过的 Ozon 套图比较。 |

尺寸图要求标明**所选 SKU 的商品本体尺寸**、单位及测量对象。只有包装尺寸、重量、容量或其他商品的数据时，应记录缺失情况。若某类图片缺少事实或素材支持，题目允许调整或省略，并说明理由。[尺寸图与质量要求][task]

## 配套资料与源码核对

- **1688 采集器。** Chrome / Edge 扩展安装包中的 11 个文件与源码目录逐字节一致。扩展导出商品、SKU、主图及详情图链接等结构化数据，最近 20 个商品可在本地重新导出。[采集器说明][collector] · [配套资料清单][materials]
- **包装尺寸的单位。** 源码中的 `parsePackageSize` 在一条解析路径上先移除 `mm`，再把数值写入厘米字段。例如，`240x160x120mm` 会被写成 240、160、120 cm，正确换算是 24、16、12 cm。后续清洗优先采用已有的结构化尺寸。核对时需要回看原始单位，还要确认页面标注的测量对象。[解析代码][units] · [字段清洗代码][schema]
- **NervGate 生图接口。** 示例脚本为每个新作品保存操作编号，首次提交生成请求，同目录重跑时查询原任务。出题方记录显示，普通 `GPT-Image-2.5-Flare` 在 11 月 29 日 16:52 复测时返回 HTTP 200，解码得到一张 1254 × 1254 的白底红杯 PNG。该记录验证了文生图，带商品参考图生成及主体一致性仍待实测。本次阅读可以打开公开模型目录，官方文档则跳转到登录页。[接口说明][image-api] · [调用脚本][image-script] · [公开目录][catalog] · [官方文档][official-doc]

## 10 个 Ozon 参考商品的访问结果

Word 附件与 Markdown 清单中的 10 个商品链接逐条一致。2026 年 11 月 29 日逐一用浏览器访问时，10 个页面均返回 HTTP 403。按页面提示直连复核第一个香包链接，仍返回 403。下表名称来自题方清单，本次没有获得可供分析的商品套图。[题方参考清单][references] · [原始 Word 附件][word]

| 分类 | 商品 | Ozon 原链接 |
| --- | --- | --- |
| 家居日用与清洁 | 青柠香衣柜香包与干花 | [4621325598](https://www.ozon.ru/product/sashe-dlya-shkafa-s-aromatom-layma-i-suhotsvet-4621325598/) |
| 家居日用与清洁 | 橄榄色毛圈小方巾套装 | [4057875552](https://www.ozon.ru/product/nabor-polotenets-mahrovyh-dlya-kuhni-dlya-ruk-dlya-litsa-30h30-6-sht-tsv-olivka-4057875552/) |
| 家居日用与清洁 | 汽车内饰清洁软胶 | [4340154873](https://www.ozon.ru/product/gel-ochistitel-salona-avtomobilya-slaym-dlya-uborki-2-sht-4340154873/) |
| 新年礼物与手工 | 六合一桌游套装 | [2195938472](https://www.ozon.ru/product/nastolnye-igry-6-v-1-nastolnaya-igra-novogodniy-podarok-2027-2195938472/) |
| 新年礼物与手工 | 可涂色圣诞树挂球套装 | [2195912941](https://www.ozon.ru/product/elochnye-shary-pod-raskrasku-nabor-4-shtuki-diametr-5-5-sm-novogodnie-podarki-dlya-detey-2195912941/) |
| 新年礼物与手工 | 圣诞树与礼物 DIY 小夜灯手工套装 | [2195918980](https://www.ozon.ru/product/nabor-dlya-tvorchestva-novogodniy-elochka-s-podarkami-16-sm-nochnik-svoimi-rukami-novogodnie-2195918980/) |
| 包装、厨房耗材与收纳 | 透明热收缩袋 | [6058774631](https://www.ozon.ru/product/prozrachnyypakety-termousadochnye-60x70-sm-50-sht-prozrachnyy-6058774631/) |
| 包装、厨房耗材与收纳 | 带扎带烤箱烘烤袋 | [6054875810](https://www.ozon.ru/product/pakety-dlya-zapekaniya-v-duhovke-s-zavyazkami-30-sht-30sm-h-40sm-6054875810/) |
| 包装、厨房耗材与收纳 | 免泵、免吸尘器真空收纳袋 | [5487880112](https://www.ozon.ru/product/vakuumnye-pakety-dlya-hraneniya-bez-nasosa-i-pylesosa-obemnye-dlya-odeyal-i-podushek-5487880112/) |
| 包装、厨房耗材与收纳 | 无硅烘焙羊皮纸卷 | [5501039489](https://www.ozon.ru/product/bumaga-pergament-dlya-vypechki-bez-silikona-50-m-1-rulon-29-sm-mnogorazovaya-antiprigarnaya-kraft-5501039489/) |

正式作答时，参考分析需要逐张查看完整套图，记录各图分工、商品主体占比、构图配色、俄语文案层级、尺寸标注方式，以及哪些做法实际用于自己的成图。若商品失效或下架，题目允许另选参考，并记录原链接、替代链接及理由。[参考分析要求][task]

## 最终提交与面试复盘

成果仓库需要提供完整源码、环境配置、运行说明、Ozon 参考分析、中间结果、实际生成的完整俄语套图，以及质检与对比记录，共七类材料。运行说明要写明商品链接和 SKU、架构、安装与运行命令、人工步骤及局限。中间结果应能串起原始素材、事实依据、卖点、分图规划、俄语文案和生成记录。密钥由招聘对接人发放，通过环境变量或本地 `.env` 配置。仓库提供密钥留空的 `.env.example` 模板，并将 `.env` 加入 `.gitignore`。[成果清单][task]

题面给出的提交窗口是收到题目和资料后的 **48–72 小时**，具体截止时间以人事通知为准。成果放在候选人自己的 GitHub 仓库，私有仓库需给面试官访问权限。提交邮件发往 `1535185616@qq.com`，主题为 `实操测试提交｜TECH-001｜姓名｜技术开发岗`。复盘会对照参考图看实际结果，要求候选人讲解核心代码与设计判断，并现场修改部分逻辑或讨论生产场景。[提交方式与邮件要求][submission] · [评估维度][task]

[snapshot]: https://github.com/ndjefn/-/tree/7e097403a48a69740f60d6ee56de4cb6a5400df2
[task]: https://github.com/ndjefn/-/blob/7e097403a48a69740f60d6ee56de4cb6a5400df2/tests/TECH-001/README.md
[materials]: https://github.com/ndjefn/-/blob/7e097403a48a69740f60d6ee56de4cb6a5400df2/tests/TECH-001/materials/README.md
[collector]: https://github.com/ndjefn/-/blob/7e097403a48a69740f60d6ee56de4cb6a5400df2/tests/TECH-001/materials/collector/README.md
[units]: https://github.com/ndjefn/-/blob/7e097403a48a69740f60d6ee56de4cb6a5400df2/tests/TECH-001/materials/collector/content/1688-collector-bundle.js#L2092-L2101
[schema]: https://github.com/ndjefn/-/blob/7e097403a48a69740f60d6ee56de4cb6a5400df2/tests/TECH-001/materials/collector/contracts/product-schema.js#L163-L168
[image-api]: https://github.com/ndjefn/-/blob/7e097403a48a69740f60d6ee56de4cb6a5400df2/tests/TECH-001/materials/api-access.md
[image-script]: https://github.com/ndjefn/-/blob/7e097403a48a69740f60d6ee56de4cb6a5400df2/tests/TECH-001/materials/image-api/generate_once.py
[catalog]: https://www.nervgate.com/api/v1/nerv-images/catalog/public
[official-doc]: https://www.nervgate.com/custom/f5bdbda60043e834
[references]: https://github.com/ndjefn/-/blob/7e097403a48a69740f60d6ee56de4cb6a5400df2/tests/TECH-001/materials/ozon-references.md
[word]: https://github.com/ndjefn/-/blob/7e097403a48a69740f60d6ee56de4cb6a5400df2/tests/TECH-001/materials/ozon站前优质ai套图商品.docx
[submission]: https://github.com/ndjefn/-/blob/7e097403a48a69740f60d6ee56de4cb6a5400df2/README.md#如何提交成果
