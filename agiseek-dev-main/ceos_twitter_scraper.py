#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CEO推特专用爬虫 - 无需登录
专门爬取Sam Altman、Dario Amodei、Elon Musk的最新推文
"""

import json
import time
import random
import requests
from datetime import datetime, timezone
from urllib.parse import quote

class CEOTwitterScraper:
    def __init__(self):
        self.ceos = {
            "Sam Altman": {
                "username": "sama", 
                "url": "https://x.com/sama",
                "description": "OpenAI CEO"
            },
            "Dario Amodei": {
                "username": "darioamodei", 
                "url": "https://x.com/darioamodei",
                "description": "Anthropic CEO"
            },
            "Elon Musk": {
                "username": "elonmusk", 
                "url": "https://x.com/elonmusk", 
                "description": "Tesla CEO"
            }
        }
        
        # 使用一些公开的推特API代理或者RSS源
        self.api_endpoints = [
            "https://nitter.poast.org",
            "https://nitter.net",
            "https://nitter.kavin.rocks"
        ]
        
    def get_tweets_from_nitter(self, username, max_tweets=5):
        """通过Nitter获取推文（免登录）"""
        tweets = []
        
        for endpoint in self.api_endpoints:
            try:
                print(f"🔄 尝试通过 {endpoint} 获取 @{username} 的推文...")
                
                # 构建RSS feed URL
                rss_url = f"{endpoint}/{username}/rss"
                
                response = requests.get(rss_url, timeout=10, headers={
                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
                })
                
                if response.status_code == 200:
                    import xml.etree.ElementTree as ET
                    root = ET.fromstring(response.content)
                    
                    count = 0
                    for item in root.findall('.//item'):
                        if count >= max_tweets:
                            break
                            
                        title = item.find('title').text if item.find('title') is not None else ""
                        link = item.find('link').text if item.find('link') is not None else ""
                        pub_date = item.find('pubDate').text if item.find('pubDate') is not None else ""
                        
                        # 清理推文内容
                        content = title.replace(f"{username}: ", "").strip()
                        
                        if content and link:
                            # 解析时间
                            tweet_time = datetime.now(timezone.utc)
                            if pub_date:
                                try:
                                    tweet_time = datetime.strptime(pub_date, "%a, %d %b %Y %H:%M:%S %Z")
                                except:
                                    tweet_time = datetime.now(timezone.utc)
                            
                            # 生成hash
                            import hashlib
                            hash_content = f"{link}_{content}_{username}"
                            hash_value = hashlib.md5(hash_content.encode()).hexdigest()
                            
                            tweet_data = {
                                "url": link,
                                "userName": username,
                                "userHandle": f"@{username}",
                                "text": content,
                                "utc_time": tweet_time.isoformat(),
                                "beijing_time": tweet_time.replace(hour=tweet_time.hour+8).isoformat(),
                                "unix_timestamp": int(time.time()),
                                "hash": hash_value,
                                "captured_at": datetime.now().isoformat(),
                                "collector": {
                                    "serial_number": "ceo_scraper",
                                    "handle": "nitter_rss"
                                }
                            }
                            
                            tweets.append(tweet_data)
                            count += 1
                            
                    print(f"✅ 成功从 {endpoint} 获取 {len(tweets)} 条推文")
                    return tweets
                    
                elif response.status_code == 404:
                    print(f"❌ {endpoint} 上找不到用户 @{username}")
                    continue
                else:
                    print(f"❌ {endpoint} 响应错误: {response.status_code}")
                    continue
                    
            except Exception as e:
                print(f"❌ 通过 {endpoint} 获取推文失败: {e}")
                continue
        
        return tweets
    
    def get_ceo_tweets(self, max_tweets_per_ceo=3):
        """获取所有CEO的最新推文"""
        all_tweets = []
        
        print("🚀 开始获取CEO最新推文...")
        print("=" * 60)
        
        for ceo_name, ceo_info in self.ceos.items():
            print(f"\n🎯 正在获取 {ceo_name} ({ceo_info['username']}) 的最新推文...")
            print("-" * 50)
            
            tweets = self.get_tweets_from_nitter(ceo_info['username'], max_tweets_per_ceo)
            
            if tweets:
                print(f"✅ 成功获取 {len(tweets)} 条推文:")
                for i, tweet in enumerate(tweets, 1):
                    print(f"   [{i}] {tweet['text'][:80]}...")
                    print(f"       📅 {tweet['utc_time'][:16]}")
                    print(f"       🔗 {tweet['url']}")
                    print()
                
                all_tweets.extend(tweets)
            else:
                print(f"❌ 未能获取 {ceo_name} 的推文")
            
            # CEO之间的随机延迟
            if ceo_name != list(self.ceos.keys())[-1]:
                delay = random.uniform(2, 5)
                print(f"⏱️ 等待 {delay:.1f} 秒后获取下一个CEO...")
                time.sleep(delay)
        
        return all_tweets
    
    def save_tweets_to_jsonl(self, tweets, filename=None):
        """保存推文到JSONL文件"""
        if filename is None:
            timestamp = int(time.time())
            filename = f"ceo_tweets_{timestamp % 100}.jsonl"
        
        saved_count = 0
        with open(filename, 'w', encoding='utf-8') as f:
            for tweet in tweets:
                f.write(json.dumps(tweet, ensure_ascii=False) + '\n')
                saved_count += 1
        
        print(f"💾 {saved_count} 条推文已保存到 {filename}")
        return filename
    
    def auto_upload_to_feishu(self, tweets):
        """自动上传到飞书"""
        try:
            from feishu_integration import get_feishu_client
            
            print("\n🔗 准备上传到飞书多维表格...")
            client = get_feishu_client()
            
            success_count = 0
            for tweet in tweets:
                try:
                    print(f"📝 处理: {tweet['userName']} - {tweet['text'][:50]}...")
                    
                    # 使用修改后的写入方法（排除时间字段）
                    success = client.write_tweet_data(tweet)
                    if success:
                        success_count += 1
                        print("   ✅ 上传成功")
                    else:
                        print("   ❌ 上传失败")
                    
                    # 随机延迟
                    time.sleep(random.uniform(1, 3))
                    
                except Exception as e:
                    print(f"   ❌ 处理推文失败: {e}")
                    continue
            
            print(f"\n📊 飞书上传统计:")
            print(f"   📈 总推文数: {len(tweets)}")
            print(f"   ✅ 上传成功: {success_count}")
            print(f"   ❌ 上传失败: {len(tweets) - success_count}")
            print(f"   📊 成功率: {success_count/len(tweets)*100:.1f}%")
            
            return success_count > 0
            
        except ImportError:
            print("⚠️ 未找到飞书集成模块，跳过上传")
            return False
        except Exception as e:
            print(f"❌ 飞书上传统失败: {e}")
            return False

def main():
    """主函数"""
    scraper = CEOTwitterScraper()
    
    print("🎯 CEO推特专用爬虫")
    print("目标人物:")
    for ceo_name, ceo_info in scraper.ceos.items():
        print(f"   • {ceo_name} - {ceo_info['description']}")
    print()
    
    # 获取推文
    tweets = scraper.get_ceo_tweets(max_tweets_per_ceo=3)
    
    if tweets:
        # 保存到文件
        filename = scraper.save_tweets_to_jsonl(tweets)
        
        # 上传到飞书
        upload_success = scraper.auto_upload_to_feishu(tweets)
        
        print("\n" + "=" * 60)
        print("🎉 CEO推特爬取完成！")
        print(f"📁 数据文件: {filename}")
        print(f"📊 总推文数: {len(tweets)}")
        print(f"🔗 飞书上传: {'✅ 成功' if upload_success else '❌ 失败'}")
        
        # 显示最新推文摘要
        print(f"\n📋 最新推文摘要:")
        for i, tweet in enumerate(tweets[:5], 1):
            print(f"   [{i}] {tweet['userName']}: {tweet['text'][:60]}...")
        
    else:
        print("\n❌ 未能获取到任何推文")
        print("可能的原因:")
        print("   • 网络连接问题")
        print("   • Nitter服务暂时不可用")
        print("   • 推特账号名称有变化")

if __name__ == "__main__":
    main()