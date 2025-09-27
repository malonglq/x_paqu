from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError
import requests
import json
import re
import time
import httpx
import os
import signal
import random
import logging
import logging.handlers
import multiprocessing
from datetime import datetime
from pathlib import Path
from queue import Queue, Empty
from openai import OpenAI, DefaultHttpxClient
from ratelimit import limits, sleep_and_retry

# 创建日志目录
log_dir = Path("./logs")
log_dir.mkdir(exist_ok=True)

# 自定义日志格式化器，处理 emoji 编码问题
class EmojiSafeFormatter(logging.Formatter):
    def format(self, record):
        """确保日志消息在编码时不会因为 emoji 出错"""
        try:
            if isinstance(record.msg, str):
                record.msg = record.msg.encode('utf-8', errors='replace').decode('utf-8')
        except (UnicodeError, AttributeError):
            pass
        return super().format(record)

# 配置日志系统
def setup_logger(process_name=None):
    """设置日志记录器，输出到控制台和文件"""
    logger = logging.getLogger()
    logger.setLevel(logging.INFO)
    
    # 清除已存在的处理器
    if logger.hasHandlers():
        logger.handlers.clear()
        
    # 控制台处理器
    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    
    # 创建带时间戳的日志文件名
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    name_suffix = f"_{process_name}" if process_name else ""
    log_file = log_dir / f"twitter_follow_{timestamp}{name_suffix}.log"
    
    # 文件处理器，使用 utf-8 编码
    file_handler = logging.FileHandler(log_file, encoding='utf-8')
    file_handler.setLevel(logging.INFO)
    
    # 使用自定义格式化器
    formatter = EmojiSafeFormatter('%(asctime)s - %(processName)s - %(levelname)s - %(message)s')
    console_handler.setFormatter(formatter)
    file_handler.setFormatter(formatter)
    
    logger.addHandler(console_handler)
    logger.addHandler(file_handler)
    
    return logger

# 配置 GLM-4 客户端
client = OpenAI(
    api_key="ae8779fe7f3d4900b3cfadd3aa0bc96d.rP707F1Puoy3YMxp",
    base_url="https://open.bigmodel.cn/api/paas/v4"
)

# 缓存已获取的浏览器信息
browser_info_cache = {}
browser_info_lock = multiprocessing.Lock()

# 添加速率限制，确保 get_browser_info 不会过于频繁调用
@sleep_and_retry
@limits(calls=1, period=2)
def get_browser_info_with_rate_limit(serial_number):
    """带速率限制的获取浏览器信息函数"""
    with browser_info_lock:
        # 检查缓存中是否已有该序列号的浏览器信息，且未过期
        cache_key = str(serial_number)
        current_time = time.time()
        
        if cache_key in browser_info_cache:
            cached_info, timestamp = browser_info_cache[cache_key]
            # 缓存 30 秒有效
            if current_time - timestamp < 30:
                logging.info(f"📂 使用缓存的浏览器信息，序列号: {serial_number}")
                return cached_info
    
    # 缓存不存在或已过期，获取新信息
    browser_info = get_browser_info(serial_number)
    
    # 更新缓存
    with browser_info_lock:
        browser_info_cache[cache_key] = (browser_info, time.time())
    
    return browser_info

def get_browser_info(serial_number):
    try:
        logging.info(f"🔍 获取序列号为 {serial_number} 的浏览器信息")
        user_list_url = f"http://localhost:55933/api/v1/user/list?serial_number={serial_number}"
        response = requests.get(user_list_url)
        response.raise_for_status()
        data = response.json()
        
        if data["code"] != 0:
            logging.error(f"❌ 获取用户列表失败: {data['msg']}")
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
                    logging.error(f"❌ 浏览器状态异常: {status_data['msg']}")
                    return None
                    
        logging.error(f"❌ 未找到序列号为 {serial_number} 的浏览器环境")
        return None
        
    except requests.RequestException as e:
        logging.error(f"❌ API 请求失败: {e}")
        return None

