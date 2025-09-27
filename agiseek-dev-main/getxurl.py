from playwright.sync_api import sync_playwright
import requests
import json
import time
import hashlib
import os
import logging
import logging.handlers
from datetime import datetime, timezone, timedelta
import traceback
import signal
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger
from threading import Lock, Event, Thread
import multiprocessing
import mysql.connector
from mysql.connector import Error
from dotenv import load_dotenv

# 加载环境变量
load_dotenv('env.txt')

# 数据库配置
DB_CONFIG = {
    'host': os.getenv('DB_HOST'),
    'user': os.getenv('DB_USER'),
    'password': os.getenv('DB_PASSWORD'),
    'database': os.getenv('DB_DATABASE'),
    'port': int(os.getenv('DB_PORT', 3306)),
    'raise_on_warnings': True
}

# 配置日志
def setup_logging(serial_number=None):
    log_dir = "logs"
    if not os.path.exists(log_dir):
        os.makedirs(log_dir)
    
    log_suffix = f"_{serial_number}" if serial_number else ""
    log_file = os.path.join(log_dir, f"twitter_crawler{log_suffix}.log")
    
    logger = logging.getLogger(f"TwitterCrawler{log_suffix}")
    logger.setLevel(logging.INFO)
    
    # 清除现有的处理器
    if logger.handlers:
        logger.handlers.clear()
    
    # 文件处理器 - 使用UTF-8编码
    file_handler = logging.handlers.RotatingFileHandler(
        log_file, maxBytes=10*1024*1024, backupCount=5, encoding='utf-8'
    )
    file_handler.setLevel(logging.INFO)
    
    # 控制台处理器
    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    
    # 格式化器
    formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s')
    file_handler.setFormatter(formatter)
    console_handler.setFormatter(formatter)
    
    # 添加处理器
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    
    return logger

# 数据库连接函数
def get_db_connection(logger):
    try:
        connection = mysql.connector.connect(**DB_CONFIG)
        if connection.is_connected():
            logger.info("成功连接到数据库")
            return connection
    except Error as e:
        logger.error(f"连接数据库失败: {e}")
    return None

# 保存到采集信息表
def save_to_crawl_info(connection, tweet_data, task_state, logger):
    try:
        cursor = connection.cursor()
        query = """
        INSERT INTO crawl_info (
            browser_serial_number, collector_handle, user_name, user_handle, 
            tweet_url, content_preview, tweet_utc_time, tweet_beijing_time, 
            tweet_unix_timestamp, captured_beijing_time, captured_unix_timestamp
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """
        captured_time = datetime.now(timezone.utc) + timedelta(hours=8)  # 北京时间
        
        # 检查是否存在MySQL兼容格式的时间字段，如果不存在则创建
        if 'utc_time_mysql' not in tweet_data:
            # 从ISO格式转换为MySQL兼容格式
            utc_time = datetime.fromisoformat(tweet_data['utc_time'].replace("Z", "+00:00"))
            tweet_data['utc_time_mysql'] = utc_time.strftime('%Y-%m-%d %H:%M:%S')
        
        if 'beijing_time_mysql' not in tweet_data:
            # 从ISO格式转换为MySQL兼容格式
            beijing_time = datetime.fromisoformat(tweet_data['beijing_time'].replace("+08:00", ""))
            tweet_data['beijing_time_mysql'] = beijing_time.strftime('%Y-%m-%d %H:%M:%S')
        
        # 使用预先格式化的MySQL兼容时间格式
        values = (
            task_state.serial_number,
            task_state.user_info.get("handle", "Unknown"),
            tweet_data['userName'],
            tweet_data['userHandle'],
            tweet_data['url'],
            tweet_data['text'][:255],  # 限制为255字符
            tweet_data['utc_time_mysql'],  # 直接使用预先格式化的MySQL兼容时间
            tweet_data['beijing_time_mysql'],  # 直接使用预先格式化的MySQL兼容时间
            tweet_data['unix_timestamp'],
            captured_time.strftime('%Y-%m-%d %H:%M:%S'),
            int(captured_time.timestamp())
        )
        cursor.execute(query, values)
        connection.commit()
        logger.info(f"成功将推文 {tweet_data['url']} 保存到 crawl_info 表")
    except Error as e:
        logger.error(f"保存到 crawl_info 表失败: {e}")
    finally:
        cursor.close()

