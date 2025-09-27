import os
import json
import logging
from datetime import datetime, timedelta
try:
    from datetime import UTC
except ImportError:
    # Python 3.9 compatibility
    from datetime import timezone
    UTC = timezone.utc
from apscheduler.schedulers.background import BackgroundScheduler
from ratelimit import limits, sleep_and_retry
import httpx
from mysql.connector import connect, Error
from dotenv import load_dotenv
import logging.handlers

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

# 微信 API 配置
WECHAT_API_URL = 'http://api.geweapi.com/gewe/v2/api/message/postText'
WECHAT_TOKEN = 'dexxxxxxxxxxxxxxxxxxxxxc32'
WECHAT_APP_ID = 'wx_xxxxxxxxxxxxxxxIMk'
WECHAT_TO_WXID = '4398xxxxxxxxxxxxxxtroom'

# 设置日志
logger = logging.getLogger()
logger.setLevel(logging.INFO)

# 控制台处理器
console_handler = logging.StreamHandler()
console_handler.setLevel(logging.INFO)
console_formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s')
console_handler.setFormatter(console_formatter)
logger.addHandler(console_handler)

# 文件处理器
os.makedirs('./logs', exist_ok=True)  # 确保日志目录存在
log_file = './logs/send_message.log'
file_handler = logging.FileHandler(log_file, mode='a')
file_handler.setLevel(logging.INFO)
file_formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s')
file_handler.setFormatter(file_formatter)
logger.addHandler(file_handler)

# 数据库连接函数
def get_db_connection():
    try:
        return connect(**DB_CONFIG)
    except Error as e:
        logging.error(f"Database connection failed: {e}")
        return None

# 处理 content_summary
def process_content_summary(content_summary):
    try:
        summary = json.loads(content_summary)
        title = summary.get('title', '')
        abstract = summary.get('abstract', '')
        body = summary.get('body', '')
        return title, abstract if abstract else body, body  # 返回 title, content（用于消息）, body（用于API）
    except json.JSONDecodeError as e:
        logging.error(f"Error decoding content_summary JSON: {e}")
        return '', content_summary, content_summary  # 如果解析失败，返回原始内容

# 生成详情链接
def generate_detail_link(title, body, tweet_url):
    # 构建 API 请求的 content，使用 body 而不是 abstract
    api_content = f"{title}\n\n{body}\n\n来源：\n{tweet_url}"
    
    # 设置 headers
    headers = {
        'accept': 'application/json, text/plain, */*',
        'accept-language': 'zh-CN,zh;q=0.9,en;q=0.8,en-GB;q=0.7,en-US;q=0.6',
        'content-type': 'application/x-www-form-urlencoded',
        'origin': 'https://pc.fenchuan8.com',
        'priority': 'u=1, i',
        'sec-ch-ua': '"Chromium";v="134", "Not:A-Brand";v="24", "Microsoft Edge";v="134"',
        'sec-ch-ua-mobile': '?0',
        'sec-ch-ua-platform': '"Windows"',
        'sec-fetch-dest': 'empty',
        'sec-fetch-mode': 'cors',
        'sec-fetch-site': 'cross-site',
        'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36 Edg/134.0.0.0'
    }
    
    # 设置 data
    data = {
        'dopost': 'save',
        'qz_id': '101028',
        'tz_id': '0',
        'content': api_content,
        'tag': '',
        'file': '',
        'wx_sph': '',
        'media': '',
        'audio': '',
        'goods_json': '',
        'task': '[]',
        'is_fufei': '0',
        'fufei_money': '',
        'pwd_code_list': '',
        'waterset': '',
        'send_time': '',
        'duedel_time': '',
        'free_json': '',
        'create_tip': '',
        'is_edit': '0',
        'is_hd': '0',
        'is_nm': '0',
        'is_tw': '0',
        'task_token': 'eyJhbGxxxxxxxxxxxxxxxxxxxxxxmcal4pLrmFroEc',
        'apiversion': '2.3',
        'app_name': 'sx',
        'clientfrom': 'pc'
    }
    
    # 发送 POST 请求
    url = 'https://api.leadshiptech.com/sx/index/material'
    try:
        with httpx.Client() as client:
            response = client.post(url, headers=headers, data=data, timeout=30.0)
            response.raise_for_status()
            response_data = response.json()
            if response_data.get('code') == 1:
                tz_id = response_data['data']['tz_id']
                detail_link = f"https://pc.fenchuan8.com/#/share?tzId=101028&dtId={tz_id}&yqm=DGD2K"
                return detail_link
            else:
                logging.error(f"API response error: {response_data}")
                return "https://link.link"  # 默认链接
    except httpx.HTTPStatusError as e:
        logging.error(f"HTTP error while generating detail link: {e}")
    except httpx.RequestError as e:
        logging.error(f"Request error while generating detail link: {e}")
    except Exception as e:
        logging.error(f"Unexpected error while generating detail link: {e}")
    return "https://link.link"  # 默认链接

