from __future__ import annotations

from functools import partial

from application.business_autonomy.channel_contracts import ChannelKind
from application.business_autonomy.provider_admin_contract import ProviderDefinition, ProviderSecretField

CANON_PROVIDER_CATALOG = True


def _token(label: str, secret_name: str, *, placeholder: str = "", kind: str = "token", required: bool = True) -> ProviderSecretField:
    return ProviderSecretField(field_key=secret_name, secret_name=secret_name, label=label, placeholder=placeholder, secret_kind=kind, required=required)


_BRIDGE_MESSAGING_TITLES = {"vk": "VK", "max": "MAX", "instagram": "Instagram Direct", "messenger": "Facebook Messenger", "slack": "Slack", "discord": "Discord", "viber": "Viber", "line": "LINE", "wechat": "WeChat", "kakaotalk": "KakaoTalk"}
_BRIDGE_NATIVE_FIELDS = {"vk": (_token("Group Access Token", "access_token", placeholder="vk-group-token", required=False), _token("Group ID", "group_id", placeholder="123456", kind="config", required=False), _token("Callback Confirmation Code", "confirmation_code", placeholder="vk-confirmation-code", kind="config", required=False)), "max": (_token("Bot Access Token", "access_token", placeholder="max-bot-token", required=False), _token("MAX Bot ID", "bot_id", placeholder="123456789", kind="config", required=False),
                                      _token("MAX Group Chat IDs", "chat_ids", placeholder="123456,789012", kind="config", required=False)), "instagram": (_token("Meta App Secret", "app_secret", placeholder="meta-app-secret", kind="signing_secret", required=False), _token("Meta Verify Token", "verify_token", placeholder="meta-verify-token", kind="config", required=False), _token("Instagram Access Token", "access_token", placeholder="IGAA...", required=False), _token("Instagram Professional User ID", "ig_user_id", placeholder="178414...", kind="config", required=False)), "messenger": (_token("Meta App Secret", "app_secret", placeholder="meta-app-secret", kind="signing_secret", required=False), _token("Meta Verify Token", "verify_token", placeholder="meta-verify-token", kind="config", required=False), _token("Page Access Token", "access_token", placeholder="EAAB...", required=False), _token("Facebook Page ID", "page_id", placeholder="123456789", kind="config", required=False)), "slack": (_token("Bot Token", "bot_token", placeholder="xoxb-...", required=False), _token("Slack Team ID", "team_id", placeholder="T...", kind="config", required=False), _token("Slack App ID", "api_app_id", placeholder="A...", kind="config", required=False)), "discord": (_token("Application Public Key", "application_public_key", placeholder="discord-application-public-key", kind="config", required=False), _token("Discord Application ID", "application_id", placeholder="123456789", kind="config", required=False), _token("Bot Token", "bot_token", placeholder="discord-bot-token", required=False)), "line": (_token("Channel Access Token", "channel_access_token", placeholder="line-channel-access-token", required=False), _token("Channel Secret", "channel_secret", placeholder="line-channel-secret", kind="signing_secret", required=False), _token("LINE Bot User ID", "bot_user_id", placeholder="U...", kind="config", required=False)), "viber": (_token("Bot Auth Token", "auth_token", placeholder="viber-auth-token", required=False), _token("Sender Name", "sender_name", placeholder="BusinessAIOS", kind="config", required=False)), "wechat": (_token("WeChat Official Account ID", "to_user_name", placeholder="gh_...", kind="config", required=False),), "kakaotalk": (_token("KakaoTalk Bot ID", "bot_id", placeholder="bot-id", kind="config", required=False),)}
MESSAGING_INTERNAL_CHANNELS = frozenset({"api"})
MESSAGING_CHANNEL_PROVIDER_KEYS = {"telegram": "telegram_bot", "whatsapp": "whatsapp_cloud", "email": "email_connector", "sms": "sms_connector", "web_chat": "generic_website", **{channel: f"{channel}_messaging" for channel in _BRIDGE_MESSAGING_TITLES}}
BRIDGE_MESSAGING_PROVIDER_KEYS = frozenset(MESSAGING_CHANNEL_PROVIDER_KEYS[channel] for channel in _BRIDGE_MESSAGING_TITLES)
MESSAGING_GUARDED_WRITE_PROVIDER_KEYS = frozenset({'telegram_bot', 'whatsapp_cloud', 'vk_messaging', 'max_messaging', 'slack_messaging', 'discord_messaging', 'instagram_messaging', 'messenger_messaging', 'line_messaging', 'viber_messaging', 'email_connector'})


