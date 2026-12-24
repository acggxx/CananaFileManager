CananaFileManager 1.0.23（CFM 纯中文独立版）—— 直接放根目录版
==========================================================

这个压缩包解压后原样放进掌机存储卡的数据分区根目录（就是能看到 roms/ 目录的那一层，
一般是 /data）：

    CananaFileManager/                  <- 程序本体（含 libs/sdl2、fonts、cert、install.sh）
    roms/ports/CananaFileManager.sh     <- Ports 菜单入口
    roms/ports/images/CananaFileManager.png
    README-FIRST.txt                    <- 就是本文件，看完可以删

放好以后应该是：

    /data/CananaFileManager/CananaFileManager.py
    /data/CananaFileManager/libs/sdl2/...
    /data/roms/ports/CananaFileManager.sh

然后在掌机菜单进 Ports -> CananaFileManager，屏幕会显示状态、访问地址和二维码。
不想走 Ports 入口也行：SSH 里 `sh /data/CananaFileManager/start.sh` 直接拉起服务。

首次使用要点
------------
1. 先让掌机连上 WiFi（菜单里能看到 IP）。
2. 电脑 / 手机浏览器打开 http://掌机IP:8081/  （明文，最快，无证书提示）
   或 https://掌机IP:8444/  （首次要点「高级 -> 继续访问」）
3. 不用账号密码，界面只有中文。
4. 每次打开菜单会自动开启服务；菜单里 A 键 = 启动/停止服务，Y 键 = 开/关防休眠，B 键 = 退出；
   防休眠倒计时可选 10 / 20 / 30 分钟或 不限时，弹窗在下屏、方向键+A/B/Y 可操作，掌机端与网页端开关联动。

