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
import random
import re
import time
import requests
import functools
from datetime import datetime, timedelta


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

# 缓存和频率限制
class APICache:
    def __init__(self):
        self.cache = {}  # 存储缓存数据
        self.last_request_time = 0  # 上次请求时间戳

    def get_with_rate_limit(self, key):
        """获取缓存并应用频率限制"""
        current_time = time.time()
        
        # 频率限制检查
        if current_time - self.last_request_time < 1:
            time_to_wait = 1 - (current_time - self.last_request_time)
            time.sleep(time_to_wait)
        
        # 更新最后请求时间
        self.last_request_time = time.time()
        
        # 检查缓存
        if key in self.cache:
            cache_entry = self.cache[key]
            if datetime.now() < cache_entry['expiry']:
                return cache_entry['data']
        
        return None
    
    def set(self, key, value, expiry_minutes=5):
        """设置缓存内容"""
        expiry_time = datetime.now() + timedelta(minutes=expiry_minutes)
        self.cache[key] = {
            'data': value,
            'expiry': expiry_time
        }

# 创建全局缓存实例
api_cache = APICache()

# 配置日志
def setup_logging(serial_number=None, module_name="tweet_detail_crawler"):
    log_dir = "logs"
    if not os.path.exists(log_dir):
        os.makedirs(log_dir)
    
    log_suffix = f"_{serial_number}" if serial_number else ""
    log_file = os.path.join(log_dir, f"{module_name}{log_suffix}.log")
    
    logger = logging.getLogger(f"{module_name}{log_suffix}")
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

def get_unprocessed_urls(connection, limit=10, browser_id=None, logger=None):
    """
    使用事务和行级锁获取并锁定未处理的URL
    """
    try:
        cursor = connection.cursor(dictionary=True)
        
        # 开启事务
        connection.start_transaction(isolation_level='READ COMMITTED')
        
        # 标记超过30分钟仍在处理中的URL为闲置状态（处理失败）
        reset_query = """
        UPDATE tweet_content_details
        SET processing_status = 'idle', 
            processing_browser_id = NULL
        WHERE processing_status = 'processing'
          AND processing_start_time < DATE_SUB(NOW(), INTERVAL 30 MINUTE)
        """
        cursor.execute(reset_query)
        
        # 查询并锁定未处理的URL
        query = """
        SELECT tweet_url, user_name, user_handle
        FROM tweet_content_details
        WHERE (content_detail_unix_timestamp IS NULL)
          AND (processing_status = 'idle' OR processing_status IS NULL)
        LIMIT %s
        FOR UPDATE
        """
        cursor.execute(query, (limit,))
        urls = cursor.fetchall()
        
        # 标记这些URL为正在处理
        if urls:
            current_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            placeholders = ', '.join(['%s'] * len(urls))
            url_list = [url['tweet_url'] for url in urls]
            
            update_query = f"""
            UPDATE tweet_content_details
            SET processing_status = 'processing',
                processing_start_time = %s,
                processing_browser_id = %s
            WHERE tweet_url IN ({placeholders})
            """
            
            cursor.execute(update_query, [current_time, browser_id] + url_list)
        
        # 提交事务
        connection.commit()
        
        if logger:
            logger.info(f"浏览器 #{browser_id} 从数据库锁定了 {len(urls)} 条URL进行处理")
            
        return urls
    except Error as e:
        # 回滚事务
        connection.rollback()
        if logger:
            logger.error(f"获取未处理URL失败: {e}")
        return []
    finally:
        cursor.close()

def update_tweet_details(connection, tweet_url, tweet_details, logger, is_failure=False):
    try:
        cursor = connection.cursor()
        
        # 当前时间（UTC和北京时间）
        current_utc = datetime.now(timezone.utc)
        current_beijing = current_utc + timedelta(hours=8)
        unix_timestamp = int(current_utc.timestamp())
        
        # 格式化时间为MySQL兼容格式
        utc_mysql_format = current_utc.strftime('%Y-%m-%d %H:%M:%S')
        beijing_mysql_format = current_beijing.strftime('%Y-%m-%d %H:%M:%S')
        
        if is_failure:
            # 如果爬取失败，更新状态为失败
            query = """
            UPDATE tweet_content_details
            SET content_detail_utc_time = %s,
                content_detail_beijing_time = %s,
                content_detail_unix_timestamp = %s,
                processing_status = 'failed'
            WHERE tweet_url = %s
            """
            params = [
                utc_mysql_format,
                beijing_mysql_format,
                unix_timestamp,
                tweet_url
            ]
            
            logger.info(f"推文爬取失败，更新状态为失败: {tweet_url}")
        else:
            # 从tweet_details中提取需要的数据
            main_tweet = tweet_details.get('tweet_data', {}).get('mainTweet', {})
            content_detail = json.dumps(tweet_details, ensure_ascii=False)
            content_preview = main_tweet.get('text', '')[:250] if main_tweet.get('text') else ''
            quoted_tweet_urls = json.dumps(tweet_details.get('quoted_tweet_urls', []), ensure_ascii=False)
            
            # 提取推文发布时间（如果存在）
            tweet_published_utc = None
            tweet_published_beijing = None
            tweet_published_timestamp = None
            
            if 'timestamp' in main_tweet:
                try:
                    # 假设timestamp是ISO格式
                    tweet_published_utc = datetime.fromisoformat(main_tweet['timestamp'].replace("Z", "+00:00"))
                    tweet_published_beijing = tweet_published_utc + timedelta(hours=8)
                    tweet_published_timestamp = int(tweet_published_utc.timestamp())
                    
                    # 格式化为MySQL兼容格式
                    tweet_published_utc_mysql = tweet_published_utc.strftime('%Y-%m-%d %H:%M:%S')
                    tweet_published_beijing_mysql = tweet_published_beijing.strftime('%Y-%m-%d %H:%M:%S')
                except Exception as e:
                    logger.warning(f"解析推文时间戳失败: {e}")
            
            # 更新数据库
            query = """
            UPDATE tweet_content_details
            SET content_preview = %s,
                content_detail = %s,
                content_detail_utc_time = %s,
                content_detail_beijing_time = %s,
                content_detail_unix_timestamp = %s,
                quoted_tweet_urls = %s,
                processing_status = 'completed'
            """
            
            params = [
                content_preview,
                content_detail,
                utc_mysql_format,
                beijing_mysql_format,
                unix_timestamp,
                quoted_tweet_urls
            ]
            
            # 如果有发布时间信息，也更新它
            if tweet_published_utc:
                query += """
                , tweet_published_utc_time = %s,
                  tweet_published_beijing_time = %s,
                  tweet_published_unix_timestamp = %s
                """
                params.extend([
                    tweet_published_utc_mysql,
                    tweet_published_beijing_mysql,
                    tweet_published_timestamp
                ])
            
            query += " WHERE tweet_url = %s"
            params.append(tweet_url)
            
            logger.info(f"推文爬取成功，更新完整内容并标记为已完成: {tweet_url}")
        
        cursor.execute(query, params)
        connection.commit()
        cursor.close()
        
        return True
    except Error as e:
        logger.error(f"更新推文详情失败: {e}")
        try:
            connection.rollback()
        except:
            pass
        return False

# 获取浏览器WebSocket端点（带缓存的版本）
def get_browser_info(serial_number, logger):
    # 使用序列号作为缓存键
    cache_key = f"browser_info_{serial_number}"
    
    # 尝试从缓存获取
    cached_result = api_cache.get_with_rate_limit(cache_key)
    if cached_result is not None:
        return cached_result
    
    # 如果缓存中没有，执行实际API请求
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
                    result = status_data["data"]["ws"]["puppeteer"]
                    # 缓存结果
                    api_cache.set(cache_key, result)
                    return result
                else:
                    logger.error(f"浏览器状态异常: {status_data['msg']}")
                    return None
                    
        logger.error(f"未找到序列号为 {serial_number} 的浏览器环境")
        return None
        
    except requests.RequestException as e:
        logger.error(f"API 请求失败: {e}")
        return None

def simulate_human_mouse_movement(page, duration=2):
    """模拟人类随机晃动鼠标"""
    print("🐭 开始模拟鼠标随机移动...")
    viewport = page.viewport_size
    if viewport is None:
        print("⚠️ 视口大小不可用，尝试获取窗口大小...")
        width = page.evaluate("window.innerWidth") or 1280
        height = page.evaluate("window.innerHeight") or 720
    else:
        width, height = viewport["width"], viewport["height"]
    print(f"ℹ️ 使用视口/窗口大小: {width}x{height}")
    start_x, start_y = width // 2, height // 2
    page.mouse.move(start_x, start_y)
    end_time = time.time() + duration
    while time.time() < end_time:
        target_x = random.randint(50, width - 50)
        target_y = random.randint(50, height - 50)
        page.mouse.move(target_x, target_y, steps=random.randint(5, 15))
        time.sleep(random.uniform(0.04, 0.1))
    print("🐭 鼠标随机移动完成")

def move_to_and_click(page, selector, button_name):
    """将鼠标移动到元素位置并点击"""
    print(f"👆 将鼠标移动到 '{button_name}' 并点击...")
    element = page.query_selector(selector)
    if element:
        box = element.bounding_box()
        if box:
            target_x = box["x"] + box["width"] / 2
            target_y = box["y"] + box["height"] / 2
            page.mouse.move(target_x, target_y, steps=10)
            time.sleep(random.uniform(0.02, 0.06))
            page.mouse.click(target_x, target_y)
            print(f"✅ 已点击 '{button_name}'")
            return True
    print(f"❌ 无法定位 '{button_name}' 的位置")
    return False

