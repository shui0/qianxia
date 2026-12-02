import unittest
from unittest.mock import AsyncMock

from qianxia_account import AccountGuard


class AccountGuardTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_selected_account_reaches_adapter(self):
        app = AsyncMock()
        guard = AccountGuard(app, "10001")
        for headers in ([], [(b"x-self-id", b"20002")],
                        [(b"x-self-id", b"10001"), (b"x-self-id", b"20002")]):
            send = AsyncMock()
            await guard({"type": "websocket", "path": "/onebot/v11/ws/", "headers": headers}, AsyncMock(), send)
            self.assertEqual(send.call_args.args[0]["code"], 1008)
        app.assert_not_awaited()
        await guard({"type": "websocket", "path": "/onebot/v11/ws", "headers": [(b"x-self-id", b"10001")]}, AsyncMock(), AsyncMock())
        app.assert_awaited_once()