1.0.23 功能简介（基于主线 2.6 的纯中文版）
-----------------------------------------
  * 文件管理（1.0.23 改版）：电脑端与手机竖屏参考 MT 管理器重新排版；电脑端顶部「防休眠」左侧显示
    版本号与「Power by acggxx」；电脑端支持鼠标右键菜单（打开 / 编辑 / 下载 / 打包 ZIP / 复制 / 移动 /
    重命名 / 删除，空白处可刷新、全选、粘贴、新建文件夹、上传）与鼠标框选（按住左键拖框多选，Ctrl 追加）；
    手机竖屏每行「复选框 | 名称 | 大小 / 时间」，底部固定上传条，长按进入多选，选中后吸底显示批量操作；
    文件管理里 md / txt 等文本文件支持在线打开、编辑、保存（带行号、Markdown 预览、Ctrl+S 保存）。
  * 文件管理：浏览 / 下载 / 多选上传 / 上传文件夹 / 拖拽 / 新建 / 重命名 / 删除 /
    递归搜索 / 排序 / 多选批量（ZIP、复制、移动、删除）/ 整目录流式 ZIP64 下载。
  * 素材刮削：页头「🖼 素材刮削」→ 掌机端直接读取卡上素材包（例如 /data/media_src/GB媒体资源/封面.zip、实体卡带.zip、卡带标签.zip，
    原样放即可不解压）与 roms/<平台> 的 ROM，按随包索引（由 GB GBC GBA NDS 素材汇总对应表 xlsx 生成）匹配，
    分 T1 精确 / T2 去尾数 / T3 包含 三档（T2/T3 为候选需人工确认）；勾选要补的封面 / 实体卡带 / 卡带标签后，
    写入 roms/<平台>/media/<box|cart|label>/<ROM名>.<png|jpg>（已有同名图不覆盖、只写缺的槽位，逐文件 fsync + 原子替换、整批 os.sync），
    只接受 PNG/JPG（WebP 先在电脑转换）。
  * 在线刮削：页头「🖼 素材刮削」页顶部「⚡ 在线刮削」——先走掌机自带 banana-scrape 封面刮削，
    仍缺的封面（及胖头鱼魔改主题下的实体卡带）再走在线素材库 API（接口地址与密钥只在卡上 banana/cfm_media_online.json 配置，不入库不显示）兜底；
    当前主题为胖头鱼魔改主题（dsog_* / DS Original *）时解锁 实体卡带 + 卡带标签 槽位，否则只刮封面。
  * 商店管理：页头「🛒 商店管理」→ 在线商店下载 / 更新 / 卸载 BananaLinux 仓库
    china-edition 分支的商店应用（安装包优先走 GitHub 镜像，不通再直连，弹窗显示下载进度与速度），
    本地应用可卸载、隐藏 / 恢复内置应用、清理未收录的本地目录。
  * 主题管理：页头「🎨 主题管理」→ 在线主题来自 BananaThemes 网站（zjz1012.github.io/BananaThemes），
    点「⬇ 下载安装」把主题 ZIP 下到临时目录、校验后自动解压覆盖到 /data/banana/themes 并立即应用，
    压缩包不保存在掌机；「📥 导入本地主题」可一次选择多个主题 ZIP 批量导入，也支持合集包（内含主题 ZIP，可多级嵌套）：上传后先列出包里找到的主题，可勾选后批量解压覆盖安装（不保留 ZIP）；导入不会自动切换当前主题，需在本地主题列表点「应用主题」才生效。本地主题卡片会读取主题 JSON 里的中文描述 description，并优先使用主题 JSON 指定的 preview / preview_bottom 预览图（如包内的实机双屏截图 *-preview-top.png / *-preview-bot.png）；每个本地主题带「详情」按钮（点缩略图也可），弹窗查看完整中文说明与上屏 / 下屏双屏预览，并可直接应用或删除。本地主题库只读取
    /data/banana/themes 的主题 JSON 文件（每个 JSON 即一个已安装主题），点「应用主题」切换并立即刷新主菜单，
    「删除」移除该主题的 JSON 与它安装的文件，「恢复默认」还原默认主题设置。默认主题 Banana Dusk 随应用预置
    （default-theme/，自动解压到 /data/banana/themes），标为「🔒 默认主题」，不能删除。
    连续点多个「⬇ 下载安装」会按点击顺序排队逐个下载安装（排队中 / 安装中 / 队列剩余数量都会显示），
    不会并发失败。「📦 本地主题库」和「🌐 在线主题」顶部标签页切换；本地主题每行带预览图
    （先匹配 BananaThemes 在线预览截图，没有就在已解压的主题文件里找合适的图）。
    大容量主题下载走 HTTP/1.1 + IPv4，直连轮询 GitHub Pages 官方多节点（出问题自动换节点），主源失败 / 中断时自动切换索引里的备用源 GitHub Releases（mirrors 字段）从断点接着下，也可在 data/theme-proxy.txt 写一行电脑代理地址加速（如 http://电脑IP:7890，自动代理/直连兜底）；最长 600 秒并支持断点续传（中断自动重试 12 轮、保留 .part，
    再点一次从断点继续），慢网也能下完。本地主题库与在线主题一样用卡片网格排版（预览图 + 信息 + 按钮）；
    网页端所有页面头部（导航 / 防休眠 / 深浅色按钮）统一按主题管理页排版。
  * 断点续传：4 MB 分片写入 .part，暂停、断网、关页之后重选同名文件接着传；
    重名可选替换 / 并存 / 跳过；仅大小写不同视为同名。
  * 机内复制 / 移动 / 粘贴：右下角进度的浮窗（可暂停 / 继续 / 取消，取消清理半成品），
    目标已有同名项时询问跳过 / 并存 / 替换；掌机下屏 HUD 同步显示进度并可触摸控制。
  * 一键备份配置 / 一键导入配置：按卡打包 roms、金手指、着色器、store、存档等目录为 zip；
    导入分「选择导入」（本机解析 zip，按分组勾选后恢复）与「全部导入」（整包恢复）。
  * 游戏管理：页头「📁 文件管理 / 🎮 游戏管理」；22 个平台 ROM 识别（含 Nintendo 3DS、
    PlayStation 2）；支持天马 media、ES-DE downloaded_media、SaveDeck（savedeck.toml + media）
    三种封面素材，按名称匹配并只补缺失的封面；支持本地 ROM 对比与「掌机已有 ROM」两种模式；
    选 ROM 文件夹自动扫描封面、可多次累加、子文件夹勾选弹窗、拖入多文件夹；列表 / 封面墙、
    封面大小（默认封面形状 / 正方形 / 长方形）、平台筛选、手动封面、失败重试、同名冲突提示；
    可「仅删封面」或「删 ROM 与封面」。
  * 传输保护：传输中切换标签 / 换卡 / 进游戏管理先确认，离开时清理断点。
  * 掌机菜单：RG DS / RG DS Plus 双屏，上屏状态 / 地址 / 二维码 / 电量 / 版本号，
    下屏触摸 HUD 实时显示上传与机内复制进度；打开菜单自动开启服务；主机端防休眠
    （awake.py 托管 /run/banana/transfer.pid 与 game.pid，合盖也不断连）；
    下屏署名「Power by acggxx」。
  * 界面与文档：去掉英文，仅保留中文；图标文字为 CFM。

万一出问题
----------
起不来或菜单闪退时，把这两个日志发给作者即可定位：

    /data/CananaFileManager/launcher.log    <- 启动过程、Python 路径、退出码
    /data/CananaFileManager/menu.log        <- 菜单自己的日志（异常带完整 traceback）

菜单起不来时脚本会直接把文件服务拉起来（后台常驻），网页照样能用。

删掉的话
--------
    rm -rf /data/CananaFileManager
    rm -f  /data/roms/ports/CananaFileManager.sh /data/roms/ports/images/CananaFileManager.png
