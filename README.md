# 我的图库

Windows 64 位本地照片整理工具，第一阶段试用版。使用说明见 [试用说明](试用说明.txt)，产品计划见 [PRD](PRD.md)。

## 运行与构建

使用 Windows、Python 3.12 x64 及 uv，在项目目录运行以下 PowerShell 命令。

~~~powershell
uv venv --python 3.12 .win
uv pip install --python .win\Scripts\python.exe -r requirements.txt
.\.win\Scripts\python.exe main.py
.\.win\Scripts\python.exe -m unittest discover -v
.\.win\Scripts\python.exe main.py --self-test
.\build.ps1
~~~

当前版本为 0.3.0。构建结果原地更新到固定的 release/Moments 目录，不会覆盖其中的 data 图库；同时生成不含个人数据的 Moments-0.3.0-win-x64.zip（解压目录为 Moments-0.3.0）。使用独立 CPython 运行库与 Windows 启动器，避免每次启动解压大型媒体组件。构建需要标准 CPython 3.12 的 pythonw.exe、DLLs、Lib 和系统 .NET Framework 的 csc.exe。默认不启动任何网络服务或共享；仅在用户主动打开“手机传图”并选择对应方式后启停临时局域网接收服务或临时 SMB 共享。

查看器中滚轮上下翻页，Ctrl + 滚轮缩放，右侧详情区域独立滚动。主界面使用浅蓝配色与微软雅黑 UI。

0.2.2 在翻页时优先显示可用的缩略图，随后用后台解码的大图替换。查看器会沿翻页方向预读相邻照片，已解码图像的缓存上限为 8 张和 160 MiB，关闭查看器后释放。缓存上限不含解码所需的临时内存和当前显示的图像。

0.2.3 优化了实况与视频播放衔接（先显示静图或视频首帧，待首帧解码就绪后再切入播放，避免黑屏闪烁；视频播放结束后回到首帧并重置进度；避免播放中途瞬态无效帧导致画面定格），在查看器中支持按 Delete 弹出回收站确认框（Enter 确认，Esc 取消，实况同目录成对删除），新增“设置”窗口（6 套浅/深色配色即时切换、硬件/软件视频解码切换及查看器偏好，保存于 data/settings.json），并将本地构建改为原地更新 release/Moments 以长期复用旁边的 data 图库。

详情页“拍摄地点”与搜索框默认支持完全离线的逆地理编码（moments/geocoder.py），保留原始经纬度作为辅助显示。中国省/市/区县边界由 GeoToolCN（MIT，边界数据源自阿里云 DataV.GeoAtlas / 高德开放平台，仅限学习交流使用）提供；台湾市县与海外城市回退使用 GeoNames cities15000 子集（moments/data/world_cities.sqlite3，CC-BY 4.0，鸣谢 https://www.geonames.org/）。

0.2.4 新增“iCloud 盘点”窗口（moments/icloud.py、moments/icloud_dialog.py）：支持检测或手动确认 Windows 版 iCloud 照片同步目录（以及 iCloud.com 手动下载批次），仅读取文件属性与 Windows Cloud Files 占位元数据（不登录 Apple 账户、不偷偷下载正文、不为占位生成缩略图或哈希）；独立展示“iCloud 状态 / 其他本地来源副本 / 指定归档目录状态”三类结果与按月汇总；支持按月份（含日期未知）、媒体类型、容量上限和比对状态创建持久化下载批次，优先通过 cldapi.dll（CfSetPinState / CfHydratePlaceholder）交给官方客户端获取，不支持时引导到资源管理器手动下载，并支持中断续做与复查。同时在“设置 → 使用帮助”中补充 privacy.apple.com 官方导出、iCloud.com 网页下载“未修改的原片”及 Windows 版 iCloud 三种方式的对比说明。无新增第三方依赖。