def simulate_natural_scrolling(page, duration=3, target_position=None):
    """模拟人类自然滚动浏览页面"""
    print(f"📜 模拟滚动浏览页面 ({duration} 秒)...")
    viewport_height = page.viewport_size["height"] if page.viewport_size else 720
    center_x = page.viewport_size["width"] // 2 if page.viewport_size else 640
    center_y = viewport_height // 2
    page.mouse.move(center_x, center_y, steps=5)
    end_time = time.time() + duration
    current_position = 0
    while time.time() < end_time:
        scroll_direction = -1 if random.random() < 0.1 else 1
        scroll_amount = random.randint(100, 300) * scroll_direction
        if target_position is not None:
            if (scroll_direction > 0 and current_position >= target_position) or \
               (scroll_direction < 0 and current_position <= 0):
                break
            if target_position > current_position:
                scroll_direction = 1
                scroll_amount = min(scroll_amount, target_position - current_position)
        page.mouse.wheel(0, scroll_amount)
        current_position += scroll_amount
        pause_time = random.uniform(0.2, 0.5)
        time.sleep(pause_time)
        if random.random() < 0.2:
            new_x = random.randint(center_x - 100, center_x + 100)
            new_y = random.randint(center_y - 100, center_y + 100)
            page.mouse.move(new_x, new_y, steps=5)
    print(f"✅ 滚动浏览完成")
    return current_position

def extract_tweet_id_from_url(url):
    """从 Twitter/X URL 中提取推文 ID"""
    pattern = r'/status/(\d+)'
    match = re.search(pattern, url)
    if match:
        return match.group(1)
    return None

def extract_username_from_url(url):
    """从 Twitter/X URL 中提取用户名"""
    pattern = r'(?:twitter|x)\.com/([^/]+)/status'
    match = re.search(pattern, url)
    if match:
        return match.group(1)
    return None

def extract_links_from_tweet_element(page):
    """提取推文中的所有链接"""
    print("🔍 提取当前页面中的所有链接...")
    links_data = page.evaluate(r"""
    () => {
        // 辅助函数：规范化链接
        const normalizeUrl = (url) => {
            if (!url) return null;
            // 如果是相对路径，添加域名
            if (url.startsWith('/')) {
                return 'https://x.com' + url;
            } 
            // 对于t.co短链接，保持原样
            return url;
        };
        
        // 查找所有文章元素
        const articles = document.querySelectorAll('article[data-testid="tweet"]');
        if (!articles.length) return { error: "没有找到推文元素" };
        
        // 存储所有链接
        const results = [];
        
        // 遍历每篇文章
        articles.forEach((article, index) => {
            // 提取所有a标签链接
            const links = article.querySelectorAll('a[href]');
            
            // 获取用户信息，用于标识链接来源
            const userNameElem = article.querySelector('div[data-testid="User-Name"]');
            let userName = "";
            let userHandle = "";
            if (userNameElem) {
                const nameSpan = userNameElem.querySelector('span');
                userName = nameSpan ? nameSpan.textContent.trim() : "";
                const handleElements = Array.from(userNameElem.querySelectorAll('div'));
                for (const elem of handleElements) {
                    const text = elem.textContent.trim();
                    if (text.includes('@')) {
                        userHandle = text;
                        break;
                    }
                }
            }
            
            // 检查是否是主推文
            const isMainTweet = article.getAttribute('tabindex') === '-1';
            
            // 遍历所有链接
            links.forEach(link => {
                const href = link.getAttribute('href');
                const normalizedUrl = normalizeUrl(href);
                if (!normalizedUrl) return;
                
                // 提取链接文本内容
                let linkText = link.textContent.trim();
                
                // 如果链接内有div标签，提取更细致的内容
                const divs = link.querySelectorAll('div');
                if (divs.length) {
                    const divTexts = Array.from(divs).map(div => div.textContent.trim()).filter(text => text);
                    if (divTexts.length) {
                        linkText = divTexts.join(' - ');
                    }
                }
                
                // 链接类型分类
                let linkType = 'general';
                if (normalizedUrl.includes('/status/')) {
                    linkType = 'tweet';
                } else if (normalizedUrl.includes('t.co/')) {
                    linkType = 'external';
                } else if (normalizedUrl.includes('/hashtag/')) {
                    linkType = 'hashtag';
                } else if (normalizedUrl.match(/\/(i\/lists|search)/)) {
                    linkType = 'platform'; 
                }
                
                results.push({
                    url: normalizedUrl,
                    text: linkText || '无文本描述',
                    type: linkType,
                    source: {
                        isMainTweet: isMainTweet,
                        articleIndex: index,
                        userName: userName,
                        userHandle: userHandle
                    }
                });
            });
        });
        
        return { links: results };
    }
    """)
    
    if 'error' in links_data:
        print(f"❌ 提取链接失败: {links_data['error']}")
        return []
    
    links = links_data.get('links', [])
    print(f"✅ 成功提取 {len(links)} 个链接")
    return links

def get_tweet_content(page):
    """获取当前页面的推文内容，使用tabindex='-1'准确找到主推文，并提取链接"""
    print("🔍 提取当前页面推文正文...")
    tweet_data = page.evaluate(r"""
    () => {
        // 辅助函数：规范化链接
        const normalizeUrl = (url) => {
            if (!url) return null;
            // 如果是相对路径，添加域名
            if (url.startsWith('/')) {
                return 'https://x.com' + url;
            } 
            // 对于t.co短链接，保持原样
            return url;
        };
        
        // 首先尝试使用tabindex="-1"找到主推文
        let mainArticle = document.querySelector('article[tabindex="-1"][data-testid="tweet"]');
        
        // 如果没有找到带tabindex="-1"的文章，退回到选择第一个文章
        if (!mainArticle) {
            console.log("未找到tabindex=-1的文章，尝试选择第一个文章");
            const articles = document.querySelectorAll('article[data-testid="tweet"]');
            if (!articles.length) return { error: "没有找到推文元素" };
            mainArticle = articles[0];
        } else {
            console.log("成功找到tabindex=-1的主文章");
        }
        
        const tweetTextElem = mainArticle.querySelector('[data-testid="tweetText"]');
        // 获取完整的文本内容，不省略
        const tweetText = tweetTextElem ? Array.from(tweetTextElem.childNodes)
            .map(node => {
                if (node.nodeType === Node.TEXT_NODE) return node.textContent;
                if (node.nodeType === Node.ELEMENT_NODE) {
                    // 处理链接、提及等元素
                    const linkTextContent = node.textContent;
                    if (linkTextContent) return linkTextContent;
                    // 处理表情符号和其他特殊元素
                    const imgAlt = node.querySelector('img')?.alt;
                    return imgAlt || '';
                }
                return '';
            })
            .join('') : "";
        
        const userNameElem = mainArticle.querySelector('div[data-testid="User-Name"]');
        let userName = "";
        let userHandle = "";
        if (userNameElem) {
            const nameSpan = userNameElem.querySelector('span');
            userName = nameSpan ? nameSpan.textContent.trim() : "";
            const handleElements = Array.from(userNameElem.querySelectorAll('div'));
            for (const elem of handleElements) {
                const text = elem.textContent.trim();
                if (text.includes('@')) {
                    userHandle = text;
                    break;
                }
            }
        }
        
        const timeElem = mainArticle.querySelector('time');
        const timestamp = timeElem ? timeElem.getAttribute('datetime') : "";
        
        const mediaContainer = mainArticle.querySelector('[data-testid="tweetPhoto"], [data-testid="videoPlayer"]');
        let mediaType = null;
        let mediaUrl = null;
        if (mediaContainer) {
            if (mediaContainer.getAttribute('data-testid') === 'tweetPhoto') {
                mediaType = 'image';
                const imgElement = mediaContainer.querySelector('img');
                mediaUrl = imgElement ? imgElement.src : null;
            } else {
                mediaType = 'video';
                const videoElement = mediaContainer.querySelector('video');
                mediaUrl = videoElement ? videoElement.src : null;
            }
        }
        
        // 提取所有链接
        const links = Array.from(mainArticle.querySelectorAll('a[href]')).map(link => {
            const href = link.getAttribute('href');
            const normalizedUrl = normalizeUrl(href);
            if (!normalizedUrl) return null;
            
            // 提取链接文本内容
            let linkText = link.textContent.trim();
            
            // 如果链接内有div标签，提取更细致的内容
            const divs = link.querySelectorAll('div');
            if (divs.length) {
                const divTexts = Array.from(divs).map(div => div.textContent.trim()).filter(text => text);
                if (divTexts.length) {
                    linkText = divTexts.join(' - ');
                }
            }
            
            // 链接类型分类
            let linkType = 'general';
            if (normalizedUrl.includes('/status/')) {
                linkType = 'tweet';
            } else if (normalizedUrl.includes('t.co/')) {
                linkType = 'external';
            } else if (normalizedUrl.includes('/hashtag/')) {
                linkType = 'hashtag';
            } else if (normalizedUrl.match(/\/(i\/lists|search)/)) {
                linkType = 'platform'; 
            }
            
            return {
                url: normalizedUrl,
                text: linkText || '无文本描述',
                type: linkType
            };
        }).filter(link => link !== null);
        
        // 检查是否有引用推文卡片
        const quoteCard = document.querySelector('div[role="link"][tabindex="0"]');
        let quotedTweetId = null;
        let quotedTweetUrl = null;
        
        if (quoteCard) {
            const quoteCardLink = quoteCard.querySelector('a[href*="/status/"]');
            if (quoteCardLink) {
                const href = quoteCardLink.getAttribute('href');
                if (href && href.includes('/status/')) {
                    quotedTweetUrl = href.startsWith('http') ? href : 'https://x.com' + href;
                    const match = /\/status\/(\d+)/.exec(quotedTweetUrl);
                    if (match) quotedTweetId = match[1];
                }
            }
        }
        
        return {
            userName,
            userHandle,
            text: tweetText,
            timestamp,
            media: mediaType ? {
                type: mediaType,
                url: mediaUrl
            } : null,
            url: window.location.href,
            foundWithTabIndex: !!document.querySelector('article[tabindex="-1"][data-testid="tweet"]'),
            quotedTweetId,
            quotedTweetUrl,
            links: links
        };
    }
    """)
    
    if 'error' in tweet_data:
        print(f"❌ 提取推文正文失败: {tweet_data['error']}")
    else:
        method = "tabindex=-1选择器" if tweet_data.get('foundWithTabIndex') else "第一篇文章"
        print(f"✅ 成功提取推文正文 (使用{method}) - 作者: {tweet_data.get('userName')} ({tweet_data.get('userHandle')})")
        if tweet_data.get('quotedTweetId'):
            print(f"🔄 发现引用的推文: {tweet_data.get('quotedTweetUrl')}")
        
        links = tweet_data.get('links', [])
        if links:
            print(f"🔗 发现 {len(links)} 个链接")
            for i, link in enumerate(links, 1):
                print(f"  {i}. [{link.get('type')}] {link.get('url')} - {link.get('text')}")
    
    return tweet_data

