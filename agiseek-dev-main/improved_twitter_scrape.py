#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
改进版Twitter数据爬取脚本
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
            "serial_number": "improved",
            "handle": "real_crawler_v2"
        }
    }
    
    # 写入文件
    with open(filename, 'a', encoding='utf-8') as f:
        f.write(json.dumps(jsonl_data, ensure_ascii=False) + '\n')
    
    print(f"✅ 推文已保存到 {filename}")
    return filename

def improved_twitter_scrape():
    """改进版Twitter数据爬取"""
    print("🚀 启动改进版Twitter数据爬取...")
    
    # 扩展目标列表，包含更多不同类型的账号
    target_accounts = [
        {"url": "https://x.com/elonmusk", "name": "Elon Musk"},
        {"url": "https://x.com/sundarpichai", "name": "Sundar Pichai"},
        {"url": "https://x.com/satyanadella", "name": "Satya Nadella"},
        {"url": "https://x.com/Tesla", "name": "Tesla"},
        {"url": "https://x.com/apple", "name": "Apple"},
        {"url": "https://x.com/nytimes", "name": "New York Times"},
        {"url": "https://x.com/techcrunch", "name": "TechCrunch"},
        {"url": "https://x.com/ylecun", "name": "Yann LeCun"}
    ]
    
    with sync_playwright() as p:
        # 使用更真实的浏览器配置
        browser = p.chromium.launch(
            headless=False,  # 显示浏览器窗口
            args=[
                '--no-sandbox',
                '--disable-setuid-sandbox',
                '--disable-dev-shm-usage',
                '--disable-accelerated-2d-canvas',
                '--no-first-run',
                '--no-zygote',
                '--disable-gpu'
            ]
        )
        
        # 创建更真实的浏览器上下文
        context = browser.new_context(
            user_agent='Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            viewport={'width': 1920, 'height': 1080},
            locale='en-US'
        )
        
        page = context.new_page()
        
        print("📖 第一步：请在浏览器中登录Twitter账号")
        print("💡 登录后按回车键继续爬取...")
        
        # 先打开Twitter登录页面
        page.goto("https://x.com/login")
        print("⏳ 等待登录...")
        
        # 等待用户登录完成
        input("🔑 登录完成后按回车键继续...")
        
        total_tweets = 0
        
        # 访问每个目标账号
        for account in target_accounts:
            try:
                print(f"\n{'='*60}")
                print(f"🎯 正在处理: {account['name']} ({account['url']})")
                print(f"{'='*60}")
                
                # 访问账号主页
                page.goto(account['url'], wait_until="domcontentloaded", timeout=60000)
                
                # 等待页面完全加载
                print("⏳ 等待页面加载...")
                time.sleep(random.uniform(3, 5))
                
                # 模拟更真实的人类行为
                simulate_human_behavior(page)
                
                # 滚动页面多次，确保加载足够多的推文
                print("📜 开始滚动页面加载推文...")
                for scroll_round in range(5):
                    print(f"  🔄 滚动第 {scroll_round + 1} 轮...")
                    
                    # 随机滚动距离
                    scroll_distance = random.randint(800, 1200)
                    page.mouse.wheel(0, scroll_distance)
                    
                    # 等待新内容加载
                    wait_time = random.uniform(2, 4)
                    time.sleep(wait_time)
                    
                    # 每轮滚动后都尝试提取推文
                    tweets = extract_tweets_enhanced(page)
                    if tweets:
                        print(f"  ✅ 当前已找到 {len(tweets)} 条推文")
                
                # 最终提取推文
                print("🔍 最终提取推文数据...")
                tweets = extract_tweets_enhanced(page)
                
                if tweets:
                    print(f"✅ 从 {account['name']} 成功提取 {len(tweets)} 条推文")
                    
                    # 保存推文数据
                    saved_count = 0
                    for i, tweet in enumerate(tweets[:10]):  # 每个账号最多保存10条
                        try:
                            filename = create_tweet_jsonl(tweet)
                            print(f"  💾 [{i+1}] {tweet['userName']}")
                            print(f"      📝 {tweet['text'][:80]}...")
                            saved_count += 1
                            total_tweets += 1
                            
                            # 随机延迟，避免被封
                            time.sleep(random.uniform(0.5, 1.5))
                        except Exception as save_error:
                            print(f"  ❌ 保存推文失败: {save_error}")
                    
                    print(f"  📊 {account['name']} 保存了 {saved_count} 条推文")
                else:
                    print(f"❌ 从 {account['name']} 未提取到推文数据")
                
                # 账号间随机延迟
                if account != target_accounts[-1]:  # 不是最后一个账号
                    wait_time = random.uniform(8, 15)
                    print(f"⏱️ 准备访问下一个账号，等待 {wait_time:.1f} 秒...")
                    time.sleep(wait_time)
                
            except Exception as e:
                print(f"❌ 处理 {account['name']} 时出错: {e}")
                continue
        
        # 关闭浏览器
        print(f"\n👋 爬取完成！总共获取了 {total_tweets} 条推文")
        browser.close()
        
        print("✅ 改进版Twitter爬取任务完成！")