def _bridge_messaging_provider(channel: str, title: str) -> ProviderDefinition:
    return ProviderDefinition(provider_key=f"{channel}_messaging", title=title, connector_id=f"messaging.{channel}", adapter_key="chatbot.default", channel_kind=ChannelKind.CHATBOT, domain="communications", description={"vk": "VK native callback and signed bridge through the canonical messaging runtime.", "max": "MAX native API/webhook and signed bridge through the canonical messaging runtime.", "slack": "Slack Events API and signed bridge through the canonical messaging runtime.", "discord": "Discord signed HTTP ingress and bridge through the canonical messaging runtime.", "line": "LINE Messaging API and signed bridge through the canonical messaging runtime.", "viber": "Viber Bot API and signed bridge through the canonical messaging runtime.", "instagram": "Instagram professional messaging webhook plus guarded Meta Send API through the canonical messaging runtime.", "messenger": "Facebook Page messaging webhook plus guarded Messenger Send API through the canonical messaging runtime."}.get(channel, f"{title} signed provider-webhook bridge through the canonical messaging runtime."), secret_fields=(_token({"vk": "Bridge Webhook Secret", "max": "Bridge Webhook Secret", "slack": "Slack Signing Secret", "discord": "Bridge Webhook Secret"}.get(channel, "Webhook Secret"), "webhook_secret", placeholder=f"{channel}-webhook-secret", kind="signing_secret"), *_BRIDGE_NATIVE_FIELDS.get(channel, ())), default_non_ai_mode="channel_driven", default_action_type="communications_write", messaging_channel=channel, messaging_capabilities={"plain_text": True, **({"buttons": True} if channel == "vk" else {}), **({"attachments": True} if channel in {"vk", "max"} else {})}, messaging_live_probe_supported=channel in {'vk', 'max', 'slack', 'discord', 'line', 'viber'})


# Keep the routing, action and onboarding defaults common to each provider family.
_messaging = partial(ProviderDefinition, channel_kind=ChannelKind.CHATBOT, domain="communications",
                     default_non_ai_mode="channel_driven", default_action_type="communications_write")
_backoffice = partial(ProviderDefinition, channel_kind=ChannelKind.BACKOFFICE,
                      default_non_ai_mode="delegated", default_action_type="task_create")
_website = partial(ProviderDefinition, channel_kind=ChannelKind.WEBSITE, domain="website",
                   default_non_ai_mode="supervised", default_action_type="profile_publish")
_commerce = partial(ProviderDefinition, channel_kind=ChannelKind.COMMERCE, domain="commerce",
                    default_non_ai_mode="policy_guided", default_action_type="platform_listing_write")
_marketplace = partial(_commerce, domain="marketplace")
_ads = partial(ProviderDefinition, channel_kind=ChannelKind.CAMPAIGN_ADS, domain="ads",
               default_non_ai_mode="supervised", default_action_type="campaign_launch")
_infrastructure = partial(ProviderDefinition, channel_kind=ChannelKind.API_BUSINESS, domain="platform_infra",
                          default_non_ai_mode="delegated", default_action_type="internal_execution",
                          supports_business_onboarding=False)