def click_article_and_get_details(page, article_index, is_author_reply=False):
    """点击指定的推文文章元素并获取详情页内容"""
    try:
        print(f"👆 尝试点击{'作者' if is_author_reply else ''}评论 #{article_index}...")
        
        # 使用JavaScript在页面上标记目标元素，使其更容易定位
        page.evaluate(f"""() => {{
            const articles = document.querySelectorAll('article[data-testid="tweet"]');
            if (articles.length > {article_index}) {{
                const targetArticle = articles[{article_index}];
                targetArticle.setAttribute('data-click-target', 'true');
                targetArticle.style.border = '2px solid rgba(29, 155, 240, 0.5)';
            }}
        }}""")
        
        # 获取目标元素
        target_element = page.query_selector('article[data-click-target="true"]')
        if not target_element:
            print("❌ 未找到目标评论元素")
            return None
            
        # 获取元素位置并点击
        box = target_element.bounding_box()
        if not box:
            print("❌ 无法获取元素位置")
            return None
            
        # 移动鼠标并点击评论文本区域 (避开按钮区域)
        target_x = box["x"] + box["width"] / 2
        target_y = box["y"] + box["height"] / 3  # 点击上部区域，更可能是文本而非按钮
        
        # 移除标记
        page.evaluate("""() => {
            const markedElement = document.querySelector('[data-click-target="true"]');
            if (markedElement) {
                markedElement.removeAttribute('data-click-target');
                markedElement.style.border = '';
            }
        }""")
        
        # 随机移动一下鼠标，更像人类操作
        random_x = target_x + random.randint(-20, 20)
        random_y = target_y + random.randint(-10, 10)
        page.mouse.move(random_x, random_y, steps=5)
        time.sleep(random.uniform(0.1, 0.3))
        
        # 最终移动到目标位置并点击
        page.mouse.move(target_x, target_y, steps=5)
        time.sleep(random.uniform(0.05, 0.15))
        page.mouse.click(target_x, target_y)
        
        print(f"⏳ 等待新页面加载...")
        
        # 等待页面跳转和加载
        try:
            page.wait_for_load_state("domcontentloaded", timeout=10000)
            page.wait_for_selector('article[data-testid="tweet"]', timeout=10000)
        except Exception as e:
            print(f"⚠️ 页面加载等待超时，但继续执行: {e}")
        
        # 给页面一些额外时间完全加载
        time.sleep(random.uniform(1.0, 2.0))
        
        # 提取新页面内容
        tweet_content = get_tweet_content(page)
        
        # 使用history API返回上一页
        print("🔙 使用history API返回上一页...")
        page.evaluate("window.history.back()")
        
        # 等待原页面恢复
        try:
            page.wait_for_load_state("domcontentloaded", timeout=10000)
            page.wait_for_selector('article[data-testid="tweet"]', timeout=10000)
        except Exception as e:
            print(f"⚠️ 返回原页面后加载等待超时，但继续执行: {e}")
        
        # 给页面一些时间恢复原状态
        time.sleep(random.uniform(1.0, 2.0))
        
        return tweet_content
        
    except Exception as e:
        print(f"❌ 点击评论获取详情失败: {e}")
        print(traceback.format_exc())
        return None