# 保存到内容详情表（首次URL获取时间，使用检查后插入的方式避免重复）
def save_to_tweet_content_details(connection, tweet_data, task_state, logger):
    try:
        cursor = connection.cursor()
        
        # 1. 首先检查记录是否已存在
        check_query = "SELECT 1 FROM tweet_content_details WHERE tweet_url = %s LIMIT 1"
        cursor.execute(check_query, (tweet_data['url'],))
        exists = cursor.fetchone() is not None
        
        # 2. 如果记录不存在，则插入新记录
        if not exists:
            insert_query = """
            INSERT INTO tweet_content_details (
                tweet_url, user_name, user_handle, 
                first_captured_utc_time, first_captured_beijing_time, first_captured_unix_timestamp
            ) VALUES (%s, %s, %s, %s, %s, %s)
            """
            captured_time = datetime.now(timezone.utc)  # UTC时间
            captured_beijing_time = captured_time + timedelta(hours=8)  # 北京时间
            
            # 确保时间格式与MySQL兼容
            captured_utc_mysql_format = captured_time.strftime('%Y-%m-%d %H:%M:%S')
            captured_beijing_mysql_format = captured_beijing_time.strftime('%Y-%m-%d %H:%M:%S')
            
            values = (
                tweet_data['url'],
                tweet_data['userName'],
                tweet_data['userHandle'],
                captured_utc_mysql_format,
                captured_beijing_mysql_format,
                int(captured_time.timestamp())
            )
            cursor.execute(insert_query, values)
            connection.commit()
            logger.info(f"成功将推文 {tweet_data['url']} 保存到 tweet_content_details 表（首次捕获）")
        else:
            logger.info(f"推文 {tweet_data['url']} 已存在于 tweet_content_details 表中，保留原有记录")
            
    except Error as e:
        logger.error(f"保存到 tweet_content_details 表失败: {e}")
        # 避免在工作流中断开
        try:
            connection.rollback()
        except:
            pass
    finally:
        cursor.close()

# 任务状态存储类
class CrawlerTaskState:
    def __init__(self, serial_number):
        self.serial_number = serial_number
        self.user_info = {
            "displayName": None,
            "handle": None
        }
        self.task_lock = Lock()
        self.current_task_start_time = None
        self.stop_current_task = Event()
        self.current_task_thread = None
        self.logger = setup_logging(serial_number)
        self.data_file = f"twitter_data_{serial_number}.jsonl"

import requests
import time
from functools import wraps
from datetime import datetime, timedelta

# 全局缓存字典
_browser_info_cache = {}
# 上次请求时间记录
_last_request_time = 0

def rate_limit(min_interval=2.0):
    """
    装饰器：限制函数调用的频率
    min_interval: 最小间隔时间(秒)
    """
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            global _last_request_time
            current_time = time.time()
            elapsed = current_time - _last_request_time
            
            # 如果距离上次请求时间不足最小间隔，则等待
            if elapsed < min_interval:
                time.sleep(min_interval - elapsed)
            
            # 更新上次请求时间
            _last_request_time = time.time()
            return func(*args, **kwargs)
        return wrapper
    return decorator

def get_browser_info(serial_number, logger):
    """
    获取浏览器信息，带缓存和频率限制
    缓存时间为10分钟
    """
    global _browser_info_cache
    
    # 检查缓存
    if serial_number in _browser_info_cache:
        cache_entry = _browser_info_cache[serial_number]
        # 检查缓存是否过期
        if datetime.now() < cache_entry['expires']:
            logger.debug(f"使用缓存的浏览器信息, 序列号: {serial_number}")
            return cache_entry['data']
    
    # 缓存未命中或已过期，调用实际的API请求函数
    browser_info = _fetch_browser_info(serial_number, logger)
    
    # 更新缓存
    if browser_info is not None:
        _browser_info_cache[serial_number] = {
            'data': browser_info,
            'expires': datetime.now() + timedelta(minutes=10)
        }
    
    return browser_info

@rate_limit(min_interval=2.0)
def _fetch_browser_info(serial_number, logger):
    """
    实际从API获取浏览器信息的函数
    """
    try:
        user_list_url = f"http://localhost:55933/api/v1/user/list?serial_number={serial_number}"
        response = requests.get(user_list_url)
        response.raise_for_status()
        data = response.json()
        
        if data["code"] != 0:
            logger.error(f"获取用户列表失败: {data['msg']}")
            return None
            
        user_list = data["data"]["list"]
        for user in user_list:
            if user["serial_number"] == str(serial_number):
                user_id = user["user_id"]
                browser_status_url = f"http://localhost:55933/api/v1/browser/active?user_id={user_id}"
                status_response = requests.get(browser_status_url)
                status_response.raise_for_status()
                status_data = status_response.json()
                
                if status_data["code"] == 0 and status_data["data"]["status"] == "Active":
                    return status_data["data"]["ws"]["puppeteer"]
                else:
                    logger.error(f"浏览器状态异常: {status_data['msg']}")
                    return None
                    
        logger.error(f"未找到序列号为 {serial_number} 的浏览器环境")
        return None
        
    except requests.RequestException as e:
        logger.error(f"API 请求失败: {e}")
        return None

def safe_wait_for_load_state(page, state="domcontentloaded", timeout=15000):
    """安全地等待页面加载状态，处理可能的超时"""
    try:
        page.wait_for_load_state(state, timeout=timeout)
        return True
    except Exception as e:
        return False

