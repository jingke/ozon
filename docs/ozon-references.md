# Ozon 图集观察与选图依据

2026-11-29 逐个打开题给的十个 Ozon 链接，跟随站点自己的重定向后均得到 403 页面，俄文标题为“Похоже, нет соединения”（似乎没有连接）。该响应不能判断商品是否下架。按各原始完整 URL 查询 Wayback Availability API，十项均返回空的 `archived_snapshots`。原清单中可实际分析的完整图集为 **0/10**。

| 题给商品 | 正常网页请求 | 对应该 URL 的存档 |
|---|---|---|
| [青柠衣柜香包](https://www.ozon.ru/product/sashe-dlya-shkafa-s-aromatom-layma-i-suhotsvet-4621325598/) | 307 → 403 | 查无快照 |
| [橄榄色毛圈小方巾](https://www.ozon.ru/product/nabor-polotenets-mahrovyh-dlya-kuhni-dlya-ruk-dlya-litsa-30h30-6-sht-tsv-olivka-4057875552/) | 307 → 403 | 查无快照 |
| [汽车清洁软胶](https://www.ozon.ru/product/gel-ochistitel-salona-avtomobilya-slaym-dlya-uborki-2-sht-4340154873/) | 307 → 403 | 查无快照 |
| [六合一桌游](https://www.ozon.ru/product/nastolnye-igry-6-v-1-nastolnaya-igra-novogodniy-podarok-2027-2195938472/) | 307 → 403 | 查无快照 |
| [可涂色圣诞挂球](https://www.ozon.ru/product/elochnye-shary-pod-raskrasku-nabor-4-shtuki-diametr-5-5-sm-novogodnie-podarki-dlya-detey-2195912941/) | 307 → 403 | 查无快照 |
| [圣诞树小夜灯手工套装](https://www.ozon.ru/product/nabor-dlya-tvorchestva-novogodniy-elochka-s-podarkami-16-sm-nochnik-svoimi-rukami-novogodnie-2195918980/) | 307 → 403 | 查无快照 |
| [透明热收缩袋](https://www.ozon.ru/product/prozrachnyypakety-termousadochnye-60x70-sm-50-sht-prozrachnyy-6058774631/) | 307 → 403 | 查无快照 |
| [带扎带烘烤袋](https://www.ozon.ru/product/pakety-dlya-zapekaniya-v-duhovke-s-zavyazkami-30-sht-30sm-h-40sm-6054875810/) | 307 → 403 | 查无快照 |
| [免泵真空收纳袋](https://www.ozon.ru/product/vakuumnye-pakety-dlya-hraneniya-bez-nasosa-i-pylesosa-obemnye-dlya-odeyal-i-podushek-5487880112/) | 307 → 403 | 查无快照 |
| [烘焙羊皮纸卷](https://www.ozon.ru/product/bumaga-pergament-dlya-vypechki-bez-silikona-50-m-1-rulon-29-sm-mnogorazovaya-antiprigarnaya-kraft-5501039489/) | 307 → 403 | 查无快照 |

## 替代样本如何核验

选取两个 Ozon 商品的公开页面数据存档。每份记录的 `seo.link[rel=canonical]` 指向商品 URL，`widgetStates` 中的 `webGallery-3311626-default-1` 包含对应 SKU 和有序 `images` 列表。逐条打开列表中 Ozon CDN 的原图，分别取得 6/6、11/11 张可解码图像，均为 HTTP 200，顺序如下。商品现页仍受访问限制。图集“完整”指存档内全部商品轮播图片；评论照片、详情模块和视频均不计入。

两件样本与扑克牌品类不同。选择它们的依据是可核验的完整轮播，以及对扁平物体的正反面、边缘与局部的不同表达。下面引用图片的设计方法；扑克上的全部规格由 1688 卖家资料提供。[扑克证据](../samples/wpt-red/SOURCES.md)

## HONOR X5es 黑色款 · 6 张

首图和其后五张都是 1080 × 1440。第一张靠上下两层文字和重叠的正背面传递多个信息，其余五张采用白底单机位，目的是看清结构。相同的黑色主体通过转动方向获得新的信息，第四、五张之间的差异在缩略图中较小。 [Ozon 商品页](https://www.ozon.ru/product/honor-smartfon-honor-x5es-eu-4-64-gb-nano-sim-chernyy-5948543555/) · [含完整图序的存档](https://github.com/omkarcloud/ozon-scraper/blob/a1edb974d8fd8281c7611f6520bc2295aba94869/ozon/fixtures/product_no_reviews_5948543555.json.gz)

| 图序 | 分工 | 实际画面 |
|---|---|---|
| [01](https://ir.ozone.ru/s3/multimedia-1-a/20050565374.jpg) | 型号与规格 | 银灰色布景。顶部粗黑型号，其下为较小的两行俄语；正背面相互遮叠、高度约占画面一半。底部排列四个小图标，缩略时说明字最先失去可读性。 |
| [02](https://ir.ozone.ru/s3/multimedia-1-f/20050562535.jpg) | 背面 | 白底正视，机体占画面大半高度；背面小屏与镜头朝向观众，没有文字覆盖。 |
| [03](https://ir.ozone.ru/s3/multimedia-1-c/20050563108.jpg) | 正面 | 同一白底与居中位置，画面切换至正面，粉紫壁纸把屏幕边界从黑色边框中区分开。 |
| [04](https://ir.ozone.ru/s3/multimedia-1-m/20050562578.jpg) | 斜后面 | 手机向一侧略转，保留背面同时交代窄边厚度；下方的浅阴影固定物体位置。 |
| [05](https://ir.ozone.ru/s3/multimedia-1-a/20050562710.jpg) | 另一侧斜后面 | 转至另一侧，补充相对侧边和按键；同色背景和尺度便于比较。 |
| [06](https://ir.ozone.ru/s3/multimedia-1-i/20050564302.jpg) | 斜前面 | 由背面切回亮屏，同时让侧边可见，完成前、后和斜向观察。 |

## iPhone 17 Pro Max 深蓝色款 · 11 张

图 1–5 是深色信息卡，图 6–11 改为干净白底的商品视图。前半组使用大标题、中等粗细的小标题和更小的正文；后半组把注意力交给外形、镜头和按键。图 2–4 在手机缩略图下的长段文字较难阅读。归档时该条目已归入缺货样本。 [Ozon 商品页](https://www.ozon.ru/product/apple-smartfon-iphone-17-pro-max-global-12-1-tb-nano-sim-temno-siniy-3755501937/) · [含完整图序的存档](https://github.com/omkarcloud/ozon-scraper/blob/a1edb974d8fd8281c7611f6520bc2295aba94869/ozon/fixtures/product_out_of_stock_3755501937.json.gz)

| 图序 | 分工 | 实际画面 |
|---|---|---|
| [01](https://ir-20.ozone.ru/s3/multimedia-1-4/8542532020.jpg) | 主图 | 双面在左下重叠，机身约占画面高度七成；型号在左上，右侧窄列排列短规格。深蓝机身、灰蓝文字和黑背景保持同一色调。 |
| [02](https://ir-20.ozone.ru/s3/multimedia-1-m/11098427026.jpg) | 新品说明 | 取消大机身图，俄语标题“Новое устройство”下用几个文字区块分别说明激活状态、参数和随附项。 |
| [03](https://ir-20.ozone.ru/s3/multimedia-1-x/11098436397.jpg) | 保修 | “Гарантийное обслуживание”占上部，数字“365 дней”在第一组文字中加粗，下方独立放咨询入口说明。 |
| [04](https://ir-20.ozone.ru/s3/multimedia-1-x/11098435929.jpg) | 地区使用说明 | 以“Подготовлено”为大标题，依靠分组的小标签、图标和文字解释在俄罗斯使用及费用。 |
| [05](https://ir-20.ozone.ru/s3/multimedia-1-6/11098422726.jpg) | 软件提示 | “Обратите внимание!” 先提示，再解释预装情况；下半部用两台亮屏手机恢复视觉焦点。 |
| [06](https://ir-20.ozone.ru/s3/multimedia-1-1/7997389813.jpg) | 外观总览 | 切到白底，无宣传文字；正背两面重叠，主体基本铺满画布，便于复核机身颜色。 |
| [07](https://ir-20.ozone.ru/s3/multimedia-1-j/7997389975.jpg) | 边缘对照 | 缩小背面图，旁边放窄侧面，中间留白把两个视角分开。这是侧面外观对照。 |
| [08](https://ir-20.ozone.ru/s3/multimedia-1-x/7997389917.jpg) | 镜头局部 | 左上后盖斜向放大，镜头环成为画面重心；截断机身让人知道此页观察的是局部。 |
| [09](https://ir-20.ozone.ru/s3/multimedia-1-3/7997389995.jpg) | 侧边局部 | 只保留一条竖直侧边与按钮，在大面积白底上交代轮廓起伏。 |
| [10](https://ir-20.ozone.ru/s3/multimedia-1-t/7997389805.jpg) | 正面 | 整机正面独立居中，四周留白多于图 6；没有和其他视图争夺注意力。 |
| [11](https://ir-20.ozone.ru/s3/multimedia-1-j/7997389831.jpg) | 系列颜色 | 将几种机身颜色并排，深蓝位于最前。此图表达系列选择，不能据此推断单件购买包含多色。 |

## 对红款扑克的应用

- **首图。** 借鉴 HONOR 第一张把标题与主体分开的做法。以原 SKU 照片同时呈现红色牌背与黑桃 A，标题标明品类，副文案交代牌背颜色和每副张数。
- **细节与卖点。** 借鉴 iPhone 第八、九张集中观察单一局部的做法。细节图放大红色几何纹，角标图保留整张黑桃 A，使读者看到大号牌值在相对两角的位置。
- **场景与功能。** 功能文案说明德州扑克用途，场景图使用商品详情中的真实握牌动作，裁去中文广告。背景里的筹码只作环境线索。
- **尺寸。** 这两套替代图均无产品长宽尺寸线。iPhone 第七、九张仅能参考窄边与留白的处理。扑克牌尺寸图独立采用单张牌面，长边、短边分别对应 88 mm、63 mm，数值和单位来自中国卖家的参数表。
- **套图差距。** 替代参考有多机位白底实拍，红款独立素材只有一张正背同框 SKU 照和一张可匹配的握牌场景。牌面、角标与纹样取自同一张原图，可用裁切区分表达重点，可见视角和细节分辨率仍受原图限制。与题给十个原案例的画面差异尚无法核对。
