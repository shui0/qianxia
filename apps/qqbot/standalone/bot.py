from pathlib import Path

import nonebot
from nonebot.adapters.onebot.v11 import Adapter
from nonebot.adapters.onebot.v11.config import Config as OneBotConfig
from qianxia_account import AccountConfig, AccountGuard


def configure():
    nonebot.init(host="127.0.0.1", port=8080, driver="~fastapi", log_level="WARNING")
    driver = nonebot.get_driver()
    account = nonebot.get_plugin_config(AccountConfig)
    driver.server_app.add_middleware(AccountGuard, expected_id=str(account.qianxia_bot_qq))
    token = nonebot.get_plugin_config(OneBotConfig).onebot_access_token
    if not token or token == "replace-with-a-random-token":
        raise RuntimeError("请在 .env 中配置随机生成的 ONEBOT_V11_ACCESS_TOKEN")
    driver.register_adapter(Adapter)
    nonebot.load_from_toml(str(Path(__file__).with_name("pyproject.toml")))
    if nonebot.get_plugin("qianxia_chat") is None:
        raise RuntimeError("千夏插件加载失败，请检查启动日志")
    from qianxia_admin import install_admin
    install_admin(driver.server_app)


if __name__ == "__main__":
    configure()
    nonebot.run()