def extract_tweets(page, max_tweets=10):
    """
    从React SPA页面中提取推文内容，确保不重复获取相同的推文
    
    Args:
        page: Playwright 页面对象
        max_tweets: 最多提取的推文数量
        
    Returns:
        list: 包含推文内容的列表
    """
    logging.info(f"🔍 开始提取推文，最多提取 {max_tweets} 条")
    
    # 检查是否有推文
    unique_tweets = []  # 最终结果：唯一的推文列表
    content_fingerprints = set()  # 用于内容去重
    
    try:
        # 使用较短的超时时间检查是否有推文
        has_tweets = page.wait_for_selector('article[data-testid="tweet"]', timeout=5000, state="attached") is not None
    except PlaywrightTimeoutError:
        logging.info("ℹ️ 没有找到推文，可能是新用户或私密账户")
        return unique_tweets
    
    if not has_tweets:
        logging.info("ℹ️ 没有找到推文，可能是新用户或私密账户")
        return unique_tweets
    
    # 获取初始推文数量
    initial_article_count = len(page.query_selector_all('article[data-testid="tweet"]'))
    logging.info(f"📊 初始推文数量: {initial_article_count}")
    
    # 跟踪已处理的推文位置，避免重复处理
    last_height = page.evaluate("document.body.scrollHeight")
    scroll_count = 0
    max_scroll_attempts = 10  # 增加最大滚动次数
    stagnant_count = 0  # 计数器：无新推文的滚动次数
    
    # 存储上次看到的所有推文的唯一标识符
    previous_tweet_ids = set()
    
    while len(unique_tweets) < max_tweets and scroll_count < max_scroll_attempts:
        # 在当前视口中获取所有推文元素
        tweet_elements = page.query_selector_all('article[data-testid="tweet"]')
        logging.info(f"🔍 当前页面上发现 {len(tweet_elements)} 个推文元素")
        
        # 当前视口下所有推文的ID
        current_tweet_ids = set()
        
        for i, tweet_element in enumerate(tweet_elements):
            try:
                # 创建严格的指纹，结合推文序号、推文日期时间和部分内容
                # 注意：eval_on_selector返回值，不会修改DOM
                tweet_attrs = page.eval_on_selector_all(
                    'article[data-testid="tweet"]', 
                    """(elements, idx) => {
                        const el = elements[idx];
                        // 获取推文文本内容
                        const textEl = el.querySelector('[data-testid="tweetText"]');
                        const text = textEl ? textEl.textContent.trim() : '';
                        
                        // 获取推文时间戳
                        const timeEl = el.querySelector('time');
                        const timestamp = timeEl ? timeEl.getAttribute('datetime') : '';
                        
                        // 获取作者用户名
                        const authorEl = el.querySelector('[data-testid="User-Name"] a');
                        const author = authorEl ? authorEl.textContent.trim() : '';
                        
                        return { text: text.substring(0, 50), timestamp, author };
                    }""", 
                    i
                )
                
                # 创建唯一指纹
                content_fingerprint = f"{tweet_attrs['author']}_{tweet_attrs['timestamp']}_{tweet_attrs['text']}"
                current_tweet_ids.add(content_fingerprint)
                
                # 如果已经处理过这个推文，跳过
                if content_fingerprint in content_fingerprints:
                    continue
                
                # 记录这个新发现的推文指纹
                content_fingerprints.add(content_fingerprint)
                
                # 提取推文文本内容
                content_element = tweet_element.query_selector('[data-testid="tweetText"]')
                if not content_element:
                    continue  # 跳过没有文本内容的推文
                
                tweet_content = content_element.inner_text()
                
                # 处理表情符号
                emoji_imgs = content_element.query_selector_all('img[alt]')
                for emoji in emoji_imgs:
                    emoji_alt = emoji.get_attribute('alt')
                    if emoji_alt:
                        tweet_content += f" {emoji_alt}"
                
                # 检查是否有引用推文 - 修正的部分
                # 使用修正的选择器逻辑：找到所有tweetText元素，第二个是引用推文
                tweet_texts = tweet_element.query_selector_all('[data-testid="tweetText"]')
                quoted_content = ""
                if len(tweet_texts) > 1:
                    quoted_text_element = tweet_texts[1]
                    quoted_content = quoted_text_element.inner_text()
                    
                    # 处理引用推文中的表情符号
                    quoted_emoji_imgs = quoted_text_element.query_selector_all('img[alt]')
                    for emoji in quoted_emoji_imgs:
                        emoji_alt = emoji.get_attribute('alt')
                        if emoji_alt:
                            quoted_content += f" {emoji_alt}"
                
                # 组合完整内容
                full_content = tweet_content
                if quoted_content:
                    full_content += f"\n[quoted]: {quoted_content}"
                
                if full_content.strip():
                    unique_tweets.append(full_content)
                    logging.info(f"✅ 已提取第 {len(unique_tweets)} 条推文: {full_content[:50]}{'...' if len(full_content) > 50 else ''}")
                    
                    # 如果达到目标数量，退出
                    if len(unique_tweets) >= max_tweets:
                        break
            except Exception as e:
                logging.warning(f"⚠️ 处理第 {i+1} 个推文元素时出错: {e}")
        
        # 如果已经达到目标推文数量，退出循环
        if len(unique_tweets) >= max_tweets:
            break
            
        # 比较当前推文集合与之前的集合，检查是否有新内容
        new_tweets_found = len(current_tweet_ids - previous_tweet_ids)
        previous_tweet_ids = current_tweet_ids.copy()  # 更新之前的推文集合
        
        logging.info(f"📊 滚动后发现 {new_tweets_found} 条新推文，当前共有 {len(unique_tweets)} 条唯一推文")
        
        if new_tweets_found == 0:
            stagnant_count += 1
        else:
            stagnant_count = 0  # 重置计数器
            
        # 自适应滚动策略
        if stagnant_count >= 3:
            # 如果连续几次没有新推文，尝试更大幅度滚动
            logging.info("🔄 检测到没有新推文加载，尝试更大幅度滚动...")
            page.evaluate(f"window.scrollBy(0, window.innerHeight * 2)")
            page.wait_for_timeout(3500)  # 等待更长时间
            
            # 如果连续5次没有新推文，且已有内容，考虑提前退出
            if stagnant_count >= 5 and len(unique_tweets) > 0:
                logging.info("⚠️ 多次滚动但没有发现新推文，可能已获取全部可见内容")
                break
        else:
            # 正常滚动，确保是增量滚动，不会重复看到相同内容
            logging.info(f"📜 滚动页面加载更多推文...当前 {len(unique_tweets)}/{max_tweets} 条")
            page.evaluate("window.scrollBy(0, window.innerHeight * 0.7)")
            page.wait_for_timeout(2500)  # 等待内容加载
        
        # 检查页面高度是否变化，判断是否有新内容加载
        new_height = page.evaluate("document.body.scrollHeight")
        if new_height == last_height and stagnant_count >= 3:
            logging.info("⚠️ 页面高度未变化，可能已到达底部")
            
            # 如果多次尝试后仍无变化，考虑退出
            if stagnant_count >= 5:
                break
        
        last_height = new_height
        scroll_count += 1
        
        # 强制等待DOM更新
        page.wait_for_timeout(1500)
    
    logging.info(f"📊 共提取了 {len(unique_tweets)} 条唯一推文，进行了 {scroll_count} 次滚动")
    return unique_tweets[:max_tweets]  # 确保不超过最大数量

