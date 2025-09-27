# 8_x - AgiSeek Twitter数据抓取与分析系统

## 项目愿景

AgiSeek是一个专注于Twitter/X平台数据抓取、内容分析和智能推送的系统。旨在实时监控特定领域的关键人物动态，通过AI技术对内容进行筛选、摘要和分类，并通过飞书多维表格将重要信息结构化存储和展示。

## 架构总览

### 系统架构图

```mermaid
graph TD
    A["(根) 8_x项目"] --> B["agiseek-dev-main"];
    
    B --> C["数据抓取模块"];
    B --> D["内容处理模块"];
    B --> E["飞书集成模块"];
    B --> F["数据存储模块"];
    
    C --> C1["improved_twitter_scrape.py<br/>改进版Twitter爬取"];
    C --> C2["test_twitter_scrape.py<br/>Twitter爬取测试"];
    
    D --> D1["contentsummary.py<br/>AI内容摘要"];
    D --> D2["contentfilter.py<br/>内容过滤筛选"];
    
    E --> E1["feishu_integration.py<br/>飞书多维表格集成"];
    E --> E2["write_real_tweets_to_feishu.py<br/>数据写入飞书"];
    
    F --> F1["JSONL文件<br/>推文数据存储"];
    F --> F2["MySQL数据库<br/>用户和内容数据"];

    click C1 "./agiseek-dev-main/improved_twitter_scrape.py/CLAUDE.md" "查看改进版Twitter爬取模块"
    click D1 "./agiseek-dev-main/contentsummary.py/CLAUDE.md" "查看AI内容摘要模块"
    click E1 "./agiseek-dev-main/feishu_integration.py/CLAUDE.md" "查看飞书集成模块"
```

### 技术栈
- **编程语言**: Python 3.x
- **Web自动化**: Playwright
- **数据库**: MySQL, 飞书多维表格
- **AI服务**: OpenAI API, GLM-4
- **HTTP客户端**: httpx, requests
- **任务调度**: APScheduler
- **日志管理**: logging.handlers
- **频率限制**: ratelimit

## 模块索引

| 模块 | 路径 | 主要功能 | 技术特点 |
|------|------|----------|----------|
| Twitter抓取 | improved_twitter_scrape.py | 改进版Twitter内容抓取 | Playwright自动化、JSONL存储、反检测 |
| 内容摘要 | contentsummary.py | AI驱动的内容摘要生成 | OpenAI API、线程池、智能过滤 |
| 飞书集成 | feishu_integration.py | 飞书多维表格数据集成 | 多维表格API、Token管理、数据格式化 |
| 数据处理 | write_real_tweets_to_feishu.py | 推文数据处理和写入 | GLM-4摘要生成、批量处理、错误恢复 |
| 内容过滤 | contentfilter.py | 内容质量筛选和分类 | 机器学习评分、内容分析 |
| 流水线 | pipeline.py | 一键式数据处理流水线 | 参数化配置、多模块协调 |

## 运行与开发

### 环境配置
1. **数据库配置**: 修改 `agiseek-dev-main/env.txt` 文件设置MySQL连接参数
2. **飞书配置**: 在 `feishu_integration.py` 中配置飞书应用凭证
3. **AI服务配置**: 设置OpenAI和GLM-4的API密钥

### 依赖安装
```bash
pip install -r agiseek-dev-main/requirements.txt
python -m playwright install
```

### 启动方式
1. **独立模块运行**:
   ```bash
   python agiseek-dev-main/improved_twitter_scrape.py
   python agiseek-dev-main/contentsummary.py
   python agiseek-dev-main/write_real_tweets_to_feishu.py
   ```

2. **流水线运行**:
   ```bash
   python agiseek-dev-main/pipeline.py --accounts "elonmusk,sundarpichai" --max-tweets 10
   ```

### 监控与日志
- 所有模块支持日志记录，日志存储在 `agiseek-dev-main/logs/` 目录
- 支持日志按日期滚动，保留30天历史
- 推文数据以JSONL格式存储，文件名格式 `twitter_data_*.jsonl`

## 测试策略

### 模块测试
- **抓取模块**: 测试Twitter页面加载和数据提取
- **处理模块**: 测试AI API响应和内容分析
- **集成模块**: 测试飞书API连接和数据写入

### 集成测试
- 端到端数据流测试：Twitter → 抓取 → 处理 → 飞书
- 错误恢复机制验证
- 性能和稳定性测试

## 编码规范

### Python代码风格
- 遵循PEP 8规范
- 使用类型注解
- 函数和类有完整的文档字符串
- 异常处理覆盖所有可能的错误场景

### 安全考虑
- 敏感信息通过环境变量管理
- API密钥和凭证不提交到代码库
- 数据库连接使用加密连接
- 频率限制防止API滥用

### 性能优化
- 使用连接池管理数据库连接
- 实现缓存机制减少重复请求
- 多线程/多进程提高并发处理能力
- 异步操作优化I/O密集型任务

## AI使用指引

### 内容摘要
- 使用OpenAI GPT模型和GLM-4进行内容摘要
- 智能识别关键信息和重要观点
- 支持多语言内容处理

### 数据存储
- 使用飞书多维表格作为主要数据存储
- JSONL文件作为原始数据备份
- 支持数据版本控制和历史追踪

## 变更记录 (Changelog)

### 2025-09-21 22:30:39
- 初始化项目架构文档
- 完成核心功能模块分析
- 建立完整的系统运行流程说明
- 制定编码规范和最佳实践