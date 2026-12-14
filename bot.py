import asyncio
import json
import math
import os
import random
import time
from collections import deque
from datetime import datetime, timedelta
from io import BytesIO
from typing import Optional, Union
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageOps

import discord
from discord import app_commands
from discord.ext import commands

TOKEN = os.getenv("DISCORD_TOKEN")
# 設定檔位置。在 Railway 建議掛載 Volume 並設為 /data/config.json，重啟後設定才不會消失
DATA_FILE = os.getenv("DATA_FILE", "config.json")

BOT_STARTED = int(time.time())  # 這次啟動的時間
VERSION = (os.getenv("RAILWAY_GIT_COMMIT_SHA") or "unknown")[:7]  # 目前部署的版本編號

intents = discord.Intents.default()
intents.members = True  # 偵測成員加入需要
intents.message_content = True  # 讀取訊息內容（早安晚安回覆需要）

bot = commands.Bot(command_prefix="!", intents=intents)


# ---------- 設定的讀取與儲存（每個伺服器各自一份）----------
def load_config() -> dict:
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_config() -> None:
    """先寫到暫存檔再替換，避免寫到一半當機把設定檔弄壞；寫入失敗只記錄，不影響機器人運作"""
    try:
        folder = os.path.dirname(DATA_FILE)
        if folder:
            os.makedirs(folder, exist_ok=True)
        tmp_path = DATA_FILE + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, DATA_FILE)
    except OSError as e:
        print(f"⚠️ 設定檔儲存失敗（{DATA_FILE}）：{e}")


config = load_config()


def guild_cfg(guild_id: int) -> dict:
    return config.setdefault(str(guild_id), {})


# ---------- 權限判斷 ----------
# 機器人作者：自動讀取機器人的擁有者，也可以在環境變數 BOT_OWNER_ID 額外指定（多人用逗號分隔）
author_ids: set[int] = {int(x) for x in os.getenv("BOT_OWNER_ID", "").replace(" ", "").split(",") if x.isdigit()}


def is_owner_level(member: discord.Member) -> bool:
    """機器人作者或伺服器擁有者"""
    return member.id in author_ids or member.guild.owner_id == member.id


def is_admin(member: discord.Member) -> bool:
    """作者、伺服器擁有者，或被授權的管理員（被防詐處理中的管理員暫時失去權限，直到被解除）"""
    if is_owner_level(member):
        return True
    cfg = guild_cfg(member.guild.id)
    if str(member.id) in cfg.get("quarantine", {}):
        return False
    return member.id in cfg.get("admins", [])


def admin_only():
    async def predicate(interaction: discord.Interaction) -> bool:
        if isinstance(interaction.user, discord.Member) and is_admin(interaction.user):
            return True
        raise app_commands.CheckFailure("no permission")

    return app_commands.check(predicate)


# ---------- 啟動 ----------
@bot.event
async def setup_hook():
    # 讀取機器人作者（如果是團隊擁有，則包含所有團隊成員）
    try:
        app = await bot.application_info()
        if app.team:
            author_ids.update(m.id for m in app.team.members)
        else:
            author_ids.add(app.owner.id)
    except discord.HTTPException as e:
        print(f"⚠️ 無法取得機器人作者資訊：{e}")
    bot.add_dynamic_items(ClaimRoleButton)  # 讓領取身分組的按鈕重啟後依然有效
    try:
        synced = await bot.tree.sync()  # 每次啟動都把最新的指令同步到 Discord
        print(f"✅ 已同步 {len(synced)} 個指令（版本：{VERSION}）")
    except discord.HTTPException as e:
        print(f"⚠️ 指令同步失敗：{e}")


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.CheckFailure):
        msg = "❌ 只有機器人作者、伺服器擁有者或被授權的管理員可以使用這個指令。"
    else:
        print(f"⚠️ 指令錯誤：{error}")
        msg = "❌ 發生錯誤，請稍後再試。"
    if interaction.response.is_done():
        await interaction.followup.send(msg, ephemeral=True)
    else:
        await interaction.response.send_message(msg, ephemeral=True)


@bot.event
async def on_ready():
    print(f"✅ 已登入：{bot.user}（ID: {bot.user.id}）")


# ---------- 管理指令（需要「管理伺服器」權限）----------
@bot.tree.command(name="設定歡迎頻道", description="設定要發送歡迎訊息的頻道")
@app_commands.describe(頻道="新成員加入時，歡迎訊息會發在這個頻道")
@admin_only()
@app_commands.guild_only()
async def set_welcome(interaction: discord.Interaction, 頻道: discord.TextChannel):
    perms = 頻道.permissions_for(interaction.guild.me)
    if not (perms.send_messages and perms.embed_links):
        await interaction.response.send_message(
            f"❌ 我在 {頻道.mention} 沒有「發送訊息」或「嵌入連結」權限，請先調整頻道權限。",
            ephemeral=True,
        )
        return
    guild_cfg(interaction.guild_id)["welcome_channel"] = 頻道.id
    save_config()
    await interaction.response.send_message(f"✅ 歡迎頻道已設定為 {頻道.mention}", ephemeral=True)


@bot.tree.command(name="設定自動身分組", description="設定新成員加入時自動獲得的身分組")
@app_commands.describe(身分組="新成員會自動獲得這個身分組")
@admin_only()
@app_commands.guild_only()
async def set_role(interaction: discord.Interaction, 身分組: discord.Role):
    me = interaction.guild.me
    if 身分組.is_default() or 身分組.managed:
        await interaction.response.send_message("❌ 這個身分組無法手動發放（@everyone 或機器人專用身分組）。", ephemeral=True)
        return
    if 身分組 >= me.top_role:
        await interaction.response.send_message(
            f"❌ {身分組.mention} 的位置比我的身分組高，我無法發放。\n"
            "請到「伺服器設定 → 身分組」，把我的身分組拖到它的上方。",
            ephemeral=True,
        )
        return
    cfg = guild_cfg(interaction.guild_id)
    if cfg.get("auto_role") != 身分組.id:
        cfg["auto_role_given"] = []  # 換了新的身分組，重新計算誰領過
    cfg["auto_role"] = 身分組.id
    save_config()
    await interaction.response.send_message(
        f"✅ 新成員將自動獲得 {身分組.mention}（每人只會給一次，退出再加入不會重複給）", ephemeral=True
    )


@bot.tree.command(name="關閉自動身分組", description="停止自動發放身分組")
@admin_only()
@app_commands.guild_only()
async def clear_role(interaction: discord.Interaction):
    guild_cfg(interaction.guild_id).pop("auto_role", None)
    save_config()
    await interaction.response.send_message("✅ 已關閉自動身分組", ephemeral=True)


@bot.tree.command(name="關閉歡迎訊息", description="停止發送歡迎訊息")
@admin_only()
@app_commands.guild_only()
async def clear_welcome(interaction: discord.Interaction):
    guild_cfg(interaction.guild_id).pop("welcome_channel", None)
    save_config()
    await interaction.response.send_message("✅ 已關閉歡迎訊息", ephemeral=True)


@bot.tree.command(name="目前設定", description="查看目前的歡迎頻道與自動身分組")
@admin_only()
@app_commands.guild_only()
async def show_settings(interaction: discord.Interaction):
    cfg = guild_cfg(interaction.guild_id)
    channel = interaction.guild.get_channel(cfg.get("welcome_channel", 0))
    leave = interaction.guild.get_channel(cfg.get("leave_channel", 0))
    role = interaction.guild.get_role(cfg.get("auto_role", 0))
    await interaction.response.send_message(
        f"📋 **目前設定**\n"
        f"歡迎頻道：{channel.mention if channel else '未設定'}\n"
        f"離開頻道：{leave.mention if leave else '未設定'}\n"
        f"自動身分組：{role.mention if role else '未設定'}",
        ephemeral=True,
    )


@bot.tree.command(name="測試歡迎", description="用你自己測試歡迎訊息的樣子")
@admin_only()
@app_commands.guild_only()
async def test_welcome(interaction: discord.Interaction):
    cfg = guild_cfg(interaction.guild_id)
    channel = interaction.guild.get_channel(cfg.get("welcome_channel", 0))
    if channel is None:
        await interaction.response.send_message("❌ 還沒設定歡迎頻道，請先用 /設定歡迎頻道", ephemeral=True)
        return
    await channel.send(embed=build_welcome_embed(interaction.user))
    await interaction.response.send_message(f"✅ 已在 {channel.mention} 發送測試訊息", ephemeral=True)


# ---------- 管理員授權（只有機器人作者與伺服器擁有者可用）----------
@bot.tree.command(name="新增管理員", description="授權某位成員使用機器人的管理員指令")
@app_commands.describe(成員="要授權的成員")
@app_commands.guild_only()
async def add_admin(interaction: discord.Interaction, 成員: discord.Member):
    if not is_owner_level(interaction.user):
        await interaction.response.send_message("❌ 只有機器人作者或伺服器擁有者可以新增管理員。", ephemeral=True)
        return
    if 成員.bot:
        await interaction.response.send_message("❌ 不能把機器人設為管理員。", ephemeral=True)
        return
    if is_owner_level(成員):
        await interaction.response.send_message(f"ℹ️ {成員.mention} 本來就有管理員權限（作者或伺服器擁有者）。", ephemeral=True)
        return
    admins = guild_cfg(interaction.guild_id).setdefault("admins", [])
    if 成員.id in admins:
        await interaction.response.send_message(f"ℹ️ {成員.mention} 已經是管理員了。", ephemeral=True)
        return
    admins.append(成員.id)
    save_config()
    await interaction.response.send_message(f"✅ 已授權 {成員.mention} 使用管理員指令。", ephemeral=True)


@bot.tree.command(name="移除管理員", description="取消某位成員的機器人管理員權限")
@app_commands.describe(成員="要取消授權的成員")
@app_commands.guild_only()
async def remove_admin(interaction: discord.Interaction, 成員: discord.Member):
    if not is_owner_level(interaction.user):
        await interaction.response.send_message("❌ 只有機器人作者或伺服器擁有者可以移除管理員。", ephemeral=True)
        return
    admins = guild_cfg(interaction.guild_id).setdefault("admins", [])
    if 成員.id not in admins:
        await interaction.response.send_message(f"ℹ️ {成員.mention} 不在管理員名單裡。", ephemeral=True)
        return
    admins.remove(成員.id)
    save_config()
    await interaction.response.send_message(f"✅ 已取消 {成員.mention} 的管理員權限。", ephemeral=True)


@bot.tree.command(name="管理員列表", description="查看目前有哪些人可以使用管理員指令")
@admin_only()
@app_commands.guild_only()
async def list_admins(interaction: discord.Interaction):
    guild = interaction.guild
    admin_ids = guild_cfg(guild.id).get("admins", [])
    lines = [f"👑 伺服器擁有者：<@{guild.owner_id}>"]
    if admin_ids:
        lines.append("🛡️ 被授權的管理員：\n" + "\n".join(f"・<@{uid}>" for uid in admin_ids))
    else:
        lines.append("🛡️ 被授權的管理員：目前沒有")
    await interaction.response.send_message("\n".join(lines), ephemeral=True)


