#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
一键流水线入口：抓取 Twitter → （可选）摘要 → 写入飞书多维表格

使用方法示例：
  python agiseek-dev-main/pipeline.py \
    --accounts "elonmusk,sundarpichai" \
    --max-tweets 10 \
    --headless false \
    --with-summary false

说明：
- 首次运行需已安装依赖与浏览器内核：
    pip install -r agiseek-dev-main/requirements.txt
    python -m playwright install
- 登录：首次会弹出浏览器，请手动登录 X/Twitter；后续会沿用会话上下文。
"""

import argparse
import json
import os
import random
import sys
import time
from datetime import datetime, timezone
from typing import List, Dict

import requests
from playwright.sync_api import sync_playwright


# ===== 飞书配置（根据用户提供的信息） =====
FEISHU_APP_ID = "cli_a84c9de8ecbfd00c"
FEISHU_APP_SECRET = "aU3cpYrRqpPenmpZs9uMLhqfYsQdPOyd"
# Base/表格参数从分享链接解析（此处直接硬编码目标表）
FEISHU_BASE_ID = "U5klbAGnvaAjNzs6Y0WcysZRnAg"
FEISHU_TABLE_ID = "tblNTD0H0tv4L2IM"


def log(msg: str):
    print(msg, flush=True)


def ensure_dirs():
    os.makedirs(os.path.join(os.path.dirname(__file__), "logs"), exist_ok=True)


def get_feishu_token() -> str:
    url = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
    data = {"app_id": FEISHU_APP_ID, "app_secret": FEISHU_APP_SECRET}
    r = requests.post(url, json=data, timeout=15)
    r.raise_for_status()
    j = r.json()
    if j.get("code") == 0:
        return j.get("tenant_access_token")
    raise RuntimeError(f"获取飞书Token失败: {j}")


def create_tweet_jsonl(tweet_data: Dict, filename: str = None) -> str:
    if filename is None:
        timestamp = int(time.time())
        filename = os.path.join(os.path.dirname(__file__), f"twitter_data_{timestamp % 100}.jsonl")

    import hashlib
    content = f"{tweet_data['url']}_{tweet_data['text']}_{tweet_data['userName']}"
    hash_value = hashlib.md5(content.encode()).hexdigest()

    jsonl_data = {
        "url": tweet_data["url"],
        "userName": tweet_data.get("userName", ""),
        "userHandle": tweet_data.get("userHandle", ""),
        "text": tweet_data.get("text", ""),
        "utc_time": tweet_data.get("utc_time", datetime.now(timezone.utc).isoformat()),
        "beijing_time": tweet_data.get("beijing_time", datetime.now().isoformat()),
        "unix_timestamp": int(time.time()),
        "hash": hash_value,
        "captured_at": datetime.now().isoformat(),
        "collector": {"serial_number": "pipeline", "handle": "real_crawler"},
    }

    with open(filename, "a", encoding="utf-8") as f:
        f.write(json.dumps(jsonl_data, ensure_ascii=False) + "\n")

    return filename


def extract_tweets_from_page(page) -> List[Dict]:
    try:
        tweets_data = page.evaluate(
            """
            () => {
                const articles = document.querySelectorAll('article[data-testid="tweet"]');
                const tweets = [];
                articles.forEach((article) => {
                    try {
                        const userNameElem = article.querySelector('div[data-testid="User-Name"] span');
                        const userName = userNameElem ? userNameElem.textContent.trim() : "未知用户";

                        const handleElements = Array.from(article.querySelectorAll('div[data-testid="User-Name"] div'));
                        let userHandle = "@unknown";
                        for (const elem of handleElements) {
                            const text = elem.textContent.trim();
                            if (text.includes('@')) { userHandle = text; break; }
                        }

                        const tweetTextElem = article.querySelector('[data-testid="tweetText"]');
                        let tweetText = '';
                        if (tweetTextElem) {
                            tweetText = Array.from(tweetTextElem.childNodes)
                                .map(node => node.textContent || '')
                                .join('')
                                .trim();
                        }

                        const timeElem = article.querySelector('time');
                        const timestamp = timeElem ? timeElem.getAttribute('datetime') : '';

                        const linkElem = article.querySelector('a[href*="/status/"]');
                        let tweetUrl = '';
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
                    } catch (e) { /* 忽略单条错误 */ }
                });
                return tweets;
            }
            """
        )
        return tweets_data
    except Exception:
        return []


def crawl_accounts(accounts: List[str], max_tweets: int, headless: bool) -> List[Dict]:
    results: List[Dict] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        context = browser.new_context()
        page = context.new_page()

        # 登录
        page.goto("https://x.com/login")
        log("⏳ 请在弹出的浏览器中登录 X/Twitter（等待 30s）…")
        time.sleep(30)

        for url in [f"https://x.com/{acc}" if not acc.startswith("http") else acc for acc in accounts]:
            try:
                log(f"🔍 访问: {url}")
                page.goto(url, wait_until="domcontentloaded", timeout=60000)
                time.sleep(random.uniform(3, 5))
                for _ in range(4):
                    page.mouse.wheel(0, 700)
                    time.sleep(random.uniform(0.8, 1.6))
                tweets = extract_tweets_from_page(page)
                if not tweets:
                    log("❌ 未提取到推文")
                    continue
                for t in tweets[:max_tweets]:
                    create_tweet_jsonl(t)
                    results.append(t)
                wait_time = random.uniform(4, 8)
                log(f"⏱️ 间隔 {wait_time:.1f}s 以避免频率过高…")
                time.sleep(wait_time)
            except Exception as e:
                log(f"❌ 访问失败: {e}")
        browser.close()
    return results


def feishu_create_records(token: str, rows: List[Dict]) -> None:
    if not rows:
        return
    url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{FEISHU_BASE_ID}/tables/{FEISHU_TABLE_ID}/records/batch_create"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json; charset=utf-8",
    }
    # 字段映射：请确保多维表格已有匹配字段名
    records = []
    for r in rows:
        fields = {
            "推文URL": r.get("url", ""),
            "用户名": r.get("userHandle", ""),
            "用户显示名": r.get("userName", ""),
            "推文内容": r.get("text", ""),
            "发布时间": r.get("timestamp", ""),
        }
        records.append({"fields": fields})

    payload = {"records": records}
    resp = requests.post(url, headers=headers, json=payload, timeout=20)
    try:
        resp.raise_for_status()
        j = resp.json()
        if j.get("code") != 0:
            raise RuntimeError(j)
        log(f"✅ 已写入飞书多维表格：{len(records)} 条")
    except Exception as e:
        log(f"❌ 写入飞书失败：{e}; 响应：{resp.text[:500]}")


def main():
    parser = argparse.ArgumentParser(description="Twitter → 飞书多维表格 一键流水线")
    parser.add_argument("--accounts", type=str, default="elonmusk", help="账号列表，逗号分隔 或 传 URL")
    parser.add_argument("--max-tweets", type=int, default=10, help="每账号最大抓取条数")
    parser.add_argument("--headless", type=str, default="false", help="是否无头：true/false")
    parser.add_argument("--with-summary", type=str, default="false", help="是否生成摘要（占位，当前未启用）")
    args = parser.parse_args()

    ensure_dirs()

    headless = str(args.headless).lower() == "true"
    accounts = [a.strip() for a in args.accounts.split(",") if a.strip()]

    log("🚀 开始流水线…")
    try:
        token = get_feishu_token()
        log("✅ 飞书鉴权成功")
    except Exception as e:
        log(f"❌ 飞书鉴权失败：{e}")
        sys.exit(1)

    tweets = crawl_accounts(accounts, args.max_tweets, headless=headless)
    log(f"📦 抓取完成，共 {len(tweets)} 条")

    # 可在此加入摘要步骤（当前占位，避免引入额外依赖）

    feishu_create_records(token, tweets)
    log("🎉 流水线结束")


if __name__ == "__main__":
    main()

