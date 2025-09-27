# AgiSeek Twitter数据抓取与分析系统

## 项目愿景

AgiSeek是一个专注于Twitter/X平台数据抓取、内容分析和智能推送的系统。旨在实时监控特定领域的关键人物动态，通过AI技术对内容进行筛选、摘要和分类，并通过即时通讯工具将重要信息推送给用户。

## 架构总览

### 系统架构图

```mermaid
graph TD
    A["(根) AgiSeek系统"] --> B["数据抓取模块"];
    A --> C["内容处理模块"];
    A --> D["消息推送模块"];
    A --> E["数据存储模块"];
    
    B --> B1["crawlcontent.py<br/>Twitter内容抓取"];
    B --> B2["getxurl.py<br/>URL链接获取"];
    B --> B3["followpeople.py<br/>关注人员管理"];
    
    C --> C1["contentsummary.py<br/>AI内容摘要"];
    C --> C2["contentfilter.py<br/>内容过滤筛选"];
    
    D --> D1["sendmessage.py<br/>文本消息推送"];
    D --> D2["sendmessagelink.py<br/>链接消息推送"];
    
    E --> E1["MySQL数据库<br/>存储用户和内容数据"];
    E --> E2["JSONL文件<br/>存储推文数据"];

    click B1 "./crawlcontent.py/CLAUDE.md" "查看Twitter内容抓取模块"
    click B2 "./getxurl.py/CLAUDE.md" "查看URL链接获取模块"
    click B3 "./followpeople.py/CLAUDE.md" "查看关注人员管理模块"
    click C1 "./contentsummary.py/CLAUDE.md" "查看AI内容摘要模块"
    click C2 "./contentfilter.py/CLAUDE.md" "查看内容过滤筛选模块"
    click D1 "./sendmessage.py/CLAUDE.md" "查看文本消息推送模块"
    click D2 "./sendmessagelink.py/CLAUDE.md" "查看链接消息推送模块"
```

### 技术栈
- **编程语言**: Python 3.x
- **Web自动化**: Playwright
- **数据库**: MySQL
- **AI服务**: OpenAI API
- **消息推送**: 微信API (geweapi)
- **任务调度**: APScheduler
- **HTTP客户端**: httpx, requests
- **日志管理**: logging.handlers
- **频率限制**: ratelimit

## 模块索引

| 模块 | 路径 | 主要功能 | 技术特点 |
|------|------|----------|----------|
| Twitter抓取 | crawlcontent.py | Twitter内容实时抓取和存储 | Playwright自动化、多线程、频率限制 |
| URL获取 | getxurl.py | Twitter链接数据抓取 | 多进程、缓存机制、日志管理 |
| 人员管理 | followpeople.py | Twitter关注人员动态监控 | 自动化交互、OpenAI集成 |
| 内容摘要 | contentsummary.py | AI驱动的内容摘要生成 | OpenAI API、线程池、智能过滤 |
| 内容过滤 | contentfilter.py | 内容质量筛选和分类 | 机器学习评分、内容分析 |
| 文本推送 | sendmessage.py | 微信文本消息推送 | API集成、数据库查询、定时任务 |
| 链接推送 | sendmessagelink.py | 微信链接消息推送 | 富文本支持、错误处理 |

## 运行与开发

### 环境配置
1. **数据库配置**: 修改 `env.txt` 文件设置MySQL连接参数
2. **微信API配置**: 在推送模块中配置geweapi连接信息
3. **OpenAI配置**: 设置AI服务的API密钥

### 依赖安装
```bash
pip install -r requirements.txt
```

### 启动顺序
1. 数据库初始化
2. 启动抓取模块 (`crawlcontent.py`, `getxurl.py`)
3. 启动内容处理模块 (`contentsummary.py`, `contentfilter.py`)
4. 启动消息推送模块 (`sendmessage.py`, `sendmessagelink.py`)

### 监控与日志
- 所有模块支持日志记录，日志存储在 `./logs/` 目录
- 支持日志按日期滚动，保留30天历史
- 实时控制台输出和文件记录

## 测试策略

### 模块测试
- **抓取模块**: 测试Twitter页面加载和数据提取
- **处理模块**: 测试AI API响应和内容分析
- **推送模块**: 测试微信API连接和消息发送

### 集成测试
- 端到端数据流测试
- 错误恢复机制验证
- 性能和稳定性测试

### 监控指标
- 抓取成功率
- 处理延迟时间
- 推送成功率
- 系统资源使用率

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
- 使用OpenAI GPT模型进行内容摘要
- 智能识别关键信息和重要观点
- 支持多语言内容处理

### 内容过滤
- 基于AI的内容质量评分
- 识别spam和低价值内容
- 自动分类和标签化

### 智能推送
- 基于用户偏好定制推送内容
- 时间智能安排推送时机
- 推送内容个性化优化

## 部署说明

### 生产环境部署
- 使用进程管理工具（如supervisor）管理进程
- 配置系统服务确保自动重启
- 监控系统资源使用情况
- 定期备份数据库

### 容器化部署
- 支持Docker容器化
- 使用docker-compose编排多服务
- 环境变量配置管理
- 日志持久化存储

## 变更记录 (Changelog)

### 2025-09-13 22:58:44
- 初始系统架构文档建立
- 完成7个核心功能模块分析
- 建立完整的系统运行流程说明
- 制定编码规范和最佳实践