PROVIDERS: tuple[ProviderDefinition, ...] = (
    _messaging("telegram_bot", "Telegram Bot", connector_id="telegram", adapter_key="chatbot.telegram",
        description="Подключение бота Telegram как управляемого business channel.",
        secret_fields=(
            _token("Bot Token", "bot_token", placeholder="123456:ABC..."),
            _token("Webhook Secret", "webhook_secret", placeholder="generated automatically", kind="signing_secret", required=False),
        ),
        messaging_channel="telegram",
        messaging_capabilities={"plain_text": True, "buttons": True, "attachments": True},
        messaging_live_probe_supported=True,
    ),
    _messaging("whatsapp_cloud", "WhatsApp Cloud", connector_id="whatsapp", adapter_key="chatbot.whatsapp",
        description="Подключение WhatsApp business messaging.",
        secret_fields=(
            _token("Access Token", "access_token", placeholder="EAAB..."),
            _token("Phone Number ID", "phone_number_id", placeholder="1234567890", kind="config"),
            _token("App Secret", "app_secret", placeholder="meta-app-secret", kind="signing_secret"),
            _token("Webhook Verify Token", "verify_token", placeholder="whatsapp-verify-token", kind="config"),
        ),
        messaging_channel="whatsapp",
        messaging_capabilities={"plain_text": True, "buttons": True, "attachments": True},
        messaging_live_probe_supported=True,
    ),
    _messaging("email_connector", "Email Connector", connector_id="communications.email", adapter_key="chatbot.email",
        description="SMTP outbound connector for governed business communications; inbox/read is not live-ready.",
        secret_fields=(
            _token("SMTP Host", "smtp_host", placeholder="smtp.example.com", kind="config"),
            _token("SMTP Port", "smtp_port", placeholder="587", kind="config"),
            _token("SMTP Security", "smtp_security", placeholder="starttls", kind="config"),
            _token("SMTP Username", "smtp_username", placeholder="user@example.com", kind="username", required=False),
            _token("SMTP Password", "smtp_password", placeholder="smtp-password", kind="password", required=False),
            _token("Legacy SMTP/API Token", "api_token", placeholder="optional-token", required=False),
            _token("From Address", "from_address", placeholder="ops@example.com", kind="config"),
        ),
        messaging_channel="email",
        messaging_capabilities={"plain_text": True, "subject_line": True},
        messaging_live_probe_supported=True,
    ),
    _messaging("sms_connector", "SMS Connector", connector_id="communications.sms", adapter_key="chatbot.sms",
        description="Contract-only SMS integration slot; a concrete vendor transport, auth contract and delivery evidence must be selected before live use.",
        secret_fields=(),
        supports_business_onboarding=False,
        messaging_channel="sms",
        messaging_capabilities={"plain_text": True},
        messaging_live_probe_supported=False,
    ),
    *tuple(_bridge_messaging_provider(channel, title) for channel, title in _BRIDGE_MESSAGING_TITLES.items()),
    _backoffice("call_tracking", "Call Tracking", connector_id="communications.call_tracking", adapter_key="backoffice.call_tracking",
        domain="communications",
        description="Call tracking and attribution connector.",
        secret_fields=(
            _token("API Token", "api_token", placeholder="call-tracking-token"),
            _token("Workspace ID", "workspace_id", placeholder="workspace-1", kind="config"),
        ),
    ),
    _website("generic_website", "Generic Website", connector_id="website.site", adapter_key="website.default",
        description="Подключение сайта как web-business system с supervised/low-autonomy path.",
        secret_fields=(
            _token("Webhook Secret", "webhook_secret", placeholder="site-webhook-secret", kind="signing_secret"),
            _token("Verified Chat Site Domain", "site_domain", placeholder="chat.example.com", kind="config", required=False),
            _token("Admin API Key", "admin_api_key", placeholder="optional-admin-key", kind="api_key"),
        ),
        messaging_channel="web_chat",
        messaging_capabilities={"plain_text": True, "buttons": True},
        messaging_live_probe_supported=False,
    ),
    _website("webflow", "Webflow", connector_id="website.webflow", adapter_key="website.webflow",
        description="Webflow site/business connector.",
        secret_fields=(_token("Webflow Token", "api_token", placeholder="webflow-token", kind="api_key"),),
    ),
    _website("wordpress", "WordPress", connector_id="website.wordpress", adapter_key="website.wordpress",
        description="WordPress site/business connector.",
        secret_fields=(
            _token("Application Password", "application_password", placeholder="xxxx xxxx xxxx", kind="password"),
            _token("Webhook Secret", "webhook_secret", placeholder="optional-webhook-secret", kind="signing_secret"),
        ),
    ),
    _commerce("shopify", "Shopify", connector_id="commerce.shopify", adapter_key="commerce.shopify",
        description="Shopify commerce business connector.",
        secret_fields=(
            _token("Admin Access Token", "admin_access_token", placeholder="shpat_..."),
            _token("Webhook Secret", "webhook_secret", placeholder="shopify-webhook-secret", kind="signing_secret"),
        ),
    ),
    _commerce("woocommerce", "WooCommerce", connector_id="commerce.woocommerce", adapter_key="commerce.woocommerce",
        description="WooCommerce store connector.",
        secret_fields=(
            _token("Consumer Key", "consumer_key", placeholder="ck_..."),
            _token("Consumer Secret", "consumer_secret", placeholder="cs_..."),
            _token("Store URL", "store_url", placeholder="https://shop.example.com", kind="url"),
        ),
    ),
    _marketplace("amazon_marketplace", "Amazon Marketplace", connector_id="marketplace.amazon", adapter_key="commerce.amazon_marketplace",
        description="Amazon marketplace onboarding for product and order surfaces.",
        secret_fields=(
            _token("Refresh Token", "refresh_token", placeholder="amzn-refresh-token"),
            _token("Seller ID", "seller_id", placeholder="A1SELLER", kind="config"),
        ),
    ),
    _marketplace("ebay_marketplace", "eBay Marketplace", connector_id="marketplace.ebay", adapter_key="commerce.ebay_marketplace",
        description="eBay marketplace onboarding for listings and order sync.",
        secret_fields=(
            _token("OAuth Token", "oauth_token", placeholder="ebay-token"),
            _token("Marketplace ID", "marketplace_id", placeholder="EBAY_US", kind="config"),
        ),
    ),
    _marketplace("etsy_marketplace", "Etsy Marketplace", connector_id="marketplace.etsy", adapter_key="commerce.etsy_marketplace",
        description="Etsy marketplace onboarding for shop catalog and order sync.",
        secret_fields=(
            _token("API Key", "api_key", placeholder="etsy-api-key"),
            _token("Shop ID", "shop_id", placeholder="123456", kind="config"),
        ),
    ),
    _marketplace("wildberries_marketplace", "Wildberries Marketplace", connector_id="marketplace.wildberries", adapter_key="commerce.wildberries_marketplace",
        description="Wildberries marketplace connector.",
        secret_fields=(
            _token("API Token", "api_token", placeholder="wb-token"),
        ),
    ),
    _marketplace("ozon_marketplace", "Ozon Marketplace", connector_id="marketplace.ozon", adapter_key="commerce.ozon_marketplace",
        description="Ozon marketplace connector.",
        secret_fields=(
            _token("Client ID", "client_id", placeholder="ozon-client-id", kind="config"),
            _token("API Key", "api_key", placeholder="ozon-api-key"),
        ),
    ),
    _backoffice("hubspot", "HubSpot", connector_id="crm.hubspot", adapter_key="backoffice.hubspot",
        domain="crm",
        description="HubSpot CRM connector.",
        secret_fields=(_token("Private App Token", "private_app_token", placeholder="pat-..."),),
    ),
    _ads("meta_ads", "Meta Ads", connector_id="ads.meta", adapter_key="campaign_ads.meta",
        description="Meta Ads campaign connector.",
        secret_fields=(
            _token("Access Token", "access_token", placeholder="EAAB..."),
            _token("Ad Account ID", "account_id", placeholder="act_123456", kind="config"),
        ),
    ),
    _ads("tiktok_ads", "TikTok Ads", connector_id="ads.tiktok", adapter_key="campaign_ads.tiktok",
        description="TikTok Ads campaign connector.",
        secret_fields=(
            _token("Access Token", "access_token", placeholder="tiktok-access-token"),
            _token("Advertiser ID", "advertiser_id", placeholder="advertiser-id", kind="config"),
        ),
    ),
    _infrastructure("postgres_runtime", "Postgres Runtime", connector_id="platform.postgres", adapter_key="api.default",
        description="Production Postgres backend for platform state and read/write surfaces.",
        secret_fields=(
            _token("Postgres DSN", "dsn", placeholder="postgres://user:pass@host:5432/db", kind="dsn"),
        ),
    ),
    _infrastructure("redis_runtime", "Redis Runtime", connector_id="platform.redis", adapter_key="api.default",
        description="Production Redis backend for idempotency, leases and fast coordination.",
        secret_fields=(
            _token("Redis URL", "redis_url", placeholder="redis://default:password@host:6379", kind="dsn"),
            _token("Redis Token", "redis_token", placeholder="optional-token", kind="api_key", required=False),
        ),
    ),
    _infrastructure("clickhouse_export", "ClickHouse Export", connector_id="platform.clickhouse", adapter_key="api.default",
        description="ClickHouse exporter for fleet reporting and analytics pipelines.",
        secret_fields=(
            _token("Endpoint", "endpoint", placeholder="https://clickhouse.example.com", kind="url"),
            _token("Database", "database", placeholder="analytics", kind="config"),
            _token("Username", "username", placeholder="default", kind="username", required=False),
            _token("Password", "password", placeholder="secret", kind="password", required=False),
        ),
    ),
    _ads("google_ads", "Google Ads", connector_id="ads.google", adapter_key="campaign_ads.google",
        description="Google Ads campaign connector.",
        secret_fields=(
            _token("Developer Token", "developer_token", placeholder="google-dev-token"),
            _token("Refresh Token", "refresh_token", placeholder="1//..."),
            _token("Client ID", "client_id", placeholder="client-id.apps.googleusercontent.com", kind="oauth_client"),
            _token("Client Secret", "client_secret", placeholder="client-secret", kind="oauth_client_secret"),
        ),
    ),
)


def provider_map() -> dict[str, ProviderDefinition]:
    return {item.provider_key: item for item in PROVIDERS}


__all__ = ["BRIDGE_MESSAGING_PROVIDER_KEYS", "CANON_PROVIDER_CATALOG", "MESSAGING_CHANNEL_PROVIDER_KEYS",
           "MESSAGING_GUARDED_WRITE_PROVIDER_KEYS", "MESSAGING_INTERNAL_CHANNELS", "PROVIDERS", "provider_map"]