# 频率限制：每秒最多 10 次请求
@sleep_and_retry
@limits(calls=10, period=1)
def check_should_follow(user_id, user_info, max_retries=3):
    """
    调用 OpenAI GPT-4o-mini API 检查是否应该关注该用户，使用所有推文作为输入，带重试逻辑
    
    Args:
        user_id: 用户ID
        user_info: 用户信息，包含提取的推文
        max_retries: 最大重试次数，默认3次
        
    Returns:
        bool: 是否应该关注
    """
    try:
        logging.info(f"🔍 API检查: 是否应该关注用户 {user_id}")
        
        # 打印提取的推文用于调试
        if "tweets" in user_info and user_info["tweets"]:
            logging.info(f"📝 用户推文分析 ({len(user_info['tweets'])} 条):")
            for i, tweet in enumerate(user_info["tweets"]):
                # 只输出前100个字符以避免日志太长
                logging.info(f"  [{i+1}] {tweet[:100]}...")
        else:
            logging.info("ℹ️ 没有获取到用户推文，可能是新用户或私密账户")
            return False

        # 构造包含所有推文的输入
        tweets_content = ""
        for i, tweet in enumerate(user_info["tweets"]):
            tweets_content += f"[{i+1}] {tweet}\n"

        # 重试逻辑
        for attempt in range(max_retries):
            try:
                logging.info(f"📤 尝试第 {attempt + 1} 次发送 API 请求")
                
                response = client.chat.completions.create(
                    model="glm-4",
                    messages=[
                        {
                            "role": "system",
                            "content": (
                                "Based on the recent tweets extracted from the given user's profile, determine whether this "
                                "user is related to the AI field, including but not limited to AI institution accounts, AI "
                                "product accounts, AI news accounts, AI enthusiasts, AI researchers, AI PhDs, etc. If the "
                                "majority of the tweets clearly involve AI-related content, the user is considered AI-related. "
                                "Return true or false.\n\nReturn example:\n- AI-related user:\n\n{\n  \"is_ai_related\": true\n}"
                                "\n\n- Non-AI-related user:\n\n{\n  \"is_ai_related\": false\n}\n"
                            )
                        },
                        {
                            "role": "user",
                            "content": tweets_content.strip()
                        }
                    ],
                    response_format={
                        "type": "json_schema",
                        "json_schema": {
                            "name": "ai_related_check",
                            "strict": True,
                            "schema": {
                                "type": "object",
                                "properties": {
                                    "is_ai_related": {
                                        "type": "boolean",
                                        "description": "Indicates whether the user is related to the AI field."
                                    }
                                },
                                "required": ["is_ai_related"],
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
                
                # 解析响应
                content = response.choices[0].message.content
                logging.info(f"📡 API 响应: {content}")
                
                try:
                    parsed_json = json.loads(content)
                    is_ai_related = parsed_json.get("is_ai_related", False)
                    logging.info(f"🤖 判断结果: 用户是否与AI相关 - {is_ai_related}")
                    return is_ai_related
                except json.JSONDecodeError as e:
                    logging.warning(f"⚠️ 无法解析JSON响应: {content} - 错误: {e}")
                
                # 如果解析失败但还有重试机会
                if attempt < max_retries - 1:
                    logging.info(f"⏳ 等待 2 秒后重试...")
                    time.sleep(2)
                continue
                
            except Exception as e:
                logging.error(f"❌ API 调用失败 (尝试 {attempt + 1}/{max_retries}): {e}")
                if attempt < max_retries - 1:
                    logging.info(f"⏳ 等待 2 秒后重试...")
                    time.sleep(2)
                continue
        
        # 重试次数耗尽
        logging.error(f"❌ 达到最大重试次数 {max_retries}，仍未成功，返回 False")
        return False
            
    except Exception as e:
        logging.error(f"❌ 未知错误: {e}")
        return False

def extract_username_from_url(url):
    """从Twitter/X用户主页URL中提取用户名"""
    match = re.search(r'x\.com/([^/]+)', url)
    if match:
        return match.group(1)
    return None

def check_follow_status(page, username):
    """
    检查是否已关注用户，支持多种状态检测
    
    Args:
        page: Playwright 页面对象
        username: 要检查的用户名
        
    Returns:
        str: "following"（已关注）, "not-following"（未关注）, 或 "unknown"（无法判断）
    """
    # 滚动到页面顶部，确保关注按钮可见
    page.evaluate("window.scrollTo(0, 0)")
    time.sleep(1)  # 等待页面更新
    
    # 使用 JavaScript 检查关注状态
    status = page.evaluate(f"""() => {{
        // 检查页面上是否有"关注"按钮（未关注状态）
        const followButtons = Array.from(document.querySelectorAll('button[aria-label^="Follow @{username}"]'));
        // 检查页面上是否有"正在关注"按钮（已关注状态）
        const followingButtons = Array.from(document.querySelectorAll('button[aria-label^="Following @{username}"]'));
        // 检查页面上是否有"取消关注"按钮（已关注状态）
        const unfollowButtons = Array.from(document.querySelectorAll('button[aria-label^="Unfollow @{username}"]'));
        
        if (unfollowButtons.length > 0 || followingButtons.length > 0) {{
            return "following";  // 已关注状态
        }} else if (followButtons.length > 0) {{
            return "not-following";  // 未关注状态
        }} else {{
            return "unknown";  // 无法判断
        }}
    }}""")
    
    logging.info(f"🔍 检查 @{username} 的关注状态: {status}")
    return status

def try_follow_user(page, username, max_attempts=2):
    """
    尝试关注用户，如果第一次失败会重试
    
    Args:
        page: Playwright 页面对象
        username: 要关注的用户名
        max_attempts: 最大尝试次数
        
    Returns:
        bool: 是否成功关注
    """
    for attempt in range(max_attempts):
        logging.info(f"👆 第 {attempt+1} 次尝试点击关注按钮...")
        clicked = page.evaluate(f"""() => {{
            const followButton = document.querySelector('button[aria-label^="Follow @{username}"]');
            if (followButton) {{
                followButton.click();
                return true;
            }}
            return false;
        }}""")
        
        if clicked:
            logging.info(f"✅ 已点击关注按钮，关注用户 @{username}")
            # 等待一段时间确认关注状态已更新
            time.sleep(5)
            
            # 检查关注状态是否已更新
            follow_status = check_follow_status(page, username)
            logging.info(f"👉 点击后的关注状态: {follow_status}")
            
            if follow_status == "following":
                return True
            elif attempt < max_attempts - 1:
                logging.info("⚠️ 关注状态未更新，将重试...")
            else:
                logging.error("❌ 多次尝试后关注操作仍未成功")
                return False
        else:
            logging.error(f"❌ 无法找到或点击关注按钮")
            if attempt < max_attempts - 1:
                logging.info("⚠️ 尝试刷新页面后重试...")
                page.reload()
                page.wait_for_load_state("domcontentloaded")
                time.sleep(3)
            else:
                return False
    
    return False

def handle_follow_user(browser_serialno, profile_url, timeout=300):
    """
    处理单个用户的关注流程，带有超时控制
    
    Args:
        browser_serialno: 浏览器序列号
        profile_url: 要访问的用户主页URL
        timeout: 处理超时时间（秒）
        
    Returns:
        dict: 包含处理结果的字典
    """
    process_name = multiprocessing.current_process().name
    logging.info(f"🚀 进程 {process_name} 开始处理用户: {profile_url}, 使用浏览器 #{browser_serialno}")
    
    start_time = time.time()
    
    try:
        # 获取浏览器 WebSocket 端点
        ws_endpoint = get_browser_info_with_rate_limit(browser_serialno)
        if not ws_endpoint:
            logging.error(f"❌ 无法获取浏览器 #{browser_serialno} 的信息，跳过处理")
            return {"success": False, "reason": "browser_connection_failed", "url": profile_url}
        
        # 控制处理超时
        def check_timeout():
            if time.time() - start_time > timeout:
                logging.warning(f"⏱️ 处理用户 {profile_url} 超时 ({timeout}秒)，强制终止")
                return True
            return False
        
        with sync_playwright() as p:
            try:
                # 连接到现有浏览器
                browser = p.chromium.connect_over_cdp(ws_endpoint)
                logging.info(f"✅ 已成功连接到浏览器 #{browser_serialno}")
                
                # 获取第一个上下文（复用现有上下文）
                context = browser.contexts[0] if browser.contexts else browser.new_context()
                logging.info(f"✅ 已获取/创建浏览器上下文")
                
                # 创建新页面
                target_page = context.new_page()
                logging.info(f"✨ 创建新页面并导航到: {profile_url}")
                target_page.goto(profile_url)
                target_page.wait_for_load_state("domcontentloaded")
                
                # 强制等待15秒
                logging.info("⏱️ 强制等待15秒确保页面加载完成...")
                target_page.wait_for_timeout(15000)
                
                # 提取用户名
                username = extract_username_from_url(profile_url)
                if not username:
                    logging.error("❌ 无法从URL提取用户名")
                    target_page.close()
                    return {"success": False, "reason": "invalid_username", "url": profile_url}
                
                # 检查是否超时
                if check_timeout():
                    target_page.close()
                    return {"success": False, "reason": "timeout", "url": profile_url}
                
                # 检查初始关注状态
                initial_status = check_follow_status(target_page, username)
                logging.info(f"📌 初始关注状态: {initial_status}")
                
                if initial_status == "following":
                    logging.info(f"✅ 已经关注了用户 @{username}")
                    target_page.close()
                    return {"success": True, "reason": "already_following", "url": profile_url}
                
                # 检查是否超时
                if check_timeout():
                    target_page.close()
                    return {"success": False, "reason": "timeout", "url": profile_url}
                
                # 提取用户的推文
                logging.info(f"🔍 正在提取用户 @{username} 的推文...")
                user_tweets = extract_tweets(target_page, max_tweets=10)
                
                # 获取用户基本信息
                user_info = {
                    "username": username,
                    "profile_url": profile_url,
                    "tweets": user_tweets
                }
                
                # 检查是否超时
                if check_timeout():
                    target_page.close()
                    return {"success": False, "reason": "timeout", "url": profile_url}
                
                # 调用API检查是否应该关注
                should_follow = check_should_follow(username, user_info)
                
                if should_follow:
                    logging.info(f"🔔 API返回应该关注用户 @{username}")
                    
                    # 回到页面顶部以确保可以找到关注按钮
                    logging.info("📜 滚动到页面顶部以处理关注按钮...")
                    target_page.evaluate("window.scrollTo(0, 0)")
                    time.sleep(1)  # 给页面一点时间更新
                    
                    # 尝试关注用户
                    follow_success = try_follow_user(target_page, username)
                    
                    if follow_success:
                        # 刷新页面并再次检查关注状态，确保关注操作真正生效
                        logging.info("🔄 刷新页面验证关注是否真正生效...")
                        target_page.reload()
                        target_page.wait_for_load_state("domcontentloaded")
                        time.sleep(3)  # 给页面充分加载时间
                        
                        # 再次检查关注状态
                        follow_status_after_refresh = check_follow_status(target_page, username)
                        logging.info(f"👉 页面刷新后的关注状态: {follow_status_after_refresh}")
                        
                        if follow_status_after_refresh == "following":
                            logging.info(f"🎉 关注操作已成功并持久化，用户 @{username} 已被关注")
                            target_page.close()
                            return {"success": True, "reason": "followed_successfully", "url": profile_url}
                        else:
                            logging.warning(f"⚠️ 警告: 刷新后关注状态不一致，可能需要重新关注")
                            target_page.close()
                            return {"success": False, "reason": "follow_status_inconsistent", "url": profile_url}
                    else:
                        logging.error(f"❌ 关注操作失败")
                        target_page.close()
                        return {"success": False, "reason": "follow_action_failed", "url": profile_url}
                else:
                    logging.info(f"❗ API指示不应关注用户 @{username}")
                    target_page.close()
                    return {"success": True, "reason": "not_recommended_to_follow", "url": profile_url}
                
            except Exception as e:
                logging.error(f"❌ 处理用户 {profile_url} 时发生错误: {e}")
                import traceback
                logging.error(f"📋 详细错误堆栈: {traceback.format_exc()}")
                if 'target_page' in locals():
                    target_page.close()
                return {"success": False, "reason": f"exception: {str(e)}", "url": profile_url}
                
    except Exception as e:
        logging.error(f"❌ 处理用户 {profile_url} 时发生错误: {e}")
        import traceback
        logging.error(f"📋 详细错误堆栈: {traceback.format_exc()}")
        return {"success": False, "reason": f"exception: {str(e)}", "url": profile_url}

def browser_worker(browser_serialno, user_queue, result_queue):
    """
    浏览器工作进程函数，按照指定频率处理用户队列中的任务
    
    Args:
        browser_serialno: 浏览器序列号
        user_queue: 含有用户URL的队列
        result_queue: 结果队列
    """
    process_name = multiprocessing.current_process().name
    # 为每个进程设置单独的日志
    setup_logger(f"browser_{browser_serialno}")
    
    logging.info(f"🚀 启动浏览器工作进程 {process_name} (浏览器 #{browser_serialno})")
    
    # 设置进程内的信号处理
    stop_signal = False
    
    def signal_handler(sig, frame):
        nonlocal stop_signal
        logging.info(f"⚠️ 进程 {process_name} 收到停止信号")
        stop_signal = True
    
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)
    
    try:
        while not stop_signal:
            try:
                # 非阻塞方式获取任务，超时1秒
                url = user_queue.get(timeout=1)
                
                logging.info(f"📌 进程 {process_name} 从队列获取到用户 URL: {url}")
                
                # 处理单个用户关注
                result = handle_follow_user(browser_serialno, url, timeout=300)  # 5分钟超时
                
                # 将结果放入结果队列
                result_queue.put(result)
                
                # 限制处理速率：每3分钟最多处理一个用户
                if not stop_signal:
                    sleep_time = 200  # 休眠200秒
                    logging.info(f"⏱️ 进程 {process_name} 休眠 {sleep_time} 秒以控制关注频率...")
                    
                    # 分段休眠，便于响应中断信号
                    for _ in range(sleep_time):
                        if stop_signal:
                            break
                        time.sleep(1)
                
            except Empty:
                # 队列为空，休眠一段时间后再检查
                logging.info(f"💤 进程 {process_name} 队列为空，等待新任务...")
                time.sleep(5)
                
                # 如果队列持续为空一段时间，可以考虑退出
                if user_queue.empty():
                    logging.info(f"🏁 进程 {process_name} 检测到队列为空，准备退出")
                    break
                
    except KeyboardInterrupt:
        logging.info(f"⚠️ 进程 {process_name} 收到键盘中断")
    
    except Exception as e:
        logging.error(f"❌ 进程 {process_name} 发生错误: {e}")
        import traceback
        logging.error(f"📋 详细错误堆栈: {traceback.format_exc()}")
    
    finally:
        logging.info(f"👋 进程 {process_name} 结束运行")

def main():
    # 设置日志记录系统
    logger = setup_logger("main")
    
    # 注册主进程信号处理
    def signal_handler(sig, frame):
        logger.info("⚠️ 收到中断信号，准备停止所有进程...")
        # 让主循环结束
        raise KeyboardInterrupt
    
    signal.signal(signal.SIGINT, signal_handler)
    
    try:
        # 读取用户名和浏览器序列号
        logger.info("📚 开始读取用户名列表...")
        usernames = []
        try:
            with open("twitter_usernames.txt", "r", encoding="utf-8") as f:
                usernames = [line.strip() for line in f if line.strip()]
                logger.info(f"✅ 已读取 {len(usernames)} 个用户名")
        except Exception as e:
            logger.error(f"❌ 读取用户名文件出错: {e}")
            return
        
        # 浏览器序列号列表
        browser_serialnos = ["5", "6", "8", "9", "10", "11", "13", "14", "15"]
        logger.info(f"🌐 将使用 {len(browser_serialnos)} 个浏览器: {', '.join(browser_serialnos)}")
        
        # 确保每个用户被两个浏览器关注
        all_urls = []
        for username in usernames:
            url = f"https://x.com/{username}"
            # 每个用户分配给2个浏览器
            all_urls.append((url, 2))
        
        # 创建结果队列
        result_queue = multiprocessing.Queue()
        
        # 给每个浏览器分配用户
        browser_to_urls = {browser: [] for browser in browser_serialnos}
        
        # 分配用户到浏览器，确保每个用户被2个不同浏览器处理
        for url, count in all_urls:
            # 随机选择不同的浏览器
            available_browsers = list(browser_serialnos)
            if len(available_browsers) > 1:
                selected_browsers = random.sample(available_browsers, min(count, len(available_browsers)))
            else:
                selected_browsers = available_browsers * count  # 如果只有一个浏览器，重复使用
                
            for browser in selected_browsers:
                browser_to_urls[browser].append(url)
        
        # 显示分配情况
        for browser, urls in browser_to_urls.items():
            logger.info(f"📊 浏览器 #{browser} 将处理 {len(urls)} 个用户")
        
        # 创建进程并启动
        processes = []
        browser_queues = {}
        
        try:
            # 为每个浏览器创建一个工作队列
            for browser in browser_serialnos:
                # 创建该浏览器的任务队列
                browser_queue = multiprocessing.Queue()
                browser_queues[browser] = browser_queue
                
                # 将任务添加到队列
                for url in browser_to_urls[browser]:
                    browser_queue.put(url)
                
                # 创建并启动浏览器进程
                logger.info(f"🚀 启动浏览器 #{browser} 的处理进程...")
                process = multiprocessing.Process(
                    target=browser_worker,
                    args=(browser, browser_queue, result_queue),
                    name=f"Browser-{browser}"
                )
                process.daemon = True  # 设置为守护进程，便于主进程退出时自动终止
                process.start()
                processes.append(process)
                
                # 每个浏览器启动间隔5秒
                logger.info(f"⏱️ 等待5秒后启动下一个浏览器进程...")
                time.sleep(5)
            
            # 主进程监控结果队列并等待所有进程完成
            total_expected_results = sum(len(urls) for urls in browser_to_urls.values())
            results_received = 0
            
            logger.info(f"⏳ 等待所有浏览器进程完成工作，预期处理 {total_expected_results} 个用户...")
            
            while results_received < total_expected_results:
                try:
                    # 非阻塞检查结果队列
                    try:
                        result = result_queue.get(timeout=2)
                        results_received += 1
                        
                        # 记录结果
                        status = "成功" if result.get("success", False) else "失败"
                        reason = result.get("reason", "unknown")
                        url = result.get("url", "unknown")
                        
                        logger.info(f"📊 结果 [{results_received}/{total_expected_results}] - {url}: {status}, 原因: {reason}")
                        
                    except Empty:
                        # 检查所有进程是否仍在运行
                        all_alive = any(p.is_alive() for p in processes)
                        if not all_alive:
                            logger.warning("⚠️ 所有进程已终止，但结果未全部接收")
                            break
                        
                        # 继续等待
                        continue
                    
                    # 每收到10个结果，显示进度
                    if results_received % 10 == 0:
                        logger.info(f"📈 进度: {results_received}/{total_expected_results} ({results_received/total_expected_results*100:.1f}%)")
                        
                except KeyboardInterrupt:
                    logger.warning("⚠️ 收到用户中断，正在停止所有进程...")
                    break
                
                except Exception as e:
                    logger.error(f"❌ 主进程处理结果时出错: {e}")
                    
            logger.info(f"✅ 已处理 {results_received}/{total_expected_results} 个用户")
                
        except KeyboardInterrupt:
            logger.warning("⚠️ 程序被用户中断")
        
        finally:
            # 终止所有子进程
            logger.info("🛑 正在终止所有浏览器进程...")
            for process in processes:
                if process.is_alive():
                    process.terminate()
                    logger.info(f"💤 已发送终止信号给进程 {process.name}")
            
            # 等待所有进程结束
            for process in processes:
                process.join(timeout=3)
                if process.is_alive():
                    logger.warning(f"⚠️ 进程 {process.name} 未响应终止信号，强制终止")
                    process.kill()
            
            logger.info("👋 所有浏览器进程已终止")
        
    except Exception as e:
        logger.error(f"❌ 主程序出错: {e}")
        import traceback
        logger.error(f"📋 详细错误堆栈: {traceback.format_exc()}")
    
    finally:
        logger.info("🏁 程序结束")

if __name__ == "__main__":
    multiprocessing.freeze_support()  # Windows上支持多进程封装
    main()
