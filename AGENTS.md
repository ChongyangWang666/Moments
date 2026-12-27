# 我的图库 · 开发约定

## 开发

- **先更新文档，再写代码**，只改相关段落：行为与验收见 [PRD](docs/PRD.md)，操作见 [试用说明](试用说明.txt)，构建见 [README](README.md)。
- 主题与字体统一走 `moments/style.py`，动态读取 `style.palette()` / `style.ACCENT` / `style.CANVAS`，勿静态导入颜色常量。
- 扫描、校验和解码放后台；快速翻页时，迟到结果不能覆盖当前照片。
- 播放先保静图或首帧，收到有效帧再切 `QVideoWidget`；切换、删除和关闭时释放播放器文件句柄。
- 逆地理编码保持纯离线，不改写原始 `gps` 字段，详情页保留原始坐标。

## 安全与边界

- 扫描和校时不改原片；归档只复制校验、不覆盖已有文件；实况按组处理，缺件不算完整。
- 删除前核对路径，只移入系统回收站，失败即停止；硬盘离线不判为缺失。查看器 `Delete` 弹窗为 `Enter` 确认、`Esc` 取消。
- 构建原地更新 `release/Moments/` 并保留 `data/`（运行中需先退出 `Moments.exe`）。
- 个人 `data/`（含 `settings.json`）、缩略图和归档记录不得提交或打包；`.gitignore` 仅放行静态文件 `moments/data/world_cities.sqlite3`。
- 新增依赖或静态数据时，同步更新 `requirements.txt` 与 `packaging/portable.py`（含许可/鸣谢文件）。

## 验证

使用临时图库和生成样本；涉及界面或播放时跑离屏自检。

```powershell
.\.win\Scripts\python.exe -m unittest discover -v
.\.win\Scripts\python.exe main.py --self-test
.\build.ps1
```

打包后确认 `release/Moments/data/` 完好、ZIP 不含 `Moments-{VERSION}/data/`，并验证 `release\Moments\Moments.exe --self-test` 退出码为 `0`。

## Git 提交

- 一次提交只处理一件事，提交前用 `git diff --cached` 核对范围。
- 提交信息分为 Header、Body、Footer 三部分，各部分之间用空行分隔：
  - **Header（必填）**：`type(scope): 中文摘要`（`scope` 可省略），动词开头，末尾不加句号，控制在 50 字符以内。常用类型：`feat`、`fix`、`perf`、`refactor`、`docs`、`test`、`chore`。
  - **Body（必填）**：用中文说明修改详情，每行建议不超过 72 字符，需覆盖以下内容：
    - 为什么需要修改（背景、缺陷、需求或性能问题）；
    - 如何解决以及主要改动与实现思路；
    - 是否存在副作用、兼容性影响或风险（无特殊风险时说明影响范围或未改变的边界）。
  - **Footer（选填）**：用于说明中断性更改（`BREAKING CHANGE: ...`）、关闭或关联的 issue（如 `Closes #123`）、相关文档或版本信息；无则省略，不虚构 issue 编号。

```text
perf(viewer): 预读相邻照片以减少翻页等待

原因：
连续翻页时在界面线程解码大图，容易出现明显卡顿。

改动：
将解码移至后台线程并按翻页方向预读相邻照片，缓存设上限。

影响与风险：
关闭查看器后释放缓存；上限不含当前显示图和解码临时内存。

文档: README.md
```
