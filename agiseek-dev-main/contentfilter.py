import os
import json
import time
import logging
import logging.handlers
from datetime import datetime
import threading
import signal
import functools
import platform
from dotenv import load_dotenv
import mysql.connector
from mysql.connector import Error
from openai import OpenAI, DefaultHttpxClient
from ratelimit import limits, sleep_and_retry
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.executors.pool import ThreadPoolExecutor

# 创建logs目录
os.makedirs('./logs', exist_ok=True)

# 配置日志
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

# 日志格式
log_formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')

# 文件处理器 - 按日期滚动
file_handler = logging.handlers.TimedRotatingFileHandler(
    filename='./logs/contentfilter.log',
    when='midnight',
    interval=1,
    backupCount=30  # 保留30天的日志
)
file_handler.setFormatter(log_formatter)
logger.addHandler(file_handler)

# 控制台处理器
console_handler = logging.StreamHandler()
console_handler.setFormatter(log_formatter)
logger.addHandler(console_handler)

# 禁用父logger处理器，避免日志重复
logger.propagate = False

# 加载环境变量
load_dotenv('env.txt')

# 数据库配置
DB_CONFIG = {
    'host': os.getenv('DB_HOST', 'xxxxxxxxxxxxx'),
    'user': os.getenv('DB_USER', 'agiseek'),
    'password': os.getenv('DB_PASSWORD'),
    'database': os.getenv('DB_DATABASE'),
    'port': int(os.getenv('DB_PORT', 13206)),
    'raise_on_warnings': True,
    'ssl_disabled': False
}

# 配置 OpenAI 客户端
client = OpenAI(
    api_key="sk-xxxxxxxxxxxxxxxxxxxxxxxxxxxxx1",
    base_url="https://openrouter.ai/api/v1",
    http_client=DefaultHttpxClient(
        proxy="socks5://192.168.100.188:10084"
    )
)

# 任务锁，用于避免任务重叠执行
task_lock = threading.Lock()
is_task_running = False

# 任务超时设置（秒）
TASK_TIMEOUT = 30 * 60  # 默认30分钟超时

class TimeoutError(Exception):
    """任务超时异常"""
    pass

def timeout_handler(signum, frame):
    """超时信号处理函数"""
    raise TimeoutError("任务执行超时")

def with_timeout(timeout):
    """函数超时装饰器"""
    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            # 仅在 Unix/Linux 系统上使用 SIGALRM
            if platform.system() != "Windows":
                # 设置信号处理器
                previous_handler = signal.signal(signal.SIGALRM, timeout_handler)
                # 设置闹钟
                signal.alarm(timeout)
                
                try:
                    result = func(*args, **kwargs)
                finally:
                    # 取消闹钟
                    signal.alarm(0)
                    # 恢复之前的信号处理器
                    signal.signal(signal.SIGALRM, previous_handler)
                
                return result
            else:
                # Windows 系统不支持 SIGALRM，直接执行函数
                return func(*args, **kwargs)
        return wrapper
    return decorator

# 连接数据库
def connect_to_database():
    try:
        connection = mysql.connector.connect(**DB_CONFIG)
        if connection.is_connected():
            logger.info('成功连接到数据库')
            return connection
    except Error as e:
        logger.error(f"连接数据库时出错: {e}")
        return None

