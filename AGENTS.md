# Repository Guidelines

本项目为基于 Python 的脚本型仓库，主要代码位于 `agiseek-dev-main/`，包含抓取（Playwright/Requests）、内容处理与飞书集成等模块。请遵循以下贡献指南以保持一致性与可维护性。

## 项目结构与模块组织
- 源码与脚本：`agiseek-dev-main/*.py`（如 `improved_twitter_scrape.py`、`feishu_integration.py`）
- 测试与演示：`agiseek-dev-main/test_*.py`（可直接运行的脚本）
- 依赖清单：`agiseek-dev-main/requirements.txt`
- 数据产物：`agiseek-dev-main/twitter_data_*.jsonl`
- 日志：`agiseek-dev-main/logs/`

## 构建、测试与开发命令
- 创建虚拟环境：`python3 -m venv .venv && source .venv/bin/activate`
- 安装依赖：`pip install -r agiseek-dev-main/requirements.txt`
- 安装浏览器内核（仅首次）：`python -m playwright install`
- 运行脚本：`python agiseek-dev-main/write_real_tweets_to_feishu.py`
- 运行测试/演示脚本：`python agiseek-dev-main/test_twitter_scrape.py`

## 代码风格与命名规范
- 缩进 4 空格，UTF-8 编码，遵循 PEP 8。
- 文件/函数/变量使用 `snake_case`；类名使用 `PascalCase`。
- 模块划分：抓取、处理、输出逻辑分层，避免脚本内巨型函数。
- I/O 约定：推文数据落盘遵循 `twitter_data_YYYY.jsonl` 命名。

## 测试指南
- 测试以可执行脚本形式存在（`test_*.py`），应可独立运行并输出可读结果。
- 需要浏览器的用例请提示人工登录步骤并设置合理超时与随机等待。
- 覆盖点优先：数据解析、生成 JSONL、飞书格式化与接口调用的失败回退。

## 提交与 Pull Request
- 提交信息建议遵循 Conventional Commits：`feat:`、`fix:`、`docs:`、`refactor:`、`test:` 等，并在主题行简要描述变更。
- PR 需包含：变更摘要、动机/背景、测试步骤（含命令与期望结果）、影响范围与回滚方案；涉及数据格式更改请附样例片段。

## 安全与配置
- 不要在代码中硬编码凭据；使用 `.env`（或参考 `agiseek-dev-main/env.txt`）并通过 `python-dotenv` 加载。
- 提交前检查敏感信息与大体量数据文件；必要时将产物移至 `logs/` 或忽略。
- 外部请求添加超时与重试，避免对目标站点造成压力。