def get_tweet_and_comments(page, max_comments=100, max_scroll_rounds=20, original_author_handle=None):
    """获取推文详情页中的主推文和评论，检测作者的回复并处理 Show more 链接"""
    print("🔍 提取推文和评论信息...")
    tweet_data = page.evaluate(r"""
    (originalAuthorHandle) => {
        // 辅助函数：规范化链接
        const normalizeUrl = (url) => {
            if (!url) return null;
            // 如果是相对路径，添加域名
            if (url.startsWith('/')) {
                return 'https://x.com' + url;
            } 
            // 对于t.co短链接，保持原样
            return url;
        };
        
        const articles = document.querySelectorAll('article[data-testid="tweet"]');
        if (!articles.length) return { error: "没有找到推文元素" };
        const result = {
            mainTweet: null,
            replies: [],
            suggestions: []
        };
        const cellInnerDivs = document.querySelectorAll('div[data-testid="cellInnerDiv"]');
        let boundary = null;
        for (const div of cellInnerDivs) {
            const spans = Array.from(div.querySelectorAll('span'));
            const hasDiscoverMore = spans.some(span => 
                span.textContent && span.textContent.includes("Discover more"));
            const hasSourced = spans.some(span => 
                span.textContent && span.textContent.includes("Sourced from across X"));
            if (hasDiscoverMore && hasSourced) {
                boundary = div;
                break;
            }
        }
        
        // 首先尝试使用tabindex="-1"找到主推文
        const mainTweetArticle = document.querySelector('article[tabindex="-1"][data-testid="tweet"]');
        if (mainTweetArticle) {
            console.log("使用tabindex=-1找到主推文");
            // 提取主推文内容和具体处理...
            const tweetTextElem = mainTweetArticle.querySelector('[data-testid="tweetText"]');
            // 获取完整的文本内容，不省略
            const tweetText = tweetTextElem ? Array.from(tweetTextElem.childNodes)
                .map(node => {
                    if (node.nodeType === Node.TEXT_NODE) return node.textContent;
                    if (node.nodeType === Node.ELEMENT_NODE) {
                        // 处理链接、提及等元素
                        const linkTextContent = node.textContent;
                        if (linkTextContent) return linkTextContent;
                        // 处理表情符号和其他特殊元素
                        const imgAlt = node.querySelector('img')?.alt;
                        return imgAlt || '';
                    }
                    return '';
                })
                .join('') : "";
                
            const userNameElem = mainTweetArticle.querySelector('div[data-testid="User-Name"]');
            let userName = "";
            let userHandle = "";
            if (userNameElem) {
                const nameSpan = userNameElem.querySelector('span');
                userName = nameSpan ? nameSpan.textContent.trim() : "";
                const handleElements = Array.from(userNameElem.querySelectorAll('div'));
                for (const elem of handleElements) {
                    const text = elem.textContent.trim();
                    if (text.includes('@')) {
                        userHandle = text;
                        break;
                    }
                }
            }
            
            const timeElem = mainTweetArticle.querySelector('time');
            const timestamp = timeElem ? timeElem.getAttribute('datetime') : "";
            const mediaContainer = mainTweetArticle.querySelector('[data-testid="tweetPhoto"], [data-testid="videoPlayer"]');
            let mediaType = null;
            let mediaUrl = null;
            if (mediaContainer) {
                if (mediaContainer.getAttribute('data-testid') === 'tweetPhoto') {
                    mediaType = 'image';
                    const imgElement = mediaContainer.querySelector('img');
                    mediaUrl = imgElement ? imgElement.src : null;
                } else {
                    mediaType = 'video';
                    const videoElement = mainTweetArticle.querySelector('video');
                    mediaUrl = videoElement ? videoElement.src : null;
                }
            }
            
            // 提取主推文中的所有链接
            const mainTweetLinks = Array.from(mainTweetArticle.querySelectorAll('a[href]')).map(link => {
                const href = link.getAttribute('href');
                const normalizedUrl = normalizeUrl(href);
                if (!normalizedUrl) return null;
                
                // 提取链接文本内容
                let linkText = link.textContent.trim();
                
                // 如果链接内有div标签，提取更细致的内容
                const divs = link.querySelectorAll('div');
                if (divs.length) {
                    const divTexts = Array.from(divs).map(div => div.textContent.trim()).filter(text => text);
                    if (divTexts.length) {
                        linkText = divTexts.join(' - ');
                    }
                }
                
                // 链接类型分类
                let linkType = 'general';
                if (normalizedUrl.includes('/status/')) {
                    linkType = 'tweet';
                } else if (normalizedUrl.includes('t.co/')) {
                    linkType = 'external';
                } else if (normalizedUrl.includes('/hashtag/')) {
                    linkType = 'hashtag';
                } else if (normalizedUrl.match(/\/(i\/lists|search)/)) {
                    linkType = 'platform'; 
                }
                
                return {
                    url: normalizedUrl,
                    text: linkText || '无文本描述',
                    type: linkType
                };
            }).filter(link => link !== null);
            
            // 检查是否有引用推文卡片
            const quoteCard = mainTweetArticle.querySelector('div[role="link"][tabindex="0"]');
            let quotedTweetId = null;
            let quotedTweetUrl = null;
            
            if (quoteCard) {
                const quoteCardLink = quoteCard.querySelector('a[href*="/status/"]');
                if (quoteCardLink) {
                    const href = quoteCardLink.getAttribute('href');
                    if (href && href.includes('/status/')) {
                        quotedTweetUrl = href.startsWith('http') ? href : 'https://x.com' + href;
                        const match = /\/status\/(\d+)/.exec(quotedTweetUrl);
                        if (match) quotedTweetId = match[1];
                    }
                }
            }
            
            const showMoreElem = mainTweetArticle.querySelector('div[data-testid="tweet-text-show-more-link"]');
            let hasShowMore = false;
            if (showMoreElem) {
                const style = window.getComputedStyle(showMoreElem);
                hasShowMore = style.color === 'rgb(29, 155, 240)' && showMoreElem.textContent.includes('Show more');
            }
            
            result.mainTweet = {
                id: 0,
                userName,
                userHandle,
                text: tweetText,
                timestamp,
                media: mediaType ? {
                    type: mediaType,
                    url: mediaUrl
                } : null,
                hasShowMore: hasShowMore,
                isAuthorReply: false,
                quotedTweetId,
                quotedTweetUrl,
                links: mainTweetLinks
            };
        }
        
        // 处理回复和其他推文
        let isFirstBeforeBoundary = !result.mainTweet; // 如果已经找到主推文，就不需要再设置
        articles.forEach((article, index) => {
            // 如果已找到主推文且当前文章是主推文，则跳过
            if (result.mainTweet && article === mainTweetArticle) {
                return;
            }
            
            const tweetTextElem = article.querySelector('[data-testid="tweetText"]');
            // 获取完整的文本内容，不省略
            const tweetText = tweetTextElem ? Array.from(tweetTextElem.childNodes)
                .map(node => {
                    if (node.nodeType === Node.TEXT_NODE) return node.textContent;
                    if (node.nodeType === Node.ELEMENT_NODE) {
                        // 处理链接、提及等元素
                        const linkTextContent = node.textContent;
                        if (linkTextContent) return linkTextContent;
                        // 处理表情符号和其他特殊元素
                        const imgAlt = node.querySelector('img')?.alt;
                        return imgAlt || '';
                    }
                    return '';
                })
                .join('') : "";
                
            const userNameElem = article.querySelector('div[data-testid="User-Name"]');
            let userName = "";
            let userHandle = "";
            if (userNameElem) {
                const nameSpan = userNameElem.querySelector('span');
                userName = nameSpan ? nameSpan.textContent.trim() : "";
                const handleElements = Array.from(userNameElem.querySelectorAll('div'));
                for (const elem of handleElements) {
                    const text = elem.textContent.trim();
                    if (text.includes('@')) {
                        userHandle = text;
                        break;
                    }
                }
            }
            
            // 检查是否是原作者的回复
            const isAuthorReply = originalAuthorHandle && userHandle.includes(originalAuthorHandle);
            
            const timeElem = article.querySelector('time');
            const timestamp = timeElem ? timeElem.getAttribute('datetime') : "";
            const mediaContainer = article.querySelector('[data-testid="tweetPhoto"], [data-testid="videoPlayer"]');
            let mediaType = null;
            let mediaUrl = null;
            if (mediaContainer) {
                if (mediaContainer.getAttribute('data-testid') === 'tweetPhoto') {
                    mediaType = 'image';
                    const imgElement = mediaContainer.querySelector('img');
                    mediaUrl = imgElement ? imgElement.src : null;
                } else {
                    mediaType = 'video';
                    const videoElement = mediaContainer.querySelector('video');
                    mediaUrl = videoElement ? videoElement.src : null;
                }
            }
            const showMoreElem = article.querySelector('div[data-testid="tweet-text-show-more-link"]');
            let hasShowMore = false;
            if (showMoreElem) {
                const style = window.getComputedStyle(showMoreElem);
                hasShowMore = style.color === 'rgb(29, 155, 240)' && showMoreElem.textContent.includes('Show more');
            }
            
            // 提取回复中的所有链接
            const replyLinks = Array.from(article.querySelectorAll('a[href]')).map(link => {
                const href = link.getAttribute('href');
                const normalizedUrl = normalizeUrl(href);
                if (!normalizedUrl) return null;
                
                // 提取链接文本内容
                let linkText = link.textContent.trim();
                
                // 如果链接内有div标签，提取更细致的内容
                const divs = link.querySelectorAll('div');
                if (divs.length) {
                    const divTexts = Array.from(divs).map(div => div.textContent.trim()).filter(text => text);
                    if (divTexts.length) {
                        linkText = divTexts.join(' - ');
                    }
                }
                
                // 链接类型分类
                let linkType = 'general';
                if (normalizedUrl.includes('/status/')) {
                    linkType = 'tweet';
                } else if (normalizedUrl.includes('t.co/')) {
                    linkType = 'external';
                } else if (normalizedUrl.includes('/hashtag/')) {
                    linkType = 'hashtag';
                } else if (normalizedUrl.match(/\/(i\/lists|search)/)) {
                    linkType = 'platform'; 
                }
                
                return {
                    url: normalizedUrl,
                    text: linkText || '无文本描述',
                    type: linkType
                };
            }).filter(link => link !== null);
            
            // 检查评论是否包含引用推文，但我们不会递归处理评论中的引用
            const quoteCard = article.querySelector('div[role="link"][tabindex="0"]');
            let hasQuotedTweet = false;
            
            if (quoteCard) {
                const quoteCardLink = quoteCard.querySelector('a[href*="/status/"]');
                hasQuotedTweet = quoteCardLink !== null;
            }
            
            const tweetInfo = {
                id: index,
                userName,
                userHandle,
                text: tweetText,
                timestamp,
                media: mediaType ? {
                    type: mediaType,
                    url: mediaUrl
                } : null,
                hasShowMore: hasShowMore,
                isAuthorReply: isAuthorReply,
                hasQuotedTweet: hasQuotedTweet,
                links: replyLinks
            };
            
            if (boundary) {
                const position = article.compareDocumentPosition(boundary);
                if (position & Node.DOCUMENT_POSITION_FOLLOWING) {
                    if (isFirstBeforeBoundary) {
                        result.mainTweet = tweetInfo;
                        isFirstBeforeBoundary = false;
                    } else {
                        result.replies.push(tweetInfo);
                    }
                } else if (position & Node.DOCUMENT_POSITION_PRECEDING) {
                    result.suggestions.push(tweetInfo);
                }
            } else {
                const tabindex = article.getAttribute('tabindex');
                if ((index === 0 || tabindex === "-1") && isFirstBeforeBoundary) {
                    // 只有在还没找到主推文的情况下才设置
                    result.mainTweet = tweetInfo;
                    isFirstBeforeBoundary = false;
                } else {
                    result.replies.push(tweetInfo);
                }
            }
        });
        return result;
    }
    """, original_author_handle)
    
    # 其余代码与原函数相同
    initial_data = tweet_data
    all_replies = tweet_data.get('replies', [])
    seen_reply_keys = set()
    
    # 提取主推文作者ID，用于后续识别作者回复
    main_tweet = tweet_data.get('mainTweet', {})
    original_author = main_tweet.get('userHandle', '')
    if not original_author_handle and original_author:
        original_author_handle = original_author.replace('@', '')
        print(f"ℹ️ 主推文作者: {original_author_handle}")
    
    # 记录已处理的回复，使用更具体的标识符
    processed_replies = set()
    
    # 记录所有回复，用于避免重复
    for reply in all_replies:
        key = f"{reply.get('userName', '')}-{reply.get('userHandle', '')}-{reply.get('text', '')[:30]}"
        seen_reply_keys.add(key)
    
    scroll_count = 0
    stagnant_count = 0
    author_replies_with_show_more = []
    
    print(f"ℹ️ 初始评论数量: {len(all_replies)}")
    
    # 先处理已加载的回复
    for i, reply in enumerate(all_replies):
        if (reply.get('isAuthorReply', False) and 
            reply.get('hasShowMore', False)):
            
            # 创建回复的唯一标识符
            reply_id = f"{reply.get('userHandle', '')}-{reply.get('text', '')[:30]}"
            
            if reply_id not in processed_replies:
                author_replies_with_show_more.append((i + 1, reply, reply_id))
                print(f"🔎 发现作者({reply.get('userHandle', '')})的回复有Show more链接, 位置: {i+1}")
    
    # 处理找到的作者回复
    for index, reply, reply_id in author_replies_with_show_more:
        if reply_id in processed_replies:
            print(f"⏭️ 跳过已处理的回复: {reply_id}")
            continue
        
        print(f"🔍 处理作者回复 #{index}...")
        # 滚动到这个评论的位置
        scroll_to_comment = page.evaluate(f"""
        () => {{
            const articles = document.querySelectorAll('article[data-testid="tweet"]');
            if (articles.length > {index}) {{
                const targetArticle = articles[{index}];
                targetArticle.scrollIntoView({{ behavior: 'smooth', block: 'center' }});
                return true;
            }}
            return false;
        }}
        """)
        
        if scroll_to_comment:
            time.sleep(random.uniform(0.5, 1.0))
            # 点击评论并获取详情页内容
            detail_content = click_article_and_get_details(page, index, is_author_reply=True)
            
            if detail_content:
                # 只保留必要的信息：作者昵称、作者ID、正文和链接
                simplified_content = {
                    'userName': detail_content.get('userName', ''),
                    'userHandle': detail_content.get('userHandle', ''),
                    'text': detail_content.get('text', ''),
                    'links': detail_content.get('links', [])
                }
                reply['expandedContent'] = simplified_content
                print(f"✅ 成功获取并展开作者回复: {simplified_content.get('text', '')[:50]}...")
            else:
                print("⚠️ 未能获取展开的作者回复内容")
            
            # 标记这条具体的回复为已处理
            processed_replies.add(reply_id)
            time.sleep(random.uniform(1.0, 1.5))
    
    # 继续加载更多评论
    while len(all_replies) < max_comments and scroll_count < max_scroll_rounds:
        scroll_count += 1
        progress = min(100, int((len(all_replies) / max_comments) * 100))
        print(f"🔄 滚动 #{scroll_count}/{max_scroll_rounds} - 已获取 {len(all_replies)}/{max_comments} 条评论 ({progress}%)")
        
        scroll_duration = random.uniform(1.0, 2.0)
        simulate_natural_scrolling(page, duration=scroll_duration)
        
        wait_time = random.uniform(0.5, 1.0)
        print(f"⏱️ 等待新内容加载 ({wait_time:.1f}秒)...")
        time.sleep(wait_time)
        
        new_data = page.evaluate(r"""
        (originalAuthorHandle) => {
            // 辅助函数：规范化链接
            const normalizeUrl = (url) => {
                if (!url) return null;
                // 如果是相对路径，添加域名
                if (url.startsWith('/')) {
                    return 'https://x.com' + url;
                } 
                // 对于t.co短链接，保持原样
                return url;
            };
            
            const articles = document.querySelectorAll('article[data-testid="tweet"]');
            const result = {
                replies: []
            };
            const cellInnerDivs = document.querySelectorAll('div[data-testid="cellInnerDiv"]');
            let boundary = null;
            for (const div of cellInnerDivs) {
                const spans = Array.from(div.querySelectorAll('span'));
                const hasDiscoverMore = spans.some(span => 
                    span.textContent && span.textContent.includes("Discover more"));
                const hasSourced = spans.some(span => 
                    span.textContent && span.textContent.includes("Sourced from across X"));
                if (hasDiscoverMore && hasSourced) {
                    boundary = div;
                    break;
                }
            }
            
            // 找到主推文，以便跳过它
            const mainTweetArticle = document.querySelector('article[tabindex="-1"][data-testid="tweet"]');
            
            articles.forEach((article, index) => {
                // 跳过第一篇文章和主推文
                if (index === 0 || article === mainTweetArticle) return;
                
                if (boundary) {
                    const position = article.compareDocumentPosition(boundary);
                    if (!(position & Node.DOCUMENT_POSITION_FOLLOWING)) {
                        return;
                    }
                }
                
                const tweetTextElem = article.querySelector('[data-testid="tweetText"]');
                // 获取完整的文本内容，不省略
                const tweetText = tweetTextElem ? Array.from(tweetTextElem.childNodes)
                    .map(node => {
                        if (node.nodeType === Node.TEXT_NODE) return node.textContent;
                        if (node.nodeType === Node.ELEMENT_NODE) {
                            // 处理链接、提及等元素
                            const linkTextContent = node.textContent;
                            if (linkTextContent) return linkTextContent;
                            // 处理表情符号和其他特殊元素
                            const imgAlt = node.querySelector('img')?.alt;
                            return imgAlt || '';
                        }
                        return '';
                    })
                    .join('') : "";
                
                const userNameElem = article.querySelector('div[data-testid="User-Name"]');
                let userName = "";
                let userHandle = "";
                if (userNameElem) {
                    const nameSpan = userNameElem.querySelector('span');
                    userName = nameSpan ? nameSpan.textContent.trim() : "";
                    const handleElements = Array.from(userNameElem.querySelectorAll('div'));
                    for (const elem of handleElements) {
                        const text = elem.textContent.trim();
                        if (text.includes('@')) {
                            userHandle = text;
                            break;
                        }
                    }
                }
                
                // 检查是否是原作者的回复
                const isAuthorReply = originalAuthorHandle && userHandle.includes(originalAuthorHandle);
                
                const timeElem = article.querySelector('time');
                const timestamp = timeElem ? timeElem.getAttribute('datetime') : "";
                const mediaContainer = article.querySelector('[data-testid="tweetPhoto"], [data-testid="videoPlayer"]');
                let mediaType = null;
                let mediaUrl = null;
                if (mediaContainer) {
                    if (mediaContainer.getAttribute('data-testid') === 'tweetPhoto') {
                        mediaType = 'image';
                        const imgElement = mediaContainer.querySelector('img');
                        mediaUrl = imgElement ? imgElement.src : null;
                    } else {
                        mediaType = 'video';
                        const videoElement = mediaContainer.querySelector('video');
                        mediaUrl = videoElement ? videoElement.src : null;
                    }
                }
                
                // 提取回复中的所有链接
                const replyLinks = Array.from(article.querySelectorAll('a[href]')).map(link => {
                    const href = link.getAttribute('href');
                    const normalizedUrl = normalizeUrl(href);
                    if (!normalizedUrl) return null;
                    
                    // 提取链接文本内容
                    let linkText = link.textContent.trim();
                    
                    // 如果链接内有div标签，提取更细致的内容
                    const divs = link.querySelectorAll('div');
                    if (divs.length) {
                        const divTexts = Array.from(divs).map(div => div.textContent.trim()).filter(text => text);
                        if (divTexts.length) {
                            linkText = divTexts.join(' - ');
                        }
                    }
                    
                    // 链接类型分类
                    let linkType = 'general';
                    if (normalizedUrl.includes('/status/')) {
                        linkType = 'tweet';
                    } else if (normalizedUrl.includes('t.co/')) {
                        linkType = 'external';
                    } else if (normalizedUrl.includes('/hashtag/')) {
                        linkType = 'hashtag';
                    } else if (normalizedUrl.match(/\/(i\/lists|search)/)) {
                        linkType = 'platform'; 
                    }
                    
                    return {
                        url: normalizedUrl,
                        text: linkText || '无文本描述',
                        type: linkType
                    };
                }).filter(link => link !== null);
                
                const showMoreElem = article.querySelector('div[data-testid="tweet-text-show-more-link"]');
                let hasShowMore = false;
                if (showMoreElem) {
                    const style = window.getComputedStyle(showMoreElem);
                    hasShowMore = style.color === 'rgb(29, 155, 240)' && showMoreElem.textContent.includes('Show more');
                }
                
                // 检查评论是否包含引用推文
                const quoteCard = article.querySelector('div[role="link"][tabindex="0"]');
                let hasQuotedTweet = false;
                
                if (quoteCard) {
                    const quoteCardLink = quoteCard.querySelector('a[href*="/status/"]');
                    hasQuotedTweet = quoteCardLink !== null;
                }
                
                const tweetInfo = {
                    id: index + 1000 * Math.floor(Math.random() * 100),
                    userName,
                    userHandle,
                    text: tweetText,
                    timestamp,
                    media: mediaType ? {
                        type: mediaType,
                        url: mediaUrl
                    } : null,
                    hasShowMore: hasShowMore,
                    isAuthorReply: isAuthorReply,
                    hasQuotedTweet: hasQuotedTweet,
                    links: replyLinks
                };
                result.replies.push(tweetInfo);
            });
            return result;
        }
        """, original_author_handle)
        
        new_replies = new_data.get('replies', [])
        added_count = 0
        new_author_replies_with_show_more = []
        
        # 处理新加载的回复
        for i, reply in enumerate(new_replies):
            key = f"{reply.get('userName', '')}-{reply.get('userHandle', '')}-{reply.get('text', '')[:30]}"
            if key not in seen_reply_keys:
                # 这是新回复
                reply_index = len(all_replies) + added_count
                all_replies.append(reply)
                seen_reply_keys.add(key)
                added_count += 1
                
                # 检查是否是作者回复且有Show more
                if (reply.get('isAuthorReply', False) and 
                    reply.get('hasShowMore', False)):
                    
                    # 创建回复的唯一标识符
                    reply_id = f"{reply.get('userHandle', '')}-{reply.get('text', '')[:30]}"
                    
                    if reply_id not in processed_replies:
                        article_index = reply_index + 1  # +1因为索引0是主推文
                        new_author_replies_with_show_more.append((article_index, reply, reply_id))
                        print(f"🔎 发现新的作者({reply.get('userHandle', '')})回复有Show more链接, 位置: {article_index}")
                
                if len(all_replies) >= max_comments:
                    print(f"🎯 已达到目标评论数量 ({max_comments}条)，停止滚动")
                    break
        
        print(f"➕ 本轮新增 {added_count} 条评论，当前总计 {len(all_replies)} 条")
        
        # 处理新发现的作者回复
        for index, reply, reply_id in new_author_replies_with_show_more:
            if reply_id in processed_replies:
                print(f"⏭️ 跳过已处理的回复: {reply_id}")
                continue
                
            print(f"🔍 处理新发现的作者回复 #{index}...")
            # 滚动到这个评论的位置
            scroll_to_comment = page.evaluate(f"""
            () => {{
                const articles = document.querySelectorAll('article[data-testid="tweet"]');
                if (articles.length > {index}) {{
                    const targetArticle = articles[{index}];
                    targetArticle.scrollIntoView({{ behavior: 'smooth', block: 'center' }});
                    return true;
                }}
                return false;
            }}
            """)
            
            if scroll_to_comment:
                time.sleep(random.uniform(0.5, 1.0))
                # 点击评论并获取详情页内容
                detail_content = click_article_and_get_details(page, index, is_author_reply=True)
                
                if detail_content:
                    # 只保留必要的信息：作者昵称、作者ID、正文和链接
                    simplified_content = {
                        'userName': detail_content.get('userName', ''),
                        'userHandle': detail_content.get('userHandle', ''),
                        'text': detail_content.get('text', ''),
                        'links': detail_content.get('links', [])
                    }
                    reply['expandedContent'] = simplified_content
                    print(f"✅ 成功获取并展开作者回复: {simplified_content.get('text', '')[:50]}...")
                else:
                    print("⚠️ 未能获取展开的作者回复内容")
                
                # 标记这条具体的回复为已处理
                processed_replies.add(reply_id)
                time.sleep(random.uniform(1.0, 1.5))  # 增加返回后的等待时间，让页面更稳定
        
        if added_count == 0:
            stagnant_count += 1
            print(f"⚠️ 连续 {stagnant_count} 次滚动没有加载到新评论")
            if stagnant_count >= 3:
                print("🛑 可能已经到达评论底部，停止滚动")
                break
        else:
            stagnant_count = 0
            
        if len(all_replies) < max_comments and scroll_count < max_scroll_rounds:
            pause_time = random.uniform(0.3, 0.8)
            print(f"⏱️ 暂停 {pause_time:.2f} 秒...")
            time.sleep(pause_time)
    
    result = {
        'mainTweet': initial_data.get('mainTweet', None),
        'replies': all_replies,
        'suggestions': initial_data.get('suggestions', [])
    }
    
    if len(all_replies) >= max_comments:
        reason = f"已达到上限 ({max_comments}条)"
    elif stagnant_count >= 3:
        reason = "可能已到达评论底部"
    else:
        reason = f"已完成预定滚动轮次 ({max_scroll_rounds}轮)"
    
    print(f"✅ 评论提取完成: 共获取 {len(all_replies)} 条评论 ({reason})")
    return result

