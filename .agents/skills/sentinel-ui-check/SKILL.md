---
name: sentinel-ui-check
description: 验证哨兵布局、弹窗、截图、筛选恢复、提醒或交互变动。
---

# 哨兵界面检查

查同一组件、样式和行为的全部调用方。用 web/tests/live.mjs 测正式页面，local.mjs 测设置与本机偏好，plans-live.mjs 测计划，npm.cmd test 测独立演示。使用拦截和合成数据。
至少覆盖反馈时的尺寸、较窄和较宽窗口。验证超长任务名、空态、加载、失败、刷新和返回页面。弹窗测试用 elementFromPoint 确认顶层内容，验证 Esc 和焦点返回；轮询期间验证手填内容和勾选不会错位。
报告复现尺寸、操作步骤和可观察变化。公开 PR 只提供脱敏结果，不提交运行截图。