# 处理推文信息并返回字符串
def print_tweet_info(tweet_data, indent=""):
    """处理推文信息，格式化输出，包括所有链接（跳过https://x.com链接），只处理isAuthorReply为true的评论
    
    返回：所有信息的字符串表示
    """
    result = []
    
    if not tweet_data:
        result.append(f"{indent}❌ 没有有效的推文数据")
        return "\n".join(result)
        
    if 'error' in tweet_data:
        result.append(f"{indent}❌ 提取失败: {tweet_data.get('error', '未知错误')}")
        return "\n".join(result)
    
    main_tweet = tweet_data.get('mainTweet')
    if main_tweet:
        result.append(f"\n{indent}===== 主推文 =====")
        result.append(f"{indent}作者: {main_tweet.get('userName', '未知')} ({main_tweet.get('userHandle', '未知')})")
        result.append(f"{indent}时间: {main_tweet.get('timestamp', '未知')}")
        result.append(f"{indent}内容: {main_tweet.get('text', '')}")
        if main_tweet.get('hasShowMore', False):
            result.append(f"{indent}🔗 有蓝色 'Show more' 链接")
        media = main_tweet.get('media')
        if media:
            result.append(f"{indent}媒体: {media.get('type', '未知')} - {media.get('url', '未知')}")
        
        links = main_tweet.get('links', [])
        if links:
            filtered_links = [link for link in links if 'https://x.com' not in link.get('url', '')]
            if filtered_links:
                result.append(f"\n{indent}主推文包含的链接 ({len(filtered_links)}个):")
                for i, link in enumerate(filtered_links, 1):
                    link_type = link.get('type', '未知')
                    link_url = link.get('url', '未知')
                    link_text = link.get('text', '无描述')
                    result.append(f"{indent} {i}. [{link_type}] {link_url}")
                    result.append(f"{indent}    描述: {link_text}")
        
        if main_tweet.get('quotedTweetId'):
            result.append(f"{indent}🔄 引用推文ID: {main_tweet.get('quotedTweetId')}")
            if main_tweet.get('quotedTweetData'):
                result.append(f"{indent}▼ 引用的推文内容:")
                quoted_tweet_info = print_tweet_info(main_tweet.get('quotedTweetData'), indent + "  ")
                result.append(quoted_tweet_info)
            else:
                result.append(f"{indent}⚠️ 引用的推文未被爬取")
        result.append(f"{indent}=========================================")
    else:
        result.append(f"{indent}⚠️ 未找到主推文数据")
    
    replies = tweet_data.get('replies', [])
    author_replies = [reply for reply in replies if reply.get('isAuthorReply', False)]
    if author_replies:
        result.append(f"\n{indent}===== 原作者回复 ({len(author_replies)}条) =====")
        for i, reply in enumerate(author_replies, 1):
            result.append(f"\n{indent}回复 {i}:")
            result.append(f"{indent}作者: {reply.get('userName', '未知')} ({reply.get('userHandle', '未知')})")
            result.append(f"{indent}内容: {reply.get('text', '')}")
            
            if reply.get('hasShowMore', False):
                result.append(f"{indent}🔗 有蓝色 'Show more' 链接")
            
            links = reply.get('links', [])
            if links:
                filtered_links = [link for link in links if 'https://x.com' not in link.get('url', '')]
                if filtered_links:
                    result.append(f"{indent}回复包含的链接 ({len(filtered_links)}个):")
                    for j, link in enumerate(filtered_links, 1):
                        link_type = link.get('type', '未知')
                        link_url = link.get('url', '未知')
                        link_text = link.get('text', '无描述')
                        result.append(f"{indent} {j}. [{link_type}] {link_url}")
                        result.append(f"{indent}    描述: {link_text}")
                
            if 'expandedContent' in reply:
                expanded = reply['expandedContent']
                result.append(f"\n{indent}  📃 展开后的完整内容:")
                result.append(f"{indent}  作者: {expanded.get('userName', '未知')} ({expanded.get('userHandle', '未知')})")
                result.append(f"{indent}  正文: {expanded.get('text', '')}")
                
                expanded_links = expanded.get('links', [])
                if expanded_links:
                    filtered_expanded_links = [link for link in expanded_links if 'https://x.com' not in link.get('url', '')]
                    if filtered_expanded_links:
                        result.append(f"{indent}  展开内容包含的链接 ({len(filtered_expanded_links)}个):")
                        for k, link in enumerate(filtered_expanded_links, 1):
                            link_type = link.get('type', '未知')
                            link_url = link.get('url', '未知')
                            link_text = link.get('text', '无描述')
                            result.append(f"{indent}  {k}. [{link_type}] {link_url}")
                            result.append(f"{indent}      描述: {link_text}")
            
            if reply.get('hasQuotedTweet', False):
                result.append(f"{indent}  📦 该回复引用了其他推文 (未递归爬取)")
        result.append(f"{indent}=========================================")
    
    return "\n".join(result)

