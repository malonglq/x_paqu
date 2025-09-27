#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
将真实爬取的Twitter数据写入飞书多维表格
"""

import json
import time
from datetime import datetime
from feishu_integration import get_feishu_client

def process_real_tweet_to_feishu():
    """处理真实推文数据并写入飞书"""
    print("🚀 开始处理真实推文数据写入飞书...")
    
    try:
        # 读取真实推文数据
        print("📖 读取真实推文数据...")
        with open('twitter_data_18.jsonl', 'r', encoding='utf-8') as f:
            lines = f.readlines()
        
        if not lines:
            print("❌ 没有找到推文数据")
            return
        
        print(f"✅ 找到 {len(lines)} 条推文数据")
        
        # 解析推文数据
        real_tweets = []
        for line in lines:
            line = line.strip()
            if line:
                try:
                    tweet = json.loads(line)
                    real_tweets.append(tweet)
                except json.JSONDecodeError as e:
                    print(f"⚠️ 解析推文数据失败: {e}")
                    continue
        
        print(f"✅ 成功解析 {len(real_tweets)} 条推文")
        
        # 获取飞书客户端
        print("🔗 连接飞书...")
        feishu_client = get_feishu_client()
        
        # 测试连接
        token = feishu_client.get_tenant_access_token()
        if not token:
            print("❌ 飞书连接失败")
            return
        
        print("✅ 飞书连接成功")
        
        # 处理每条推文
        success_count = 0
        for i, tweet in enumerate(real_tweets):
            try:
                print(f"\n{'='*60}")
                print(f"📝 处理第 {i+1} 条推文")
                print(f"{'='*60}")
                
                print(f"👤 作者: {tweet.get('userName', '未知')}")
                print(f"📱 用户ID: {tweet.get('userHandle', '未知')}")
                print(f"🔗 链接: {tweet.get('url', '未知')}")
                print(f"📝 内容: {tweet.get('text', '无内容')[:100]}...")
                print(f"⏰ 时间: {tweet.get('utc_time', '未知')}")
                
                # 写入飞书
                print("💾 正在写入飞书多维表格...")
                success = feishu_client.write_tweet_data(tweet)
                
                if success:
                    success_count += 1
                    print("✅ 写入成功!")
                    
                    # 使用GLM-4生成摘要
                    print("🤖 生成AI摘要...")
                    try:
                        from openai import OpenAI
                        
                        client = OpenAI(
                            api_key='ae8779fe7f3d4900b3cfadd3aa0bc96d.rP707F1Puoy3YMxp',
                            base_url='https://open.bigmodel.cn/api/paas/v4'
                        )
                        
                        tweet_text = tweet.get('text', '')
                        response = client.chat.completions.create(
                            model='glm-4',
                            messages=[
                                {'role': 'system', 'content': '你是一个专业的推文摘要助手，请用中文生成简洁的内容摘要，不超过50字。'},
                                {'role': 'user', 'content': f'请为以下推文生成摘要：{tweet_text}'}
                            ],
                            max_tokens=100,
                            temperature=0.7
                        )
                        
                        summary = response.choices[0].message.content
                        print(f"✅ 摘要生成成功: {summary}")
                        
                        # 写入摘要数据
                        summary_data = {
                            "tweet_url": tweet.get('url', ''),
                            "summary": summary,
                            "generated_at": datetime.now().isoformat(),
                            "model_version": "GLM-4",
                            "status": "success",
                            "processing_time": "2.5s"
                        }
                        
                        print("💾 写入摘要数据到飞书...")
                        summary_success = feishu_client.write_summary_data(summary_data)
                        if summary_success:
                            print("✅ 摘要数据写入成功!")
                        else:
                            print("⚠️ 摘要数据写入失败")
                            
                    except Exception as summary_error:
                        print(f"❌ 摘要生成失败: {summary_error}")
                        # 使用备用摘要
                        summary_data = {
                            "tweet_url": tweet.get('url', ''),
                            "summary": "摘要生成失败，请查看原文",
                            "generated_at": datetime.now().isoformat(),
                            "model_version": "GLM-4",
                            "status": "failed",
                            "processing_time": "0s"
                        }
                        feishu_client.write_summary_data(summary_data)
                else:
                    print("❌ 写入失败!")
                
                # 推文间延迟
                if i < len(real_tweets) - 1:
                    wait_time = random.uniform(2, 5)
                    print(f"⏱️ 等待 {wait_time:.1f} 秒后处理下一条...")
                    time.sleep(wait_time)
                    
            except Exception as e:
                print(f"❌ 处理推文时出错: {e}")
                import traceback
                print(traceback.format_exc())
                continue
        
        print(f"\n{'='*60}")
        print(f"📊 处理结果汇总:")
        print(f"📈 总推文数: {len(real_tweets)}")
        print(f"✅ 成功写入: {success_count}")
        print(f"❌ 写入失败: {len(real_tweets) - success_count}")
        print(f"📊 成功率: {success_count/len(real_tweets)*100:.1f}%")
        print(f"{'='*60}")
        
        if success_count > 0:
            print("🎉 真实Twitter数据已成功写入飞书多维表格!")
            print("🔍 请登录飞书查看新增的推文数据")
        else:
            print("⚠️ 所有推文写入失败，请检查飞书权限配置")
            
    except Exception as e:
        print(f"❌ 程序执行失败: {e}")
        import traceback
        print(traceback.format_exc())

if __name__ == "__main__":
    import random
    process_real_tweet_to_feishu()