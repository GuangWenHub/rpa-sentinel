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
| 处理一次失败并保留原始证据 | 异常管理 · 摘要、截图、AI 分析、同步、已解决、回收站 |
| 让异常等原机器人空闲再重试 | 执行记录 · 立即操作、定时管理、撤销待执行的预约 |
| 发现下班时仍未上线的机器人 | 机器人状态 · 逐台订阅、Windows 提醒、可选飞书本人加急 |
| 比较恢复前后的成功率 | 运行统计 · 原始执行与最终结果两种口径、失败排行、月历 |
| 评估等待和执行超时上限 | 计划超时建议 · 查看草稿、打开本机工具核对样本、预览及撤回 |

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

仅提供影刀 OpenAPI 配置即可巡检。计划超时的完整历史与写回需要配套插件和相应控制台权限。Web 页显示已保存的草稿，点击「打开计划工具」进入按需启动的本机界面。

## 工作原理

```mermaid
flowchart LR
  Tray[Windows 托盘] --> Scan[Python 巡检与预约]
  Web[本机 Web 控制台] <-->|同源回环| Host[本机服务]
  Host --> Scan
  Scan <-->|按执行 ID 核对| API[影刀公有云]
  Scan --> Store[(本机记录与 SQLite)]
  Host <--> Store
  Host --> Tools[本机计划工具]
  Tools <-->|配套插件| Console[影刀控制台]
  Scan -.按配置.-> AI[AI 后端]
```

| 路径 | 职责 |
| --- | --- |
| [`web/src/live.tsx`](./web/src/live.tsx) · [`web/src/main.tsx`](./web/src/main.tsx) | 正式版与纯演示的独立入口。共用视觉组件，分开构建 |
| [`app/`](./app/) | 托盘、启动与重启、回环服务、PySide6 高级工具 |
| [`src/rpa_monitor/`](./src/rpa_monitor/) | 影刀客户端、巡检规则、恢复核对、统计、AI 和定时队列 |
| [`config/`](./config/) · [`tests/`](./tests/) · [`web/tests/`](./web/tests/) | 输出结构、Python 回归、浏览器交互测试 |
| `data/` | 本机异常账本、历史、截图、SQLite 索引、预约和计划草稿。禁止提交 |

首次查询从既有记录建立 SQLite 索引，保留原始执行和首次失败。点击「已解决」只改变本机处置状态。自动恢复需要原执行或已核实的重试链成功，同名任务成功不能替代关联证据。详见[统计口径](./GUIDE.md#运行统计口径)与[同步逻辑](./GUIDE.md#重试成功状态同步)。

## 升级和排障

- **从桌面版升级**　保留原目录中的 `.env`、`data/` 和插件配对信息。先完成当前操作并保存设置。更新代码后按上面的步骤安装依赖、重建 Web，在原托盘点「重启程序」。无需迁移或清空历史。
- **刷新后要求重新连接**　从托盘重新打开。首次连接的短码仅可用一次，60 秒后失效。关闭并重启服务会使原页面授权失效。
- **打不开正式页面**　检查 `web/dist/live/index.html`，缺失时重新构建。直接双击 `web/dist/index.html` 只会打开演示。可从仓库根目录执行 `.\.venv\Scripts\python.exe app\qt_console.py --web` 查看启动错误。
- **临时回退**　先从托盘退出，再运行 `.\.venv\Scripts\pythonw.exe app\qt_console.py --desktop`。回退期间 Web 定时队列不运行，提前核对待执行预约。恢复正式版时退出旧实例并双击启动器。

## 开发与验证

在仓库根目录执行。浏览器测试使用本机标准安装路径下的 Chrome 或 Edge，外部操作使用模拟响应。

```powershell
$env:PYTHONPATH = (Resolve-Path .\src).Path
$env:QT_QPA_PLATFORM = 'offscreen'
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
Remove-Item Env:QT_QPA_PLATFORM
Set-Location web
npm.cmd run build
npm.cmd test
node tests/live.mjs
node tests/local.mjs
```

发布预览时，`gh-pages` 分支只放构建后的 `web/dist/index.html`。不要上传整个 `dist/`、正式页面、配对文件或测试截图。

## 贡献与反馈

先阅读 [开发约定](./AGENTS.md)。报告故障时请附复现步骤、预期行为、实际结果和脱敏诊断编号。涉及授权、数据或重试的修改请附失败场景测试。不要在 Issue、提交或截图中公开业务原文、凭据和个人资料。

仓库目前未附开源许可证。