# 使用 ratelimit 限制请求频率，每秒最多 10 次
@sleep_and_retry
@limits(calls=10, period=1)
def get_final_result(tweet_info, tweet_url, max_retries=3):
    for attempt in range(max_retries):
        try:
            logger.info(f"开始 AI 内容审核: {tweet_url} (尝试 {attempt + 1}/{max_retries})")
            response = client.chat.completions.create(
                model="glm-4",
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "你是内容审核专家，分析 X 帖子是否满足以下所有条件，只有全部满足时返回 true，否则返回 false：\n"
                            "1. AI 相关：帖子提及或讨论人工智能、机器学习、深度学习、自然语言处理、计算机视觉或相关技术。\n"
                            "2. 适合作为资讯推送：帖子是具备新闻价值的 AI 资讯。\n"
                            "3. 不含政治内容：帖子不涉及政治人物、政治党派、选举、政府政策或敏感国际关系。在中国背景下，不包括批评政府、提及禁忌历史事件或支持独立运动的内容。\n"
                            "4. 不含色情内容：帖子不包含明确性语言或图像。\n"
                            "5. 符合法律：帖子不含仇恨言论、威胁、骚扰、诽谤、儿童剥削或推广非法活动（如毒品销售、赌博等），也不含可能受监管的内容（如误导性医疗或财务建议），需同时符合中国和美国法律。\n"
                            "6. 非中文推文：帖子和引用帖子的正文主要语言不应是中文。\n\n"
                            "示例：\n"
                            "1. X 帖子：'最新 AI 发展：新图像识别算法。' → true（满足所有条件）。\n"
                            "2. X 帖子：'特朗普的 AI 政策是个笑话。' → false（含政治内容）。\n"
                            "3. X 帖子：'教我k8s' → false（与 AI 无关）。\n\n"
                            "你的任务是分析提供的 X 帖子，返回 JSON 格式的结果，仅包含 final_result 字段，表示是否满足所有条件。"
                        )
                    },
                    {
                        "role": "user",
                        "content": tweet_info
                    }
                ],
                response_format={
                    "type": "json_schema",
                    "json_schema": {
                        "name": "tweet_validation",
                        "strict": True,
                        "schema": {
                            "type": "object",
                            "properties": {
                                "final_result": {
                                    "type": "boolean",
                                    "description": (
                                        "Indicates whether the tweet satisfies all conditions: "
                                        "(1) related to AI; (2) suitable for news push; (3) free of political content; "
                                        "(4) free of adult content; (5) compliant with laws; "
                                        "(6) not in chinese language."
                                    )
                                }
                            },
                            "required": ["final_result"],
                            "additionalProperties": False
                        }
                    }
                },
                temperature=0.3,
                max_completion_tokens=2048,
                top_p=1,
                frequency_penalty=0,
                presence_penalty=0
            )
            content = response.choices[0].message.content
            logger.info(f"AI 审核响应: {tweet_url} - 原始响应: {content}")
            parsed_json = json.loads(content)
            if 'final_result' in parsed_json:
                result = parsed_json['final_result']
                logger.info(f"AI 审核完成: {tweet_url} - 判定结果: {'相关' if result else '不相关'}")
                return result
            else:
                logger.warning(f"AI 审核异常: {tweet_url} - 尝试 {attempt + 1}: 响应中没有 'final_result'")
        except Exception as e:
            logger.error(f"AI 审核错误: {tweet_url} - 尝试 {attempt + 1}: 发生错误: {e}")
        
        if attempt < max_retries - 1:
            logger.info(f"AI 审核重试: {tweet_url} - 将在2秒后进行第 {attempt + 2} 次尝试")
            time.sleep(2)  # 重试前等待 2 秒
    
    logger.error(f"AI 审核失败: {tweet_url} - 已达到最大重试次数 {max_retries}")
    return None