def simulate_human_behavior(page):
    """模拟更真实的人类行为"""
    try:
        # 随机鼠标移动
        print("🐭 模拟鼠标移动...")
        viewport = page.viewport_size
        if viewport:
            for _ in range(random.randint(3, 6)):
                x = random.randint(100, viewport["width"] - 100)
                y = random.randint(100, viewport["height"] - 100)
                page.mouse.move(x, y, steps=random.randint(5, 15))
                time.sleep(random.uniform(0.1, 0.3))
        
        # 随机页面滚动
        print("📜 随机页面滚动...")
        for _ in range(random.randint(2, 4)):
            scroll_amount = random.randint(200, 500)
            direction = random.choice([1, -1])
            page.mouse.wheel(0, scroll_amount * direction)
            time.sleep(random.uniform(0.5, 1.5))
            
    except Exception as e:
        print(f"⚠️ 模拟人类行为时出错: {e}")

def extract_tweets_enhanced(page):
    """增强版推文提取函数"""
    try:
        tweets_data = page.evaluate("""
        () => {
            const articles = document.querySelectorAll('article[data-testid="tweet"]');
            const tweets = [];
            
            console.log(`找到 ${articles.length} 篇文章`);
            
            articles.forEach((article, index) => {
                try {
                    // 获取用户信息 - 多种方式尝试
                    let userName = "未知用户";
                    let userHandle = "@unknown";
                    
                    // 方法1：通过User-Name区域获取
                    const userArea = article.querySelector('div[data-testid="User-Name"]');
                    if (userArea) {
                        // 获取显示名称
                        const nameSpans = userArea.querySelectorAll('span');
                        for (let span of nameSpans) {
                            if (span.textContent && span.textContent.trim() && !span.textContent.includes('@')) {
                                userName = span.textContent.trim();
                                break;
                            }
                        }
                        
                        // 获取用户ID
                        const allDivs = userArea.querySelectorAll('div');
                        for (let div of allDivs) {
                            const text = div.textContent.trim();
                            if (text.includes('@')) {
                                userHandle = text;
                                break;
                            }
                        }
                    }
                    
                    // 获取推文内容 - 多种方法尝试
                    let tweetText = "";
                    const tweetTextElem = article.querySelector('[data-testid="tweetText"]');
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
                    
                    // 如果没有找到tweetText，尝试其他选择器
                    if (!tweetText) {
                        const textSpans = article.querySelectorAll('span');
                        for (let span of textSpans) {
                            const text = span.textContent.trim();
                            if (text && text.length > 10 && !text.includes('@') && !text.includes('·')) {
                                tweetText = text;
                                break;
                            }
                        }
                    }
                    
                    // 获取时间信息
                    let timestamp = "";
                    const timeElem = article.querySelector('time');
                    if (timeElem) {
                        timestamp = timeElem.getAttribute('datetime') || "";
                    }
                    
                    // 获取推文链接 - 多种方式
                    let tweetUrl = "";
                    
                    // 方法1：通过status链接
                    const statusLinks = article.querySelectorAll('a[href*="/status/"]');
                    if (statusLinks.length > 0) {
                        const href = statusLinks[0].getAttribute('href');
                        if (href && href.includes('/status/')) {
                            tweetUrl = href.startsWith('http') ? href : 'https://x.com' + href;
                        }
                    }
                    
                    // 方法2：通过文章父级链接
                    if (!tweetUrl) {
                        const articleLinks = article.querySelectorAll('a');
                        for (let link of articleLinks) {
                            const href = link.getAttribute('href');
                            if (href && href.includes('/status/')) {
                                tweetUrl = href.startsWith('http') ? href : 'https://x.com' + href;
                                break;
                            }
                        }
                    }
                    
                    // 数据验证和清理
                    userName = userName.replace(/\\s+/g, ' ').trim();
                    userHandle = userHandle.replace(/\\s+/g, ' ').trim();
                    tweetText = tweetText.replace(/\\s+/g, ' ').trim();
                    
                    // 只保存有效的推文
                    if (tweetText && tweetText.length > 5 && tweetUrl && tweetUrl.includes('/status/')) {
                        tweets.push({
                            userName: userName,
                            userHandle: userHandle,
                            text: tweetText,
                            timestamp: timestamp,
                            url: tweetUrl
                        });
                        
                        console.log(`推文 ${index + 1}: ${userName} - ${tweetText.substring(0, 50)}...`);
                    }
                    
                } catch (e) {
                    console.log(`处理第${index + 1}篇文章时出错:`, e);
                }
            });
            
            console.log(`成功提取 ${tweets.length} 条有效推文`);
            return tweets;
        }
        """)
        
        return tweets_data
        
    except Exception as e:
        print(f"❌ 增强版推文提取失败: {e}")
        return []

if __name__ == "__main__":
    improved_twitter_scrape()