def read_existing_data(data_file, logger):
    """读取现有的数据文件"""
    existing_data = {}
    try:
        if os.path.exists(data_file):
            with open(data_file, 'r', encoding='utf-8') as f:
                for line in f:
                    if line.strip():
                        tweet = json.loads(line)
                        existing_data[tweet['url']] = tweet
            logger.info(f"已从文件加载 {len(existing_data)} 条推文数据")
        else:
            logger.info(f"数据文件 {data_file} 不存在，将创建新文件")
    except Exception as e:
        logger.error(f"读取数据文件时出错: {e}")
    return existing_data

def write_tweet_to_file(tweet, data_file, logger):
    """将单条推文写入JSONL文件"""
    try:
        with open(data_file, 'a', encoding='utf-8') as f:
            f.write(json.dumps(tweet, ensure_ascii=False) + '\n')
        return True
    except Exception as e:
        logger.error(f"写入推文到文件时出错: {e}")
        return False

def clean_old_data(data_file, logger):
    """清理48小时前的数据，并重写文件"""
    try:
        if not os.path.exists(data_file):
            return {}
            
        current_time = datetime.now(timezone.utc)
        cutoff_time = current_time - timedelta(hours=48)
        
        existing_data = read_existing_data(data_file, logger)
        fresh_data = {}
        
        for url, tweet in existing_data.items():
            try:
                tweet_time = datetime.fromisoformat(tweet['utc_time'].replace("Z", "+00:00"))
                if tweet_time > cutoff_time:
                    fresh_data[url] = tweet
            except Exception as e:
                logger.warning(f"处理推文时间时出错: {e}, 推文将被保留")
                fresh_data[url] = tweet
        
        # 重写文件
        with open(data_file, 'w', encoding='utf-8') as f:
            for tweet in fresh_data.values():
                f.write(json.dumps(tweet, ensure_ascii=False) + '\n')
                
        logger.info(f"数据清理完成：从 {len(existing_data)} 条减少到 {len(fresh_data)} 条")
        return fresh_data
    
    except Exception as e:
        logger.error(f"清理旧数据时出错: {e}")
        return read_existing_data(data_file, logger)  # 发生错误时返回原始数据

def analyze_time_gaps(existing_data, logger):
    """分析现有数据中的时间间隔，寻找缺失的时间段"""
    try:
        # 提取所有推文的时间并排序
        timestamps = []
        for tweet in existing_data.values():
            try:
                tweet_time = datetime.fromisoformat(tweet['utc_time'].replace("Z", "+00:00"))
                timestamps.append(tweet_time)
            except Exception as e:
                logger.warning(f"解析推文时间时出错: {e}")
        
        timestamps.sort()
        
        if len(timestamps) < 2:
            logger.info("数据不足，无法分析时间间隔")
            return []
        
        # 查找超过3小时的间隔
        gaps = []
        for i in range(1, len(timestamps)):
            time_diff = (timestamps[i] - timestamps[i-1]).total_seconds() / 3600  # 小时
            if time_diff > 3:
                gap = {
                    'start': timestamps[i-1].isoformat(),
                    'end': timestamps[i].isoformat(),
                    'duration_hours': round(time_diff, 2)
                }
                gaps.append(gap)
        
        # 记录发现的间隔
        if gaps:
            logger.info(f"发现 {len(gaps)} 个超过3小时的时间间隔:")
            for i, gap in enumerate(gaps, 1):
                logger.info(f"  间隔 {i}: {gap['start']} 到 {gap['end']} (约 {gap['duration_hours']} 小时)")
        else:
            logger.info("未发现超过3小时的时间间隔")
            
        return gaps
        
    except Exception as e:
        logger.error(f"分析时间间隔时出错: {e}")
        return []

def check_exit_conditions(processed_count, skipped_count, old_tweets_count, existing_data, page_scroll_y, stop_current_task, logger):
    """检查是否应该退出抓取过程"""
    # 1. 如果连续10条推文时间都是48小时以前的，则停止抓取
    if old_tweets_count >= 10:
        logger.info(f"连续发现 {old_tweets_count} 条48小时以前的推文，停止抓取")
        return True
        
    # 2. 如果一次性抓取大于300条，则停止抓取
    if processed_count >= 300:
        logger.info(f"已抓取 {processed_count} 条推文，达到上限，停止抓取")
        return True
        
    # 3. 重复率过高时停止抓取（如果跳过的推文数量是处理推文的两倍以上且已处理至少50条）
    if processed_count > 50 and skipped_count > (processed_count * 2):
        logger.info(f"重复率过高：已处理 {processed_count} 条，跳过 {skipped_count} 条，停止抓取")
        return True
        
    # 4. 如果滚动位置过低（通常表示已经到达非常早的推文）
    if page_scroll_y > 50000:  # 根据实际情况调整这个阈值
        logger.info(f"滚动位置 ({page_scroll_y}) 过低，可能已经到达很早的推文，停止抓取")
        return True
        
    # 如果当前任务被标记为停止
    if stop_current_task.is_set():
        logger.info("收到停止当前任务的信号")
        return True
        
    return False