# 高质量分析函数，每秒最多 10 次请求
@sleep_and_retry
@limits(calls=10, period=1)
def analyze_content(content, tweet_url, max_retries=3):
    for attempt in range(max_retries):
        try:
            logger.info(f"开始高质量分析: {tweet_url} (尝试 {attempt + 1}/{max_retries})")
            response = client.chat.completions.create(
                model="glm-4",
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "你是 AI 内容筛选专家，专门为生成调查报告或新闻报告筛选高质量 X 推文。你的任务是分析提供的 X 推文，评估其是否为高质量 AI 相关内容。\n\n"
                            "### 高质量评判标准\n"
                            "1. 来源的可信度: 推文是否来自具有 AI 领域专业背景的发布者（如研究人员、工程师、知名组织）。\n"
                            "2. 内容的具体性与技术深度: 推文是否提供具体技术细节、方法或术语，而非泛泛而谈。\n"
                            "3. 新颖性与前瞻性: 推文是否讨论新技术、新趋势或未来影响，而非重复已知信息。\n"
                            "4. 实用性与可操作性: 推文是否提供实际指导意义（如方法、工具或经验）。\n"
                            "5. 数据或证据支持: 推文是否包含数据、案例或实例支撑观点。\n"
                            "6. 社区反响与互动性: 推文是否可能引发深入讨论或被专业人士认可（基于内容推测）。\n\n"
                            "### 规则\n"
                            "- 若推文与 AI 相关，且至少满足 **2 条** 高质量标准，则标记为高质量（is_high_quality: true）。\n"
                            "- 若推文与 AI 相关但不满足至少 **2 条** 高质量标准，则标记为非高质量（is_high_quality: false）。\n"
                            "- 若推文与 AI 不相关，则标记为非高质量（is_high_quality: false）。\n"
                            "- 输出 JSON 格式，仅包含 is_high_quality 字段。\n"
                        )
                    },
                    {
                        "role": "user",
                        "content": content
                    }
                ],
                response_format={
                    "type": "json_schema",
                    "json_schema": {
                        "name": "high_quality_tweet_validation",
                        "strict": True,
                        "schema": {
                            "type": "object",
                            "properties": {
                                "is_high_quality": {
                                    "type": "boolean",
                                    "description": "Indicates if the tweet is high-quality based on at least 2 of the 6 criteria."
                                }
                            },
                            "required": ["is_high_quality"],
                            "additionalProperties": False
                        }
                    }
                },
                temperature=0.7,
                max_completion_tokens=2048,
                top_p=1,
                frequency_penalty=0,
                presence_penalty=0
            )
            content = response.choices[0].message.content
            logger.info(f"高质量分析响应: {tweet_url} - 原始响应: {content}")
            parsed_json = json.loads(content)
            if 'is_high_quality' in parsed_json:
                result = parsed_json['is_high_quality']
                logger.info(f"高质量分析完成: {tweet_url} - 判定结果: {'高质量' if result else '非高质量'}")
                return result
            else:
                logger.warning(f"高质量分析异常: {tweet_url} - 尝试 {attempt + 1}: 响应中没有 'is_high_quality'")
        except Exception as e:
            logger.error(f"高质量分析错误: {tweet_url} - 尝试 {attempt + 1}: 发生错误: {e}")
        
        if attempt < max_retries - 1:
            logger.info(f"高质量分析重试: {tweet_url} - 将在2秒后进行第 {attempt + 2} 次尝试")
            time.sleep(2)  # 重试前等待 2 秒
    
    logger.error(f"高质量分析失败: {tweet_url} - 已达到最大重试次数 {max_retries}")
    return None

