CananaFileManager 1.0.23（CFM · 纯中文版 · CFM-LOONGOS）—— 迷你龙 Pocket 1 / LoongOS Ports 版
================================================================================

这个压缩包是给迷你龙 Pocket 1（MiniLoong / LoongOS，RK3566）用的 Ports 版。
本分支（CFM-LOONGOS）去掉了「商店管理」「主题管理」，并把封面刮削的保存目的地
改成可下拉自选的多种格式（默认天马 / LoongOS 格式）。
1.0.23 起「游戏管理」适配 LoongOS 原生封面与 metadata.pegasus.txt：可一键把已匹配封面
同步进 LoongOS 原生游戏库并自动刷新桌面列表，支持 cover.png、卷共享封面、<卷 · 名>
目录、多文件 files: 块拆分，以及 GBA hack 等未内置目录自动注册进 GAME_SCANNER_DIR_MAPS。

安装
----
把压缩包内容解压到存储卡的 roms/ports/ 目录（已有 media 目录时只合并图标，
不要覆盖别的应用的 安装说明.txt）：

    CananaFileManager.sh                     Ports 启动入口
    cfm_app/                                 程序本体（含 libs/sdl2、fonts、cert）
    media/box/CananaFileManager.png          Ports 图标
    CananaFileManager-安装说明.txt            本说明

放好以后应该是：

    /mnt/sdcard/roms/ports/CananaFileManager.sh
    /mnt/sdcard/roms/ports/cfm_app/CananaFileManager.py
    /mnt/sdcard/roms/ports/media/box/CananaFileManager.png

然后在掌机菜单进 Ports → CananaFileManager，屏幕会显示状态、访问地址和二维码。
也可以在 SSH 里直接拉起服务：

    sh /mnt/sdcard/roms/ports/cfm_app/start.sh
    sh /mnt/sdcard/roms/ports/cfm_app/stop.sh

状态与配置（日志、证书、封面保存格式 cfm_media_dest.json、pid）保存在内置存储
/userdata/CananaFileManager/，更新覆盖 cfm_app 不会丢配置。

首次使用要点
------------
1. 先让掌机连上 WiFi（菜单里能看到 IP）。
2. 电脑 / 手机浏览器打开：
     http://掌机IP:8081/   （明文，最快，无证书提示）
     https://掌机IP:8444/  （首次要点「高级 → 继续访问」）
3. 不用账号密码，界面只有中文。
4. 存储位置：卡1 = 存储卡 /mnt/sdcard（roms 在这里），卡2 = 内置存储 /userdata。
5. 每次打开菜单都会自动开启服务；菜单里 A 键 = 启动/停止服务，Y 键 = 开/关防休眠，
   B 键 = 退出；屏幕为横屏 960×720，SDL 自动缩放 640×480 逻辑画面。
   菜单起不来时会自动退回只启动网页服务（日志在
   /userdata/CananaFileManager/launcher.log 与 menu.log）。

功能简介
--------
  * 文件管理：浏览 / 下载 / 多选上传 / 上传文件夹 / 拖拽 / 新建 / 重命名 / 删除 /
    递归搜索 / 排序 / 多选批量（ZIP、复制、移动、删除）/ 整目录流式 ZIP64 下载。
  * 封面刮削目的地（自选格式）：素材刮削页与自动刮削弹窗里可下拉选择，
    保存后所有写入（本地素材包、本地/在线自动刮削、游戏管理封面上传）都按所选格式：
      天马 / LoongOS 格式（默认） roms/<平台>/media/<游戏名>/boxFront.<png|jpg>
                                （优先跟随 metadata.pegasus.txt 的 assets.box_front）
      香蕉引擎格式              roms/<平台>/media/<槽位>/<ROM名>.<png|jpg>
      SaveDeck 格式             roms/<平台>/media/<游戏名>/cover.<png|jpg>
                                （优先跟随 savedeck.toml 的 cover）
      ES-DE 格式                ES-DE/downloaded_media/<系统>/covers|marquees/<ROM名>.<png|jpg>
      自选目录                  <自选目录>/<ROM名>.<png|jpg>，可用 {sys} {folder} {slot} 占位
    掌机在线刮削（banana-scrape）只能写香蕉格式，选了其他格式时会自动跳过该阶段。
  * 素材刮削 / 在线刮削：读卡上素材包（封面.zip / 实体卡带.zip / 卡带标签.zip）
    给 GB/GBC/GBA/NDS 补图，缺的再走本地 / 在线素材库兜底。
  * 游戏管理：22 个平台 ROM 识别，支持天马 media、ES-DE downloaded_media、SaveDeck
    三种封面素材，列表 / 封面墙、封面大小、平台筛选、手动封面。
  * 断点续传：4 MB 分片上传，暂停 / 断网 / 关页面后可续传；重名可选替换 / 并存 / 跳过。
  * 机内复制 / 移动、一键备份配置 / 一键导入配置。
  * 已移除：商店管理、主题管理（本分支不包含商店版功能）。

万一出问题
----------
起不来或菜单闪退时，把这两个日志发给作者即可定位：

    /userdata/CananaFileManager/launcher.log   <- 启动过程、Python 路径、退出码
    /userdata/CananaFileManager/menu.log       <- 菜单自己的日志（异常带完整 traceback）

删掉的话
--------
    rm -rf /mnt/sdcard/roms/ports/cfm_app
    rm -f  /mnt/sdcard/roms/ports/CananaFileManager.sh
    rm -f  /mnt/sdcard/roms/ports/media/box/CananaFileManager.png
    rm -rf /userdata/CananaFileManager