def get_user_info(page, logger):
    """获取当前登录的Twitter用户信息"""
    try:
        logger.info("正在获取当前用户信息...")
        # 等待侧边栏中的用户信息
        user_info_selector = 'button[data-testid="SideNav_AccountSwitcher_Button"]'
        page.wait_for_selector(user_info_selector, timeout=10000)
        
        # 使用JavaScript获取用户名和用户句柄
        user_info = page.evaluate("""() => {
            const userBtn = document.querySelector('button[data-testid="SideNav_AccountSwitcher_Button"]');
            if (!userBtn) return null;
            
            // 获取显示名称 (Gricelda Christia)
            const displayNameElement = userBtn.querySelector('div[dir="ltr"] span span');
            const displayName = displayNameElement ? displayNameElement.textContent.trim() : null;
            
            // 获取用户句柄 (@GriceldaCh84149)
            // 用户句柄通常在一个[dir="ltr"]元素中，包含"@"前缀
            let userHandle = null;
            const handleElements = userBtn.querySelectorAll('div[dir="ltr"]');
            for (const el of handleElements) {
                const text = el.textContent.trim();
                if (text.startsWith('@')) {
                    userHandle = text.substring(1); // 移除@符号
                    break;
                }
            }
            
            return {
                displayName: displayName,
                userHandle: userHandle
            };
        }""")
        
        if user_info and user_info['displayName'] and user_info['userHandle']:
            logger.info(f"成功获取用户信息: {user_info['displayName']} (@{user_info['userHandle']})")
            return user_info
        else:
            logger.warning("获取用户信息失败，无法识别用户名或句柄")
            return {"displayName": "Unknown", "userHandle": "Unknown"}
    
    except Exception as e:
        logger.error(f"获取用户信息时发生错误: {e}")
        logger.error(traceback.format_exc())
        return {"displayName": "Unknown", "userHandle": "Unknown"}

