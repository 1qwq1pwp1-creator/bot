import json
import os
import random
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands

TOKEN = os.getenv("DISCORD_TOKEN")
# 設定檔位置。在 Railway 建議掛載 Volume 並設為 /data/config.json，重啟後設定才不會消失
DATA_FILE = os.getenv("DATA_FILE", "config.json")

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
    folder = os.path.dirname(DATA_FILE)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)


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
    """作者、伺服器擁有者，或被授權的管理員"""
    return is_owner_level(member) or member.id in guild_cfg(member.guild.id).get("admins", [])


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
    await bot.tree.sync()  # 註冊斜線指令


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
    guild_cfg(interaction.guild_id)["auto_role"] = 身分組.id
    save_config()
    await interaction.response.send_message(f"✅ 新成員將自動獲得 {身分組.mention}", ephemeral=True)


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
    role = interaction.guild.get_role(cfg.get("auto_role", 0))
    await interaction.response.send_message(
        f"📋 **目前設定**\n"
        f"歡迎頻道：{channel.mention if channel else '未設定'}\n"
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
@bot.tree.command(name="ping", description="檢查機器人是否在線上")
async def ping(interaction: discord.Interaction):
    latency_ms = round(bot.latency * 1000)
    await interaction.response.send_message(f"🏓 Pong！機器人在線上，延遲 **{latency_ms} ms**")


@bot.tree.command(name="help", description="查看機器人的功能與使用方式")
async def help_command(interaction: discord.Interaction):
    embed = discord.Embed(
        title="📖 使用說明",
        description="我會在新成員加入時，自動發送歡迎訊息並給予指定的身分組。",
        color=discord.Color.blurple(),
    )
    embed.add_field(
        name="👥 所有人都能用",
        value="`/ping`：檢查機器人是否在線上\n`/help`：顯示這份說明",
        inline=False,
    )
    embed.add_field(
        name="🛠️ 管理員指令（作者、伺服器擁有者、被授權的管理員）",
        value=(
            "`/設定歡迎頻道`：選擇要發送歡迎訊息的頻道\n"
            "`/設定自動身分組`：選擇新成員自動獲得的身分組\n"
            "`/目前設定`：查看目前的設定\n"
            "`/測試歡迎`：預覽歡迎訊息的樣子\n"
            "`/關閉歡迎訊息`：停止發送歡迎訊息\n"
            "`/關閉自動身分組`：停止自動發放身分組\n"
            "`/開關早晚安`：開啟或關閉早安晚安自動回覆\n"
            "`/回覆列表`、`/新增回覆`、`/刪除回覆`、`/重設回覆`：自訂早安晚安的回覆內容\n"
            "`/管理員列表`：查看目前的管理員"
        ),
        inline=False,
    )
    embed.add_field(
        name="👑 授權指令（只有作者與伺服器擁有者）",
        value="`/新增管理員`：授權成員使用管理員指令\n`/移除管理員`：取消成員的管理員權限",
        inline=False,
    )
    await interaction.response.send_message(embed=embed, ephemeral=True)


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

    # 自動給身分組
    role = member.guild.get_role(cfg.get("auto_role", 0))
    if role:
        try:
            await member.add_roles(role, reason="新成員自動身分組")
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