# ---------- 一般指令（所有人都能用）----------
@bot.tree.command(name="重新整理指令", description="重新同步所有指令到 Discord（更新後新指令沒出現時使用）")
@app_commands.guild_only()
async def refresh_commands(interaction: discord.Interaction):
    if interaction.user.id not in author_ids:
        await interaction.response.send_message("❌ 只有機器人作者可以使用這個指令。", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    try:
        synced = await bot.tree.sync()
    except discord.HTTPException as e:
        await interaction.followup.send(f"❌ 同步失敗：{e}", ephemeral=True)
        return
    missing = sorted({c.name for c in bot.tree.get_commands()} - {c.name for c in synced})
    msg = (
        f"✅ 已重新同步 **{len(synced)}** 個指令\n"
        f"🔖 目前版本：`{VERSION}`（啟動於 <t:{BOT_STARTED}:R>）"
    )
    if missing:
        msg += "\n⚠️ 這些指令沒有同步成功：" + "、".join(missing)
    msg += "\n💡 如果 Discord 裡還看不到新指令，請重新整理 Discord（電腦版按 Ctrl+R，手機請完全關閉再重開）。"
    await interaction.followup.send(msg, ephemeral=True)


@bot.tree.command(name="我的權限", description="查看你目前在機器人裡的權限狀態（排查用）")
@app_commands.guild_only()
async def my_permissions(interaction: discord.Interaction):
    member = interaction.user
    cfg = guild_cfg(interaction.guild_id)
    lines = []
    if member.id in author_ids:
        lines.append("✅ 你是機器人作者")
    if member.guild.owner_id == member.id:
        lines.append("✅ 你是伺服器擁有者")
    if member.id in cfg.get("admins", []):
        lines.append("✅ 你在被授權的管理員名單中")
    if str(member.id) in cfg.get("quarantine", {}):
        lines.append("🚨 你正被防詐處理中，管理員權限已暫停，需要作者或服主用 /解除防詐 處理")
    if not lines:
        lines.append("ℹ️ 你不是作者、服主，也不在管理員名單中")
    lines.append("👉 結果：" + ("可以使用管理員指令" if is_admin(member) else "不能使用管理員指令"))
    if is_owner_level(member):
        lines.append(f"\n📁 設定檔位置：`{DATA_FILE}`")
        if not os.path.isabs(DATA_FILE):
            lines.append("⚠️ 這不是 Volume 路徑，重新部署後管理員名單等設定會消失，請設定 DATA_FILE=/data/config.json 並掛載 Volume。")
    await interaction.response.send_message("\n".join(lines), ephemeral=True)


@bot.tree.command(name="作者", description="查看機器人的作者")
async def author_command(interaction: discord.Interaction):
    if not author_ids:
        await interaction.response.send_message("😵 暫時查不到作者資訊，請稍後再試。", ephemeral=True)
        return
    await interaction.response.defer()
    embed = discord.Embed(title="👑 偉大的創作者", color=LOVE_COLOR)
    lines = []
    for index, uid in enumerate(sorted(author_ids)):
        try:
            user = await bot.fetch_user(uid)
        except discord.HTTPException:
            user = None
        if user and index == 0:
            embed.set_thumbnail(url=user.display_avatar.url)
        who = f"{user.mention}（{user.name}）" if user else f"<@{uid}>"
        lines.append(f"{who}\nDiscord ID：`{uid}`")
    embed.description = "\n\n".join(lines)
    embed.set_footer(text="✨ 感謝創作者的付出")
    await interaction.followup.send(embed=embed)


@bot.tree.command(name="ping", description="檢查機器人是否在線上")
async def ping(interaction: discord.Interaction):
    latency_ms = round(bot.latency * 1000)
    await interaction.response.send_message(f"🏓 Pong！機器人在線上，延遲 **{latency_ms} ms**")


def help_pages(member) -> list:
    """依照使用者的身分產生說明頁：一般成員只看得到一般指令，管理員才會看到管理頁面"""
    is_member = isinstance(member, discord.Member)
    pages = [
        ("👥 一般指令", "所有人都能使用的指令。", [
            ("`/ping`", "檢查機器人是否在線上"),
            ("`/help`", "顯示這份說明"),
            ("`/我的權限`", "查看自己的權限狀態"),
            ("`/作者`", "查看機器人的作者"),
            ("`/頭像gif`", f"把頭像做成搞笑 GIF 動圖（{len(GIF_EFFECTS)} 種效果）"),
        ]),
        ("💕 老婆老公系統", "所有人都能玩，每天可以抽一次。", [
            ("`/抽老婆`、`/抽老公`", "隨機抽一位單身成員結婚"),
            ("`/強制結婚`", "指定單身成員直接結婚（每天一次）"),
            ("`/離婚`", "結束婚姻"),
            ("`/我的婚姻`", "查看結婚證書"),
            ("`/婚姻排行`", "結婚最久的情侶"),
            ("`/婚姻設定`", "設定別人能不能抽到你"),
        ]),
    ]
    if is_member and is_admin(member):
        pages += [
            ("👋 歡迎・離開・身分組", "需要作者、服主或被授權的管理員身分。", [
                ("`/設定歡迎頻道`、`/關閉歡迎訊息`、`/測試歡迎`", "歡迎訊息"),
                ("`/設定離開頻道`、`/關閉離開訊息`、`/測試離開`", "成員離開的再見訊息"),
                ("`/設定自動身分組`、`/關閉自動身分組`", "新成員自動獲得的身分組（每人只給一次）"),
                ("`/目前設定`", "查看目前的設定"),
                ("`/建立領取按鈕`", "建立讓成員點按鈕領取身分組的訊息"),
                ("`/設定婚姻身分組`", "限制只有某身分組能玩老婆老公系統"),
            ]),
            ("🚨 防詐・語音", (
                f"防詐：{SPAM_WINDOW} 秒內發送 {SPAM_THRESHOLD} 次相同訊息，會刪除訊息、移除所有身分組並禁言。\n"
                f"語音：{VOICE_WINDOW} 秒內進入語音 {VOICE_THRESHOLD} 次，會禁言 1 分鐘。"
            ), [
                ("`/防詐開關`、`/設定防詐通知頻道`", "設定防詐"),
                ("`/防詐名單`、`/解除防詐`", "查看並處理被防詐處理的成員"),
                ("`/語音偵測開關`、`/設定語音通知頻道`", "語音進出通知與反覆進出禁言"),
            ]),
            ("💬 自動回覆", "讓機器人自動回應訊息。", [
                ("`/開關早晚安`", "開啟或關閉早安晚安回覆"),
                ("`/回覆列表`、`/新增回覆`、`/刪除回覆`、`/重設回覆`", "自訂早安晚安的回覆內容"),
                ("`/新增人員回覆`、`/人員回覆列表`、`/刪除人員回覆`", "指定成員發言時自動回覆"),
            ]),
            ("👑 授權與維護", "管理誰可以使用管理員指令。", [
                ("`/新增管理員`、`/移除管理員`", "授權或取消管理員（只有作者與服主）"),
                ("`/管理員列表`", "查看目前的管理員"),
                ("`/重新整理指令`", "重新同步指令（只有作者）"),
            ]),
        ]
    embeds = []
    for index, (title, desc, lines) in enumerate(pages, start=1):
        body = desc + "\n\n" + "\n".join(f"{cmd}：{text}" for cmd, text in lines)
        embed = discord.Embed(title=f"📖 使用說明｜{title}", description=body, color=discord.Color.blurple())
        embed.set_footer(text=f"第 {index}/{len(pages)} 頁・用下方按鈕或選單切換")
        embeds.append(embed)
    return embeds


class HelpView(discord.ui.View):
    def __init__(self, user_id: int, pages: list):
        super().__init__(timeout=180)
        self.user_id, self.pages, self.index, self.message = user_id, pages, 0, None

        self.select = discord.ui.Select(
            placeholder="📚 選擇分類",
            options=[
                discord.SelectOption(label=p.title.split("｜", 1)[1][:100], value=str(i))
                for i, p in enumerate(pages)
            ],
            row=0,
        )
        self.select.callback = self.on_select
        self.prev_button = discord.ui.Button(label="◀ 上一頁", style=discord.ButtonStyle.secondary, row=1)
        self.prev_button.callback = self.on_prev
        self.next_button = discord.ui.Button(label="下一頁 ▶", style=discord.ButtonStyle.primary, row=1)
        self.next_button.callback = self.on_next
        for item in (self.select, self.prev_button, self.next_button):
            self.add_item(item)
        self.refresh_state()

    def refresh_state(self):
        self.prev_button.disabled = self.index == 0
        self.next_button.disabled = self.index >= len(self.pages) - 1
        for option in self.select.options:
            option.default = option.value == str(self.index)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ 這不是你的說明喔，請自己輸入 /help。", ephemeral=True)
            return False
        return True

    async def show(self, interaction: discord.Interaction):
        self.refresh_state()
        await interaction.response.edit_message(embed=self.pages[self.index], view=self)

    async def on_prev(self, interaction: discord.Interaction):
        self.index = max(0, self.index - 1)
        await self.show(interaction)

    async def on_next(self, interaction: discord.Interaction):
        self.index = min(len(self.pages) - 1, self.index + 1)
        await self.show(interaction)

    async def on_select(self, interaction: discord.Interaction):
        self.index = int(self.select.values[0])
        await self.show(interaction)

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(view=None)
            except discord.HTTPException:
                pass


@bot.tree.command(name="help", description="查看機器人的功能與使用方式")
async def help_command(interaction: discord.Interaction):
    pages = help_pages(interaction.user)
    view = HelpView(interaction.user.id, pages)
    await interaction.response.send_message(embed=pages[0], view=view, ephemeral=True)
    view.message = await interaction.original_response()


# ---------- 防詐（重複洗版偵測）----------
SPAM_THRESHOLD = 5                     # 相同訊息發送幾次就觸發
SPAM_WINDOW = 15                       # 在幾秒內算「太快」
TIMEOUT_DURATION = timedelta(minutes=5)  # 禁言時間（時間到自動解除；身分組要管理員用 /解除防詐 還原）
spam_tracker: dict[tuple[int, int], deque] = {}
spam_processing: set[tuple[int, int]] = set()


def spam_key(message: discord.Message) -> str:
    """把訊息轉成比對用的內容；純圖片/檔案則用檔名和大小"""
    text = " ".join(message.content.lower().split())
    if text:
        return text
    if message.attachments:
        return "|".join(f"{a.filename}:{a.size}" for a in message.attachments)
    return ""


async def check_spam(message: discord.Message) -> bool:
    """回傳 True 代表已觸發防詐處理"""
    member = message.author
    if not isinstance(member, discord.Member) or is_owner_level(member):
        return False  # 只有作者和服主不受限制，被授權的管理員一樣會被偵測

    key = spam_key(message)
    if not key:
        return False

    uid = (message.guild.id, member.id)
    if uid in spam_processing:
        return True

    now = time.time()
    history = spam_tracker.setdefault(uid, deque(maxlen=30))
    while history and now - history[0][0] > SPAM_WINDOW:
        history.popleft()
    history.append((now, key, message))

    matches = [m for _, k, m in history if k == key]
    if len(matches) < SPAM_THRESHOLD:
        return False

    spam_processing.add(uid)
    try:
        history.clear()
        await punish_spammer(member, matches)
    finally:
        spam_processing.discard(uid)
    return True


async def punish_spammer(member: discord.Member, messages: list[discord.Message]):
    guild = member.guild
    me = guild.me
    reason = "防詐：短時間內重複洗版"

    # 1. 移除所有身分組，並記錄下來方便之後還原
    #    （先移除，因為帶有「管理員」權限的身分組會讓 Discord 拒絕禁言）
    removable = [r for r in member.roles if not r.is_default() and not r.managed and r < me.top_role]
    blocked = [r for r in member.roles if not r.is_default() and r not in removable]  # 位階高於機器人或系統身分組
    removed: list[discord.Role] = []
    if removable:
        try:
            await member.remove_roles(*removable, reason=reason)
            removed = list(removable)
        except discord.HTTPException:
            # 一次移除失敗就改成一個一個移除，能移除多少算多少
            for r in removable:
                try:
                    await member.remove_roles(r, reason=reason)
                    removed.append(r)
                except discord.HTTPException:
                    blocked.append(r)
    guild_cfg(guild.id).setdefault("quarantine", {})[str(member.id)] = {
        "roles": [r.id for r in removed],
        "time": int(time.time()),
    }
    save_config()

    # 2. 禁言
    timed_out = False
    timeout_error = ""
    try:
        await member.timeout(TIMEOUT_DURATION, reason=reason)
        timed_out = True
    except discord.HTTPException as e:
        fresh = guild.get_member(member.id) or member
        if not me.guild_permissions.moderate_members:
            timeout_error = "機器人缺少「禁言成員」權限"
        elif fresh.guild_permissions.administrator:
            timeout_error = "對方仍有「管理員」權限（可能來自 @everyone 或機器人無法移除的身分組），Discord 不允許禁言"
        elif fresh.top_role >= me.top_role:
            timeout_error = "對方的最高身分組不低於機器人，請把機器人的身分組拖到更上面"
        else:
            timeout_error = f"Discord 回應：{e.text or e.status}"

    # 3. 刪除剛剛洗版的訊息
    deleted = 0
    for m in messages:
        try:
            await m.delete()
            deleted += 1
        except discord.HTTPException:
            pass

    # 4. 通知管理員
    blocked_text = ""
    if blocked:
        blocked_text = (
            "\n⚠️ 無法移除：" + "、".join(r.mention for r in blocked[:10])
            + "（位階高於機器人，請把機器人的身分組拖到最上面）"
        )
    embed = discord.Embed(
        title="🚨 防詐已觸發",
        description=f"{member.mention} 在 {SPAM_WINDOW} 秒內重複發送相同訊息 {len(messages)} 次。",
        color=discord.Color.red(),
    )
    embed.add_field(
        name="處理結果",
        value=(
            f"禁言：{'✅ 已禁言 5 分鐘' if timed_out else '❌ 失敗：' + timeout_error}\n"
            f"刪除訊息：已刪除 {deleted}/{len(messages)} 則\n"
            f"移除身分組：已移除 {len(removed)}/{len(removed) + len(blocked)} 個{blocked_text}"
        ),
        inline=False,
    )
    embed.set_footer(text="只有作者、服主與管理員可以用 /解除防詐 處理")
    log_channel = guild.get_channel(guild_cfg(guild.id).get("antiscam_log", 0)) or messages[-1].channel
    try:
        await log_channel.send(embed=embed)
    except discord.HTTPException:
        pass


@bot.tree.command(name="防詐開關", description="開啟或關閉防詐（重複洗版自動處理）")
@app_commands.describe(啟用="選擇開啟或關閉")
@admin_only()
@app_commands.guild_only()
async def toggle_antiscam(interaction: discord.Interaction, 啟用: bool):
    guild_cfg(interaction.guild_id)["antiscam"] = 啟用
    save_config()
    if not 啟用:
        await interaction.response.send_message("✅ 防詐已關閉", ephemeral=True)
        return
    perms = interaction.guild.me.guild_permissions
    missing = [
        name
        for name, ok in {
            "管理訊息": perms.manage_messages,
            "管理身分組": perms.manage_roles,
            "禁言成員（Timeout Members）": perms.moderate_members,
        }.items()
        if not ok
    ]
    msg = (
        f"✅ 防詐已開啟：同一個人在 {SPAM_WINDOW} 秒內發送 {SPAM_THRESHOLD} 次相同訊息，"
        "就會刪除訊息、移除所有身分組並禁言 5 分鐘。"
    )
    if missing:
        msg += "\n⚠️ 機器人目前缺少這些權限，請到伺服器設定 → 身分組幫機器人開啟：" + "、".join(missing)
    await interaction.response.send_message(msg, ephemeral=True)


@bot.tree.command(name="設定防詐通知頻道", description="設定防詐觸發時發送通知的頻道（未設定則發在洗版的頻道）")
@app_commands.describe(頻道="防詐通知要發送的頻道")
@admin_only()
@app_commands.guild_only()
async def set_antiscam_log(interaction: discord.Interaction, 頻道: discord.TextChannel):
    guild_cfg(interaction.guild_id)["antiscam_log"] = 頻道.id
    save_config()
    await interaction.response.send_message(f"✅ 防詐通知將發送到 {頻道.mention}", ephemeral=True)


@bot.tree.command(name="防詐名單", description="查看被防詐處理、尚未解除的成員")
@admin_only()
@app_commands.guild_only()
async def antiscam_list(interaction: discord.Interaction):
    records = guild_cfg(interaction.guild_id).get("quarantine", {})
    if not records:
        await interaction.response.send_message("目前沒有被防詐處理的成員。", ephemeral=True)
        return
    lines = [
        f"・<@{uid}>（<t:{rec['time']}:R>，已移除 {len(rec['roles'])} 個身分組）"
        for uid, rec in records.items()
    ]
    await interaction.response.send_message("🚨 **待處理名單**\n" + "\n".join(lines), ephemeral=True)


@bot.tree.command(name="解除防詐", description="解除成員的禁言，並還原被移除的身分組")
@app_commands.describe(成員="要解除處理的成員")
@admin_only()
@app_commands.guild_only()
async def release_antiscam(interaction: discord.Interaction, 成員: discord.Member):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild
    records = guild_cfg(guild.id).setdefault("quarantine", {})
    record = records.get(str(成員.id))

    problems = []
    try:
        await 成員.timeout(None, reason=f"由 {interaction.user} 解除防詐")
    except discord.HTTPException:
        problems.append("解除禁言失敗（請檢查機器人權限）")

    restored = 0
    if record:
        roles = [guild.get_role(rid) for rid in record["roles"]]
        roles = [r for r in roles if r is not None and r < guild.me.top_role]
        if roles:
            try:
                await 成員.add_roles(*roles, reason=f"由 {interaction.user} 解除防詐")
                restored = len(roles)
            except discord.HTTPException:
                problems.append("還原身分組失敗（請確認機器人的身分組在它們上方）")
        auto_role = guild.get_role(guild_cfg(guild.id).get("auto_role", 0))
        if not record["roles"] and auto_role and auto_role < guild.me.top_role and auto_role not in 成員.roles:
            try:
                await 成員.add_roles(auto_role, reason=f"由 {interaction.user} 解除防詐")
                restored += 1
            except discord.HTTPException:
                problems.append("給予自動身分組失敗")
        if not problems:
            records.pop(str(成員.id), None)
            save_config()

    msg = f"✅ 已處理 {成員.mention}：解除禁言"
    msg += f"，還原 {restored} 個身分組" if record else "（沒有找到被移除身分組的紀錄）"
    if problems:
        msg += "\n⚠️ " + "；".join(problems)
    await interaction.followup.send(msg, ephemeral=True)


# ---------- 早安 / 晚安 回覆 ----------
TZ = ZoneInfo(os.getenv("TIMEZONE", "Asia/Taipei"))  # 判斷早上或晚上用的時區
GREETING_COOLDOWN = 30  # 同一個人 30 秒內只回覆一次，避免洗版
last_greeted: dict[int, float] = {}

MORNING_REPLIES = [
    "早安！今天也要元氣滿滿 ☀️",
    "早安～記得吃早餐喔 🍞",
    "早啊！新的一天開始囉 🌞",
]
NIGHT_REPLIES = [
    "晚安，好夢 🌙",
    "晚安～早點休息喔 😴",
    "晚安！明天見 ✨",
]
# 早上（05:00–11:59）說晚安時的調侃
TEASE_REPLIES = [
    "早上睡覺是豬豬嗎 🐷",
    "現在是早上欸，你是要睡到什麼時候 🐷",
    "早上就晚安？該不會是昨晚熬夜的豬豬 🐷",
    "太陽都出來了還晚安，豬豬你是不是時差沒調 🐷",
]

DEFAULT_REPLIES = {"morning": MORNING_REPLIES, "night": NIGHT_REPLIES, "tease": TEASE_REPLIES}
TYPE_NAMES = {"morning": "早安回覆", "night": "晚安回覆", "tease": "早上說晚安的調侃"}
REPLY_TYPES = [app_commands.Choice(name=name, value=key) for key, name in TYPE_NAMES.items()]
MAX_REPLIES = 20      # 每種類型最多幾句
MAX_REPLY_LENGTH = 100  # 每句最多幾個字


def get_replies(guild_id: int, kind: str) -> list[str]:
    """有自訂就用自訂的，沒有就用預設"""
    custom = guild_cfg(guild_id).get("greeting_replies", {}).get(kind)
    return custom if custom else DEFAULT_REPLIES[kind]


def editable_replies(guild_id: int, kind: str) -> list[str]:
    """取得可編輯的清單；第一次編輯時會先複製預設內容"""
    store = guild_cfg(guild_id).setdefault("greeting_replies", {})
    if not store.get(kind):
        store[kind] = list(DEFAULT_REPLIES[kind])
    return store[kind]


async def handle_greeting(message: discord.Message):
    text = message.content
    is_morning = "早安" in text
    is_night = "晚安" in text
    if is_morning == is_night:  # 兩個都沒有或兩個都有，就不回
        return

    now = time.time()
    if now - last_greeted.get(message.author.id, 0) < GREETING_COOLDOWN:
        return

    hour = datetime.now(TZ).hour
    if is_morning:
        reply = random.choice(get_replies(message.guild.id, "morning"))
    elif 5 <= hour < 12:
        reply = random.choice(get_replies(message.guild.id, "tease"))
    else:
        reply = random.choice(get_replies(message.guild.id, "night"))

    last_greeted[message.author.id] = now
    try:
        await message.reply(reply, mention_author=False)
    except discord.HTTPException:
        pass


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or message.guild is None:
        return
    if guild_cfg(message.guild.id).get("antiscam") and await check_spam(message):
        return
    await handle_user_replies(message)
    # 只處理短訊息，避免「我昨天說了晚安」這類長句被誤觸發
    if guild_cfg(message.guild.id).get("greetings", True) and len(message.content) <= 20:
        await handle_greeting(message)
    await bot.process_commands(message)


@bot.tree.command(name="回覆列表", description="查看早安晚安的回覆內容")
@app_commands.describe(類型="要查看哪一種回覆")
@app_commands.choices(類型=REPLY_TYPES)
@admin_only()
@app_commands.guild_only()
async def list_replies(interaction: discord.Interaction, 類型: app_commands.Choice[str]):
    replies = get_replies(interaction.guild_id, 類型.value)
    lines = "\n".join(f"{i}. {r}" for i, r in enumerate(replies, start=1))
    await interaction.response.send_message(f"📝 **{類型.name}**\n{lines}", ephemeral=True)


@bot.tree.command(name="新增回覆", description="新增一句早安晚安的回覆")
@app_commands.describe(類型="要新增到哪一種回覆", 內容="機器人要回覆的句子")
@app_commands.choices(類型=REPLY_TYPES)
@admin_only()
@app_commands.guild_only()
async def add_reply(interaction: discord.Interaction, 類型: app_commands.Choice[str], 內容: str):
    內容 = 內容.strip()
    if not 內容 or len(內容) > MAX_REPLY_LENGTH:
        await interaction.response.send_message(f"❌ 內容不能是空的，且最多 {MAX_REPLY_LENGTH} 個字。", ephemeral=True)
        return
    replies = editable_replies(interaction.guild_id, 類型.value)
    if len(replies) >= MAX_REPLIES:
        await interaction.response.send_message(f"❌ 每種回覆最多 {MAX_REPLIES} 句，請先刪除一些。", ephemeral=True)
        return
    replies.append(內容)
    save_config()
    await interaction.response.send_message(f"✅ 已新增到「{類型.name}」（第 {len(replies)} 句）：{內容}", ephemeral=True)


@bot.tree.command(name="刪除回覆", description="刪除一句早安晚安的回覆")
@app_commands.describe(類型="要從哪一種回覆刪除", 編號="用 /回覆列表 看到的編號")
@app_commands.choices(類型=REPLY_TYPES)
@admin_only()
@app_commands.guild_only()
async def delete_reply(interaction: discord.Interaction, 類型: app_commands.Choice[str], 編號: int):
    replies = editable_replies(interaction.guild_id, 類型.value)
    if not 1 <= 編號 <= len(replies):
        await interaction.response.send_message(f"❌ 編號要在 1 到 {len(replies)} 之間。", ephemeral=True)
        return
    if len(replies) == 1:
        await interaction.response.send_message("❌ 至少要保留一句回覆。想還原預設請用 /重設回覆。", ephemeral=True)
        return
    removed = replies.pop(編號 - 1)
    save_config()
    await interaction.response.send_message(f"✅ 已從「{類型.name}」刪除：{removed}", ephemeral=True)


@bot.tree.command(name="重設回覆", description="把某種回覆還原成預設內容")
@app_commands.describe(類型="要還原哪一種回覆")
@app_commands.choices(類型=REPLY_TYPES)
@admin_only()
@app_commands.guild_only()
async def reset_replies(interaction: discord.Interaction, 類型: app_commands.Choice[str]):
    guild_cfg(interaction.guild_id).get("greeting_replies", {}).pop(類型.value, None)
    save_config()
    await interaction.response.send_message(f"✅ 「{類型.name}」已還原成預設內容。", ephemeral=True)


@bot.tree.command(name="開關早晚安", description="開啟或關閉早安晚安自動回覆")
@app_commands.describe(啟用="選擇開啟或關閉")
@admin_only()
@app_commands.guild_only()
async def toggle_greetings(interaction: discord.Interaction, 啟用: bool):
    guild_cfg(interaction.guild_id)["greetings"] = 啟用
    save_config()
    await interaction.response.send_message(
        "✅ 早安晚安回覆已開啟" if 啟用 else "✅ 早安晚安回覆已關閉", ephemeral=True
    )


# ---------- 領取身分組按鈕 ----------
# 這些身分組帶有管理或處罰權限，不允許做成人人可領的按鈕，避免被拿來提權
DANGEROUS_PERMS = [
    "administrator", "manage_guild", "manage_roles", "manage_channels", "manage_webhooks",
    "ban_members", "kick_members", "moderate_members", "manage_messages", "mention_everyone",
]


def is_dangerous_role(role: discord.Role) -> bool:
    perms = role.permissions
    return any(getattr(perms, name, False) for name in DANGEROUS_PERMS)


class ClaimRoleButton(discord.ui.DynamicItem[discord.ui.Button], template=r"claimrole:(?P<role_id>[0-9]+)"):
    """身分組 ID 寫在按鈕的 custom_id 裡，所以機器人重啟後按鈕依然有效"""

    def __init__(self, role_id: int, label: str = "領取身分組"):
        super().__init__(
            discord.ui.Button(label=label, style=discord.ButtonStyle.success, custom_id=f"claimrole:{role_id}")
        )
        self.role_id = role_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match, /):
        return cls(int(match["role_id"]))

    async def callback(self, interaction: discord.Interaction):
        guild = interaction.guild
        member = interaction.user
        role = guild.get_role(self.role_id) if guild else None

        if role is None:
            await interaction.response.send_message("❌ 這個身分組已經不存在了，請通知管理員。", ephemeral=True)
            return
        if str(member.id) in guild_cfg(guild.id).get("quarantine", {}):
            await interaction.response.send_message("❌ 你目前正在被防詐處理中，無法領取身分組。", ephemeral=True)
            return
        if role.managed or role >= guild.me.top_role or is_dangerous_role(role):
            await interaction.response.send_message("❌ 機器人無法發放這個身分組，請通知管理員。", ephemeral=True)
            return

        try:
            if role in member.roles:
                await member.remove_roles(role, reason="按鈕取消領取身分組")
                await interaction.response.send_message(f"✅ 已移除身分組 {role.mention}", ephemeral=True)
            else:
                await member.add_roles(role, reason="按鈕領取身分組")
                await interaction.response.send_message(f"✅ 已領取身分組 {role.mention}", ephemeral=True)
        except discord.HTTPException:
            await interaction.response.send_message("❌ 發放失敗，請通知管理員檢查機器人的權限。", ephemeral=True)


