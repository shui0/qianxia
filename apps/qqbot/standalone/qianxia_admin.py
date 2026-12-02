"""Local voice preview and explicit group delivery using the connected bot."""

import asyncio
import base64
from collections import OrderedDict
from pathlib import Path
import secrets
import time
from typing import Literal

import nonebot
from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, Field, model_validator

from qianxia_account import AccountConfig


class GenerateVoice(BaseModel):
    text: str = Field(min_length=1, max_length=200)


class SendVoice(BaseModel):
    group_id: int | None = Field(default=None, gt=0)
    user_id: int | None = Field(default=None, ge=10000, le=999999999999)
    audio_id: str

    @model_validator(mode="after")
    def one_recipient(self):
        if (self.group_id is None) == (self.user_id is None):
            raise ValueError("请选择一个群或一个私聊 QQ，不能同时指定")
        return self


def install_admin(app):
    token = secrets.token_urlsafe(32)
    clips = OrderedDict()
    generation_lock = asyncio.Lock()
    delivery_lock = asyncio.Lock()

    def check(request, *, operation=True):
        if (not request.client or request.client.host not in {"127.0.0.1", "::1"}
                or request.headers.get("host") not in {"127.0.0.1:8080", "localhost:8080", "[::1]:8080"}):
            raise HTTPException(403, "后台仅允许本机访问")
        if operation and not secrets.compare_digest(request.headers.get("x-admin-token", ""), token):
            raise HTTPException(403, "页面已过期，请刷新后台")
        if request.method == "POST" and request.headers.get("origin") != f"http://{request.headers['host']}":
            raise HTTPException(403, "请求来源不匹配，请从本机后台操作")

    def connected_bot():
        expected = str(nonebot.get_plugin_config(AccountConfig).qianxia_bot_qq)
        bot = nonebot.get_bots().get(expected)
        if bot is None:
            raise HTTPException(503, "机器人小号未连接，请先完成 NapCat 登录")
        return bot

    def get_clip(audio_id):
        for key in list(clips):
            if time.monotonic() - clips[key]["created"] > 1800:
                del clips[key]
        if audio_id not in clips:
            raise HTTPException(404, "试听已过期，请重新生成")
        return clips[audio_id]

    async def groups(bot):
        try:
            return await bot.get_group_list()
        except Exception:
            raise HTTPException(502, "获取群列表失败，请检查小号连接") from None

    @app.get("/admin/voice", response_class=HTMLResponse)
    async def page(request: Request):
        check(request, operation=False)
        html = Path(__file__).with_name("voice_admin.html").read_text(encoding="utf-8")
        return HTMLResponse(html.replace("__ADMIN_TOKEN__", token), headers={
            "Cache-Control": "no-store", "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
        })

    @app.get("/admin/voice/groups")
    async def list_groups(request: Request):
        check(request)
        bot = connected_bot()
        records = await groups(bot)
        return {"account": bot.self_id, "groups": [
            {"id": int(row["group_id"]), "name": str(row["group_name"])} for row in records
        ]}

    @app.get("/admin/voice/friends")
    async def list_friends(request: Request):
        check(request)
        bot = connected_bot()
        try:
            records = await bot.get_friend_list()
        except Exception:
            raise HTTPException(502, "获取好友列表失败，请重试或直接输入 QQ 号") from None
        return {"account": bot.self_id, "friends": [
            {"id": int(row["user_id"]), "name": str(row.get("remark") or row.get("nickname") or row["user_id"])}
            for row in records
        ]}

    @app.post("/admin/feed/video")
    async def send_feed_video(request: Request, kind: Literal["cos", "bangdream"] = "cos"):
        check(request)
        bot = connected_bot()
        from plugins import qianxia_feed
        if kind == "bangdream" and not qianxia_feed.config.qianxia_feed_bangdream_enabled:
            raise HTTPException(409, "邦邦分享尚未启用")
        records = await groups(bot)
        if not any(int(row["group_id"]) == qianxia_feed.config.qianxia_feed_group for row in records):
            raise HTTPException(400, "小号不在定时分享的群里")
        try:
            receipt = await qianxia_feed.publish(video_only=True, bangdream=kind == "bangdream")
        except Exception:
            raise HTTPException(502, "发送未确认，请先查看群消息") from None
        if receipt is None:
            raise HTTPException(409, "没有找到可发的新视频，或已超过分享时段")
        return receipt

    @app.post("/admin/voice/generate")
    async def generate(request: Request, payload: GenerateVoice):
        check(request)
        text = payload.text.strip()
        if not text:
            raise HTTPException(400, "先输入想让千夏念的文字")
        if generation_lock.locked():
            raise HTTPException(409, "正在生成另一段语音，请稍等")
        from plugins.qianxia_voice import synthesize
        async with generation_lock:
            try:
                audio = await synthesize(text)
            except Exception:
                raise HTTPException(502, "语音生成失败或超时，请检查语音服务后重试") from None
        audio_id = secrets.token_urlsafe(24)
        clips[audio_id] = {"audio": audio, "text": text, "created": time.monotonic(), "sent": False}
        while len(clips) > 16:
            clips.popitem(last=False)
        return {"audio_id": audio_id, "text": text}

    @app.get("/admin/voice/audio/{audio_id}")
    async def preview(audio_id: str, request: Request):
        check(request)
        return Response(get_clip(audio_id)["audio"], media_type="audio/wav", headers={"Cache-Control": "no-store"})

    @app.post("/admin/voice/send")
    async def send(request: Request, payload: SendVoice):
        check(request)
        async with delivery_lock:
            clip = get_clip(payload.audio_id)
            if clip["sent"]:
                raise HTTPException(409, "这段语音已经发送过，请重新生成后再发")
            bot = connected_bot()
            if payload.group_id is not None:
                records = await groups(bot)
                target = next((row for row in records if int(row["group_id"]) == payload.group_id), None)
                if target is None:
                    raise HTTPException(400, "小号不在这个群，请刷新群列表")
                recipient = str(target["group_name"])
            else:
                recipient = f"QQ {payload.user_id}"
            # Mark before submission: an ambiguous timeout must not silently resend.
            clip["sent"] = True
            try:
                message = [{
                    "type": "record", "data": {"file": "base64://" + base64.b64encode(clip["audio"]).decode("ascii")}
                }]
                if payload.group_id is not None:
                    result = await bot.send_group_msg(group_id=payload.group_id, message=message)
                else:
                    result = await bot.send_private_msg(user_id=payload.user_id, message=message)
            except Exception:
                detail = "发送未确认，请先查看对应聊天，避免重复发送"
                if payload.user_id is not None:
                    detail += "；非好友或受 QQ 限制时可能无法私聊，建议先加小号好友"
                raise HTTPException(502, detail) from None
            return {"recipient": recipient, "kind": "group" if payload.group_id is not None else "private",
                    "group": recipient if payload.group_id is not None else None, "message_id": result.get("message_id")}
