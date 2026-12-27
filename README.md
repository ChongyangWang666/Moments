<div align="center">
  <img src="docs/images/moments.png" width="80" alt="">
  <h1>我的图库 · Moments</h1>
  <p>在 Windows 上整理散落在手机、电脑和移动硬盘里的照片、实况与视频。</p>
  <p>
    <a href="https://github.com/ChongyangWang666/Moments/releases/download/v0.4.5/Moments-0.4.5-win-x64.zip"><strong>下载 Windows x64 便携版 · 152.4 MiB</strong></a>
    &nbsp; · &nbsp; <a href="https://github.com/ChongyangWang666/Moments/releases/tag/v0.4.5">v0.4.5 发布说明</a>
    &nbsp; · &nbsp; <a href="试用说明.txt">使用指南</a>
    &nbsp; · &nbsp; <a href="https://github.com/ChongyangWang666/Moments/issues">反馈问题</a>
  </p>
</div>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/library-dark.png">
  <img src="docs/images/library.png" alt="按月份浏览照片，左侧可切换收藏、重复副本、缺失文件和归档中心" width="100%">
</picture>

## 解决什么问题

**原片留在原处，只在本机建立索引，完全离线可用。**

| 常见痛点 | 我的图库怎么解决 |
| --- | --- |
| **导入电脑后时间线乱序** | 读取照片和视频内嵌拍摄时间（保留时区偏移）并按年、月、日排序；缺少拍摄信息的单独归入「日期待确认」，支持批量校时且不改原片。 |
| **记得在哪儿拍的，忘了是哪一天** | 搜索“西湖区”或“浦东新区”，从带 GPS 的照片和视频中找回那次旅行。地点在本机离线解析，详情页保留原始坐标。 |
| **多处备份产生大量重复** | 按完整内容（SHA-256）识别重复副本，图库折叠展示并保留每一份路径；同名但内容不同的文件会全部保留，不误判去重。 |
| **iPhone 照片传到 Windows 麻烦** | 内置免管理员的局域网扫码上传（可对接 iPhone「快捷指令」）和临时 SMB 共享两种方式，传完自动清理并核对去重。 |
| **Windows 版 iCloud 照片想先看清再分批下** | 只读占位属性盘点同步目录（或手动下载批次），不登录 Apple 账户、不偷偷拉取正文，可按月份和容量分批下载复查。 |
| **实况照片（Live Photo）散落缺件** | 按内嵌标识自动配对静图与 `.MOV` 短片，按住空格即可播放；按目录分别标出缺件，并将「组件齐全」与「当前能否播放」分开显示。 |

此外，分散在多块硬盘的照片可统一建立索引，拔盘后仍保留缩略图并区分「来源离线」与「缺失文件」（换盘符可重新定位）；向另一块盘归档备份时，支持按目标盘核验状态、增量补齐、SHA-256 校验（绝不覆盖已有文件）及中断续做。

> **当前暂不包含**：联网地图、人脸识别、画面/OCR 检索、相似照片清理和自动云同步。

## 0.4.5 新增离线区县搜索

便携包已内置 OpenStreetMap 区划数据，解压后即可使用，无需下载地图。打开有拍摄坐标的照片，在「详情 → 拍摄地点」可看到 **浙江省 · 杭州市 · 西湖区**。直辖市按实际层级显示，例如 **上海市 · 浦东新区**。

公开版和本地版共用解析代码与地名数据，[5,948 组输入的结果逐项一致](docs/0.4.5/验收.md)。升级后可直接搜索原图库中已有坐标的项目，无需重新导入。

## 3 步上手

