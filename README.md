<div align="center">
  <img src="docs/images/moments.png" width="80" alt="">
  <h1>我的图库 · Moments</h1>
  <p>在 Windows 上整理散落在手机、电脑和移动硬盘里的照片、实况与视频。</p>
  <p>
    <a href="https://github.com/ChongyangWang666/Moments/releases/download/v0.4.4/Moments-0.4.4-win-x64.zip"><strong>下载 Windows x64 便携版</strong></a>
    &nbsp; · &nbsp; <a href="https://github.com/ChongyangWang666/Moments/releases/tag/v0.4.4">v0.4.4 发布说明</a>
    &nbsp; · &nbsp; <a href="试用说明.txt">使用指南</a>
    &nbsp; · &nbsp; <a href="https://github.com/ChongyangWang666/Moments/issues">反馈问题</a>
  </p>
</div>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/library-dark.png">
  <img src="docs/images/library.png" alt="按月份浏览照片，左侧可切换收藏、重复副本、缺失文件和归档中心" width="100%">
</picture>

把几个照片文件夹拖进窗口，就能在同一条时间线上浏览。**原片留在原来的位置**，图库只在本机建立索引。拔下移动硬盘后仍能查看已缓存的缩略图，重新接入后按 <kbd>F5</kbd> 刷新。

## 第一次使用

1. [下载便携包](https://github.com/ChongyangWang666/Moments/releases/download/v0.4.4/Moments-0.4.4-win-x64.zip)，完整解压到可写目录，双击 `Moments.exe`。无需安装 Python。当前版本未做代码签名，文件校验值见[发布页](https://github.com/ChongyangWang666/Moments/releases/tag/v0.4.4)。
2. 选择 **导入 → 本地照片与视频**，先选一个小文件夹试用。搜索文件名、标签、日期或地点，例如 `2024-10` 或 `杭州`。
3. 双击打开照片。想把原片备份到另一块硬盘时，进入 **归档中心**，选择目标目录，先看预览，再确认复制。

> **从旧版升级**　退出旧版，先备份旧程序旁的 `data` 文件夹。将新版解压到新目录，把旧 `data` 整个复制到新版 `Moments.exe` 旁，再启动。原片需单独保管。盘符变化后可在「管理来源」中重新定位。

## 看照片，也看清每一份原片

| 场景 | 可以做什么 |
| --- | --- |
| 找回一段回忆 | 按年、月、日浏览，结合地点、媒体类型和来源筛选。用相册、标签和收藏做长期整理。 |
| 看实况照片 | 将配对的静图与短片放在一起，按住空格播放。查看拍摄时间、原始坐标、播放状态和各份文件的位置。 |
| 整理多个硬盘 | 查看重复副本，区分暂时离线的来源和确实缺失的文件。修正拍摄时间只更新图库记录。 |
| 分批整理 iCloud | 盘点 Windows 版 iCloud 同步目录或手动下载的文件夹。按月份和容量分批下载、复查，本地盘点不会主动下载占位文件。 |
| 核对归档 | 按年月复制，核对 SHA-256，不覆盖已有文件。实况缺件时会提示，可查看批次记录、补齐缺件或重试失败项。 |

### 查看器

六套主题各有对应的深色查看器。顶部显示文件名，底部缩略图可直接跳转，右侧按拍摄日期汇总信息。

![深色查看器展示上海旅行示例照片、时间、地点、文件信息与存储位置](docs/0.4.4/验收/01-晴空浅蓝-照片.png)

<kbd>←</kbd> <kbd>→</kbd> 翻页　·　<kbd>Ctrl</kbd> + 滚轮缩放　·　<kbd>F</kbd> 收藏　·　<kbd>F11</kbd> 全屏　·　<kbd>Esc</kbd> 返回

[查看六套主题的照片与离线视频截图](docs/0.4.4/验收/README.md) · 截图使用示例图库，地点显示精度取决于所用的离线数据。

### 从手机导入

在同一可信局域网内打开 **导入 → 手机传图**。少量照片可直接扫码上传。要保留 iPhone 实况的静图与短片，可将未修改的原片导出到「文件」后上传，或使用临时 SMB 共享。

<p align="center"><img src="docs/images/transfer.png" alt="手机传图提供扫码上传和临时 SMB 共享两种方式" width="760"></p>

扫码接收使用局域网 HTTP，可启用配对码。结束接收、关闭窗口或闲置 15 分钟后链接失效。SMB 方式需要 Windows 管理员确认，传完请点击「关闭并清理共享」。

## 数据与隐私

- **图库记录**保存在程序旁的 `data/`，包含路径、缩略图、设置和归档记录。不要把这个文件夹发给他人。备份图库记录不会备份原片。
- **删除来源**会移除对应的图库索引，保留磁盘原文件。**移入回收站**会操作磁盘文件，确认前请核对路径。外接盘离线时请先重新连接。
- **离线使用**无需登录 Apple 账户，默认不开启局域网接收或共享。iCloud 自动下载依赖已配置的 Windows 版 iCloud 客户端。
- **地点匹配**在本机完成。公开 ZIP 使用 GeoNames 近邻地名，可能只显示附近城市，原始坐标仍可查看。含 GeoToolCN 的本地构建还可识别部分区县。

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

- 公开构建在 `build/public/` 下生成独立程序目录和 ZIP，排除个人图库、依赖安装来源记录及 GeoToolCN 区划数据。
- 本地使用 `.\build.ps1`。先退出旧程序，构建会原地更新 `release/Moments/` 并保留 `data/`。本地包与公开包有区别。
- 需要 CPython 的 `pythonw.exe`、`DLLs`、`Lib` 以及系统 .NET Framework 的 `csc.exe`。源码运行使用项目根目录的 `data/`，测试使用临时图库。

</details>

[版本记录](CHANGELOG.md) · [性能与实现说明](docs/development.md) · [产品需求](docs/PRD.md) · [开发约定](AGENTS.md)

## 反馈与致谢

欢迎[提交问题](https://github.com/ChongyangWang666/Moments/issues/new)。请附上系统和软件版本、复现步骤、预期与实际结果。分享截图前请遮挡路径、坐标、配对码和私人照片。

界面使用 PySide6，图像与视频处理使用 Pillow、pillow-heif 和 PyAV，二维码由 Segno 生成。详见[依赖清单](requirements.txt)。

离线城市数据来自 [GeoNames](https://www.geonames.org/) 的 cities15000 子集，采用 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)，详见[数据说明](moments/data/GEONAMES_NOTICE.txt)。本地构建使用的 GeoToolCN 代码采用 MIT 许可，所附区划数据另有使用条件，公开包不包含该组件。
