<div align="center">

# RPA Sentinel · RPA 异常哨兵

在 Windows 上巡检影刀公有云，追踪每一次异常、重试和恢复。

[**打开交互预览 ↗**](https://guangwenhub.github.io/rpa-sentinel/) · [快速开始](#快速开始) · [操作手册](./GUIDE.md) · [反馈问题](https://github.com/GuangWenHub/rpa-sentinel/issues)

![Windows](https://img.shields.io/badge/Windows-10%20%2F%2011-0078D4?logo=windows)
![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)
![React](https://img.shields.io/badge/React-19-20232a?logo=react)
![TypeScript](https://img.shields.io/badge/TypeScript-5-3178C6?logo=typescript&logoColor=white)

</div>

## 先试一遍

打开 [在线演示](https://guangwenhub.github.io/rpa-sentinel/)，在**运行看板**点一个异常密集的半小时区间，查看任务名单。在**异常管理**标记已解决，观察原记录变灰。再到**执行记录**选择「定时」，试试指定时间和空闲后重试。

演示使用合成数据，无需登录。演示页不连接本机服务和业务系统。请勿在演示中填写真实凭据。

| 你想做什么 | 从哪里开始 |
| --- | --- |
| 找出最近七天出错最集中的时段 | 运行看板 · 半小时热力图、任务明细、重试进度 |
| 处理一批异常并保留原始证据 | 异常管理 · [逐次异常时间线](./GUIDE.md#异常历程)、本页多选、批量标记、AI 分析、同步、回收站与恢复 |
| 选择何时重试异常 | 异常管理和执行记录 · 单条或批量选择立即、定时、空闲后重试，在[定时管理](./GUIDE.md#定时管理)查看与撤销预约。执行记录还可停止任务，或立即、定时、空闲后再次执行原应用 |
| 查看后台进程的资源峰值 | [系统监控](./GUIDE.md#系统监控) · 近 1 小时至 7 天的内存和 CPU 趋势、平均值、采样峰值及时间 |
| 发现下班时仍未上线的机器人 | 机器人状态 · 逐台订阅、Windows 提醒、可选飞书本人加急 |
| 比较恢复前后的成功率 | 运行统计 · 原始执行与最终结果两种口径、失败排行、月历 |
| 评估等待和执行超时上限 | 计划超时建议 · 核对样本、计算公式、AI 复核、手填、预览写入及按批次撤回 |

## 快速开始

正式版在本机运行。建议使用 Windows 10/11、Python 3.13、Node.js 24、Git 和 Chrome 或 Edge。Node.js 仅用于构建和前端测试。以下命令在 PowerShell 执行。

```powershell
git clone https://github.com/GuangWenHub/rpa-sentinel.git
Set-Location rpa-sentinel
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Set-Location web
npm.cmd ci --ignore-scripts
npm.cmd run build
Set-Location ..
```

**首次配置**

1. 复制 [`.env.example`](./.env.example) 为 `.env`，已有文件请保留。影刀公有云地址为 `https://api.yingdao.com`。填入 `YINGDAO_ACCESS_KEY_ID` 和 `YINGDAO_ACCESS_KEY_SECRET`，也可在启动后的「巡检设置 → 影刀连接」成对更新。如果首次启动时没有 `.env`，初始化脚本会尝试复制同名 Windows 用户环境变量，原变量保持不变。
2. 双击根目录的 **`启动新版巡检控制台.vbs`**。系统托盘启动单个本机服务并打开默认浏览器。需要再次打开时双击托盘图标或启动器。不要把带临时授权的地址转发给他人。
3. 核对「巡检设置 → 巡检计划」。默认时段为 **08:00–17:30，每 10 分钟一次**。默认按飞书排班，每天核对一次。没有配置飞书时，可关闭排班，按每天执行。保存后核对下次巡检时间。
4. 核对 AI 后端和自动重试设置。非循环的需关注异常可将摘要和截图交给所选模型。只使用获准处理这些资料的服务。**AI 自动重试默认关闭**，开启前请检查名单和重试条件。

> [!IMPORTANT]
> 正式版的停止、重试、再次执行、预约及计划写入会影响线上任务。检查对象和时间后再确认。关闭网页保留托盘运行。暂停巡检只暂停周期扫描，已确认的预约和已启用的机器人监测独立运行。

### 可选连接

| 组件 | 用途 | 配置 |
| --- | --- | --- |
| 飞书 CLI | 本人资料、排班、下班未上线加急 | [飞书与机器人](./GUIDE.md#飞书与机器人) |
| 本地 Codex CLI 或 OpenAI 兼容 API | 分析错误与截图，复核超时建议 | [AI 分析](./GUIDE.md#ai-分析) |
| [哨兵计划查看](./browser/yingdao-plan-read/) | 访问控制台计划及核对跨执行 ID 重试 | [计划超时建议](./GUIDE.md#计划超时建议) |

正式版顶部显示配套插件连接状态和巡检实际读取来源。点击提示可查看在线版本、巡检读取授权和上次成功读取时间，也可以重新检测。

在「巡检设置 → 影刀连接」选择插件实时连接、仅使用 API Key 或插件优先并用 Key 备用。检测按钮向已配对的插件查询当前运行版本。插件需要升级至 1.6.1 并重新加载，巡检读取还要单独开启「允许读取巡检历史」。仅使用 Key 时无法在线核对或写回计划。机器人查询、任务控制和重试仍需 Key。

正式版所有操作都在同一个 Web 控制台完成。「巡检设置 → 本地缓存」可预览并清除页面、飞书资料和统计缓存。界面偏好、提醒、机器人开关、计划草稿和执行证据独立保存在本机。详见[本机存储](./GUIDE.md#本机存储与维护)。

## 工作原理

```mermaid
flowchart LR
  Tray[Windows 托盘] --> Scan[Python 巡检与预约]
  Web[本机 Web 控制台] <-->|同源回环| Host[本机服务]
  Host --> Scan
  Scan <-->|按执行 ID 核对| API[影刀公有云]
  Scan --> Store[(本机记录与 SQLite)]
  Host <--> Store
  Host <-->|配套插件| Console[影刀控制台]
  Scan <-->|启用后只读| Console
  Scan -.按配置.-> AI[AI 后端]
```

| 路径 | 职责 |
| --- | --- |
| [`web/src/live.tsx`](./web/src/live.tsx) · [`web/src/main.tsx`](./web/src/main.tsx) | 正式版与纯演示的独立入口。共用视觉组件，分开构建 |
| [`app/`](./app/) | Windows 托盘、单实例、启动与重启、回环服务 |
| [`src/rpa_monitor/`](./src/rpa_monitor/) | 影刀客户端、巡检规则、恢复核对、统计、AI 和定时队列 |
| [`config/`](./config/) · [`tests/`](./tests/) · [`web/tests/`](./web/tests/) | 输出结构、Python 回归、浏览器交互测试 |
| `data/` | 本机异常账本、历史、截图、SQLite 索引、预约和计划草稿。禁止提交 |

首次查询从既有记录建立 SQLite 索引，保留原始执行和首次失败。点击「已解决」只改变本机处置状态。自动恢复需要原执行或已核实的重试链成功，同名任务成功不能替代关联证据。详见[统计口径](./GUIDE.md#运行统计口径)与[同步逻辑](./GUIDE.md#重试成功状态同步)。

## 升级和排障

- **整体移动目录**　先从托盘退出，保留隐藏文件、数据和插件配对文件。移动后按[迁移检查清单](./GUIDE.md#迁移安装目录)核对快捷方式、Python 环境、浏览器插件和历史图片。

- **从桌面版升级**　保留原目录中的 `.env`、`data/` 和插件配对信息。先完成当前操作并保存设置。更新代码后按上面的步骤安装依赖、重建 Web，先退出旧版托盘，再双击新版启动器。无需清空历史。
- **机器人状态待核实**　机器人清单需要影刀公有云凭据。当前版本按[官方鉴权说明](https://www.yingdao.com/yddoc/rpa/zh-CN/710499792859115520)用 HTTPS GET 申请令牌。遇到鉴权 400 时先核对后台版本和「巡检设置 → 影刀连接」，再点击「刷新机器人」。请勿分享带查询参数的鉴权地址。日常监测遇到鉴权 400 后等待 5 分钟再查，更新凭据、手动刷新和待核实的下班检查不受此限制。读取失败不会触发掉线提醒。
- **刷新后要求重新连接**　从托盘重新打开。首次连接的短码仅可用一次，60 秒后失效。关闭并重启服务会使原页面授权失效。
- **打不开正式页面**　检查 `web/dist/live/index.html`，缺失时重新构建。直接双击 `web/dist/index.html` 只会打开演示。可从仓库根目录执行 `.\.venv\Scripts\python.exe app\web_console.py` 查看启动错误。
- **刷新时仍显示上一次结果**　顶部蓝色进度条表示正在读取。失败时继续展示旧结果并提示原因。切换账号前应使用不同的本机数据目录。

## 开发与验证

正式版使用独立主检出。维护和 AI 研究使用隔离的工作树。详见[模块与协作边界](./docs/architecture.md)和[AI 专项设计（待开发）](./docs/ai/README.md)。附加工作树只能运行隔离测试，禁止启动生产托盘。

在仓库根目录执行。浏览器测试使用本机标准安装路径下的 Chrome 或 Edge，外部操作使用模拟响应。

```powershell
.\.venv\Scripts\python.exe -B -I -S tests\run_isolated.py --check
.\.venv\Scripts\python.exe -B -I -S tests\run_isolated.py
Set-Location web
npm.cmd run build
npm.cmd test
node tests/live.mjs
node tests/local.mjs
node tests/plans-live.mjs

```

Python 测试只在隔离副本运行。启动器仅复制源码和必要的模拟文件，排除正式数据与本机凭据。请勿在正式工作目录直接运行测试发现。

发布预览时，`gh-pages` 分支只放构建后的 `web/dist/index.html`。不要上传整个 `dist/`、正式页面、配对文件或测试截图。

## 贡献与反馈

每项改动先建或复用 [Issue](https://github.com/GuangWenHub/rpa-sentinel/issues/new/choose)，写清验收条件和影响范围。短分支默认面向 `main`。PR 中给出复现、回归与恢复证据。GitHub 用 [Windows 工作流](./.github/workflows/sentinel.yml) 执行隔离测试、源码检查、依赖审计与两套 Web 构建、浏览器验收。两项检查通过后再合并。详见 [项目技能与交付约定](./AGENTS.md#开发与验收分工)。

| 在仓库根目录运行 | 用途 |
| --- | --- |
| `python -B -I -S scripts/check_source.py --self-test --since origin/main` | 推送前查索引及所有新提交。先同步主线，另行审查业务内容 |
| `python scripts/delivery.py inspect` | 查看源码提交、文件树、版本和本地差异数 |
| `python scripts/delivery.py rehearse HEAD` | 从指定提交还原到临时空目录，逐文件核对 Git 对象，结束后清理。也可指定已核实的旧提交 |
| `python scripts/delivery.py metrics` | 通过已授权的 GitHub CLI 只读汇总本仓库已合并 PR、直接进入主线数、合并耗时中位数、开放 PR 和 Issue |

版本采用 `v主版本.次版本.补丁`，依次用于不兼容变更、兼容新功能和修复。正式 Web 的系统监控显示构建时的 Git 提交和本地差异提示，另行核对后台是否已重启。无 Git 元数据时提示未核实。合并不会自动打标签或发布。

需要恢复时，先核对上个稳定提交并运行恢复演练，再用 `git worktree add --detach <独立空目录> <已验证的提交>` 还原，按上文在新目录构建和隔离验收。确认数据格式兼容并保留本机配置、账本、预约和配对信息后，按当次授权切换程序。不要启动第二个巡检进程。

先阅读 [开发约定](./AGENTS.md)。报告故障时请附复现步骤、预期行为、实际结果和脱敏诊断编号。涉及授权、数据或重试的修改请附失败场景测试。不要在 Issue、提交或截图中公开业务原文、凭据和个人资料。

仓库目前未附开源许可证。