0.2.5 新增“手机传图”无线导入窗口（moments/transfer.py、moments/transfer_dialog.py）：无需管理员权限或开启 Windows SMB 共享，仅在窗口打开期间启动带一次性随机令牌（及可选 6 位配对码）的临时局域网 HTTP 接收服务，关闭窗口、点击结束或闲置 15 分钟后自动关闭并作废令牌；同时支持手机扫码网页上传与单文件 PUT/POST 接口（可对接 iPhone「快捷指令」直传），采用流式写盘、剩余空间检查、SHA-256 去重跳过与同名不覆盖策略。离线二维码生成新增纯 Python 零依赖库 segno（BSD-3-Clause 许可，已同步至 requirements.txt 与 portable.py）。同时修复了离线未校验旧副本与在线新副本并存导致同一实况标识出现多条记录时误标“疑似实况”的配对问题（moments/library.py）。

0.2.6 将“手机传图”升级为双方式选择入口（局域网扫码传图 / SMB 共享传图），新增 moments/smb.py 与 moments/smb_dialog.py：主程序保持普通权限运行，仅在开启与清理临时 SMB 共享时各请求一次 UAC；默认创建随机密码的临时标准本地账号并仅授权接收目录（绝不授予 Everyone），公用网络默认阻止自动放行防火墙，开启期间仅添加限定 Private + LocalSubnet 的临时规则并在关闭时移除（不篡改内置防火墙规则），开启失败自动回滚，关闭时清理共享与临时账号；通过 data/smb-session.json 检测异常退出残留并提醒一键清理；无新增第三方依赖。此外，时间线新增“全部状态 / 在线可用 / 来源离线”筛选、“全选当前范围”一键切换取消全选（含 Ctrl+A），以及网格多选后通过选择栏、右键或 Delete 批量移入系统回收站（复用 moments/recycle.py 的逐项校验、实况同目录成对处理与失败即停策略）；并将“时间线”更名为“全部项目”，重构侧栏为“图库 / 收藏与分类 / 检查与维护”三组且将“设置”沉底，检查与维护项显示数量、将纯来源离线移出“待整理”并为“待整理”增加问题类型筛选，切换左侧视图时自动重置来源/状态/问题/搜索筛选（保留排序、分组与缩放）。

0.3.0 采用默认按月的照片墙、可展开筛选、最近导入和底部选择栏。地点检索在后台离线匹配。修正指定来源的查看、回收和离线判断，保护自定义同步目录，重新定位时后台核验原有记录。归档复查与传图去重核对现有文件，实况关系先判定后筛选。扫码与 SMB 共用归档结果摘要。沿用原有依赖和便携目录。

## 测试与数据

自动测试采用程序生成的 HEIC、JPEG、H.264 和 HEVC 样本，使用独立的临时数据库。自检使用 Qt 离屏模式，若工作目录已有 .trial 目录，会将测试界面截图写入其中。退出码为零表示测试成功。

数据库由 moments/library.py 管理，媒体解析由 moments/media.py 处理。moments/archive.py 的 prepare 阶段只读，execute 阶段按文件校验后才完成命名。失败时保留已核对的目标文件。实况配对依赖苹果照片 MakerNote 与 QuickTime 元数据，缺少标识时由用户判断。

便携版将数据库、缩略图、归档记录及设置写入 Moments.exe 同级的 data 目录。首次启动时由 moments/storage.py 处理旧版 %LOCALAPPDATA%\MomentsPhoto 的迁移。同盘移动后复核，跨盘复制校验并保留原目录。已有便携图库优先使用。源码运行使用项目根目录的 data，测试使用临时目录，两者均不会接管已安装的图库。

迁移便携版时，退出程序后连同 data 一起复制整个文件夹。原片独立保存，盘符或路径变化后在“管理来源”中重新定位。外部删除全部副本会进入“缺失文件”，离线磁盘单独标记。通过 moments/recycle.py 发起的删除需要逐个位置确认，使用系统回收站，失败不会改为永久删除。测试通过在隔离目录内改名模拟回收和恢复。

未启用持续监听，运行期间接入硬盘或从回收站恢复文件后按 F5。归档校验后自动关联整个目标文件夹。断电后可重新预览和核对，无法在文件字节中间续传。iCloud 盘点仅使用本机可见目录与 Windows Cloud Files 状态，不登录 Apple 账户，也不会将未下载占位混入本地时间线。
