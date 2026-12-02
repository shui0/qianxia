"""Reject unintended QQ accounts before the OneBot adapter connects."""

from pydantic import BaseModel, Field


class AccountConfig(BaseModel):
    qianxia_bot_qq: int = Field(ge=1, le=999999999999)


class AccountGuard:
    def __init__(self, app, expected_id: str):
        self.app = app
        self.expected_id = expected_id.encode("ascii")

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket" and scope["path"].rstrip("/") == "/onebot/v11/ws":
            identities = [value for key, value in scope.get("headers", []) if key.lower() == b"x-self-id"]
            if identities != [self.expected_id]:
                await send({"type": "websocket.close", "code": 1008, "reason": "QQ account is not allowed"})
                return
        await self.app(scope, receive, send)
