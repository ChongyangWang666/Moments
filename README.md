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

当前版本为 0.2.0。构建结果位于 release/Moments-0.2.0。分发到另一台电脑需要保留整个目录。使用独立 CPython 运行库与 Windows 启动器，避免每次启动解压大型媒体组件。构建需要标准 CPython 3.12 的 pythonw.exe、DLLs、Lib 和系统 .NET Framework 的 csc.exe。程序不启动本地服务。

## 测试与数据

自动测试采用程序生成的 HEIC、JPEG、H.264 和 HEVC 样本，使用独立的临时数据库。自检使用 Qt 离屏模式，若工作目录已有 .trial 目录，会将测试界面截图写入其中。退出码为零表示测试成功。

数据库由 moments/library.py 管理，媒体解析由 moments/media.py 处理。moments/archive.py 的 prepare 阶段只读，execute 阶段按文件校验后才完成命名。失败时保留已核对的目标文件。实况配对依赖苹果照片 MakerNote 与 QuickTime 元数据，缺少标识时由用户判断。

图库沿用本机数据库。0.2.0 会补充所需字段并在启动时后台刷新。外部删除全部副本会进入“缺失文件”，离线磁盘单独标记。通过 moments/recycle.py 发起的删除需要逐个位置确认，使用系统回收站，失败不会改为永久删除。测试通过在隔离目录内改名模拟回收和恢复。

未启用持续监听，运行期间接入硬盘或从回收站恢复文件后按 F5。归档校验后自动关联整个目标文件夹。断电后可重新预览和核对，无法在文件字节中间续传。未接入 iCloud 在线图库。
