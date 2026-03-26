你可以使用阿里云提供的 Python SDK 来调用 OpenAPI 获取账号资产信息，例如：

账号余额（通过 BSS OpenAPI）
域名到期时间（通过 Domain 或 AlibabaCloud DNS 相关 API）

下面是一个完整的 Python 脚本示例，展示如何：

使用 AccessKey 安全地初始化客户端（从环境变量读取）  
查询 当前账号余额  
查询 所有域名及其到期时间

✅ 前提条件

安装所需 SDK
pip install alibabacloud_bssopenapi20171214==2.0.25 \
           alibabacloud_domain20180129==3.0.13 \
           alibabacloud_tea_openapi==0.3.7 \
           alibabacloud_tea_util==0.3.10

推荐使用新版 Alibaba Cloud SDK for Python (Tea-based)，更安全、易维护。

创建 RAM 用户并授权（强烈推荐不要用主账号 AK）

为 RAM 用户授予以下权限策略：
AliyunBSSReadOnlyAccess（查余额）
AliyunDomainReadOnlyAccess（查域名）

设置环境变量（避免硬编码 AK）
export ALIBABA_CLOUD_ACCESS_KEY_ID='your-access-key-id'
export ALIBABA_CLOUD_ACCESS_KEY_SECRET='your-access-key-secret'

🐍 Python 脚本：get_assets.py

import os
from alibabacloud_bssopenapi20171214.client import Client as BssClient
from alibabacloud_domain20180129.client import Client as DomainClient
from alibabacloud_tea_openapi import models as open_api_models
from alibabacloud_tea_util import models as util_models

def create_bss_client():
    config = open_api_models.Config(
        access_key_id=os.getenv('ALIBABA_CLOUD_ACCESS_KEY_ID'),
        access_key_secret=os.getenv('ALIBABA_CLOUD_ACCESS_KEY_SECRET'),
        endpoint='business.aliyuncs.com',
        region_id='cn-hangzhou'  # BSS 固定用 cn-hangzhou
    )
    return BssClient(config)

def create_domain_client():
    config = open_api_models.Config(
        access_key_id=os.getenv('ALIBABA_CLOUD_ACCESS_KEY_ID'),
        access_key_secret=os.getenv('ALIBABA_CLOUD_ACCESS_KEY_SECRET'),
        endpoint='domain.aliyuncs.com',
        region_id='cn-hangzhou'
    )
    return DomainClient(config)

def get_account_balance():
    client = create_bss_client()
    try:
        response = client.get_account_balance()
        balance = response.body.data.available_amount
        print(f"✅ 账号可用余额: {balance} 元")
        return balance
    except Exception as e:
        print(f"❌ 获取余额失败: {e}")
        return None

def list_domains_with_expiry():
    client = create_domain_client()
    page_num = 1
    page_size = 50
    total_count = 0

    print("n🔍 正在查询域名列表及到期时间...")
    while True:
        try:
            request = {
                "page_num": page_num,
                "page_size": page_size
            }
            response = client.query_domain_list(**request)
            data = response.body
            domains = data.domain_list.domain if data.domain_list else []
            
            if not domains:
                break

            total_count += len(domains)
            for domain in domains:
                print(f"  🌐 域名: {domain.domain_name:<30} | 到期时间: {domain.expiration_date}")

            if len(domains) < page_size:
                break
            page_num += 1
        except Exception as e:
            print(f"❌ 查询域名失败: {e}")
            break

    print(f"n📌 共查询到 {total_count} 个域名。")

if name == "main":
    print("🚀 开始获取阿里云账号资产信息...n")
    
    # 1. 获取余额
    get_account_balance()
    
    # 2. 获取域名及到期时间
    list_domains_with_expiry()
    
    print("n✅ 资产信息获取完成！")

🔒 安全建议

永远不要将 AK 硬编码在代码中 → 使用环境变量或 KMS 凭据管理（参考你知识库中的 [1]）
生产环境建议使用 ECS 实例 RAM 角色 或 STS 临时凭证
定期轮转 AccessKey（可结合 KMS 自动轮转，见 [1]）

📌 补充说明
功能   API 产品   权限策略
查询余额   BSSOpenAPI   AliyunBSSReadOnlyAccess

查询域名   Domain   AliyunDomainReadOnlyAccess

如果你还想查 ECS 实例、RDS、OSS 等资源到期时间，可以调用 云治理中心（Governance） 或 配置审计（Config） 的 API，但域名和余额是最常见的两类资产。

需要我帮你扩展支持 证书（SSL）、ECS 实例到期、CDN 流量包余量 等功能吗？欢迎继续提问！