@bot.tree.command(name="建立領取按鈕", description="建立一則訊息，讓成員點按鈕領取（再點一次取消）身分組")
@app_commands.describe(
    身分組="成員點按鈕要領取的身分組",
    頻道="要發送的頻道（不填則發在目前頻道）",
    標題="訊息標題（不填使用預設）",
    說明="訊息說明文字（不填使用預設）",
    按鈕文字="按鈕上的文字（不填使用預設）",
)
@admin_only()
@app_commands.guild_only()
async def create_claim_button(
    interaction: discord.Interaction,
    身分組: discord.Role,
    頻道: Optional[discord.TextChannel] = None,
    標題: Optional[str] = None,
    說明: Optional[str] = None,
    按鈕文字: Optional[str] = None,
):
    guild = interaction.guild
    if 身分組.is_default() or 身分組.managed:
        await interaction.response.send_message("❌ 這個身分組無法手動發放（@everyone 或機器人專用身分組）。", ephemeral=True)
        return
    if 身分組 >= guild.me.top_role:
        await interaction.response.send_message(
            f"❌ {身分組.mention} 的位置比我的身分組高，我無法發放。請先把我的身分組拖到它上方。", ephemeral=True
        )
        return
    if is_dangerous_role(身分組):
        await interaction.response.send_message(
            f"❌ {身分組.mention} 帶有管理或處罰類權限，不能做成人人可領的按鈕。", ephemeral=True
        )
        return

    target = 頻道 or interaction.channel
    perms = target.permissions_for(guild.me)
    if not (perms.send_messages and perms.embed_links):
        await interaction.response.send_message(f"❌ 我在 {target.mention} 沒有「發送訊息」或「嵌入連結」權限。", ephemeral=True)
        return

    embed = discord.Embed(
        title=(標題 or "🎁 領取身分組")[:256],
        description=(說明 or f"點下方按鈕領取 {身分組.mention}，再點一次可以取消。")[:2000],
        color=身分組.color if 身分組.color.value else discord.Color.blurple(),
    )
    view = discord.ui.View(timeout=None)
    view.add_item(ClaimRoleButton(身分組.id, (按鈕文字 or "領取身分組")[:80]))
    try:
        await target.send(embed=embed, view=view)
    except discord.HTTPException:
        await interaction.response.send_message("❌ 發送失敗，請檢查機器人在該頻道的權限。", ephemeral=True)
        return
    await interaction.response.send_message(f"✅ 已在 {target.mention} 建立 {身分組.mention} 的領取按鈕。", ephemeral=True)