def process_tweets(page, existing_data, stop_current_task, data_file, logger, task_state):
    """处理时间线上的推文"""
    serial_number = task_state.serial_number
    user_handle = task_state.user_info.get("handle", "Unknown")
    
    logger.info(f"浏览器 #{serial_number} (采集者: @{user_handle}) 开始处理推文...")
    
    try:
        tweet_container_selector = 'div[data-testid="primaryColumn"]'
        page.wait_for_selector(tweet_container_selector, timeout=15000)
        logger.info("推文容器已加载")
    except Exception as e:
        logger.warning(f"等待推文容器超时: {e}")
        return {}
    
    newly_processed_tweets = {}
    max_scroll_attempts = 20
    scroll_attempts = 0
    processed_count = 0
    skipped_count = 0
    old_tweets_count = 0  # 连续的48小时前的推文计数
    last_scroll_position = 0
    
    # 48小时前的截止时间
    cutoff_time = datetime.now(timezone.utc) - timedelta(hours=48)
    
    # 获取数据库连接
    db_connection = get_db_connection(logger)
    if not db_connection:
        logger.error("无法连接数据库，跳过数据库存储")
    
    while not stop_current_task.is_set():
        page.wait_for_timeout(500)
        
        current_scroll_position = page.evaluate("window.scrollY")
        logger.debug(f"当前滚动位置: {current_scroll_position}")
        
        try:
            tweets_selector = f'{tweet_container_selector} article[role="article"]'
            tweets = page.query_selector_all(tweets_selector)
            logger.debug(f"当前视图找到 {len(tweets)} 条推文")
            
            if not tweets:
                logger.warning("没有找到推文，尝试滚动页面...")
                page.mouse.wheel(0, 500)
                page.wait_for_timeout(500)
                scroll_attempts += 1
                if scroll_attempts >= max_scroll_attempts:
                    logger.info(f"连续 {max_scroll_attempts} 次未找到推文，停止抓取")
                    break
                continue
            
            tweet_info_list = []
            for i, tweet in enumerate(tweets):
                try:
                    tweet_data = page.evaluate("""(tweet) => {
                        if (!document.contains(tweet)) return null;
                        
                        const rect = tweet.getBoundingClientRect();
                        const y = window.scrollY + rect.top;
                        
                        const timeLink = tweet.querySelector('a[role="link"] time');
                        const tweetUrl = timeLink ? timeLink.parentElement.href : '';
                        const tweetTimestamp = timeLink ? timeLink.getAttribute('datetime') : '';
                        
                        const userName = tweet.querySelector('[data-testid="User-Name"] a')?.innerText.trim() || '';
                        const userHandle = tweet.querySelector('[data-testid="User-Name"] a')?.getAttribute('href').replace('/', '@') || '';                        const tweetText = tweet.querySelector('[data-testid="tweetText"]')?.innerText.trim() || '';
                        
                        return {
                            url: tweetUrl,
                            userName: userName,
                            userHandle: userHandle,
                            text: tweetText.substring(0, 100),
                            timestamp: tweetTimestamp,
                            position: {
                                top: y,
                                bottom: y + rect.height,
                                height: rect.height
                            },
                            hasText: !!tweetText,
                            boundingBox: {
                                x: rect.left,
                                y: rect.top,
                                width: rect.width,
                                height: rect.height
                            }
                        };
                    }""", tweet)
                    
                    if not tweet_data or not tweet_data['url'] or not tweet_data['timestamp']:
                        continue
                    
                    # 时间处理：转换为北京时间和时间戳
                    utc_time = datetime.fromisoformat(tweet_data['timestamp'].replace("Z", "+00:00"))
                    beijing_time = utc_time + timedelta(hours=8)  # UTC+8
                    timestamp = int(utc_time.timestamp())  # Unix时间戳
                    
                    content_for_hash = f"{tweet_data['userName']}|{tweet_data['userHandle']}|{tweet_data['text']}|{tweet_data['timestamp']}"
                    tweet_hash = hashlib.md5(content_for_hash.encode()).hexdigest()
                    
                    tweet_data['hash'] = tweet_hash
                    tweet_data['element_index'] = i
                    
                    # 同时保存原始ISO格式(用于JSON保存)和MySQL兼容格式(用于数据库)
                    tweet_data['utc_time'] = tweet_data['timestamp']  # 保留原始UTC时间，ISO格式
                    tweet_data['beijing_time'] = beijing_time.isoformat() + "+08:00"  # 北京时间，ISO格式
                    
                    # 添加MySQL兼容的格式
                    tweet_data['utc_time_mysql'] = utc_time.strftime('%Y-%m-%d %H:%M:%S')  # MySQL兼容的UTC时间
                    tweet_data['beijing_time_mysql'] = beijing_time.strftime('%Y-%m-%d %H:%M:%S')  # MySQL兼容的北京时间
                    
                    tweet_data['unix_timestamp'] = timestamp  # 时间戳
                    tweet_data['processed'] = tweet_data['url'] in existing_data or tweet_data['url'] in newly_processed_tweets
                    tweet_data['is_old'] = utc_time < cutoff_time
                    
                    tweet_info_list.append(tweet_data)
                    
                except Exception as e:
                    logger.warning(f"分析推文 {i} 时出错: {e}")
            
            # 按位置排序
            tweet_info_list.sort(key=lambda x: x['position']['top'])
            
            # 筛选未处理且包含文本的推文
            unprocessed_tweets = [t for t in tweet_info_list if not t['processed'] and t['hasText']]
            
            # 检查是否有推文可处理
            if not unprocessed_tweets:
                logger.info(f"浏览器 #{serial_number} (采集者: @{user_handle}) 当前视图内所有推文已处理，滚动页面寻找新推文...")
                new_scroll_position = current_scroll_position + 600
                page.evaluate(f"window.scrollTo(0, {new_scroll_position})")
                page.wait_for_timeout(1000)
                last_scroll_position = new_scroll_position
                scroll_attempts += 1
                
                # 检查是否应该停止抓取
                if check_exit_conditions(processed_count, skipped_count, old_tweets_count, existing_data, current_scroll_position, stop_current_task, logger):
                    break
                
                if scroll_attempts >= max_scroll_attempts:
                    logger.info(f"浏览器 #{serial_number} (采集者: @{user_handle}) 连续 {max_scroll_attempts} 次未找到新推文，停止抓取")
                    break
                
                continue
            
            # 重置滚动尝试计数
            scroll_attempts = 0
            
            # 处理当前未处理的第一条推文
            tweet_to_process = unprocessed_tweets[0]
            tweet_element = tweets[tweet_to_process['element_index']]
            
            # 检查是否是48小时前的推文
            if tweet_to_process['is_old']:
                old_tweets_count += 1
                logger.info(f"浏览器 #{serial_number} (采集者: @{user_handle}) 发现48小时前的推文 ({old_tweets_count}/10): {tweet_to_process['userName']}: {tweet_to_process['text'][:30]}...")
                # 标记为已处理但不保存
                newly_processed_tweets[tweet_to_process['url']] = {'skipped': True, 'reason': 'too_old'}
                skipped_count += 1
                
                # 检查是否应该停止抓取
                if check_exit_conditions(processed_count, skipped_count, old_tweets_count, existing_data, current_scroll_position, stop_current_task, logger):
                    break
                    
                # 跳过此推文的剩余处理
                continue
            else:
                old_tweets_count = 0  # 重置计数器
            
            # 记录推文信息
            logger.info(f"浏览器 #{serial_number} (采集者: @{user_handle}) 处理推文 ({processed_count+1}):")
            logger.info(f"  - 用户: {tweet_to_process['userName']} ({tweet_to_process['userHandle']})")
            logger.info(f"  - 内容: {tweet_to_process['text'][:50]}...")
            logger.info(f"  - URL: {tweet_to_process['url']}")
            logger.info(f"  - UTC时间: {tweet_to_process['utc_time']}")
            logger.info(f"  - 北京时间: {tweet_to_process['beijing_time']}")
            
            # 滚动到推文位置
            target_y = tweet_to_process['position']['top'] - 150
            page.evaluate(f"window.scrollTo({{top: {target_y}, behavior: 'smooth'}})")
            page.wait_for_timeout(500)
            
            # 高亮显示当前处理的推文
            page.evaluate("""(tweet) => {
                if (!document.contains(tweet)) return false;
                tweet.style.backgroundColor = "rgba(255, 0, 0, 0.3)";
                tweet.style.boxShadow = "0 0 8px 2px rgba(255, 0, 0, 0.5)";
                tweet.style.transition = "background-color 0.5s, box-shadow 0.5s";
                
                setTimeout(() => {
                    if (document.contains(tweet)) {
                        tweet.style.backgroundColor = "";
                        tweet.style.boxShadow = "";
                    }
                }, 1000);
                return true;
            }""", tweet_element)
            
            logger.info(f"浏览器 #{serial_number} (采集者: @{user_handle}) 已将推文背景标记为红色，将在1秒后自动消失")
            page.wait_for_timeout(1000)
            
            # 保存到数据库
            if db_connection:
                save_to_crawl_info(db_connection, tweet_to_process, task_state, logger)
                save_to_tweet_content_details(db_connection, tweet_to_process, task_state, logger)
            
            # 保存推文数据
            tweet_for_saving = {
                'url': tweet_to_process['url'],
                'userName': tweet_to_process['userName'],
                'userHandle': tweet_to_process['userHandle'],
                'text': tweet_to_process['text'],
                'utc_time': tweet_to_process['utc_time'],
                'beijing_time': tweet_to_process['beijing_time'],
                'unix_timestamp': tweet_to_process['unix_timestamp'],
                'hash': tweet_to_process['hash'],
                'captured_at': datetime.now().isoformat(),
                'collector': {
                    'serial_number': serial_number,
                    'handle': user_handle
                }
            }
            
            # 将推文写入文件
            if write_tweet_to_file(tweet_for_saving, data_file, logger):
                newly_processed_tweets[tweet_to_process['url']] = tweet_for_saving
                processed_count += 1
                logger.info(f"浏览器 #{serial_number} (采集者: @{user_handle}) 成功保存推文 #{processed_count}")
            else:
                logger.warning(f"浏览器 #{serial_number} (采集者: @{user_handle}) 保存推文失败")
            
            # 检查是否应该停止抓取
            if check_exit_conditions(processed_count, skipped_count, old_tweets_count, existing_data, current_scroll_position, stop_current_task, logger):
                break
                
        except Exception as e:
            logger.error(f"浏览器 #{serial_number} (采集者: @{user_handle}) 获取或处理推文列表时出错: {e}")
            logger.error(traceback.format_exc())
            try:
                logger.info(f"浏览器 #{serial_number} (采集者: @{user_handle}) 尝试恢复到主页...")
                page.goto("https://x.com/home")
                safe_wait_for_load_state(page, "domcontentloaded", 10000)
                page.wait_for_timeout(3000)
            except Exception as nav_error:
                logger.error(f"浏览器 #{serial_number} (采集者: @{user_handle}) 恢复到主页失败: {nav_error}")
            scroll_attempts += 1
    
    if db_connection:
        db_connection.close()
        logger.info("数据库连接已关闭")
    
    logger.info(f"浏览器 #{serial_number} (采集者: @{user_handle}) 完成推文处理，共处理了 {processed_count} 条新推文，跳过了 {skipped_count} 条已处理或过时推文")
    return newly_processed_tweets

