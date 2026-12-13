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


# ---------- 啟動 ----------
@bot.event
async def setup_hook():
    await bot.tree.sync()  # 註冊斜線指令


@bot.event
async def on_ready():
    print(f"✅ 已登入：{bot.user}（ID: {bot.user.id}）")


# ---------- 管理指令（需要「管理伺服器」權限）----------
@bot.tree.command(name="設定歡迎頻道", description="設定要發送歡迎訊息的頻道")
@app_commands.describe(頻道="新成員加入時，歡迎訊息會發在這個頻道")
@app_commands.default_permissions(manage_guild=True)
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
@app_commands.default_permissions(manage_guild=True)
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
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def clear_role(interaction: discord.Interaction):
    guild_cfg(interaction.guild_id).pop("auto_role", None)
    save_config()
    await interaction.response.send_message("✅ 已關閉自動身分組", ephemeral=True)


@bot.tree.command(name="關閉歡迎訊息", description="停止發送歡迎訊息")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def clear_welcome(interaction: discord.Interaction):
    guild_cfg(interaction.guild_id).pop("welcome_channel", None)
    save_config()
    await interaction.response.send_message("✅ 已關閉歡迎訊息", ephemeral=True)


@bot.tree.command(name="目前設定", description="查看目前的歡迎頻道與自動身分組")
@app_commands.default_permissions(manage_guild=True)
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
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def test_welcome(interaction: discord.Interaction):
    cfg = guild_cfg(interaction.guild_id)
    channel = interaction.guild.get_channel(cfg.get("welcome_channel", 0))
    if channel is None:
        await interaction.response.send_message("❌ 還沒設定歡迎頻道，請先用 /設定歡迎頻道", ephemeral=True)
        return
    await channel.send(embed=build_welcome_embed(interaction.user))
    await interaction.response.send_message(f"✅ 已在 {channel.mention} 發送測試訊息", ephemeral=True)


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
        name="🛠️ 管理員指令（需要「管理伺服器」權限）",
        value=(
            "`/設定歡迎頻道`：選擇要發送歡迎訊息的頻道\n"
            "`/設定自動身分組`：選擇新成員自動獲得的身分組\n"
            "`/目前設定`：查看目前的設定\n"
            "`/測試歡迎`：預覽歡迎訊息的樣子\n"
            "`/關閉歡迎訊息`：停止發送歡迎訊息\n"
            "`/關閉自動身分組`：停止自動發放身分組\n"
            "`/開關早晚安`：開啟或關閉早安晚安自動回覆"
        ),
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
        reply = random.choice(MORNING_REPLIES)
    elif 5 <= hour < 12:
        reply = random.choice(TEASE_REPLIES)
    else:
        reply = random.choice(NIGHT_REPLIES)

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


@bot.tree.command(name="開關早晚安", description="開啟或關閉早安晚安自動回覆")
@app_commands.describe(啟用="選擇開啟或關閉")
@app_commands.default_permissions(manage_guild=True)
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