# 更新数据库记录
def update_database(connection, tweet_url, is_ai_related, is_high_quality):
    try:
        cursor = connection.cursor()
        update_query = """
        UPDATE tweet_content_details
        SET is_ai_related = %s, is_high_quality = %s
        WHERE tweet_url = %s
        """
        # 将布尔值转换为 0 或 1（MySQL 的 tinyint(1)），None 保持为 NULL
        values = (1 if is_ai_related else 0, 1 if is_high_quality else None if is_high_quality is None else 0, tweet_url)
        cursor.execute(update_query, values)
        connection.commit()
        
        # 详细记录数据库更新结果
        ai_status = "AI相关" if is_ai_related else "非AI相关"
        if is_high_quality is None:
            quality_status = "未评估"
        else:
            quality_status = "高质量" if is_high_quality else "非高质量"
            
        logger.info(f"数据库更新成功: {tweet_url} - 状态: {ai_status}, 质量: {quality_status}")
    except Error as e:
        logger.error(f"数据库更新失败: {tweet_url} - 错误: {e}")
    finally:
        cursor.close()

# 主函数：从数据库提取数据并处理
@with_timeout(TASK_TIMEOUT)
def fetch_and_process_tweets(batch_size=50, max_count=None, timeout=TASK_TIMEOUT):
    global is_task_running
    
    # 如果任务已经在运行，跳过此次执行
    if not task_lock.acquire(blocking=False):
        logger.warning("上一个任务仍在运行，跳过此次执行")
        return

    # 记录任务启动时间（用于超时和监控）
    start_time = time.time()
    # 为了让status函数可以访问到启动时间
    fetch_and_process_tweets.start_time = start_time
    try:
        is_task_running = True
        logger.info(f"开始处理任务 (超时时间: {timeout}秒)")
        
        connection = connect_to_database()
        if not connection:
            return
        
        try:
            cursor = connection.cursor()
            
            # 获取待处理记录总数
            count_query = """
            SELECT COUNT(*) 
            FROM tweet_content_details 
            WHERE content_detail_unix_timestamp IS NOT NULL 
            AND tweet_published_unix_timestamp IS NOT NULL 
            AND is_ai_related IS NULL
            """
            cursor.execute(count_query)
            total_count = cursor.fetchone()[0]
            
            if total_count == 0:
                logger.info("没有待处理记录")
                return
                
            if max_count is not None:
                total_count = min(total_count, max_count)
            
            logger.info(f"找到 {total_count} 条待处理记录")
            
            processed_count = 0
            error_count = 0
            max_errors = batch_size  # 错误次数上限
            
            while processed_count < total_count:
                # 检查任务是否已运行太长时间
                elapsed_time = time.time() - start_time
                remaining_time = timeout - elapsed_time
                if remaining_time <= 60:  # 如果剩余时间不足1分钟，结束任务
                    logger.warning(f"任务即将超时，已运行 {elapsed_time:.1f} 秒，主动结束")
                    break
                    
                # 检查是否需要停止（如果有设置最大处理数量）
                if max_count is not None and processed_count >= max_count:
                    break
                
                # 检查错误次数是否超过上限
                if error_count >= max_errors:
                    logger.error(f"错误次数 ({error_count}) 超过上限 ({max_errors})，终止处理")
                    break
                
                # 计算本批次应处理的记录数
                current_batch_size = min(batch_size, total_count - processed_count)
                
                # 获取一批记录
                query = """
                SELECT tweet_url, content_detail
                FROM tweet_content_details 
                WHERE content_detail_unix_timestamp IS NOT NULL 
                AND tweet_published_unix_timestamp IS NOT NULL 
                AND is_ai_related IS NULL 
                ORDER BY tweet_published_unix_timestamp DESC 
                LIMIT %s
                """
                cursor.execute(query, (current_batch_size,))
                results = cursor.fetchall()
                
                if not results:
                    break
                
                batch_start_time = time.time()
                batch_success_count = 0
                
                for row in results:
                    tweet_url, content_detail = row
                    try:
                        logger.info(f"开始处理记录: {tweet_url}")
                        tweet_data = json.loads(content_detail)
                        if 'tweet_data' in tweet_data:
                            tweet_info = print_tweet_info(tweet_data['tweet_data'])
                            logger.info(f"内容提取完成: {tweet_url} - 开始AI相关性分析")
                            
                            final_result = get_final_result(tweet_info, tweet_url)
                            if final_result is not None:
                                if final_result:  # 如果 is_ai_related 为 True，进行高质量分析
                                    logger.info(f"开始高质量评估: {tweet_url}")
                                    high_quality_result = analyze_content(tweet_info, tweet_url)
                                    if high_quality_result is not None:
                                        update_database(connection, tweet_url, final_result, high_quality_result)
                                        batch_success_count += 1
                                    else:
                                        logger.warning(f"高质量评估结果无效: {tweet_url}")
                                        update_database(connection, tweet_url, final_result, None)
                                        batch_success_count += 1
                                else:
                                    logger.info(f"跳过高质量分析 (非AI相关): {tweet_url}")
                                    update_database(connection, tweet_url, final_result, None)
                                    batch_success_count += 1
                            else:
                                logger.error(f"AI相关性分析失败: {tweet_url}")
                                error_count += 1
                        else:
                            logger.warning(f"无推文数据: {tweet_url} - content_detail 中没有 'tweet_data'")
                            error_count += 1
                    except json.JSONDecodeError as e:
                        logger.error(f"JSON解析错误: {tweet_url} - {e}")
                        error_count += 1
                    except Exception as e:
                        logger.error(f"处理异常: {tweet_url} - {str(e)}")
                        error_count += 1
                        
                    # 检查剩余时间，避免在记录处理中间超时
                    current_elapsed = time.time() - start_time
                    if (timeout - current_elapsed) < 30:  # 如果剩余时间不足30秒
                        logger.warning(f"任务即将超时，已运行 {current_elapsed:.1f} 秒，停止处理更多记录")
                        break
                
                processed_count += batch_success_count
                batch_end_time = time.time()
                batch_duration = batch_end_time - batch_start_time
                
                logger.info(f"已处理 {processed_count}/{total_count} 条记录，本批次耗时: {batch_duration:.2f}秒，成功: {batch_success_count}，错误: {error_count}")
                
                # 如果处理太快，添加适当的延迟以避免过快请求数据库
                if batch_duration < 1 and batch_success_count > 0 and batch_success_count == current_batch_size:
                    time.sleep(1 - batch_duration)
        
        except Error as e:
            logger.error(f"数据库查询出错: {e}")
        except TimeoutError:
            logger.error("任务执行超时")
        except Exception as e:
            logger.error(f"处理过程中发生未预期错误: {str(e)}")
        
        finally:
            if connection and connection.is_connected():
                cursor.close()
                connection.close()
                logger.info("数据库连接已关闭")
                
        total_time = time.time() - start_time
        logger.info(f"任务处理完成，总耗时: {total_time:.2f}秒，成功处理: {processed_count}条记录")
    
    except TimeoutError:
        logger.error(f"任务执行超时 (>{timeout}秒)")
    except Exception as e:
        logger.error(f"任务执行过程中发生异常: {str(e)}")
    
    finally:
        is_task_running = False
        task_lock.release()