def navigate_to_quoted_tweet_and_return(page):
    """通过点击引用卡片导航到引用的推文，然后返回原始页面"""
    print("🔍 寻找并点击引用卡片...")
    
    # 记录原始页面URL和标题，用于验证返回
    original_url = page.url
    
    # 确保URL格式正确 - 修复可能的多余斜杠问题
    if "://" in original_url:
        protocol, rest = original_url.split("://", 1)
        rest = rest.replace("//", "/")  # 将多余的斜杠替换为单个斜杠
        original_url = f"{protocol}://{rest}"
    
    original_title = page.title()
    print(f"📍 原始URL: {original_url}")
    
    try:
        # 找到主推文
        tweet = page.query_selector('article[data-testid="tweet"][tabindex="-1"]')
        if not tweet:
            print("❌ 未找到主推文")
            return None
        
        # 使用JavaScript直接找到符合条件的引用卡片
        quote_card = page.evaluate("""() => {
            const tweet = document.querySelector('article[data-testid="tweet"][tabindex="-1"]');
            if (!tweet) return null;
            
            const potentialQuoteCards = Array.from(tweet.querySelectorAll('div[role="link"][tabindex="0"]'));
            
            // 过滤出不在a标签内的引用卡片
            const validQuoteCards = potentialQuoteCards.filter(card => {
                let parent = card.parentElement;
                while (parent && parent !== tweet) {
                    if (parent.tagName.toLowerCase() === 'a') {
                        return false; // 如果找到a标签作为祖先，则排除这个卡片
                    }
                    parent = parent.parentElement;
                }
                return true; // 如果没有a标签作为祖先，则保留这个卡片
            });
            
            return validQuoteCards.length > 0 ? validQuoteCards[0] : null;
        }""")
        
        if not quote_card:
            print("❌ 未找到有效的引用卡片（排除a标签内的卡片后）")
            return None
            
        # 打印引用卡片信息，便于调试
        quoted_username = page.evaluate("""() => {
            const tweet = document.querySelector('article[data-testid="tweet"][tabindex="-1"]');
            if (!tweet) return null;
            
            const potentialQuoteCards = Array.from(tweet.querySelectorAll('div[role="link"][tabindex="0"]'));
            
            // 过滤出不在a标签内的引用卡片
            const validQuoteCards = potentialQuoteCards.filter(card => {
                let parent = card.parentElement;
                while (parent && parent !== tweet) {
                    if (parent.tagName.toLowerCase() === 'a') {
                        return false;
                    }
                    parent = parent.parentElement;
                }
                return true;
            });
            
            if (validQuoteCards.length === 0) return null;
            
            const card = validQuoteCards[0];
            const username = card.querySelector('[data-testid="User-Name"] span');
            return username ? username.innerText : null;
        }""")
        
        if quoted_username:
            print(f"📍 引用的用户: {quoted_username}")
        
        # 检查是否有文本元素
        has_text = page.evaluate("""() => {
            const tweet = document.querySelector('article[data-testid="tweet"][tabindex="-1"]');
            if (!tweet) return false;
            
            const potentialQuoteCards = Array.from(tweet.querySelectorAll('div[role="link"][tabindex="0"]'));
            
            const validQuoteCards = potentialQuoteCards.filter(card => {
                let parent = card.parentElement;
                while (parent && parent !== tweet) {
                    if (parent.tagName.toLowerCase() === 'a') {
                        return false;
                    }
                    parent = parent.parentElement;
                }
                return true;
            });
            
            if (validQuoteCards.length === 0) return false;
            
            const card = validQuoteCards[0];
            const text = card.querySelector('[data-testid="tweetText"]');
            return text ? true : false;
        }""")
        
        if has_text:
            # 获取并打印文本预览
            text_preview = page.evaluate("""() => {
                const tweet = document.querySelector('article[data-testid="tweet"][tabindex="-1"]');
                if (!tweet) return "";
                
                const potentialQuoteCards = Array.from(tweet.querySelectorAll('div[role="link"][tabindex="0"]'));
                
                const validQuoteCards = potentialQuoteCards.filter(card => {
                    let parent = card.parentElement;
                    while (parent && parent !== tweet) {
                        if (parent.tagName.toLowerCase() === 'a') {
                            return false;
                        }
                        parent = parent.parentElement;
                    }
                    return true;
                });
                
                if (validQuoteCards.length === 0) return "";
                
                const card = validQuoteCards[0];
                const text = card.querySelector('[data-testid="tweetText"]');
                if (!text) return "";
                
                const content = text.innerText;
                return content.length > 50 ? content.substring(0, 50) + "..." : content;
            }""")
            print(f"📍 引用的内容: {text_preview}")
            print("👆 点击引用卡片文本元素...")
            
            # 通过JavaScript点击文本元素
            with page.expect_navigation(timeout=30000) as navigation_info:
                page.evaluate("""() => {
                    const tweet = document.querySelector('article[data-testid="tweet"][tabindex="-1"]');
                    if (!tweet) return;
                    
                    const potentialQuoteCards = Array.from(tweet.querySelectorAll('div[role="link"][tabindex="0"]'));
                    
                    const validQuoteCards = potentialQuoteCards.filter(card => {
                        let parent = card.parentElement;
                        while (parent && parent !== tweet) {
                            if (parent.tagName.toLowerCase() === 'a') {
                                return false;
                            }
                            parent = parent.parentElement;
                        }
                        return true;
                    });
                    
                    if (validQuoteCards.length === 0) return;
                    
                    const card = validQuoteCards[0];
                    const text = card.querySelector('[data-testid="tweetText"]');
                    if (text) {
                        text.click();
                    }
                }""")
        else:
            print("⚠️ 未找到文本元素，尝试点击整个引用卡片...")
            
            # 通过JavaScript点击整个卡片
            with page.expect_navigation(timeout=30000) as navigation_info:
                page.evaluate("""() => {
                    const tweet = document.querySelector('article[data-testid="tweet"][tabindex="-1"]');
                    if (!tweet) return;
                    
                    const potentialQuoteCards = Array.from(tweet.querySelectorAll('div[role="link"][tabindex="0"]'));
                    
                    const validQuoteCards = potentialQuoteCards.filter(card => {
                        let parent = card.parentElement;
                        while (parent && parent !== tweet) {
                            if (parent.tagName.toLowerCase() === 'a') {
                                return false;
                            }
                            parent = parent.parentElement;
                        }
                        return true;
                    });
                    
                    if (validQuoteCards.length === 0) return;
                    
                    const card = validQuoteCards[0];
                    card.click();
                }""")
        
        # 获取新页面URL
        new_url = page.url
        print(f"🎯 导航到引用推文: {new_url}")
        
        # 等待引用推文页面加载
        try:
            page.wait_for_selector('[data-testid="tweet"]', timeout=20000)
            print("✅ 引用推文页面加载成功")
        except Exception as e:
            print(f"⚠️ 等待引用推文页面加载超时: {e}")
        
        # 给页面一点时间完全加载
        import time
        time.sleep(2)
        
        # 直接导航回原始页面，不使用历史API
        print(f"🔙 直接导航回原始页面: {original_url}")
        page.goto(original_url, wait_until="domcontentloaded", timeout=30000)
        
        # 等待原始页面加载
        try:
            page.wait_for_selector('article[data-testid="tweet"]', timeout=20000)
            print("✅ 成功返回原始页面")
        except Exception as e:
            print(f"⚠️ 等待原始页面加载超时: {e}")
        
        # 返回引用推文的URL
        return new_url
        
    except Exception as e:
        print(f"❌ 导航到引用推文时出错: {str(e)}")
        import traceback
        print(traceback.format_exc())
        
        # 确保我们返回原始页面，即使发生错误
        try:
            if page.url != original_url:
                print(f"🔄 发生错误后强制返回原始页面: {original_url}")
                page.goto(original_url, wait_until="domcontentloaded", timeout=30000)
        except:
            print("❌ 尝试返回原始页面失败")
        
        return None

