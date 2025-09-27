#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
飞书集成诊断脚本
用于排查权限和配置问题
"""

import requests
import json
from feishu_integration import get_feishu_client

def diagnose_feishu_connection():
    """诊断飞书连接问题"""
    print("🔍 开始飞书连接诊断...")
    print("="*60)
    
    try:
        client = get_feishu_client()
        
        # 1. 测试Token获取
        print("1️⃣ 测试Tenant Access Token获取...")
        token = client.get_tenant_access_token()
        if token:
            print(f"✅ Token获取成功: {token[:20]}...")
        else:
            print("❌ Token获取失败")
            return
        
        # 2. 测试应用基本信息
        print("\n2️⃣ 测试应用信息...")
        print(f"   App ID: {client.app_id}")
        print(f"   App Token: {client.app_token}")
        
        # 3. 测试不同的API端点
        print("\n3️⃣ 测试API端点...")
        
        headers = {
            'Authorization': f'Bearer {token}',
            'Content-Type': 'application/json'
        }
        
        # 测试3.1: 获取应用信息
        print("   3.1 测试获取应用信息...")
        try:
            url = "https://open.feishu.cn/open-apis/application/v6/applications/get"
            response = requests.get(url, headers=headers)
            print(f"   状态码: {response.status_code}")
            if response.status_code == 200:
                result = response.json()
                if result.get("code") == 0:
                    app_info = result.get("data", {}).get("application", {})
                    print(f"   ✅ 应用名称: {app_info.get('display_name', '未知')}")
                    print(f"   ✅ 应用描述: {app_info.get('description', '无')}")
                else:
                    print(f"   ❌ 获取应用信息失败: {result.get('msg')}")
            else:
                print(f"   ❌ HTTP错误: {response.text[:100]}")
        except Exception as e:
            print(f"   ❌ 异常: {e}")
        
        # 测试3.2: 获取多维表格信息 (尝试不同的端点)
        print("\n   3.2 测试获取多维表格信息...")
        try:
            # 方法1: 使用sheets API
            url1 = f"https://open.feishu.cn/open-apis/sheets/v2/spreadsheets/{client.app_token}"
            response1 = requests.get(url1, headers=headers)
            print(f"   方法1状态码: {response1.status_code}")
            if response1.status_code == 200:
                print("   ✅ 方法1成功 - 这是一个Sheets文档")
            else:
                print(f"   ❌ 方法1失败: {response1.text[:100]}")
            
            # 方法2: 使用bitable API
            url2 = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{client.app_token}"
            response2 = requests.get(url2, headers=headers)
            print(f"   方法2状态码: {response2.status_code}")
            if response2.status_code == 200:
                print("   ✅ 方法2成功 - 这是一个多维表格")
                result = response2.json()
                if result.get("code") == 0:
                    app_info = result.get("data", {}).get("app", {})
                    print(f"   ✅ 表格名称: {app_info.get('name', '未知')}")
                    print(f"   ✅ 表格描述: {app_info.get('description', '无')}")
                else:
                    print(f"   ❌ 获取表格信息失败: {result.get('msg')}")
            else:
                print(f"   ❌ 方法2失败: {response2.text[:100]}")
                
        except Exception as e:
            print(f"   ❌ 异常: {e}")
        
        # 4. 权限建议
        print("\n4️⃣ 权限配置建议:")
        print("   请确保飞书应用已开启以下权限:")
        print("   - 🔑 bitable:app (多维表格应用)")
        print("   - 🔑 bitable:app:readonly (多维表格只读权限)")
        print("   - 🔑 bitable:app:write (多维表格写入权限)")
        print("   - 🔑 sheets:spreadsheet (电子表格权限)")
        print("   ")
        print("   检查步骤:")
        print("   1. 打开飞书开放平台 (https://open.feishu.cn)")
        print("   2. 进入应用管理 -> 权限管理")
        print("   3. 确保已启用上述权限")
        print("   4. 检查App Token是否正确对应多维表格")
        
        # 5. App Token格式检查
        print(f"\n5️⃣ App Token格式检查:")
        print(f"   当前Token: {client.app_token}")
        if len(client.app_token) < 20:
            print("   ⚠️ App Token可能不完整，请检查是否复制完整")
        if not client.app_token.startswith(('bas', 'basc', 'U5')):
            print("   ⚠️ 多维表格Token通常以 'bas' 或 'basc' 开头")
        
    except Exception as e:
        print(f"❌ 诊断过程中出现异常: {e}")
        import traceback
        print(traceback.format_exc())

if __name__ == "__main__":
    diagnose_feishu_connection()