# 构建消息内容
def build_message(tweet):
    title, content, body = process_content_summary(tweet['content_summary'])  # 获取 body
    user_name = tweet.get('user_name', '未知用户')
    user_handle = tweet.get('user_handle', '未知ID')
    published_time = tweet['tweet_published_beijing_time'].strftime('%Y-%m-%d %H:%M:%S')
    
    # 生成详情链接，使用 body 而不是 content
    detail_link = generate_detail_link(title, body, tweet['tweet_url'])
    
    message = f"{title} | {user_name} ({user_handle}) | {published_time}\n\n{content}\n\n详情见：{detail_link}\n\n七天免费体验卡：http://t.a0b.top/DGD2K/B_JzsQV3dq"
    return message

# 发送消息到微信，限制频率为一分钟一次
@sleep_and_retry
@limits(calls=1, period=60)  # 每 60 秒最多发送一次
def send_to_wechat(message):
    headers = {
        'X-GEWE-TOKEN': WECHAT_TOKEN,
        'User-Agent': 'Apifox/1.0.0 (https://apifox.com)',
        'Content-Type': 'application/json',
        'Accept': '*/*',
        'Host': 'api.geweapi.com',
        'Connection': 'keep-alive'
    }
    data = {
        "appId": WECHAT_APP_ID,
        "toWxid": WECHAT_TO_WXID,
        "content": message
    }
    try:
        with httpx.Client() as client:
            response = client.post(WECHAT_API_URL, headers=headers, json=data)
            response.raise_for_status()
            logging.info("Message sent successfully")
            return True
    except httpx.HTTPStatusError as e:
        logging.error(f"HTTP error while sending to WeChat: {e}")
    except httpx.RequestError as e:
        logging.error(f"Request error while sending to WeChat: {e}")
    return False

# 记录发送结果到数据库
def record_send_result(tweet_url, content, status):
    try:
        with get_db_connection() as conn:
            if conn is None:
                return
            with conn.cursor() as cursor:
                now_utc = datetime.now(UTC)
                now_beijing = now_utc + timedelta(hours=8)
                unix_timestamp = int(now_utc.timestamp())
                cursor.execute("""
                    INSERT INTO send_records (tweet_url, send_utc_time, send_beijing_time, send_unix_timestamp, content, status)
                    VALUES (%s, %s, %s, %s, %s, %s)
                """, (tweet_url, now_utc, now_beijing, unix_timestamp, content, status))
                conn.commit()
                logging.info(f"Recorded send result for {tweet_url}: {status}")
    except Error as e:
        logging.error(f"Error recording send result: {e}")

# 直接获取并发送最新推文
def send_latest_tweet():
    logging.info("Checking for new tweets to send...")
    try:
        with get_db_connection() as conn:
            if conn is None:
                logging.error("Database connection failed")
                return
            
            with conn.cursor(dictionary=True) as cursor:
                cursor.execute("""
                    SELECT tcd.tweet_url, tcd.content_summary, tcd.tweet_published_beijing_time,
                           tcd.user_name, tcd.user_handle
                    FROM tweet_content_details tcd
                    LEFT JOIN send_records sr ON tcd.tweet_url = sr.tweet_url
                    WHERE tcd.content_summary IS NOT NULL 
                      AND sr.tweet_url IS NULL
                      AND tcd.is_blacklisted = 0
                    ORDER BY tcd.tweet_published_beijing_time DESC
                    LIMIT 1
                """)
                tweet = cursor.fetchone()
                
                if tweet is None:
                    logging.info("No new tweets to send")
                    return
                
                logging.info(f"Preparing to send tweet: {tweet['tweet_url']}")
                message = build_message(tweet)
                success = send_to_wechat(message)
                status = 'success' if success else 'failed'
                record_send_result(tweet['tweet_url'], message, status)
                
                if success:
                    logging.info(f"Successfully sent tweet: {tweet['tweet_url']}")
                else:
                    logging.error(f"Failed to send tweet: {tweet['tweet_url']}")
    except Error as e:
        logging.error(f"Database error in send_latest_tweet: {e}")
    except Exception as e:
        logging.error(f"Unexpected error in send_latest_tweet: {e}")

# 主函数
def main():
    logging.info("Starting tweet sending service...")
    scheduler = BackgroundScheduler()
    # 每分钟直接获取并发送最新推文
    scheduler.add_job(send_latest_tweet, 'interval', minutes=1)
    scheduler.start()
    logging.info("Scheduler started, will check for new tweets every minute")

    try:
        # 立即执行一次，不等待第一个间隔
        send_latest_tweet()
        
        # 保持程序运行
        while True:
            pass
    except (KeyboardInterrupt, SystemExit):
        scheduler.shutdown()
        logging.info("Scheduler shut down")

if __name__ == "__main__":
    main()