def scrape_tweet_with_quoted_content(page, url, current_depth=0, max_depth=3, visited_urls=None, max_comments=100):
    """递归爬取推文及其引用推文，通过点击卡片来处理引用推文"""
    if visited_urls is None:
        visited_urls = set()
    
    if url in visited_urls:
        print(f"🔄 已爬取过该URL: {url}, 跳过...")
        return None
    
    if current_depth >= max_depth:
        print(f"🛑 已达到最大深度 ({max_depth}) 对于URL: {url}")
        return None
    
    visited_urls.add(url)
    
    print(f"\n{'='*20} 深度 {current_depth} {'='*20}")
    print(f"🔍 爬取推文: {url}")
    
    # 导航到推文页面
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_selector('article', timeout=30000)
        print(f"✅ 页面加载成功: {url}")
    except Exception as e:
        print(f"❌ 页面加载失败: {str(e)}")
        return None
    
    # 等待页面稳定
    time.sleep(3)
    
    # 在递归的入口层(0层)检查tabindex='-1'的article前面是否有其他article
    if current_depth == 0:
        has_articles_before_main = page.evaluate("""
        () => {
            const mainArticle = document.querySelector('article[tabindex="-1"][data-testid="tweet"]');
            if (!mainArticle) return false; // 如果没有找到主推文就不判断
            
            // 查找所有推文article
            const allArticles = Array.from(document.querySelectorAll('article[data-testid="tweet"]'));
            
            // 获取主推文的索引
            const mainIndex = allArticles.indexOf(mainArticle);
            
            // 如果主推文前面有其他article，返回true
            return mainIndex > 0;
        }
        """)
        
        if has_articles_before_main:
            print("❌ 检测到主推文(tabindex='-1')前面有其他推文，这可能不是原始推文页面，递归终止")
            return None
    
    # 1. 通过点击方式获取引用推文URL
    quoted_tweet_url = navigate_to_quoted_tweet_and_return(page)
    quoted_tweet_data = None
    
    # 2. 如果有引用推文，递归处理
    if quoted_tweet_url and quoted_tweet_url != url:  # 避免自引用
        print(f"📦 递归爬取引用的推文: {quoted_tweet_url} (当前深度: {current_depth})")
        quoted_tweet_data = scrape_tweet_with_quoted_content(
            page,
            quoted_tweet_url,
            current_depth + 1, 
            max_depth,
            visited_urls,
            max_comments
        )
        
        # 递归后确保返回原始页面
        try:
            print(f"🔙 返回到原始推文页面: {url}")
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_selector('article', timeout=30000)
            time.sleep(2)  # 给页面时间加载
        except Exception as e:
            print(f"⚠️ 返回原始页面时出错: {str(e)}")
    
    # 3. 获取当前推文和评论，包括评论区连集
    author_handle = extract_username_from_url(url)
    tweet_data = get_tweet_and_comments(page, max_comments=max_comments, max_scroll_rounds=10, original_author_handle=author_handle)
    
    # 4. 如果有引用推文数据，添加到结果中
    if quoted_tweet_data and tweet_data and 'mainTweet' in tweet_data:
        tweet_data['mainTweet']['quotedTweetData'] = quoted_tweet_data
        tweet_data['mainTweet']['quotedTweetUrl'] = quoted_tweet_url
        tweet_data['mainTweet']['quotedTweetId'] = extract_tweet_id_from_url(quoted_tweet_url)
    
    return tweet_data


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
    
    # 同时打印和返回结果
    output = "\n".join(result)
    print(output)
    return output