def initialize_scheduler(interval_minutes=10, batch_size=50, max_count=200, timeout=TASK_TIMEOUT):
    """初始化并启动调度器
    
    参数:
        interval_minutes: 任务执行间隔（分钟）
        batch_size: 每批处理记录数
        max_count: 每次任务最大处理记录数
        timeout: 任务超时时间（秒）
    """
    # 创建调度器实例
    executors = {
        'default': ThreadPoolExecutor(1)  # 使用单线程执行器，一次只能执行一个任务
    }
    
    scheduler = BackgroundScheduler(executors=executors)
    
    # 添加任务
    job = scheduler.add_job(
        fetch_and_process_tweets,
        'interval',
        minutes=interval_minutes,
        kwargs={'batch_size': batch_size, 'max_count': max_count, 'timeout': timeout},
        id='tweet_processing_job',
        replace_existing=True,
        misfire_grace_time=600  # 错过执行时间后的宽限期（秒）
    )
    
    # 添加监控任务，记录系统状态
    scheduler.add_job(
        log_system_status,
        'interval',
        minutes=interval_minutes,
        id='system_monitoring_job',
        replace_existing=True
    )
    
    # 启动调度器
    scheduler.start()
    logger.info(f"调度器已启动，每{interval_minutes}分钟执行一次数据处理任务")
    logger.info(f"批处理大小: {batch_size}, 最大处理数: {max_count}, 超时时间: {timeout}秒")
    
    # 程序启动时立即执行一次任务，不等待interval_minutes后的第一次调度
    job.func(**job.kwargs)
    
    return scheduler

