#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
飞书多维表格集成模块
用于替代MySQL数据库，将Twitter数据存储到飞书多维表格
"""

import requests
import json
import time
import logging
from datetime import datetime, timezone
from typing import Dict, List, Any, Optional

# 配置日志
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

class FeishuIntegration:
    """飞书多维表格集成类"""
    
    def __init__(self, app_id: str, app_secret: str, app_token: str):
        """
        初始化飞书集成
        
        Args:
            app_id: 飞书应用ID
            app_secret: 飞书应用密钥
            app_token: 多维表格Token
        """
        self.app_id = app_id
        self.app_secret = app_secret
        self.app_token = app_token
        self.tenant_access_token = None
        self.token_expire_time = 0
        
        # 数据表ID映射
        self.table_ids = {
            '推文原始数据': 'tbl9jCo45yhxHa2J',
            '内容摘要': 'tblEtZC4yHX9LzFH',
            '推送记录表': 'tblNTD0H0tv4L2IM'
        }
        
    def get_tenant_access_token(self) -> str:
        """获取或刷新Tenant Access Token"""
        current_time = time.time()
        
        # 如果Token未过期，直接返回
        if self.tenant_access_token and current_time < self.token_expire_time:
            return self.tenant_access_token
            
        try:
            url = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
            data = {
                "app_id": self.app_id,
                "app_secret": self.app_secret
            }
            
            response = requests.post(url, json=data)
            result = response.json()
            
            if result.get("code") == 0:
                self.tenant_access_token = result.get("tenant_access_token")
                # Token有效期2小时，提前5分钟刷新
                self.token_expire_time = current_time + result.get("expire", 7200) - 300
                logger.info("✅ 飞书Token获取成功")
                return self.tenant_access_token
            else:
                logger.error(f"❌ 飞书Token获取失败: {result.get('msg')}")
                raise Exception(f"Token获取失败: {result.get('msg')}")
                
        except Exception as e:
            logger.error(f"❌ 获取Token异常: {e}")
            raise
    
    def get_headers(self) -> Dict[str, str]:
        """获取请求头"""
        token = self.get_tenant_access_token()
        return {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json"
        }
    
    def get_table_sheets(self) -> List[Dict]:
        """获取多维表格中的所有工作表"""
        try:
            url = f"https://open.feishu.cn/open-apis/sheets/v2/spreadsheets/{self.app_token}/sheets/query"
            response = requests.get(url, headers=self.get_headers())
            result = response.json()
            
            if result.get("code") == 0:
                sheets = result.get("data", {}).get("sheets", [])
                logger.info(f"✅ 获取到 {len(sheets)} 个工作表")
                return sheets
            else:
                logger.error(f"❌ 获取工作表失败: {result.get('msg')}")
                return []
                
        except Exception as e:
            logger.error(f"❌ 获取工作表异常: {e}")
            return []
    
    def create_table_if_not_exists(self, table_name: str, columns: List[Dict]) -> Optional[str]:
        """
        创建工作表（如果不存在）
        
        Args:
            table_name: 工作表名称
            columns: 列定义 [{"title": "列名", "type": "text"}]
        
        Returns:
            工作表ID或None
        """
        try:
            # 先检查是否已存在
            sheets = self.get_table_sheets()
            for sheet in sheets:
                if sheet.get("title") == table_name:
                    logger.info(f"✅ 工作表 '{table_name}' 已存在")
                    return sheet.get("sheet_id")
            
            # 创建新的工作表
            url = f"https://open.feishu.cn/open-apis/sheets/v2/spreadsheets/{self.app_token}/sheets"
            data = {
                "title": table_name,
                "sheet_type": "grid"
            }
            
            response = requests.post(url, headers=self.get_headers(), json=data)
            result = response.json()
            
            if result.get("code") == 0:
                sheet_id = result.get("data", {}).get("sheet_id")
                logger.info(f"✅ 工作表 '{table_name}' 创建成功")
                return sheet_id
            else:
                logger.error(f"❌ 创建工作表失败: {result.get('msg')}")
                return None
                
        except Exception as e:
            logger.error(f"❌ 创建工作表异常: {e}")
            return None
    
    def write_tweet_data(self, tweet_data: Dict) -> bool:
        """
        写入推文数据到飞书多维表格
        
        Args:
            tweet_data: 推文数据字典
        
        Returns:
            是否成功
        """
        try:
            table_id = self.table_ids.get('推文原始数据')
            if not table_id:
                logger.error("❌ 未找到推文原始数据表ID")
                return False
            
            # 构建符合飞书字段格式的数据
            # 处理日期时间字段，避免格式转换错误
            utc_time = tweet_data.get('utc_time', '')
            beijing_time = tweet_data.get('beijing_time', '')
            captured_at = tweet_data.get('captured_at', '')
            
            # 如果是ISO格式的时间，转换为更简单的字符串格式
            if isinstance(utc_time, str) and 'T' in utc_time:
                utc_time = utc_time.replace('T', ' ').replace('+00:00', ' UTC')
            if isinstance(beijing_time, str) and 'T' in beijing_time:
                beijing_time = beijing_time.replace('T', ' ').replace('+00:00', ' Beijing')
            if isinstance(captured_at, str) and 'T' in captured_at:
                captured_at = captured_at.replace('T', ' ')
            
            fields = {
                '推文URL': tweet_data.get('url', ''),
                '用户名': tweet_data.get('userHandle', ''),
                '用户显示名': tweet_data.get('userName', ''),
                '推文内容': tweet_data.get('text', ''),
                '内容预览': tweet_data.get('text', '')[:200] + "..." if len(tweet_data.get('text', '')) > 200 else tweet_data.get('text', ''),
                '抓取状态': tweet_data.get('status', '成功')
            }
            
            # 先尝试不包含时间字段的数据
            logger.info(f"🔍 尝试写入基础数据（排除时间字段）...")
            url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{self.app_token}/tables/{table_id}/records"
            data = {'fields': fields}
            
            response = requests.post(url, headers=self.get_headers(), json=data)
            result = response.json()
            
            if result.get("code") == 0:
                record_id = result.get("data", {}).get("record", {}).get("record_id")
                logger.info(f"✅ 推文数据写入成功: {tweet_data.get('url', '')}, 记录ID: {record_id}")
                return True
            else:
                logger.error(f"❌ 推文数据写入失败: {result.get('msg')}")
                logger.error(f"🔍 错误详情: {result}")
                
                # 如果还是失败，尝试更少的数据
                logger.info(f"🔍 尝试写入最简数据...")
                simple_fields = {
                    '推文URL': tweet_data.get('url', ''),
                    '用户名': tweet_data.get('userHandle', ''),
                    '推文内容': tweet_data.get('text', ''),
                }
                
                simple_data = {'fields': simple_fields}
                simple_response = requests.post(url, headers=self.get_headers(), json=simple_data)
                simple_result = simple_response.json()
                
                if simple_result.get("code") == 0:
                    logger.info(f"✅ 最简数据写入成功: {tweet_data.get('url', '')}")
                    return True
                else:
                    logger.error(f"❌ 最简数据也写入失败: {simple_result.get('msg')}")
                    return False
                
        except Exception as e:
            logger.error(f"❌ 写入推文数据异常: {e}")
            return False
    
    def write_summary_data(self, summary_data: Dict) -> bool:
        """
        写入摘要数据
        
        Args:
            summary_data: 摘要数据字典
        
        Returns:
            是否成功
        """
        try:
            # 确保工作表存在
            sheet_id = self.create_table_if_not_exists("推文摘要", [
                {"title": "推文URL", "type": "text"},
                {"title": "摘要内容", "type": "text"},
                {"title": "生成时间", "type": "text"},
                {"title": "模型版本", "type": "text"},
                {"title": "处理状态", "type": "text"},
                {"title": "处理耗时", "type": "text"}
            ])
            
            if not sheet_id:
                return False
            
            # 准备写入数据
            url = f"https://open.feishu.cn/open-apis/sheets/v2/spreadsheets/{self.app_token}/values"
            
            # 构建数据行
            row_data = [
                summary_data.get("tweet_url", ""),
                summary_data.get("summary", ""),
                summary_data.get("generated_at", ""),
                summary_data.get("model_version", "GLM-4"),
                summary_data.get("status", "success"),
                summary_data.get("processing_time", "")
            ]
            
            data = {
                "valueRange": {
                    "range": f"{sheet_id}!A1",  # 从A1开始写入
                    "values": [row_data]
                }
            }
            
            response = requests.post(url, headers=self.get_headers(), json=data)
            result = response.json()
            
            if result.get("code") == 0:
                logger.info(f"✅ 摘要数据写入成功: {summary_data.get('tweet_url', '')}")
                return True
            else:
                logger.error(f"❌ 摘要数据写入失败: {result.get('msg')}")
                return False
                
        except Exception as e:
            logger.error(f"❌ 写入摘要数据异常: {e}")
            return False


# 全局实例（使用你的飞书凭据）
def get_feishu_client():
    """获取飞书客户端实例"""
    return FeishuIntegration(
        app_id="cli_a84c9de8ecbfd00c",
        app_secret="aU3cpYrRqpPenmpZs9uMLhqfYsQdPOyd",
        app_token="U5klbAGnvaAjNzs6Y0WcysZRnAg"
    )


if __name__ == "__main__":
    """测试飞书集成"""
    print("🧪 测试飞书多维表格集成...")
    
    try:
        client = get_feishu_client()
        
        # 测试获取Token
        token = client.get_tenant_access_token()
        print(f"✅ Token获取成功: {token[:20]}...")
        
        # 测试获取应用信息
        app_token = 'U5klbAGnvaAjNzs6Y0WcysZRnAg'
        print(f"📋 应用Token: {app_token}")
        
        # 显示数据表信息
        print("📊 数据表映射:")
        for table_name, table_id in client.table_ids.items():
            print(f"   {table_name}: {table_id}")
        
        # 测试写入推文数据
        test_tweet = {
            "url": "https://twitter.com/test/status/123456789",
            "userHandle": "@testuser",
            "userName": "Test User",
            "text": "这是一条测试推文内容，用于验证飞书API写入功能",
            "utc_time": "2025-01-01T12:00:00Z",
            "beijing_time": "2025-01-01T20:00:00+08:00",
            "captured_at": "2025-01-01T20:01:00",
            "status": "成功"
        }
        
        print("\\n🧪 测试写入推文数据...")
        success = client.write_tweet_data(test_tweet)
        if success:
            print("✅ 推文数据写入测试成功")
        else:
            print("❌ 推文数据写入测试失败")
            
    except Exception as e:
        print(f"❌ 测试失败: {e}")
        import traceback
        traceback.print_exc()