def connect_and_scrape_tweet_thread(ws_endpoint, tweet_url, max_comments=100, max_depth=3):
    with sync_playwright() as p:
        try:
            browser = p.chromium.connect_over_cdp(ws_endpoint)
            print(f"✅ 已成功连接到浏览器")
            
            context = browser.contexts[0] if browser.contexts else browser.new_context()
            print(f"✅ 已获取/创建浏览器上下文")
            
            # 始终创建新页面
            target_page = context.new_page()
            print(f"✨ 创建新页面")
            
            # 识别推文ID和作者
            tweet_id = extract_tweet_id_from_url(tweet_url)
            author = extract_username_from_url(tweet_url)
            
            print(f"🔍 开始爬取 {author} 的推文 (ID: {tweet_id})")
            
            # 使用新的函数爬取推文及其引用
            result = scrape_tweet_with_quoted_content(target_page, tweet_url, max_depth=max_depth, max_comments=max_comments)
            
            # 滚动回顶部并关闭页面
            print("⬆️ 滚动回顶部...")
            target_page.evaluate("window.scrollTo(0, 0)")
            time.sleep(random.uniform(0.5, 1.0))
            
            simulate_human_mouse_movement(target_page, duration=1)
            
            # 关闭页面
            print("👋 关闭页面...")
            target_page.close()
            
            # 检查是否有有效的爬取结果
            if result is None:
                return {
                    "tweet_data": None,
                    "quoted_tweet_urls": [],
                    "status": "failed",
                    "error": "检测到主推文前面有其他推文，可能不是原始推文页面"
                }
            
            # 收集引用推文URL列表
            quoted_tweet_urls = []
            
            # 递归收集引用推文URL
            def collect_quoted_urls(tweet_data, urls_list):
                if not tweet_data or 'mainTweet' not in tweet_data:
                    return
                
                main_tweet = tweet_data.get('mainTweet')
                if main_tweet and main_tweet.get('quotedTweetUrl'):
                    quoted_url = main_tweet.get('quotedTweetUrl')
                    if quoted_url not in urls_list:
                        urls_list.append(quoted_url)
                
                # 递归处理嵌套引用
                if main_tweet and main_tweet.get('quotedTweetData'):
                    collect_quoted_urls(main_tweet.get('quotedTweetData'), urls_list)
            
            collect_quoted_urls(result, quoted_tweet_urls)
            
            # 返回结果和引用URL列表
            return {
                "tweet_data": result,
                "quoted_tweet_urls": quoted_tweet_urls,
                "status": "success"
            }
            
        except Exception as e:
            print(f"❌ 操作失败: {e}")
            print(f"📋 详细错误堆栈: {traceback.format_exc()}")
            return {
                "tweet_data": None,
                "quoted_tweet_urls": [],
                "status": "error",
                "error": str(e)
            }
# 打印推文信息（用于调试）
def print_tweet_info(tweet_data):
    main_tweet = tweet_data.get("mainTweet", {})
    
    output = [
        "===== 主推文信息 =====",
        f"用户: {main_tweet.get('userName', 'Unknown')} (@{main_tweet.get('userHandle', 'Unknown')})",
        f"内容: {main_tweet.get('text', 'No text')[:100]}...",
        f"时间: {main_tweet.get('timestamp', 'Unknown time')}"
    ]
    
    replies = tweet_data.get("replies", [])
    output.append(f"\n===== 回复 ({len(replies)}) =====")
    
    for i, reply in enumerate(replies[:5], 1):  # 仅显示前5条回复
        output.append(f"{i}. {reply.get('userName', 'Unknown')}: {reply.get('text', 'No text')[:50]}...")
    
    if len(replies) > 5:
        output.append(f"... 还有 {len(replies) - 5} 条回复 ...")
    
    return "\n".join(output)

# 爬虫任务状态类
class DetailCrawlerTaskState:
    def __init__(self, serial_number):
        self.serial_number = serial_number
        self.current_task_lock = Lock()
        self.current_task_start_time = None
        self.stop_current_task = Event()
        self.current_task_thread = None
        self.logger = setup_logging(serial_number, "tweet_detail_crawler")
        self.current_url = None
        self.processed_count = 0
        self.failed_count = 0

