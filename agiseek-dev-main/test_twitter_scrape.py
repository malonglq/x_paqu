#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
简单Twitter数据爬取测试脚本
"""

import json
import time
import random
from datetime import datetime, timezone
from playwright.sync_api import sync_playwright

def create_tweet_jsonl(tweet_data, filename=None):
    """将推文数据保存为JSONL格式"""
    if filename is None:
        timestamp = int(time.time())
        filename = f"twitter_data_{timestamp % 100}.jsonl"
    
    # 生成hash
    import hashlib
    content = f"{tweet_data['url']}_{tweet_data['text']}_{tweet_data['userName']}"
    hash_value = hashlib.md5(content.encode()).hexdigest()
    
    # 构建符合项目格式的数据
    jsonl_data = {
        "url": tweet_data["url"],
        "userName": tweet_data["userName"],
        "userHandle": tweet_data["userHandle"],
        "text": tweet_data["text"],
        "utc_time": tweet_data.get("utc_time", datetime.now(timezone.utc).isoformat()),
        "beijing_time": tweet_data.get("beijing_time", (datetime.now(timezone.utc).replace(hour=8)).isoformat()),
        "unix_timestamp": int(time.time()),
        "hash": hash_value,
        "captured_at": datetime.now().isoformat(),
        "collector": {
            "serial_number": "test",
            "handle": "real_crawler"
        }
    }
    
    # 写入文件
    with open(filename, 'a', encoding='utf-8') as f:
        f.write(json.dumps(jsonl_data, ensure_ascii=False) + '\n')
    
    print(f"✅ 推文已保存到 {filename}")
    return filename

def test_twitter_scrape():
    """测试Twitter数据爬取"""
    print("🚀 开始测试Twitter数据爬取...")
    
    # 目标Twitter URL（一些热门账号）
    test_urls = [
        "https://x.com/elonmusk",
        "https://x.com/sundarpichai", 
        "https://x.com/satyanadella"
    ]
    
    with sync_playwright() as p:
        # 启动浏览器
        browser = p.chromium.launch(headless=False)  # 显示浏览器界面，方便登录
        context = browser.new_context()
        page = context.new_page()
        
        print("📖 请在打开的浏览器中手动登录Twitter账号...")
        print("💡 登录后，脚本会自动开始爬取数据")
        
        # 先打开Twitter登录页面
        page.goto("https://x.com/login")
        print("⏳ 等待30秒让你登录...")
        time.sleep(30)
        
        # 尝试访问每个URL并爬取数据
        for url in test_urls:
            try:
                print(f"\n🔍 正在访问: {url}")
                page.goto(url, wait_until="domcontentloaded", timeout=60000)
                
                # 等待页面加载
                time.sleep(random.uniform(3, 5))
                
                # 模拟人类行为
                print("🐭 模拟人类鼠标移动...")
                viewport = page.viewport_size
                if viewport:
                    for _ in range(3):
                        x = random.randint(100, viewport["width"] - 100)
                        y = random.randint(100, viewport["height"] - 100)
                        page.mouse.move(x, y)
                        time.sleep(random.uniform(0.1, 0.3))
                
                # 滚动页面加载更多内容
                print("📜 滚动页面加载推文...")
                for i in range(3):
                    page.mouse.wheel(0, 500)
                    time.sleep(random.uniform(1, 2))
                
                # 提取推文数据
                tweets = extract_tweets_from_page(page)
                
                if tweets:
                    print(f"✅ 成功提取 {len(tweets)} 条推文")
                    
                    # 保存推文数据
                    for i, tweet in enumerate(tweets[:5]):  # 只保存前5条
                        filename = create_tweet_jsonl(tweet)
                        print(f"  {i+1}. {tweet['userName']}: {tweet['text'][:50]}...")
                        
                        # 随机延迟，避免被封
                        time.sleep(random.uniform(1, 3))
                else:
                    print("❌ 未提取到推文数据")
                
                # 随机延迟，避免请求过于频繁
                wait_time = random.uniform(5, 10)
                print(f"⏱️ 等待 {wait_time:.1f} 秒...")
                time.sleep(wait_time)
                
            except Exception as e:
                print(f"❌ 访问 {url} 失败: {e}")
                continue
        
        # 关闭浏览器
        print("\n👋 关闭浏览器...")
        browser.close()
        
        print("✅ Twitter爬取测试完成！")

def extract_tweets_from_page(page):
    """从页面提取推文数据"""
    try:
        tweets_data = page.evaluate("""
        () => {
            const articles = document.querySelectorAll('article[data-testid="tweet"]');
            const tweets = [];
            
            articles.forEach((article, index) => {
                try {
                    // 获取用户信息
                    const userNameElem = article.querySelector('div[data-testid="User-Name"] span');
                    const userName = userNameElem ? userNameElem.textContent.trim() : "未知用户";
                    
                    // 获取用户handle
                    const handleElements = Array.from(article.querySelectorAll('div[data-testid="User-Name"] div'));
                    let userHandle = "@unknown";
                    for (const elem of handleElements) {
                        const text = elem.textContent.trim();
                        if (text.includes('@')) {
                            userHandle = text;
                            break;
                        }
                    }
                    
                    // 获取推文内容
                    const tweetTextElem = article.querySelector('[data-testid="tweetText"]');
                    let tweetText = "";
                    if (tweetTextElem) {
                        tweetText = Array.from(tweetTextElem.childNodes)
                            .map(node => {
                                if (node.nodeType === Node.TEXT_NODE) return node.textContent;
                                if (node.nodeType === Node.ELEMENT_NODE) {
                                    return node.textContent || '';
                                }
                                return '';
                            })
                            .join('').trim();
                    }
                    
                    // 获取时间
                    const timeElem = article.querySelector('time');
                    const timestamp = timeElem ? timeElem.getAttribute('datetime') : "";
                    
                    // 获取推文链接
                    const linkElem = article.querySelector('a[href*="/status/"]');
                    let tweetUrl = "";
                    if (linkElem) {
                        const href = linkElem.getAttribute('href');
                        if (href && href.includes('/status/')) {
                            tweetUrl = href.startsWith('http') ? href : 'https://x.com' + href;
                        }
                    }
                    
                    if (tweetText && tweetUrl) {
                        tweets.push({
                            userName: userName,
                            userHandle: userHandle,
                            text: tweetText,
                            timestamp: timestamp,
                            url: tweetUrl
                        });
                    }
                } catch (e) {
                    console.log("处理文章时出错:", e);
                }
            });
            
            return tweets;
        }
        """)
        
        return tweets_data
        
    except Exception as e:
        print(f"❌ 提取推文数据失败: {e}")
        return []

if __name__ == "__main__":
    test_twitter_scrape()