1. [下载 Moments-0.4.5-win-x64.zip](https://github.com/ChongyangWang666/Moments/releases/download/v0.4.5/Moments-0.4.5-win-x64.zip)，完整解压到可写目录，双击 `Moments.exe`（无需安装 Python）。当前版本未做代码签名，SHA-256 校验值见[发布页](https://github.com/ChongyangWang666/Moments/releases/tag/v0.4.5)。
2. 选择 **导入 → 本地照片与视频**，先选一个小文件夹试用；可直接搜索文件名、标签、日期或地点（如 `2024-10`、`杭州`）。
3. 双击浏览照片与实况；需要备份到另一块硬盘时，进入 **归档中心** 选择目标目录，先看预览再确认复制。

<details>
<summary><strong>从旧版升级</strong></summary>

退出旧版，先备份旧程序旁的 `data` 文件夹。将新版解压到新目录，把旧 `data` 整个复制到新版 `Moments.exe` 旁再启动（原片需单独保管）。盘符变化后可在「管理来源」中重新定位。

</details>

## 界面与常用操作

### 查看器

六套主题各有对应的深色查看器。顶部显示文件名，底部缩略图可直接跳转，右侧按拍摄日期汇总信息与存储位置。

![深色查看器展示上海旅行示例照片、时间、地点、文件信息与存储位置](docs/0.4.4/验收/01-晴空浅蓝-照片.png)

<kbd>←</kbd> <kbd>→</kbd> 翻页　·　<kbd>Ctrl</kbd> + 滚轮缩放　·　按住 <kbd>Space</kbd> 播实况　·　<kbd>F</kbd> 收藏　·　<kbd>F11</kbd> 全屏　·　<kbd>Esc</kbd> 返回

[查看六套主题的照片与离线视频截图](docs/0.4.4/验收/README.md) · 截图使用示例图库，地点显示精度取决于所用的离线数据。

### 手机传图

在同一可信局域网内打开 **导入 → 手机传图**，按需选择方式：

<p align="center"><img src="docs/images/transfer.png" alt="手机传图提供扫码上传和临时 SMB 共享两种方式" width="760"></p>

- **扫码上传**：局域网 HTTP 接收（支持配对码），结束、关闭窗口或闲置 15 分钟后链接失效；少量原片或实况可先导出到「文件」再上传。
- **临时 SMB 共享**：适合大批量传输和完整保留实况静图与短片，开启需 Windows 管理员确认，传完请点击「关闭并清理共享」。

### 归档与 iCloud 盘点

- **归档中心**：按目标硬盘展示「已校验 / 部分保存 / 未归档 / 待复核」，支持增量补齐、查看批次记录和重试失败项；复制前统一预览，默认保留原文件名并按年月存放。
- **iCloud 照片**：打开 **导入 → iCloud 照片**，支持接入 Windows 版 iCloud 同步目录或手动下载文件夹，与本地已有副本对照并按月汇总。

## 数据安全与隐私

- **图库记录**：保存在程序旁的 `data/`（含路径、缩略图、设置和归档记录），请勿发给他人；备份 `data/` 不会备份原片。
- **删除边界**：「删除来源」仅移除图库索引，保留磁盘原文件；「移入回收站」会操作磁盘文件，确认前请核对路径，外接盘离线时请先重新连接。
- **离线运行**：无需登录 Apple 账户，默认不开启局域网接收或共享。iCloud 自动下载依赖已配置的 Windows 版 iCloud 客户端。
- **地点匹配**：坐标仅在本机处理。未命中区划时用 GeoNames 查找附近地名。边界重叠、区划调整或拍摄设备的定位误差都可能影响结果。

## 从源码运行

在 Windows x64 上准备标准 CPython 3.12、Git 和 uv，打开 PowerShell。

~~~powershell
git clone https://github.com/ChongyangWang666/Moments.git
cd Moments
uv venv --python 3.12 .win
uv pip install --python .win\Scripts\python.exe -r requirements.txt
.\.win\Scripts\python.exe main.py
~~~

<details>
<summary><strong>测试与构建便携版</strong></summary>

~~~powershell
.\.win\Scripts\python.exe -m unittest discover -v
.\.win\Scripts\python.exe main.py --self-test
.\build.ps1 -PublicRelease
~~~

- 公开构建在 `build/public/` 下生成独立程序目录和 ZIP，排除个人图库及依赖安装来源记录。
- 本地使用 `.\build.ps1`。先退出旧程序，构建会原地更新 `release/Moments/` 并保留 `data/`。两种构建都使用仓库中同一份只读区划库，无需联网下载数据。
- 需要 CPython 的 `pythonw.exe`、`DLLs`、`Lib` 以及系统 .NET Framework 的 `csc.exe`。源码运行使用项目根目录的 `data/`，测试使用临时图库。

**仅供区划数据维护者**　普通构建直接使用随附的只读库。需要重新生成时，在独立环境中安装 [构建工具](packaging/requirements-admin.txt)，使用空目录缓存指定日期的 OSM 快照。以下操作需要联网和 curl，输出到临时目录，不覆盖发行库。

~~~powershell
uv venv --python 3.12 .trial/admin-env
uv pip install --python .trial/admin-env/Scripts/python.exe -r packaging/requirements-admin.txt
.trial/admin-env/Scripts/python.exe packaging/build_admin.py .trial/osm-045 --download --output .trial/osm-045/rebuilt.db
~~~

复用完整缓存时省略 `--download`。替换区划库前须检查边界闭合、层级与代表点，核对快照例外并同步更新 `OSM_NOTICE.txt` 中的摘要。

</details>

[版本记录](CHANGELOG.md) · [性能与实现说明](docs/development.md) · [产品需求](docs/PRD.md) · [开发约定](AGENTS.md)

## 反馈与致谢

欢迎[提交问题](https://github.com/ChongyangWang666/Moments/issues/new)。请附上系统和软件版本、复现步骤、预期与实际结果。分享截图前请遮挡路径、坐标、配对码和私人照片。

界面使用 PySide6，图像与视频处理使用 Pillow、pillow-heif 和 PyAV，二维码由 Segno 生成。详见[依赖清单](requirements.txt)。

离线城市数据来自 [GeoNames](https://www.geonames.org/) 的 cities15000 子集，采用 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)，详见[数据说明](moments/data/GEONAMES_NOTICE.txt)。

区划数据 © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright)，衍生数据库按 [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/) 提供。[下载可机读的区划库](moments/data/china_admin.db) · [来源和处理说明](moments/data/OSM_NOTICE.txt)。区划数据仅用于照片地点整理。