# ---------- 語音進出偵測 ----------
VOICE_WINDOW = 60                      # 在幾秒內
VOICE_THRESHOLD = 3                    # 進入語音幾次就觸發
VOICE_TIMEOUT = timedelta(minutes=1)   # 禁言時間
voice_tracker: dict[tuple[int, int], deque] = {}


async def send_voice_log(guild: discord.Guild, text: str):
    channel = guild.get_channel(guild_cfg(guild.id).get("voice_log", 0))
    if channel is None:
        return
    try:
        await channel.send(text, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        pass


@bot.event
async def on_voice_state_update(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
    # 只處理進入、離開、換頻道；靜音、開鏡頭等狀態變化不處理
    if member.bot or before.channel == after.channel:
        return
    guild = member.guild
    if not guild_cfg(guild.id).get("voice_watch"):
        return

    # 1. 通知
    if before.channel is None:
        text = f"🔊 {member.mention} 加入了 {after.channel.mention}"
    elif after.channel is None:
        text = f"🔇 {member.mention} 離開了 {before.channel.mention}"
    else:
        text = f"🔀 {member.mention} 從 {before.channel.mention} 移到 {after.channel.mention}"
    await send_voice_log(guild, text)

    # 2. 偵測反覆進出（只算「進入語音」的次數；作者與服主不受限制）
    if before.channel is not None or is_owner_level(member):
        return
    now = time.time()
    history = voice_tracker.setdefault((guild.id, member.id), deque(maxlen=10))
    while history and now - history[0] > VOICE_WINDOW:
        history.popleft()
    history.append(now)
    if len(history) < VOICE_THRESHOLD:
        return

    history.clear()
    try:
        await member.timeout(VOICE_TIMEOUT, reason="反覆進出語音頻道")
        result = "已禁言 1 分鐘"
    except discord.HTTPException:
        result = "但禁言失敗（機器人權限不足或身分組位階不夠）"
    await send_voice_log(
        guild, f"🚫 {member.mention} 在 {VOICE_WINDOW} 秒內進入語音 {VOICE_THRESHOLD} 次，{result}"
    )


@bot.tree.command(name="語音偵測開關", description="開啟或關閉語音進出通知與反覆進出禁言")
@app_commands.describe(啟用="選擇開啟或關閉")
@admin_only()
@app_commands.guild_only()
async def toggle_voice_watch(interaction: discord.Interaction, 啟用: bool):
    cfg = guild_cfg(interaction.guild_id)
    cfg["voice_watch"] = 啟用
    save_config()
    if not 啟用:
        await interaction.response.send_message("✅ 語音偵測已關閉", ephemeral=True)
        return
    msg = (
        f"✅ 語音偵測已開啟：會通知成員進出語音；{VOICE_WINDOW} 秒內進入語音 {VOICE_THRESHOLD} 次，"
        "會禁言 1 分鐘。"
    )
    if not cfg.get("voice_log"):
        msg += "\n⚠️ 還沒設定通知頻道，請用 /設定語音通知頻道（沒設定的話只會偵測禁言，不會發通知）。"
    if not interaction.guild.me.guild_permissions.moderate_members:
        msg += "\n⚠️ 機器人缺少「禁言成員」權限，禁言會失敗。"
    await interaction.response.send_message(msg, ephemeral=True)


@bot.tree.command(name="設定語音通知頻道", description="設定語音進出通知要發送的頻道（可選文字頻道或語音頻道）")
@app_commands.describe(頻道="通知要發送的頻道")
@admin_only()
@app_commands.guild_only()
async def set_voice_log(interaction: discord.Interaction, 頻道: Union[discord.TextChannel, discord.VoiceChannel]):
    perms = 頻道.permissions_for(interaction.guild.me)
    if not (perms.view_channel and perms.send_messages):
        await interaction.response.send_message(f"❌ 我在 {頻道.mention} 沒有「檢視頻道」或「發送訊息」權限。", ephemeral=True)
        return
    guild_cfg(interaction.guild_id)["voice_log"] = 頻道.id
    save_config()
    await interaction.response.send_message(f"✅ 語音進出通知將發送到 {頻道.mention}", ephemeral=True)


# ---------- 指定成員回覆 ----------
MAX_USER_RULES = 20          # 每個伺服器最多幾條規則
MAX_USER_REPLY_LENGTH = 200  # 回覆內容最多幾個字
USER_REPLY_COOLDOWN = 10     # 同一條規則幾秒內只回覆一次，避免洗版
rule_last_fired: dict[tuple[int, int], float] = {}


async def handle_user_replies(message: discord.Message):
    rules = guild_cfg(message.guild.id).get("user_replies", [])
    if not rules:
        return
    text = message.content.lower()
    now = time.time()
    for rule in rules:
        if rule["user"] != message.author.id:
            continue
        keyword = rule.get("keyword", "")
        if keyword and keyword.lower() not in text:
            continue
        fire_key = (message.guild.id, rule["id"])
        if now - rule_last_fired.get(fire_key, 0) < USER_REPLY_COOLDOWN:
            continue
        rule_last_fired[fire_key] = now
        try:
            await message.reply(
                rule["reply"], mention_author=False, allowed_mentions=discord.AllowedMentions.none()
            )
        except discord.HTTPException:
            pass
        return  # 一則訊息最多回覆一次


@bot.tree.command(name="新增人員回覆", description="指定一個人，他發言時機器人自動回覆你設定的內容")
@app_commands.describe(
    成員="要偵測的人",
    回覆內容="機器人要回覆的內容",
    關鍵字="（選填）訊息裡包含這個字才回覆；不填則他每次發言都回覆",
)
@admin_only()
@app_commands.guild_only()
async def add_user_reply(
    interaction: discord.Interaction,
    成員: discord.Member,
    回覆內容: str,
    關鍵字: Optional[str] = None,
):
    回覆內容 = 回覆內容.strip()
    關鍵字 = (關鍵字 or "").strip()
    if 成員.bot:
        await interaction.response.send_message("❌ 不能指定機器人。", ephemeral=True)
        return
    if not 回覆內容 or len(回覆內容) > MAX_USER_REPLY_LENGTH:
        await interaction.response.send_message(f"❌ 回覆內容不能是空的，且最多 {MAX_USER_REPLY_LENGTH} 個字。", ephemeral=True)
        return
    rules = guild_cfg(interaction.guild_id).setdefault("user_replies", [])
    if len(rules) >= MAX_USER_RULES:
        await interaction.response.send_message(f"❌ 最多只能有 {MAX_USER_RULES} 條規則，請先刪除一些。", ephemeral=True)
        return
    rule_id = max((r["id"] for r in rules), default=0) + 1
    rules.append({"id": rule_id, "user": 成員.id, "keyword": 關鍵字, "reply": 回覆內容})
    save_config()
    cond = f"訊息包含「{關鍵字}」時" if 關鍵字 else "每次發言時"
    await interaction.response.send_message(
        f"✅ 已新增規則 #{rule_id}：{成員.mention} {cond}，機器人會回覆：{回覆內容}", ephemeral=True
    )


@bot.tree.command(name="人員回覆列表", description="查看所有指定成員的自動回覆規則")
@admin_only()
@app_commands.guild_only()
async def list_user_replies(interaction: discord.Interaction):
    rules = guild_cfg(interaction.guild_id).get("user_replies", [])
    if not rules:
        await interaction.response.send_message("目前沒有任何規則。", ephemeral=True)
        return
    lines = [
        f"**#{r['id']}** <@{r['user']}>・{'關鍵字：' + r['keyword'] if r.get('keyword') else '每次發言'}・回覆：{r['reply']}"
        for r in rules
    ]
    await interaction.response.send_message("📋 **指定成員回覆規則**\n" + "\n".join(lines), ephemeral=True)


@bot.tree.command(name="刪除人員回覆", description="刪除一條指定成員的自動回覆規則")
@app_commands.describe(編號="用 /人員回覆列表 看到的規則編號")
@admin_only()
@app_commands.guild_only()
async def delete_user_reply(interaction: discord.Interaction, 編號: int):
    rules = guild_cfg(interaction.guild_id).get("user_replies", [])
    target = next((r for r in rules if r["id"] == 編號), None)
    if target is None:
        await interaction.response.send_message(f"❌ 找不到規則 #{編號}。", ephemeral=True)
        return
    rules.remove(target)
    save_config()
    await interaction.response.send_message(f"✅ 已刪除規則 #{編號}", ephemeral=True)


# ---------- 老婆 / 老公系統 ----------
LOVE_COLOR = discord.Color(0xFF8FB1)
DRAW_LINES = [
    "命運的紅線纏在一起了～ 🧵",
    "月老今天特別有幹勁！🌙",
    "愛情來得像一陣風 🌸",
    "這一定是緣分 ✨",
    "丘比特的箭正中紅心！💘",
]
FORCE_LINES = [
    "掙扎也沒用，婚都結了 😈",
    "這是霸道的愛，不接受拒絕 💍",
    "命運已經幫你們蓋好章了 📜",
]


def marriages(guild_id: int) -> list:
    return guild_cfg(guild_id).setdefault("marriages", [])


def find_marriage(guild_id: int, user_id: int):
    for m in marriages(guild_id):
        if user_id in (m["husband"], m["wife"]):
            return m
    return None


def other_half(m: dict, user_id: int) -> int:
    return m["wife"] if user_id == m["husband"] else m["husband"]


def today_str() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%d")


def love_score(a: int, b: int) -> int:
    """兩人專屬、固定不變的契合度（0~100）"""
    lo, hi = sorted((a, b))
    return (lo * 31 + hi * 17) % 101


def mention_of(guild: discord.Guild, user_id: int) -> str:
    member = guild.get_member(user_id)
    return member.mention if member else f"<@{user_id}>"


def couple_embed(guild: discord.Guild, m: dict, title: str, description: str = "") -> discord.Embed:
    days = (int(time.time()) - m["since"]) // 86400 + 1
    score = love_score(m["husband"], m["wife"])
    bar = "💖" * (score // 10) + "🤍" * (10 - score // 10)
    embed = discord.Embed(title=title, description=description, color=LOVE_COLOR)
    embed.add_field(name="🤵 老公", value=mention_of(guild, m["husband"]), inline=True)
    embed.add_field(name="👰 老婆", value=mention_of(guild, m["wife"]), inline=True)
    embed.add_field(name="💞 契合度", value=f"{bar} **{score}%**", inline=False)
    embed.add_field(name="📅 結婚紀念日", value=f"<t:{m['since']}:D>（第 {days} 天）", inline=False)
    wife = guild.get_member(m["wife"])
    if wife:
        embed.set_thumbnail(url=wife.display_avatar.url)
    embed.set_footer(text="💕 祝你們百年好合")
    return embed


def marriage_role(guild: discord.Guild):
    """設定的參加身分組；沒設定或身分組已被刪除就回傳 None（代表不限制）"""
    return guild.get_role(guild_cfg(guild.id).get("marriage_role", 0))


def has_marriage_access(guild: discord.Guild, member: discord.Member) -> bool:
    role = marriage_role(guild)
    return role is None or role in member.roles


def no_access_text(guild: discord.Guild) -> str:
    role = marriage_role(guild)
    return f"🔒 需要擁有 {role.mention} 身分組才能參加老婆老公系統喔！" if role else "🔒 你沒有參加資格。"


def can_be_picked(guild: discord.Guild, member: discord.Member) -> bool:
    optout = guild_cfg(guild.id).get("marriage_optout", [])
    return (
        not member.bot
        and member.id not in optout
        and find_marriage(guild.id, member.id) is None
        and has_marriage_access(guild, member)
    )


async def run_draw(interaction: discord.Interaction, drawer_is_husband: bool):
    guild = interaction.guild
    user = interaction.user
    cfg = guild_cfg(guild.id)

    if not has_marriage_access(guild, user):
        await interaction.response.send_message(no_access_text(guild), ephemeral=True)
        return
    if find_marriage(guild.id, user.id):
        await interaction.response.send_message("💍 你已經有伴侶囉！想換人的話，先用 `/離婚` 吧～", ephemeral=True)
        return
    draws = cfg.setdefault("marriage_draws", {})
    if draws.get(str(user.id)) == today_str():
        await interaction.response.send_message("🌙 你今天已經抽過了，明天再來試試手氣吧！", ephemeral=True)
        return
    pool = [m for m in guild.members if m.id != user.id and can_be_picked(guild, m)]
    if not pool:
        await interaction.response.send_message("🥺 目前沒有可以抽的單身成員，晚點再來看看～", ephemeral=True)
        return

    target = random.choice(pool)
    record = {
        "husband": user.id if drawer_is_husband else target.id,
        "wife": target.id if drawer_is_husband else user.id,
        "since": int(time.time()),
    }
    draws[str(user.id)] = today_str()
    marriages(guild.id).append(record)
    save_config()

    kind = "老婆" if drawer_is_husband else "老公"
    waiting = discord.Embed(
        title="🎲 命運之輪轉動中…",
        description="💫 正在尋找你的另一半……\n\n🌸 🌸 🌸",
        color=LOVE_COLOR,
    )
    await interaction.response.send_message(embed=waiting)
    await asyncio.sleep(2)
    embed = couple_embed(
        guild, record, f"💘 抽到{kind}啦！",
        f"{random.choice(DRAW_LINES)}\n\n{user.mention} 抽到了 {target.mention} 當{kind}！",
    )
    await interaction.edit_original_response(embed=embed)
    await interaction.followup.send(
        f"💌 {target.mention}，你被 {user.mention} 抽中結婚啦！不想要的話可以用 `/離婚`。",
        allowed_mentions=discord.AllowedMentions(users=[target]),
    )


@bot.tree.command(name="抽老婆", description="每天一次，隨機抽一位單身成員當你的老婆 💕")
@app_commands.guild_only()
async def draw_wife(interaction: discord.Interaction):
    await run_draw(interaction, drawer_is_husband=True)


@bot.tree.command(name="抽老公", description="每天一次，隨機抽一位單身成員當你的老公 💕")
@app_commands.guild_only()
async def draw_husband(interaction: discord.Interaction):
    await run_draw(interaction, drawer_is_husband=False)


@bot.tree.command(name="強制結婚", description="指定一個單身成員，直接結婚（對方不能拒絕，每天限一次）😈")
@app_commands.describe(對象="要強制結婚的對象", 身分="你在這段婚姻裡的身分")
@app_commands.choices(
    身分=[
        app_commands.Choice(name="我是老公 🤵", value="husband"),
        app_commands.Choice(name="我是老婆 👰", value="wife"),
    ]
)
@app_commands.guild_only()
async def force_marry(interaction: discord.Interaction, 對象: discord.Member, 身分: app_commands.Choice[str]):
    guild = interaction.guild
    user = interaction.user
    cfg = guild_cfg(guild.id)

    if not has_marriage_access(guild, user):
        await interaction.response.send_message(no_access_text(guild), ephemeral=True)
        return
    if 對象.id == user.id:
        await interaction.response.send_message("🪞 不能跟自己結婚啦～", ephemeral=True)
        return
    if 對象.bot:
        await interaction.response.send_message("🤖 機器人沒有心，不能結婚喔。", ephemeral=True)
        return
    if find_marriage(guild.id, user.id):
        await interaction.response.send_message("💍 你已經有伴侶囉！先 `/離婚` 再說吧～", ephemeral=True)
        return
    if not has_marriage_access(guild, 對象):
        await interaction.response.send_message(f"🔒 {對象.mention} 沒有參加資格，不能跟他結婚喔。", ephemeral=True)
        return
    if find_marriage(guild.id, 對象.id):
        await interaction.response.send_message(f"💔 {對象.mention} 已經結婚了，不能搶婚喔！", ephemeral=True)
        return
    if 對象.id in cfg.get("marriage_optout", []):
        await interaction.response.send_message(f"🔒 {對象.mention} 關閉了被抽到／被強制結婚。", ephemeral=True)
        return
    forced = cfg.setdefault("marriage_force", {})
    if forced.get(str(user.id)) == today_str():
        await interaction.response.send_message("🌙 你今天已經強制結過婚了，明天再來吧！", ephemeral=True)
        return

    is_husband = 身分.value == "husband"
    record = {
        "husband": user.id if is_husband else 對象.id,
        "wife": 對象.id if is_husband else user.id,
        "since": int(time.time()),
    }
    forced[str(user.id)] = today_str()
    marriages(guild.id).append(record)
    save_config()

    kind = "老婆" if is_husband else "老公"
    embed = couple_embed(
        guild, record, "💍 強制結婚成功！",
        f"{user.mention} 把 {對象.mention} 娶回家當{kind}了！\n{random.choice(FORCE_LINES)}",
    )
    await interaction.response.send_message(
        content=f"💌 {對象.mention}，你被強制結婚啦！",
        embed=embed,
        allowed_mentions=discord.AllowedMentions(users=[對象]),
    )


class DivorceView(discord.ui.View):
    def __init__(self, user_id: int):
        super().__init__(timeout=60)
        self.user_id = user_id
        self.message = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ 這不是你的按鈕喔～", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="💔 確定離婚", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild = interaction.guild
        self.stop()
        m = find_marriage(guild.id, self.user_id)
        if m is None:
            await interaction.response.edit_message(content="你已經沒有伴侶了～", embed=None, view=None)
            return
        ex = other_half(m, self.user_id)
        marriages(guild.id).remove(m)
        save_config()
        embed = discord.Embed(
            title="💔 離婚成功",
            description=f"{interaction.user.mention} 與 {mention_of(guild, ex)} 結束了這段婚姻……\n\n願你們都能遇見更好的人 🍃",
            color=discord.Color(0x9AA5B1),
        )
        await interaction.response.edit_message(content=None, embed=embed, view=None)

    @discord.ui.button(label="🌸 我再想想", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        embed = discord.Embed(title="🌸 太好了！", description="你們繼續幸福下去吧～ 💕", color=LOVE_COLOR)
        await interaction.response.edit_message(content=None, embed=embed, view=None)

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(content="⏰ 已逾時，婚姻維持不變～", embed=None, view=None)
            except discord.HTTPException:
                pass


@bot.tree.command(name="離婚", description="結束你目前的婚姻 💔")
@app_commands.guild_only()
async def divorce(interaction: discord.Interaction):
    guild = interaction.guild
    m = find_marriage(guild.id, interaction.user.id)
    if m is None:
        await interaction.response.send_message("🌱 你目前是單身，沒有婚姻可以離。", ephemeral=True)
        return
    ex = other_half(m, interaction.user.id)
    embed = discord.Embed(
        title="💔 真的要離婚嗎？",
        description=f"你和 {mention_of(guild, ex)} 的婚姻已經走過第 **{(int(time.time()) - m['since']) // 86400 + 1}** 天了……",
        color=discord.Color(0x9AA5B1),
    )
    view = DivorceView(interaction.user.id)
    await interaction.response.send_message(embed=embed, view=view)
    view.message = await interaction.original_response()


@bot.tree.command(name="我的婚姻", description="查看你（或別人）的結婚證書 📜")
@app_commands.describe(成員="要查看的成員（不填就是自己）")
@app_commands.guild_only()
async def my_marriage(interaction: discord.Interaction, 成員: Optional[discord.Member] = None):
    guild = interaction.guild
    target = 成員 or interaction.user
    m = find_marriage(guild.id, target.id)
    if m is None:
        embed = discord.Embed(
            title="🌱 單身中",
            description=f"{target.mention} 目前沒有伴侶。\n用 `/抽老婆` 或 `/抽老公` 試試手氣吧！",
            color=discord.Color(0xB5EAD7),
        )
        embed.set_thumbnail(url=target.display_avatar.url)
        await interaction.response.send_message(embed=embed)
        return
    await interaction.response.send_message(embed=couple_embed(guild, m, "📜 結婚證書"))


@bot.tree.command(name="婚姻排行", description="看看伺服器裡結婚最久的情侶 🏆")
@app_commands.guild_only()
async def marriage_ranking(interaction: discord.Interaction):
    guild = interaction.guild
    ranked = sorted(marriages(guild.id), key=lambda x: x["since"])[:10]
    if not ranked:
        await interaction.response.send_message("目前還沒有任何夫妻，快來當第一對吧！💕", ephemeral=True)
        return
    medals = ["🥇", "🥈", "🥉"]
    lines = []
    for i, m in enumerate(ranked):
        days = (int(time.time()) - m["since"]) // 86400 + 1
        mark = medals[i] if i < 3 else f"**{i + 1}.**"
        lines.append(f"{mark} {mention_of(guild, m['husband'])} 💕 {mention_of(guild, m['wife'])}・第 {days} 天")
    embed = discord.Embed(title="🏆 恩愛夫妻排行榜", description="\n".join(lines), color=LOVE_COLOR)
    await interaction.response.send_message(embed=embed, allowed_mentions=discord.AllowedMentions.none())


@bot.tree.command(name="婚姻設定", description="設定別人能不能抽到你或強制跟你結婚")
@app_commands.describe(允許="選擇「是」代表允許被抽到／被強制結婚，「否」則不會")
@app_commands.guild_only()
async def marriage_settings(interaction: discord.Interaction, 允許: bool):
    optout = guild_cfg(interaction.guild_id).setdefault("marriage_optout", [])
    if 允許 and interaction.user.id in optout:
        optout.remove(interaction.user.id)
    elif not 允許 and interaction.user.id not in optout:
        optout.append(interaction.user.id)
    save_config()
    msg = (
        "🔓 別人現在可以抽到你，也可以強制跟你結婚囉！"
        if 允許
        else "🔒 別人不會再抽到你，也不能強制跟你結婚（已經存在的婚姻不受影響）。"
    )
    await interaction.response.send_message(msg, ephemeral=True)


@bot.tree.command(name="設定婚姻身分組", description="設定擁有哪個身分組的人才能參加老婆老公系統（不選則取消限制）")
@app_commands.describe(身分組="參加者需要擁有的身分組；不填則所有人都能參加")
@admin_only()
@app_commands.guild_only()
async def set_marriage_role(interaction: discord.Interaction, 身分組: Optional[discord.Role] = None):
    cfg = guild_cfg(interaction.guild_id)
    if 身分組 is None or 身分組.is_default():
        cfg.pop("marriage_role", None)
        save_config()
        await interaction.response.send_message("✅ 已取消限制，所有人都能參加老婆老公系統。", ephemeral=True)
        return
    cfg["marriage_role"] = 身分組.id
    save_config()
    await interaction.response.send_message(
        f"✅ 現在只有擁有 {身分組.mention} 的成員，才能抽老婆／老公、被抽到或被強制結婚。\n（已經存在的婚姻不受影響）",
        ephemeral=True,
    )


def build_leave_embed(member: discord.Member) -> discord.Embed:
    guild = member.guild
    embed = discord.Embed(
        title="👋 再見了",
        description=f"**{member.display_name}** 離開了 **{guild.name}**……\n目前剩下 **{guild.member_count}** 位成員。",
        color=discord.Color(0x9AA5B1),
    )
    if member.joined_at:
        embed.add_field(name="🕒 待了", value=f"{(datetime.now(TZ) - member.joined_at).days} 天", inline=False)
    embed.set_thumbnail(url=member.display_avatar.url)
    return embed


@bot.tree.command(name="設定離開頻道", description="設定成員離開時，要發送再見訊息的頻道")
@app_commands.describe(頻道="成員離開時，再見訊息會發在這個頻道")
@admin_only()
@app_commands.guild_only()
async def set_leave_channel(interaction: discord.Interaction, 頻道: discord.TextChannel):
    perms = 頻道.permissions_for(interaction.guild.me)
    if not (perms.send_messages and perms.embed_links):
        await interaction.response.send_message(
            f"❌ 我在 {頻道.mention} 沒有「發送訊息」或「嵌入連結」權限，請先調整頻道權限。", ephemeral=True
        )
        return
    guild_cfg(interaction.guild_id)["leave_channel"] = 頻道.id
    save_config()
    await interaction.response.send_message(f"✅ 離開訊息將發送到 {頻道.mention}", ephemeral=True)


@bot.tree.command(name="關閉離開訊息", description="停止發送成員離開的再見訊息")
@admin_only()
@app_commands.guild_only()
async def clear_leave(interaction: discord.Interaction):
    guild_cfg(interaction.guild_id).pop("leave_channel", None)
    save_config()
    await interaction.response.send_message("✅ 已關閉離開訊息", ephemeral=True)


@bot.tree.command(name="測試離開", description="用你自己預覽離開訊息的樣子（不會真的離開）")
@admin_only()
@app_commands.guild_only()
async def test_leave(interaction: discord.Interaction):
    channel = interaction.guild.get_channel(guild_cfg(interaction.guild_id).get("leave_channel", 0))
    if channel is None:
        await interaction.response.send_message("❌ 還沒設定離開頻道，請先用 /設定離開頻道", ephemeral=True)
        return
    await channel.send(embed=build_leave_embed(interaction.user))
    await interaction.response.send_message(f"✅ 已在 {channel.mention} 發送測試訊息", ephemeral=True)


@bot.event
async def on_member_remove(member: discord.Member):
    # 成員離開伺服器時，自動解除他的婚姻，讓另一半恢復單身
    m = find_marriage(member.guild.id, member.id)
    if m:
        marriages(member.guild.id).remove(m)
        save_config()

    # 發送離開訊息
    channel = member.guild.get_channel(guild_cfg(member.guild.id).get("leave_channel", 0))
    if channel:
        try:
            await channel.send(embed=build_leave_embed(member))
        except discord.HTTPException:
            pass


# ---------- 頭像 GIF ----------
GIF_SIZE = 256        # 動圖尺寸（像素）
GIF_FACE = 180        # 頭像本體大小
GIF_FRAMES = 24       # 影格數
GIF_FRAME_MS = 60     # 每格毫秒
GIF_COOLDOWN = 5      # 同一個人幾秒內只能做一張，避免佔用太多運算
gif_last_used: dict[int, float] = {}

# 效果代號: (顯示名稱, 背景色, [搞笑標題，{name} 會換成對方的名字])
GIF_EFFECTS = {
    "spin": ("🌀 轉到暈", (255, 240, 245), [
        "{name} 已經轉暈了，請勿打擾 🌀",
        "{name} 正被地球自轉甩出去",
        "{name} 聽到「這題很簡單」時的腦袋",
        "{name} 假日的作息：轉圈圈",
    ]),
    "shake": ("😡 憤怒抖動", (255, 230, 230), [
        "{name} 發現訊息被已讀不回",
        "{name} 的怒氣值已經爆表 💢",
        "{name} 看到有人劇透的瞬間",
        "{name} 發現最後一塊炸雞被吃掉了",
    ]),
    "bounce": ("🏀 彈跳", (225, 245, 255), [
        "{name} 聽到放假的反應",
        "{name} 領到薪水的心情",
        "{name} 看到外送終於到了",
        "{name} 準備下班的腳步",
    ]),
    "pulse": ("💓 心跳", (255, 228, 240), [
        "{name} 看到喜歡的人上線 💓",
        "{name} 的心臟：噗通噗通噗通",
        "{name} 偷看暗戀對象時的心情",
        "{name} 看到限定商品補貨了",
    ]),
    "rainbow": ("🌈 彩虹", (245, 240, 255), [
        "{name} 中了發票的瞬間 🌈",
        "{name} 被彩虹閃瞎了眼睛",
        "{name} 開了濾鏡自拍的樣子",
        "{name} 的人生：五顏六色",
    ]),
    "wobble": ("🤪 搖頭晃腦", (240, 255, 235), [
        "{name} 在聽老師講課的樣子",
        "{name} 聽到好歌忍不住搖頭",
        "{name} 的腦袋：什麼都沒有，只有晃來晃去",
        "{name} 假裝有在認真開會",
    ]),
    "launch": ("🚀 被打飛", (205, 225, 255), [
        "{name} 說錯話，被一拳打飛到外太空 🚀",
        "{name} 惹毛了全世界，已飛離地球",
        "{name}：我還會回來的……（飛走）",
        "{name} 被「再說一次」的氣勢轟飛",
    ]),
    "squash": ("🫓 被壓扁", (235, 235, 245), [
        "{name} 被週一的重量壓扁 🫓",
        "{name} 被作業和報告一起壓成薄片",
        "{name} 被錢包的重量壓得喘不過氣",
        "{name} 被「明天要早起」壓垮了",
    ]),
    "dizzy": ("😵 暈眩", (255, 250, 220), [
        "{name} 看到成績單當場暈眩 😵",
        "{name} 被自己的笑話尬到暈",
        "{name} 坐完雲霄飛車的腦袋",
        "{name} 起床後的腦袋：還在轉",
    ]),
    "shock": ("⚡ 觸電", (230, 230, 255), [
        "{name} 摸到插座的瞬間 ⚡",
        "{name} 看到電費帳單當場觸電",
        "{name} 被好笑的梗電到",
        "{name} 被突然傳來的訊息嚇到觸電",
    ]),
    "balloon": ("🎈 膨脹爆炸", (255, 245, 225), [
        "{name} 吹牛吹到爆炸 🎈",
        "{name} 的自信膨脹到極限，砰！",
        "{name} 吃太飽，肚子要爆了",
        "{name} 被稱讚到飄飄然，然後……砰",
    ]),
    "jail": ("🚓 被抓去關", (255, 130, 130), [
        "{name} 因為太可愛被警察逮捕 🚓",
        "{name} 偷吃別人的炸雞被抓",
        "{name} 被控「未經允許過度帥氣」",
        "{name} 熬夜不睡覺，被警察抓去關",
    ]),
    "jelly": ("🍮 果凍抖", (255, 240, 215), [
        "{name} 假日在床上的狀態：果凍 🍮",
        "{name} 吃完大餐後的肚子",
        "{name} 被戳了一下，Q 彈 Q 彈",
        "{name} 聽到好笑的笑話整個人在抖",
    ]),
    "flip": ("🪙 翻臉", (240, 250, 235), [
        "{name} 翻臉比翻書還快 🪙",
        "{name} 聽到「我請客」跟「各付各的」的表情",
        "{name} 上班前後的表情差異",
        "{name} 看到帳單前後的臉",
    ]),
    "ghost": ("👻 靈魂出竅", (45, 35, 70), [
        "{name} 想到明天要上班，靈魂出竅 👻",
        "{name} 熬夜後的靈魂",
        "{name} 假日過完，靈魂還沒回來",
        "{name} 看到還沒寫的報告",
    ]),
    "cool": ("😎 裝酷", (228, 236, 248), [
        "{name}：Deal with it 😎",
        "{name} 自以為很帥的瞬間",
        "{name} 戴上墨鏡假裝沒看到訊息",
        "{name} 酷到不用回訊息",
    ]),
}


def lerp(a: float, b: float, q: float) -> float:
    return a + (b - a) * q


def star_points(cx: float, cy: float, r: float, spikes: int = 5, inner: float = 0.5) -> list:
    pts = []
    for k in range(spikes * 2):
        rad = r if k % 2 == 0 else r * inner
        ang = -math.pi / 2 + k * math.pi / spikes
        pts.append((cx + rad * math.cos(ang), cy + rad * math.sin(ang)))
    return pts


def circle_face(img: Image.Image, size: int) -> Image.Image:
    """把頭像裁成圓形"""
    face = ImageOps.fit(img.convert("RGBA"), (size, size), Image.Resampling.LANCZOS)
    big = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(big).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
    face.putalpha(big.resize((size, size), Image.Resampling.LANCZOS))
    return face


def tint(face: Image.Image, color: tuple, amount: float) -> Image.Image:
    r, g, b, a = face.split()
    mixed = Image.blend(Image.merge("RGB", (r, g, b)), Image.new("RGB", face.size, color), amount)
    mixed.putalpha(a)
    return mixed


def fade(face: Image.Image, alpha: float) -> Image.Image:
    out = face.copy()
    out.putalpha(face.getchannel("A").point(lambda v: int(v * alpha)))
    return out


def hue_shift(face: Image.Image, shift: int) -> Image.Image:
    r, g, b, a = face.split()
    h, s, v = Image.merge("RGB", (r, g, b)).convert("HSV").split()
    h = h.point(lambda x: (x + shift) % 256)
    out = Image.merge("HSV", (h, s, v)).convert("RGB")
    out.putalpha(a)
    return out


def make_frame(face: Image.Image, effect: str, i: int) -> Image.Image:
    t = i / GIF_FRAMES
    size = GIF_SIZE
    LANCZOS = Image.Resampling.LANCZOS
    BICUBIC = Image.Resampling.BICUBIC
    bg = GIF_EFFECTS[effect][1]
    if effect == "jail":  # 警車燈：每 6 格（約 0.36 秒）才換色，避免閃太快
        bg = (255, 130, 130) if (i // 6) % 2 == 0 else (130, 160, 255)
    canvas = Image.new("RGBA", (size, size), bg + (255,))
    draw = ImageDraw.Draw(canvas)
    cx = cy = size // 2
    f = face
    y = None          # 有些效果會自己指定高度
    overlay = None    # 貼完頭像後還要再畫的東西（墨鏡、星星、閃電…）

    if effect == "spin":
        f = face.rotate(-360 * t, resample=BICUBIC)

    elif effect == "shake":
        rng = random.Random(i)
        f = tint(face, (255, 60, 60), 0.35)
        cx += rng.randint(-14, 14)
        cy += rng.randint(-14, 14)

    elif effect == "bounce":
        h = abs(math.sin(2 * math.pi * t))
        f = face.resize((GIF_FACE, int(GIF_FACE * (0.85 + 0.15 * h))), LANCZOS)
        y = size - 22 - int(40 * h) - f.height
        shadow_w = int(GIF_FACE * (0.9 - 0.4 * h))
        draw.ellipse((cx - shadow_w // 2, size - 26, cx + shadow_w // 2, size - 10), fill=(200, 190, 205, 255))

    elif effect == "pulse":
        beat = abs(math.sin(2 * math.pi * t))
        side = int(GIF_FACE * (1 + 0.15 * beat))
        f = tint(face, (255, 105, 160), 0.3 * beat).resize((side, side), LANCZOS)

    elif effect == "rainbow":
        f = hue_shift(face, int(256 * t))

    elif effect == "wobble":
        f = face.rotate(18 * math.sin(2 * math.pi * t), resample=BICUBIC)

    elif effect == "launch":
        star_rng = random.Random(7)
        for _ in range(8):
            sx, sy = star_rng.randint(10, size - 10), star_rng.randint(10, size - 10)
            draw.ellipse((sx - 2, sy - 2, sx + 2, sy + 2), fill=(255, 255, 255, 255))
        if t < 0.15:
            cx += random.Random(i).randint(-4, 4)
        elif t < 0.8:
            q = (t - 0.15) / 0.65
            cx = int(size // 2 + q * 170)
            cy = int(size // 2 - q * 170)
            side = max(8, int(GIF_FACE * (1 - 0.75 * q)))
            f = face.rotate(-720 * q, resample=BICUBIC).resize((side, side), LANCZOS)
        else:
            f = None
            q = (t - 0.8) / 0.2
            draw.polygon(star_points(size - 30, 30, 10 + 22 * q, 5, 0.45), fill=(255, 235, 80), outline=(255, 170, 0))

    elif effect == "squash":
        ground = size - 24
        wb = None  # 重物底部的高度
        sy = 1.0
        if t < 0.3:
            q = t / 0.3
            wb = lerp(-10, ground - GIF_FACE, q * q)
        elif t < 0.6:
            sy = 0.3
            wb = ground - GIF_FACE * sy
        elif t < 0.85:
            q = (t - 0.6) / 0.25
            sy = lerp(0.3, 1.0, q)
            wb = lerp(ground - GIF_FACE * 0.3, -10, q)
        w, h = int(GIF_FACE * (1 + (1 - sy) * 0.45)), max(8, int(GIF_FACE * sy))
        f = face.resize((w, h), LANCZOS)
        y = ground - h

        def overlay():
            if wb is not None:
                draw.ellipse((cx - 14, wb - 72, cx + 14, wb - 44), outline=(50, 55, 70), width=4)
                draw.rectangle((cx - 65, wb - 50, cx + 65, wb), fill=(105, 110, 125), outline=(50, 55, 70), width=3)
                draw.rectangle((cx - 55, wb - 42, cx + 55, wb - 36), fill=(150, 155, 170))

    elif effect == "dizzy":
        f = face.rotate(10 * math.sin(2 * math.pi * t), resample=BICUBIC)

        def overlay():
            for k in range(3):
                a = 2 * math.pi * (t + k / 3)
                draw.polygon(
                    star_points(cx + 75 * math.cos(a), cy - 92 + 14 * math.sin(a), 13, 5, 0.45),
                    fill=(255, 220, 40), outline=(230, 150, 0),
                )

    elif effect == "shock":
        rng = random.Random(i)
        flash = i % 12 in (0, 1)  # 每圈只閃兩次，避免閃太快
        f = tint(face, (255, 255, 255), 0.65) if flash else tint(face, (255, 235, 90), 0.25)
        cx += rng.randint(-8, 8)
        cy += rng.randint(-8, 8)

        def overlay():
            for start in (rng.randint(18, 50), rng.randint(206, 238)):
                x = start
                pts = [(x, 0)]
                for yy in range(40, size + 1, 40):
                    x += rng.randint(-24, 24)
                    pts.append((x, yy))
                draw.line(pts, fill=(255, 230, 0), width=5, joint="curve")

    elif effect == "balloon":
        rng = random.Random(i)
        if t < 0.55:
            q = t / 0.55
            side = int(GIF_FACE * (1 + 0.35 * q))
            f = tint(face, (255, 70, 70), 0.3 * q).resize((side, side), LANCZOS)
            jitter = int(1 + 3 * q)
            cx += rng.randint(-jitter, jitter)
            cy += rng.randint(-jitter, jitter)
        elif t < 0.7:
            q = (t - 0.55) / 0.15
            f = None
            r = lerp(30, 125, q)
            draw.polygon(star_points(cx, cy, r, 12, 0.55), fill=(255, 140, 0))
            draw.polygon(star_points(cx, cy, r * 0.65, 12, 0.55), fill=(255, 230, 60))
        else:
            q = (t - 0.7) / 0.3
            f = tint(face, (50, 50, 50), 0.5).rotate(8 * math.sin(4 * math.pi * q), resample=BICUBIC)

    elif effect == "jail":
        f = face.rotate(4 * math.sin(2 * math.pi * t), resample=BICUBIC)

        def overlay():
            for k in range(6):
                x = 24 + k * 41
                draw.rectangle((x, 0, x + 12, size), fill=(60, 62, 72))
                draw.rectangle((x + 2, 0, x + 4, size), fill=(120, 124, 138))

    elif effect == "jelly":
        s = math.sin(4 * math.pi * t)
        f = face.resize((int(GIF_FACE * (1 + 0.2 * s)), int(GIF_FACE * (1 - 0.2 * s))), LANCZOS)
        y = cy + GIF_FACE // 2 - f.height

    elif effect == "flip":
        c = math.cos(2 * math.pi * t)
        side = face if c >= 0 else tint(ImageOps.mirror(face), (255, 90, 90), 0.35)
        f = side.resize((max(4, int(GIF_FACE * abs(c))), GIF_FACE), LANCZOS)

    elif effect == "ghost":
        pulse = 0.5 + 0.5 * math.sin(2 * math.pi * t)
        f = fade(tint(face, (200, 220, 255), 0.4), 0.4 + 0.45 * pulse)
        cy += int(18 * math.sin(2 * math.pi * t)) - 10

    elif effect == "cool":
        p = min(1.0, t / 0.4)
        gy = lerp(-40, cy - 14, 1 - (1 - p) ** 3)

        def overlay():
            dark, glint = (20, 20, 28), (120, 130, 150)
            draw.rounded_rectangle((cx - 74, gy - 17, cx - 6, gy + 23), radius=10, fill=dark)
            draw.rounded_rectangle((cx + 6, gy - 17, cx + 74, gy + 23), radius=10, fill=dark)
            draw.rectangle((cx - 8, gy - 8, cx + 8, gy - 1), fill=dark)
            draw.line((cx - 74, gy - 8, cx - 88, gy - 12), fill=dark, width=5)
            draw.line((cx + 74, gy - 8, cx + 88, gy - 12), fill=dark, width=5)
            draw.line((cx - 60, gy - 8, cx - 44, gy + 8), fill=glint, width=3)
            draw.line((cx + 20, gy - 8, cx + 36, gy + 8), fill=glint, width=3)
            if 0.45 < t < 0.6:
                draw.polygon(star_points(cx - 52, gy - 10, 12, 4, 0.3), fill=(255, 255, 255))

    if f is not None:
        x = cx - f.width // 2
        if y is None:
            y = cy - f.height // 2
        canvas.paste(f, (x, y), f)
    if overlay:
        overlay()
    return canvas.convert("RGB")


def build_gif(avatar_bytes: bytes, effect: str) -> BytesIO:
    base = Image.open(BytesIO(avatar_bytes))
    face = circle_face(base, GIF_FACE)
    frames = [make_frame(face, effect, i).quantize(colors=128) for i in range(GIF_FRAMES)]
    buf = BytesIO()
    frames[0].save(
        buf, format="GIF", save_all=True, append_images=frames[1:],
        duration=GIF_FRAME_MS, loop=0, disposal=2,
    )
    buf.seek(0)
    return buf


@bot.tree.command(name="頭像gif", description="把頭像做成搞笑、惡作劇的 GIF 動圖 🤪")
@app_commands.describe(
    效果="選擇搞笑主題",
    成員="要處理誰的頭像（不填就是你自己）",
    題目="（選填）自訂搞笑標題，不填會隨機產生",
)
@app_commands.choices(效果=[app_commands.Choice(name=v[0], value=k) for k, v in GIF_EFFECTS.items()])
@app_commands.guild_only()
async def avatar_gif(
    interaction: discord.Interaction,
    效果: app_commands.Choice[str],
    成員: Optional[discord.Member] = None,
    題目: Optional[str] = None,
):
    now = time.time()
    if now - gif_last_used.get(interaction.user.id, 0) < GIF_COOLDOWN:
        await interaction.response.send_message("⏳ 慢一點～等幾秒再做下一張！", ephemeral=True)
        return
    gif_last_used[interaction.user.id] = now

    target = 成員 or interaction.user
    await interaction.response.defer()
    try:
        data = await target.display_avatar.with_static_format("png").with_size(256).read()
        gif = await asyncio.to_thread(build_gif, data, 效果.value)
    except Exception as e:
        print(f"⚠️ 頭像 GIF 製作失敗：{e}")
        await interaction.followup.send("😵 動圖製作失敗了，請稍後再試。", ephemeral=True)
        return

    custom = (題目 or "").strip()
    caption = custom[:100] if custom else random.choice(GIF_EFFECTS[效果.value][2]).replace("{name}", target.display_name)
    embed = discord.Embed(title=caption[:256], color=LOVE_COLOR)
    embed.set_image(url="attachment://avatar.gif")
    embed.set_footer(text=f"{效果.name}・由 {interaction.user.display_name} 製作")
    await interaction.followup.send(embed=embed, file=discord.File(gif, filename="avatar.gif"))


# ---------- 新成員加入 ----------
def build_welcome_embed(member: discord.Member) -> discord.Embed:
    guild = member.guild
    embed = discord.Embed(
        title="🎉 歡迎加入！",
        description=f"{member.mention} 歡迎來到 **{guild.name}**！\n你是第 **{guild.member_count}** 位成員，玩得開心～",
        color=discord.Color.green(),
    )
    embed.set_thumbnail(url=member.display_avatar.url)
    return embed


@bot.event
async def on_member_join(member: discord.Member):
    cfg = guild_cfg(member.guild.id)

    # 被防詐處理中的人重新加入：不給自動身分組，並再次禁言
    if str(member.id) in cfg.get("quarantine", {}):
        try:
            await member.timeout(TIMEOUT_DURATION, reason="防詐：處理中的成員重新加入")
        except discord.HTTPException:
            pass
        return

    # 自動給身分組
    role = member.guild.get_role(cfg.get("auto_role", 0))
    given = cfg.setdefault("auto_role_given", [])  # 已經領過自動身分組的成員，只給一次
    if role and member.id not in given:
        try:
            await member.add_roles(role, reason="新成員自動身分組")
            given.append(member.id)
            save_config()
        except discord.HTTPException as e:
            print(f"⚠️ 給予身分組失敗（{member.guild.name}）：{e}")

    # 發送歡迎訊息
    channel = member.guild.get_channel(cfg.get("welcome_channel", 0))
    if channel:
        try:
            await channel.send(embed=build_welcome_embed(member))
        except discord.HTTPException as e:
            print(f"⚠️ 發送歡迎訊息失敗（{member.guild.name}）：{e}")


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("請先設定環境變數 DISCORD_TOKEN")
    bot.run(TOKEN)