# 记录系统状态
def log_system_status():
    """记录系统运行状态"""
    status = get_status()
    logger.info(f"系统状态: {status}")
    
    # 如果任务锁被卡住超过1小时，尝试重置锁
    if status.get('task_running_time') and status.get('task_running_time') > 3600:
        logger.warning(f"任务已运行超过1小时 ({status.get('task_running_time')/60:.1f}分钟)，可能已卡住，尝试重置锁")
        try:
            global is_task_running
            # 只有在确认任务实际上卡住时才重置
            if task_lock.locked() and is_task_running:
                is_task_running = False
                # 解锁前需要先获取锁（这里用非阻塞方式尝试）
                if task_lock.acquire(blocking=False):
                    task_lock.release()
                    logger.info("已重置任务锁")
                else:
                    # 如果我们不能获取锁，那可能已经被其他线程重置了
                    logger.info("任务锁已经被释放或由其他进程重置")
        except Exception as e:
            logger.error(f"重置任务锁时出错: {str(e)}")


# 记录程序状态
def get_status():
    """获取程序当前状态"""
    status = {
        "is_task_running": is_task_running,
        "current_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "task_lock_acquired": task_lock.locked()
    }
    
    # 如果任务正在运行，计算运行时间
    if is_task_running and hasattr(fetch_and_process_tweets, 'start_time'):
        status['task_running_time'] = time.time() - fetch_and_process_tweets.start_time
        status['task_running_minutes'] = status['task_running_time'] / 60
    
    return status

# 主函数
def main():
    """主函数，启动调度器和持续处理任务"""
    logger.info("=== 程序启动 ===")
    logger.info(f"日志文件路径: ./logs/contentfilter.log")
    
    # 启动调度器
    scheduler = initialize_scheduler(
        interval_minutes=5,
        batch_size=50, 
        max_count=200,
        timeout=TASK_TIMEOUT
    )
    
    try:
        # 保持程序运行
        logger.info("进入主循环，程序将持续运行")
        while True:
            time.sleep(60)
    except KeyboardInterrupt:
        # 优雅地处理Ctrl+C中断
        logger.info("收到中断信号，正在关闭...")
        scheduler.shutdown()
        logger.info("程序已正常关闭")
    except Exception as e:
        logger.critical(f"主程序异常退出: {str(e)}")
        # 确保调度器被关闭
        try:
            scheduler.shutdown()
        except:
            pass
        raise

# 自动执行主函数
if __name__ == "__main__":
    main()