def connect_and_manage_page(ws_endpoint, task_state, close_when_done=True):
    serial_number = task_state.serial_number
    logger = task_state.logger
    data_file = task_state.data_file
    stop_current_task = task_state.stop_current_task
    
    target_url = "https://x.com/home"
    newly_processed_tweets = {}
    
    with sync_playwright() as p:
        try:
            browser = p.chromium.connect_over_cdp(ws_endpoint)
            logger.info(f"浏览器 #{serial_number} 已成功连接")
            
            context = browser.contexts[0] if browser.contexts else browser.new_context()
            logger.info(f"浏览器 #{serial_number} 已获取/创建浏览器上下文")
            
            # 获取并清理现有数据
            existing_data = clean_old_data(data_file, logger)
            
            # 分析时间间隔
            time_gaps = analyze_time_gaps(existing_data, logger)
            
            target_page = None
            for page in context.pages:
                if page.url.startswith(target_url):
                    target_page = page
                    logger.info(f"浏览器 #{serial_number} 找到已有目标页面: {page.url}")
                    break
            
            if not target_page:
                target_page = context.new_page()
                logger.info(f"浏览器 #{serial_number} 创建新页面并导航到: {target_url}")
                target_page.goto(target_url)
                safe_wait_for_load_state(target_page, "domcontentloaded")
                target_page.wait_for_timeout(1000)
            else:
                logger.info(f"浏览器 #{serial_number} 切换到已有页面并刷新")
                target_page.bring_to_front()
                target_page.reload()
                safe_wait_for_load_state(target_page, "domcontentloaded")
                logger.info(f"浏览器 #{serial_number} 等待页面内容加载...")
                target_page.wait_for_timeout(1000)
            
            # 获取当前用户信息
            user_info = get_user_info(target_page, logger)
            if user_info and user_info['userHandle'] != "Unknown":
                task_state.user_info = {
                    "displayName": user_info['displayName'],
                    "handle": user_info['userHandle']
                }
                logger.info(f"浏览器 #{serial_number} 当前用户: @{user_info['userHandle']} ({user_info['displayName']})")
            
            logger.info(f"浏览器 #{serial_number} 等待页面关键元素加载...")
            try:
                target_page.wait_for_selector("main nav", timeout=15000)
                logger.info(f"浏览器 #{serial_number} 导航栏元素已加载")
            except Exception as e:
                logger.warning(f"浏览器 #{serial_number} 导航栏元素加载失败: {e}")
                logger.info(f"浏览器 #{serial_number} 尝试继续执行...")
            
            try:
                a_tags = target_page.eval_on_selector_all(
                    "main nav div a[role='tab']",
                    """elements => elements.map(element => ({
                        href: element.href,
                        text: element.textContent.trim(),
                        className: element.className,
                        role: element.getAttribute('role') || '',
                        ariaSelected: element.getAttribute('aria-selected') || 'false'
                    }))"""
                )
                
                logger.info(f"浏览器 #{serial_number} 找到 {len(a_tags)} 个 role='tab' 的 <a> 标签")
                for i, a_tag in enumerate(a_tags, 1):
                    logger.debug(f"<a> 标签 {i}: text={a_tag['text']}, selected={a_tag['ariaSelected']}")
                    
                    if a_tag['text'] == "Following":
                        if a_tag['ariaSelected'] == "true":
                            logger.info(f"浏览器 #{serial_number} 'Following' 标签已选中，无需点击")
                        else:
                            logger.info(f"浏览器 #{serial_number} 'Following' 标签未选中，正在点击...")
                            selector = "main nav div a[role='tab']:has-text('Following')"
                            try:
                                target_page.wait_for_selector(selector, state="visible", timeout=10000)
                                is_clickable = target_page.eval_on_selector(
                                    selector,
                                    "element => element.offsetParent !== null && window.getComputedStyle(element).visibility === 'visible'"
                                )
                                if is_clickable:
                                    target_page.click(selector, timeout=10000)
                                    logger.info(f"浏览器 #{serial_number} 已点击 'Following' 标签")
                                    safe_wait_for_load_state(target_page, "domcontentloaded")
                                    target_page.wait_for_timeout(1000)
                                else:
                                    logger.warning(f"浏览器 #{serial_number} 'Following' 标签不可点击（可能被遮挡或不可见）")
                            except Exception as e:
                                logger.warning(f"浏览器 #{serial_number} 点击 'Following' 标签失败: {e}")
            except Exception as e:
                logger.warning(f"浏览器 #{serial_number} 获取标签列表失败: {e}")
            
            logger.info(f"浏览器 #{serial_number} 尝试将浏览器窗口置于最前端")
            target_page.bring_to_front()
            try:
                target_page.evaluate("""
                    () => {
                        window.focus();
                        window.moveTo(0, 0);
                    }
                """)
            except Exception as e:
                logger.warning(f"浏览器 #{serial_number} 将窗口置于前端失败: {e}")
            
            try:
                logger.info(f"浏览器 #{serial_number} 当前页面标题: {target_page.title()}")
            except:
                logger.warning(f"浏览器 #{serial_number} 无法获取页面标题")
                
            logger.info(f"浏览器 #{serial_number} 准备处理推文...")
            newly_processed_tweets = process_tweets(target_page, existing_data, stop_current_task, data_file, logger, task_state)
            
            if close_when_done:
                logger.info(f"浏览器 #{serial_number} 任务完成，关闭页面...")
                target_page.close()
            else:
                logger.info(f"浏览器 #{serial_number} 任务完成，保持页面打开状态")
            
        except Exception as e:
            logger.error(f"浏览器 #{serial_number} 操作失败: {e}")
            logger.error(traceback.format_exc())
        
        return newly_processed_tweets