# 单个URL的爬取任务
def crawl_single_url(task_state, url_info, db_connection=None):
    serial_number = task_state.serial_number
    logger = task_state.logger
    
    tweet_url = url_info['tweet_url']
    logger.info(f"浏览器 #{serial_number} 开始处理URL: {tweet_url}")
    
    task_state.current_url = tweet_url
    
    # 获取浏览器WebSocket端点
    ws_endpoint = get_browser_info(serial_number, logger)
    if not ws_endpoint:
        logger.error(f"浏览器 #{serial_number} 无法获取WebSocket端点，跳过URL: {tweet_url}")
        task_state.failed_count += 1
        return False
    
    try:
        # 开始爬取
        logger.info(f"浏览器 #{serial_number} 开始爬取URL: {tweet_url}")
        
        # 调用你的爬取函数
        result = connect_and_scrape_tweet_thread(ws_endpoint, tweet_url, max_comments=30, max_depth=3)
        
        if not result or result.get("status") != "success":
            logger.error(f"浏览器 #{serial_number} 爬取失败: {tweet_url}")
            # 即使失败也更新数据库中的时间戳
            if db_connection:
                success = update_tweet_details(db_connection, tweet_url, None, logger, is_failure=True)
                if success:
                    task_state.processed_count += 1
                    logger.info(f"浏览器 #{serial_number} 成功更新数据库时间戳（爬取失败）: {tweet_url}")
                else:
                    task_state.failed_count += 1
                    logger.error(f"浏览器 #{serial_number} 数据库更新失败（爬取失败后）: {tweet_url}")
            task_state.failed_count += 1
            return False
        
        # 打印结果摘要
        if "tweet_data" in result:
            logger.info(f"浏览器 #{serial_number} 爬取成功: {tweet_url}")
            tweet_info = print_tweet_info(result["tweet_data"])
            logger.info(f"推文信息概览:\n{tweet_info}")
            
            # 打印引用推文列表
            quoted_urls = result.get("quoted_tweet_urls", [])
            if quoted_urls:
                logger.info(f"引用推文URL列表 ({len(quoted_urls)}):")
                for i, quoted_url in enumerate(quoted_urls[:5], 1):
                    logger.info(f"  {i}. {quoted_url}")
                if len(quoted_urls) > 5:
                    logger.info(f"  ... 还有 {len(quoted_urls) - 5} 个URL ...")
            
            # 更新数据库
            if db_connection:
                success = update_tweet_details(db_connection, tweet_url, result, logger, is_failure=False)
                if success:
                    task_state.processed_count += 1
                    logger.info(f"浏览器 #{serial_number} 成功更新数据库: {tweet_url}")
                else:
                    task_state.failed_count += 1
                    logger.error(f"浏览器 #{serial_number} 数据库更新失败: {tweet_url}")
            else:
                logger.warning(f"浏览器 #{serial_number} 无可用数据库连接，跳过保存: {tweet_url}")
                task_state.processed_count += 1  # 虽然没有保存到数据库，但爬取是成功的
                
            return True
        else:
            logger.error(f"浏览器 #{serial_number} 爬取结果无效: {tweet_url}")
            # 即使返回无效结果也更新时间戳
            if db_connection:
                success = update_tweet_details(db_connection, tweet_url, None, logger, is_failure=True)
                if success:
                    logger.info(f"浏览器 #{serial_number} 成功更新数据库时间戳（爬取结果无效）: {tweet_url}")
                else:
                    logger.error(f"浏览器 #{serial_number} 数据库更新失败（爬取结果无效后）: {tweet_url}")
            task_state.failed_count += 1
            return False
    
    except Exception as e:
        logger.error(f"浏览器 #{serial_number} 爬取过程异常: {e}")
        logger.error(traceback.format_exc())
        # 发生异常也更新时间戳
        if db_connection:
            try:
                success = update_tweet_details(db_connection, tweet_url, None, logger, is_failure=True)
                if success:
                    logger.info(f"浏览器 #{serial_number} 成功更新数据库时间戳（爬取异常）: {tweet_url}")
                else:
                    logger.error(f"浏览器 #{serial_number} 数据库更新失败（爬取异常后）: {tweet_url}")
            except Exception as db_error:
                logger.error(f"浏览器 #{serial_number} 更新数据库时出现二次异常: {db_error}")
        task_state.failed_count += 1
        return False
    finally:
        task_state.current_url = None

def detail_crawler_task(task_state, shared_url_queue=None, shared_lock=None):
    serial_number = task_state.serial_number
    logger = task_state.logger
    
    # 检查是否有正在运行的任务
    with task_state.current_task_lock:
        if task_state.current_task_start_time is not None:
            elapsed_time = (datetime.now() - task_state.current_task_start_time).total_seconds() / 60
            
            # 如果上一个任务运行时间超过30分钟，则强制停止
            if elapsed_time > 30:
                logger.warning(f"浏览器 #{serial_number} 上一个任务已运行 {elapsed_time:.1f} 分钟，超过最大允许时间，强制停止")
                task_state.stop_current_task.set()
                if task_state.current_task_thread and task_state.current_task_thread.is_alive():
                    task_state.current_task_thread.join(10)
                task_state.current_task_start_time = None
            else:
                logger.info(f"浏览器 #{serial_number} 上一个任务仍在运行 ({elapsed_time:.1f} 分钟)，跳过当前调度")
                return
    
    # 重置停止标志
    task_state.stop_current_task.clear()
    
    # 标记新任务开始
    with task_state.current_task_lock:
        task_state.current_task_start_time = datetime.now()
    
    # 启动爬虫任务
    def run_crawler():
        try:
            logger.info(f"浏览器 #{serial_number} 爬虫任务启动")
            
            # 建立数据库连接
            db_connection = get_db_connection(logger)
            if not db_connection:
                logger.error(f"浏览器 #{serial_number} 无法连接到数据库，任务终止")
                return
            
            # 不再使用共享队列，直接从数据库获取任务
            # 这样可以确保每个URL只被一个浏览器处理
            urls_to_process = get_unprocessed_urls(db_connection, limit=5, browser_id=serial_number, logger=logger)
            
            for url_info in urls_to_process:
                if task_state.stop_current_task.is_set():
                    break
                    
                success = crawl_single_url(task_state, url_info, db_connection)
                
                # 随机等待5-10秒，避免请求过于频繁
                wait_time = random.uniform(5, 10)
                logger.info(f"浏览器 #{serial_number} 等待 {wait_time:.1f} 秒后继续...")
                time.sleep(wait_time)
            
            # 关闭数据库连接
            if db_connection.is_connected():
                db_connection.close()
                logger.info(f"浏览器 #{serial_number} 数据库连接已关闭")
            
        except Exception as e:
            logger.error(f"浏览器 #{serial_number} 爬虫任务异常: {e}")
            logger.error(traceback.format_exc())
        finally:
            with task_state.current_task_lock:
                task_state.current_task_start_time = None
            logger.info(f"浏览器 #{serial_number} 爬虫任务结束，处理成功: {task_state.processed_count}，失败: {task_state.failed_count}")
    
    # 在新线程中运行任务
    task_state.current_task_thread = Thread(target=run_crawler)
    task_state.current_task_thread.daemon = True
    task_state.current_task_thread.start()

def schedule_detail_crawler(serial_number, shared_url_queue=None, shared_lock=None):
    # 创建任务状态
    task_state = DetailCrawlerTaskState(serial_number)
    logger = task_state.logger
    
    # 创建调度器
    scheduler = BackgroundScheduler()
    
    # 添加任务，每20秒执行一次，增加时间间隔减少资源争用
    scheduler.add_job(
        detail_crawler_task,
        trigger=IntervalTrigger(seconds=20),
        args=[task_state, None, None],  # 不再传递共享队列和锁
        id=f'tweet_detail_crawler_{serial_number}',
        name=f'Tweet Detail Crawler {serial_number}',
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
    detail_crawler_task(task_state, None, None)
    
    # 启动调度器
    scheduler.start()
    logger.info(f"浏览器 #{serial_number} 调度器已启动，每20s抓取一次推文详情")
    
    return scheduler, task_state

# 填充URL队列
def fill_url_queue(queue, lock, logger, limit=20):
    try:
        db_connection = get_db_connection(logger)
        if not db_connection:
            logger.error("无法连接到数据库，跳过URL队列填充")
            return 0
        
        urls = get_unprocessed_urls(db_connection, limit=limit, logger=logger)
        db_connection.close()
        
        count = 0
        with lock:
            for url_info in urls:
                queue.put(url_info)
                count += 1
        
        logger.info(f"已将 {count} 条URL添加到共享队列")
        return count
    except Exception as e:
        logger.error(f"填充URL队列时出错: {e}")
        logger.error(traceback.format_exc())
        return 0

# 多进程爬虫进程
def run_detail_crawler_process(serial_number):
    """在单独的进程中运行爬虫"""
    try:
        # 创建该进程的日志记录器
        logger = setup_logging(serial_number, "tweet_detail_crawler")
        logger.info(f"浏览器 #{serial_number} 的爬虫进程已启动")
        
        # 启动调度器，不使用共享队列
        scheduler, task_state = schedule_detail_crawler(serial_number)
        
        # 保持主线程运行
        while True:
            time.sleep(1)
    except (KeyboardInterrupt, SystemExit):
        logger.info(f"浏览器 #{serial_number} 的爬虫进程收到退出信号")
        scheduler.shutdown()
        task_state.stop_current_task.set()
        if task_state.current_task_thread and task_state.current_task_thread.is_alive():
            task_state.current_task_thread.join(10)
        logger.info(f"浏览器 #{serial_number} 的爬虫进程已退出")

def run_detail_crawlers_threaded(serial_numbers):
    """使用多线程运行多个爬虫实例"""
    # 创建主日志记录器
    main_logger = setup_logging(module_name="tweet_detail_main")
    main_logger.info(f"启动多线程推文详情爬虫，浏览器列表: {serial_numbers}")
    
    # 创建调度器和任务状态
    schedulers = []
    task_states = []
    
    for serial in serial_numbers:
        # 不再使用共享队列和锁
        scheduler, task_state = schedule_detail_crawler(serial, None, None)
        schedulers.append(scheduler)
        task_states.append(task_state)
        time.sleep(1)  # 稍微错开启动时间
    
    # 处理程序退出
    def shutdown_all_gracefully(signum, frame):
        main_logger.info("接收到退出信号，正在关闭所有调度器...")
        for scheduler in schedulers:
            scheduler.shutdown()
        for task_state in task_states:
            task_state.stop_current_task.set()
            if task_state.current_task_thread and task_state.current_task_thread.is_alive():
                task_state.current_task_thread.join(10)
        main_logger.info("所有程序已退出")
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


# 运行多个爬虫实例
def run_multiple_detail_crawlers(serial_numbers, use_multiprocessing=True):
    """运行多个爬虫实例，可选择使用多进程或多线程"""
    if use_multiprocessing:
        # 多进程模式
        processes = []
        for serial in serial_numbers:
            p = multiprocessing.Process(target=run_detail_crawler_process, args=(serial,))
            p.start()
            processes.append(p)
            time.sleep(3)  # 稍微错开启动时间
        
        # 等待所有进程完成
        for p in processes:
            p.join()
    else:
        # 多线程模式
        run_detail_crawlers_threaded(serial_numbers)

if __name__ == "__main__":
    # 设置序列号数组，可以根据需要修改
    serial_numbers = ["5", "6", "8", "9", "10", "11", "13", "14", "15"]

    # 使用多进程运行多个爬虫（也可以设置为False使用多线程）
    run_multiple_detail_crawlers(serial_numbers, use_multiprocessing=True)

