import os

import discord
from discord.ext import commands

# ====== 設定區（請改成你自己的）======
TOKEN = os.getenv("DISCORD_TOKEN")  # 機器人 Token，建議用環境變數，不要直接寫在程式裡
WELCOME_CHANNEL_ID = 0  # 歡迎訊息要發送的頻道 ID（填 0 則使用伺服器預設系統頻道）
AUTO_ROLE_ID = 0        # 新成員自動獲得的身分組 ID（填 0 則不給身分組）
# ====================================

intents = discord.Intents.default()
intents.members = True  # 必須開啟，才能偵測成員加入

bot = commands.Bot(command_prefix="!", intents=intents)


@bot.event
async def on_ready():
    print(f"✅ 已登入：{bot.user}（ID: {bot.user.id}）")


@bot.event
async def on_member_join(member: discord.Member):
    guild = member.guild

    # 1. 自動給予身分組
    if AUTO_ROLE_ID:
        role = guild.get_role(AUTO_ROLE_ID)
        if role is None:
            print(f"⚠️ 找不到身分組 ID：{AUTO_ROLE_ID}")
        else:
            try:
                await member.add_roles(role, reason="新成員自動身分組")
            except discord.Forbidden:
                print("⚠️ 權限不足：請確認機器人有「管理身分組」權限，且機器人的身分組在目標身分組之上")
            except discord.HTTPException as e:
                print(f"⚠️ 給予身分組失敗：{e}")

    # 2. 發送歡迎訊息
    channel = guild.get_channel(WELCOME_CHANNEL_ID) if WELCOME_CHANNEL_ID else guild.system_channel
    if channel is None:
        return

    embed = discord.Embed(
        title="🎉 歡迎加入！",
        description=f"{member.mention} 歡迎來到 **{guild.name}**！\n你是第 **{guild.member_count}** 位成員，玩得開心～",
        color=discord.Color.green(),
    )
    embed.set_thumbnail(url=member.display_avatar.url)

    try:
        await channel.send(embed=embed)
    except discord.Forbidden:
        print("⚠️ 機器人無法在歡迎頻道發言，請檢查頻道權限")


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("請先設定環境變數 DISCORD_TOKEN")
    bot.run(TOKEN)