def crawler_task(task_state):
    serial_number = task_state.serial_number
    logger = task_state.logger
    user_handle = task_state.user_info.get("handle", "Unknown")
    
    # 检查是否有正在运行的任务
    with task_state.task_lock:
        if task_state.current_task_start_time is not None:
            elapsed_time = (datetime.now() - task_state.current_task_start_time).total_seconds() / 60
            
            # 如果上一个任务运行时间超过30分钟，则强制停止
            if elapsed_time > 30:
                logger.warning(f"浏览器 #{serial_number} (采集者: @{user_handle}) 上一个任务已运行 {elapsed_time:.1f} 分钟，超过最大允许时间，强制停止")
                task_state.stop_current_task.set()
                if task_state.current_task_thread and task_state.current_task_thread.is_alive():
                    # 等待一定时间让任务自己结束
                    task_state.current_task_thread.join(10)
                task_state.current_task_start_time = None
            else:
                logger.info(f"浏览器 #{serial_number} (采集者: @{user_handle}) 上一个任务仍在运行 ({elapsed_time:.1f} 分钟)，跳过当前调度")
                return
    
    # 重置停止标志
    task_state.stop_current_task.clear()
    
    # 标记新任务开始
    with task_state.task_lock:
        task_state.current_task_start_time = datetime.now()
    
    # 启动爬虫任务
    def run_crawler():
        try:
            logger.info(f"浏览器 #{serial_number} 爬虫任务启动")
            ws_endpoint = get_browser_info(serial_number, logger)
            
            if ws_endpoint:
                logger.info(f"浏览器 #{serial_number} 获取 WebSocket 端点成功，开始管理浏览器")
                print(ws_endpoint)
                connect_and_manage_page(ws_endpoint, task_state)
            else:
                logger.error(f"浏览器 #{serial_number} 无法连接到浏览器，未获取到有效的 WebSocket 端点")
        except Exception as e:
            logger.error(f"浏览器 #{serial_number} 爬虫任务异常: {e}")
            logger.error(traceback.format_exc())
        finally:
            with task_state.task_lock:
                task_state.current_task_start_time = None
            user_handle = task_state.user_info.get("handle", "Unknown")
            logger.info(f"浏览器 #{serial_number} (采集者: @{user_handle}) 爬虫任务结束")
    
    # 在新线程中运行任务
    task_state.current_task_thread = Thread(target=run_crawler)
    task_state.current_task_thread.daemon = True
    task_state.current_task_thread.start()

