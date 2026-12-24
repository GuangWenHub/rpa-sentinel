---
name: sentinel-github
description: 处理哨兵 Issue、短分支、PR 检查、自动合并和合并后核对。
---

# 哨兵 PR 交付

读取 AGENTS.md 的 Git 与发布规则，核对仓库、上游身份、变更授权和目标 Issue。推前运行 python -B -I -S scripts/check_source.py --self-test --since origin/main，检查每次提交的文件和敏感信息。
普通 PR 直接面向 main。完整交付写 Closes #编号；有依赖的中间 PR 用 Refs。禁止把自动关闭当成部署成功。核对两个 Sentinel 检查都来自本仓库的 sentinel.yml、pull_request 事件和最新 head，结论为 success。缺少检查、失败或冲突时先排查。检查工作流变化须独立审查。
按最新 head 使用正常 PR 合并，不用管理员绕过。合并后复核主线文件、关联 Issue、临时分支和工作树，禁止删除仍被引用或有本地改动的分支。需要统计时运行 python scripts/delivery.py metrics。
