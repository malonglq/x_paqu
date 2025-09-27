import os
import json
import time
import logging
import logging.handlers
from datetime import datetime
try:
    from datetime import UTC
except ImportError:
    # Python 3.9 compatibility
    from datetime import timezone
    UTC = timezone.utc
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
    filename='./logs/contentsummary.log',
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
    'host': os.getenv('DB_HOST', 'xxxxxxxxxxx'),
    'user': os.getenv('DB_USER', 'agiseek'),
    'password': os.getenv('DB_PASSWORD'),
    'database': os.getenv('DB_DATABASE'),
    'port': int(os.getenv('DB_PORT', 13206)),
    'raise_on_warnings': True,
    'ssl_disabled': False
}

# 配置 GLM-4 客户端
client = OpenAI(
    api_key="ae8779fe7f3d4900b3cfadd3aa0bc96d.rP707F1Puoy3YMxp",
    base_url="https://open.bigmodel.cn/api/paas/v4"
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
    """打印推文信息，格式化输出，包括所有链接（跳过https://x.com链接）
    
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
        
        # 打印主推文中的链接，跳过x.com链接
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
        
        # 打印引用的推文信息
        if main_tweet.get('quotedTweetId'):
            result.append(f"{indent}🔄 引用推文ID: {main_tweet.get('quotedTweetId')}")
            
            if main_tweet.get('quotedTweetData'):
                result.append(f"{indent}▼ 引用的推文内容:")
                quoted_tweet_info = print_tweet_info(main_tweet.get('quotedTweetData'), indent + "  ")
                result.append(quoted_tweet_info)
            else:
                result.append(f"{indent}⚠️ 引用的推文未被爬取")
        # 处理这行特殊的打印
        result.append(f"{indent}={'=' * 40}")
    else:
        result.append(f"{indent}⚠️ 未找到主推文数据")
    
    replies = tweet_data.get('replies', [])
    if replies:
        result.append(f"\n{indent}===== 评论 ({len(replies)}条) =====")
        for i, reply in enumerate(replies, 1):
            result.append(f"\n{indent}评论 {i}:")
            result.append(f"{indent}作者: {reply.get('userName', '未知')} ({reply.get('userHandle', '未知')})")
            result.append(f"{indent}内容: {reply.get('text', '')}")
            
            if reply.get('isAuthorReply', False):
                result.append(f"{indent}👤 这是原推文作者的回复")
                
            if reply.get('hasShowMore', False):
                result.append(f"{indent}🔗 有蓝色 'Show more' 链接")
            
            # 打印评论中的链接，跳过x.com链接
            links = reply.get('links', [])
            if links:
                filtered_links = [link for link in links if 'https://x.com' not in link.get('url', '')]
                if filtered_links:
                    result.append(f"{indent}评论包含的链接 ({len(filtered_links)}个):")
                    for j, link in enumerate(filtered_links, 1):
                        link_type = link.get('type', '未知')
                        link_url = link.get('url', '未知')
                        link_text = link.get('text', '无描述')
                        result.append(f"{indent} {j}. [{link_type}] {link_url}")
                        result.append(f"{indent}    描述: {link_text}")
                
            # 如果有展开的内容，打印出来
            if 'expandedContent' in reply:
                expanded = reply['expandedContent']
                result.append(f"\n{indent}  📃 展开后的完整内容:")
                result.append(f"{indent}  作者: {expanded.get('userName', '未知')} ({expanded.get('userHandle', '未知')})")
                result.append(f"{indent}  正文: {expanded.get('text', '')}")
                
                # 打印展开内容中的链接，跳过x.com链接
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
                result.append(f"{indent}  📦 该评论引用了其他推文 (未递归爬取)")
        # 处理这行特殊的打印
        result.append(f"{indent}={'=' * 40}")
    
    # 返回结果
    output = "\n".join(result)
    return output

# 使用 ratelimit 限制请求频率，每秒最多 10 次
@sleep_and_retry
@limits(calls=10, period=1)
def generate_summary(tweet_info, tweet_url, max_retries=3):
    """根据推文内容生成新闻摘要"""
    for attempt in range(max_retries):
        try:
            logger.info(f"开始生成内容摘要: {tweet_url} (尝试 {attempt + 1}/{max_retries})")
            response = client.chat.completions.create(
                model="glm-4",
                messages=[
                    {
                        "role": "system",
                        "content": [
                            {
                                "type": "text",
                                "text": "根据用户提交的推文生成一份专业的新闻稿，内容要尽量详尽。新闻稿重在阐述事实，分享AI知识，不要强调自己是新闻稿。忽略评论区广告或者无意义内容或者与主题无关内容，忽略无关链接，带pbs.twimg.com的链接是图片链接也请忽略。只关注重要评论，有新闻价值的评论，别的评论直接忽略，不要将重点放在用户评论上面，也不用专门搞个重要评论的篇幅，而是把具备新闻价值的重要评论缝合在文章里面。相关链接要以Markdown格式展示并缝合在文章里面，链接要能从用户提交的推文信息里面找到依据，不要自行杜撰链接。最终生成一个包含新闻标题和新闻摘要和新闻正文的json文本，新闻标题和新闻摘要和新闻正文尽量都使用中文。新闻标题是首个字符应当是一个尽可能符合内容的emoji表情。新闻标题案例如下：🛰️ Google CEO宣布FireSat卫星成功发射，利用AI监测野火\n正文案例如下：\nGoogle升级Gemini应用功能，Deep Research现已支持2.0 Flash Thinking实验\n\nGoogle宣布对其Gemini应用进行功能升级，其中包括Deep Research现已支持2.0 Flash Thinking实验。这一更新使得所有用户都可以免费尝试这一新功能。此外，Gemini应用还将增加更多应用程序，以丰富用户体验。\n\n- Deep Research支持2.0 Flash Thinking实验\n- 新增更多应用程序\n\n详情请访问：[https://goo.gle/4iEBY9K](Gemini app updates: Deep Research, connected apps,...)\n\n相关链接：\n[https://goo.gle/4iEBY9K](https://goo.gle/4iEBY9K)\n[https://twitter.com/Google/status/1900231703416782905](https://twitter.com/Google/status/1900231703416782905)\n\n"
                            }
                        ]
                    },
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": tweet_info
                            }
                        ]
                    }
                ],
                response_format={
                    "type": "json_schema",
                    "json_schema": {
                        "name": "news_article",
                        "strict": True,
                        "schema": {
                            "type": "object",
                            "properties": {
                                "title": {
                                    "type": "string",
                                    "description": "The title of the news article."
                                },
                                "abstract": {
                                    "type": "string",
                                    "description": "The main points of the news."
                                },
                                "body": {
                                    "type": "string",
                                    "description": "The main content of the news article."
                                }
                            },
                            "required": [
                                "title",
                                "abstract",
                                "body"
                            ],
                            "additionalProperties": False
                        }
                    }
                },
                temperature=1,
                max_completion_tokens=2048,
                top_p=1,
                frequency_penalty=0,
                presence_penalty=0
            )
            content = response.choices[0].message.content
            logger.info(f"内容摘要生成成功: {tweet_url}")
            logger.debug(f"原始返回内容: {content}")
            
            parsed_json = json.loads(content)
            if 'title' in parsed_json and 'body' in parsed_json:
                return parsed_json
            else:
                logger.warning(f"内容摘要格式异常: {tweet_url} - 尝试 {attempt + 1}: 响应中没有有效字段")
        except Exception as e:
            logger.error(f"内容摘要生成错误: {tweet_url} - 尝试 {attempt + 1}: 发生错误: {e}")
        
        if attempt < max_retries - 1:
            logger.info(f"内容摘要生成重试: {tweet_url} - 将在2秒后进行第 {attempt + 2} 次尝试")
            time.sleep(2)  # 重试前等待 2 秒
    
    logger.error(f"内容摘要生成失败: {tweet_url} - 已达到最大重试次数 {max_retries}")
    return None

# 更新数据库记录
def update_database_summary(connection, tweet_url, summary_json):
    try:
        cursor = connection.cursor()
        
        # 获取当前时间用于更新时间戳
        current_utc_time = datetime.now(UTC)
        current_unix_timestamp = int(time.time())
        
        # 北京时间 (UTC+8)
        beijing_time = current_utc_time.replace(tzinfo=None)
        beijing_time_str = (beijing_time.strftime('%Y-%m-%d %H:%M:%S'))
        
        # 构建更新SQL
        update_query = """
        UPDATE tweet_content_details
        SET content_summary = %s,
            summary_utc_time = %s,
            summary_beijing_time = %s,
            summary_unix_timestamp = %s
        WHERE tweet_url = %s
        """
        
        # 将JSON对象转换为字符串
        summary_json_str = json.dumps(summary_json, ensure_ascii=False)
        
        values = (
            summary_json_str,
            current_utc_time.strftime('%Y-%m-%d %H:%M:%S'),
            beijing_time_str,
            current_unix_timestamp,
            tweet_url
        )
        
        cursor.execute(update_query, values)
        connection.commit()
        
        logger.info(f"数据库摘要更新成功: {tweet_url}")
    except Error as e:
        logger.error(f"数据库摘要更新失败: {tweet_url} - 错误: {e}")
    finally:
        cursor.close()

# 主函数：从数据库提取数据并处理
@with_timeout(TASK_TIMEOUT)
def summarize_high_quality_tweets(batch_size=50, max_count=None, timeout=TASK_TIMEOUT):
    global is_task_running
    
    # 如果任务已经在运行，跳过此次执行
    if not task_lock.acquire(blocking=False):
        logger.warning("上一个任务仍在运行，跳过此次执行")
        return
    
    # 记录任务启动时间（用于超时和监控）
    start_time = time.time()
    # 为了让status函数可以访问到启动时间
    summarize_high_quality_tweets.start_time = start_time
    
    try:
        is_task_running = True
        logger.info(f"开始处理摘要任务 (超时时间: {timeout}秒)")
        
        connection = connect_to_database()
        if not connection:
            return
        
        try:
            cursor = connection.cursor()
            
            # 获取待处理记录总数
            count_query = """
            SELECT COUNT(*) 
            FROM tweet_content_details 
            WHERE is_high_quality = true 
            AND summary_utc_time IS NULL 
            ORDER BY tweet_published_unix_timestamp DESC
            """
            cursor.execute(count_query)
            total_count = cursor.fetchone()[0]
            
            if total_count == 0:
                logger.info("没有待处理的高质量推文记录")
                return
                
            if max_count is not None:
                total_count = min(total_count, max_count)
            
            logger.info(f"找到 {total_count} 条待处理的高质量推文记录")
            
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
                WHERE is_high_quality = true 
                AND summary_utc_time IS NULL 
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
                        logger.info(f"开始处理高质量推文摘要: {tweet_url}")
                        tweet_data = json.loads(content_detail)
                        if 'tweet_data' in tweet_data:
                            tweet_info = print_tweet_info(tweet_data['tweet_data'])
                            logger.info(f"内容提取完成: {tweet_url} - 开始生成摘要")
                            
                            summary_result = generate_summary(tweet_info, tweet_url)
                            if summary_result:
                                update_database_summary(connection, tweet_url, summary_result)
                                batch_success_count += 1
                            else:
                                logger.error(f"生成摘要失败: {tweet_url}")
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
        logger.info(f"摘要任务处理完成，总耗时: {total_time:.2f}秒，成功处理: {processed_count}条记录")
    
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
        summarize_high_quality_tweets,
        'interval',
        minutes=interval_minutes,
        kwargs={'batch_size': batch_size, 'max_count': max_count, 'timeout': timeout},
        id='tweet_summary_job',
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
    logger.info(f"调度器已启动，每{interval_minutes}分钟执行一次摘要处理任务")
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
    if is_task_running and hasattr(summarize_high_quality_tweets, 'start_time'):
        status['task_running_time'] = time.time() - summarize_high_quality_tweets.start_time
        status['task_running_minutes'] = status['task_running_time'] / 60
    
    return status

# 主函数
def main():
    """主函数，启动调度器和持续处理任务"""
    logger.info("=== 内容摘要程序启动 ===")
    logger.info(f"日志文件路径: ./logs/contentsummary.log")
    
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