def schedule_crawler_for_serial(serial_number):
    # 创建任务状态
    task_state = CrawlerTaskState(serial_number)
    logger = task_state.logger
    
    # 创建调度器
    scheduler = BackgroundScheduler()
    
    # 添加任务，每5分钟执行一次
    scheduler.add_job(
        crawler_task,
        trigger=IntervalTrigger(minutes=5),
        args=[task_state],
        id=f'twitter_crawler_{serial_number}',
        name=f'Twitter Crawler {serial_number}',
        replace_existing=True
    )
    
    # 处理程序退出
    def shutdown_gracefully(signum, frame):
        logger.info(f"浏览器 #{serial_number} 接收到退出信号，正在关闭调度器...")
        scheduler.shutdown()
        task_state.stop_current_task.set()
        if task_state.current_task_thread and task_state.current_task_thread.is_alive():
            task_state.current_task_thread.join(10)
        logger.info(f"浏览器 #{serial_number} 程序已退出")
        exit(0)
    
    # 注册信号处理
    signal.signal(signal.SIGINT, shutdown_gracefully)
    signal.signal(signal.SIGTERM, shutdown_gracefully)
    
    # 立即执行一次任务
    crawler_task(task_state)
    
    # 启动调度器
    scheduler.start()
    logger.info(f"浏览器 #{serial_number} 调度器已启动，每5分钟抓取一次推文")
    
    return scheduler, task_state

def run_crawler_process(serial_number):
    """在单独的进程中运行爬虫"""
    try:
        scheduler, task_state = schedule_crawler_for_serial(serial_number)
        
        # 保持主线程运行
        while True:
            time.sleep(1)
    except (KeyboardInterrupt, SystemExit):
        task_state.logger.info(f"浏览器 #{serial_number} 的爬虫进程收到退出信号")

def run_multiple_crawlers(serial_numbers, use_multiprocessing=True):
    """运行多个爬虫实例"""
    if use_multiprocessing:
        # 多进程模式
        processes = []
        for serial in serial_numbers:
            p = multiprocessing.Process(target=run_crawler_process, args=(serial,))
            p.start()
            processes.append(p)
            time.sleep(3)  # 稍微错开启动时间
        
        # 等待所有进程完成
        for p in processes:
            p.join()
    else:
        # 多线程模式
        schedulers = []
        task_states = []
        
        for serial in serial_numbers:
            scheduler, task_state = schedule_crawler_for_serial(serial)
            schedulers.append(scheduler)
            task_states.append(task_state)
            time.sleep(5)  # 稍微错开启动时间
        
        # 处理程序退出
        def shutdown_all_gracefully(signum, frame):
            print("接收到退出信号，正在关闭所有调度器...")
            for scheduler in schedulers:
                scheduler.shutdown()
            for task_state in task_states:
                task_state.stop_current_task.set()
                if task_state.current_task_thread and task_state.current_task_thread.is_alive():
                    task_state.current_task_thread.join(10)
            print("所有程序已退出")
            exit(0)
        
        # 注册信号处理
        signal.signal(signal.SIGINT, shutdown_all_gracefully)
        signal.signal(signal.SIGTERM, shutdown_all_gracefully)
        
        try:
            # 保持主线程运行
            while True:
                time.sleep(1)
        except (KeyboardInterrupt, SystemExit):
            shutdown_all_gracefully(None, None)

if __name__ == "__main__":
    # 设置序列号数组，可以根据需要修改
    serial_numbers = ['5', '6', '8', '9', '10', '11', '13', '14', '15']
    
    # 使用多进程运行多个爬虫
    run_multiple_crawlers(serial_numbers, use_multiprocessing=True)


