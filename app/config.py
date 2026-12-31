from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "云资源监控平台"

    admin_bootstrap_user: str = "admin"
    admin_bootstrap_pass: str = "<<填写>>"
    auth_secret_key: str = "<<填写>>"
    auth_token_expire_minutes: int = 60

    # Support both current ALIYUN_* and legacy ALIBABA_* env names.
    aliyun_access_key_id: str = Field(
        default="<<填写>>",
        validation_alias=AliasChoices("ALIYUN_ACCESS_KEY_ID", "ALIBABA_CLOUD_ACCESS_KEY_ID"),
    )
    aliyun_access_key_secret: str = Field(
        default="<<填写>>",
        validation_alias=AliasChoices("ALIYUN_ACCESS_KEY_SECRET", "ALIBABA_CLOUD_ACCESS_KEY_SECRET"),
    )
    aliyun_region: str = Field(
        default="<<填写>>",
        validation_alias=AliasChoices("ALIYUN_REGION", "ALIBABA_REGION"),
    )

    volcengine_access_key: str = "<<填写>>"
    volcengine_secret_key: str = "<<填写>>"
    volcengine_region: str = "<<填写>>"

    tencent_secret_id: str = Field(
        default="<<填写>>",
        validation_alias=AliasChoices("TENCENT_SECRET_ID", "TENCENTCLOUD_SECRET_ID"),
    )
    tencent_secret_key: str = Field(
        default="<<填写>>",
        validation_alias=AliasChoices("TENCENT_SECRET_KEY", "TENCENTCLOUD_SECRET_KEY"),
    )
    tencent_region: str = Field(
        default="<<填写>>",
        validation_alias=AliasChoices("TENCENT_REGION", "TENCENTCLOUD_REGION"),
    )

    feishu_smtp_host: str = "<<填写>>"
    feishu_smtp_port: int = 587
    feishu_smtp_user: str = "<<填写>>"
    feishu_smtp_pass: str = "<<填写>>"
    feishu_mail_from: str = "<<填写>>"
    feishu_mail_to: str = "<<填写, 多个逗号分隔>>"

    feishu_bot_webhook: str = "<<填写>>"
    feishu_bot_secret: str = "<<可选>>"

    schedule_daily_cron: str = "0 2 * * *"
    schedule_weekly_cron: str = "0 8 * * 1"
    weekly_report_enabled: bool = True
    weekly_report_subject: str = "运维资产周报"
    domain_expire_threshold_days: int = 30
    timezone: str = "Asia/Shanghai"

    database_url: str = "sqlite:///./data/app.db"

    # Tencent Cloud 4-stream integration settings
    tencent_api_max_qps: int = 40
    tencent_api_max_retries: int = 5
    enable_event_fallback: bool = True
    tencent_webhook_token: str = ""

    # Stream 4: TheWake PostgreSQL read-only usage_records aggregation
    thewake_pg_dsn: str = ""
    thewake_pg_table: str = "usage_records"
    thewake_pg_time_column: str = "created_at"
    thewake_pg_tokens_column: str = "total_tokens"
    thewake_ssh_key_path: str = ""


settings = Settings()
