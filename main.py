import discord
from discord.ext import commands
import yt_dlp
import asyncio
from collections import deque

# ── Config ──────────────────────────────────────────────────────────────────
FFMPEG_OPTIONS = {
    "before_options": "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5",
    "options": "-vn",
}

YDL_OPTIONS = {
    # Prefer opus/webm stream — no transcoding needed, instant start
    "format": "bestaudio[ext=webm]/bestaudio[ext=opus]/bestaudio/best",
    "noplaylist": False,
    "quiet": True,
    "no_warnings": True,
    "default_search": "ytsearch",
    "source_address": "0.0.0.0",
    # No postprocessors — streaming directly, nothing downloaded
}

# ── Bot setup ────────────────────────────────────────────────────────────────
intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix="!", intents=intents)

# Per-guild state
queues: dict[int, deque] = {}
now_playing: dict[int, dict] = {}


def get_queue(guild_id: int) -> deque:
    if guild_id not in queues:
        queues[guild_id] = deque()
    return queues[guild_id]


# ── YouTube helpers ──────────────────────────────────────────────────────────
def fetch_info(query: str) -> list[dict]:
    """Return list of track dicts for a URL or search query."""
    with yt_dlp.YoutubeDL(YDL_OPTIONS) as ydl:
        if not query.startswith("http"):
            query = f"ytsearch1:{query}"
        info = ydl.extract_info(query, download=False)
        if "entries" in info:
            return [e for e in info["entries"] if e]
        return [info]


def make_source(url: str) -> discord.FFmpegPCMAudio:
    with yt_dlp.YoutubeDL(YDL_OPTIONS) as ydl:
        info = ydl.extract_info(url, download=False)
        stream_url = info["url"]
    return discord.FFmpegPCMAudio(stream_url, **FFMPEG_OPTIONS)


# ── Playback ─────────────────────────────────────────────────────────────────
async def play_next(ctx: commands.Context):
    guild_id = ctx.guild.id
    queue = get_queue(guild_id)

    if not queue:
        now_playing.pop(guild_id, None)
        await ctx.send("⏹️ Queue empty. Bot chilling.")
        return

    track = queue.popleft()
    now_playing[guild_id] = track

    loop = asyncio.get_event_loop()
    source = await loop.run_in_executor(None, make_source, track["webpage_url"])
    source = discord.PCMVolumeTransformer(source, volume=0.5)

    def after_play(error):
        if error:
            print(f"Player error: {error}")
        asyncio.run_coroutine_threadsafe(play_next(ctx), loop)

    ctx.voice_client.play(source, after=after_play)
    await ctx.send(f"▶️ **{track['title']}** `{format_duration(track.get('duration', 0))}`")


def format_duration(seconds: int) -> str:
    if not seconds:
        return "live"
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"


# ── Commands ──────────────────────────────────────────────────────────────────
@bot.command(aliases=["p"])
async def play(ctx: commands.Context, *, query: str):
    """Play a YouTube URL or search query. Adds to queue if already playing."""
    if not ctx.author.voice:
        return await ctx.send("❌ Join a voice channel first.")

    vc = ctx.voice_client
    if vc is None:
        vc = await ctx.author.voice.channel.connect()
    elif vc.channel != ctx.author.voice.channel:
        await vc.move_to(ctx.author.voice.channel)

    async with ctx.typing():
        loop = asyncio.get_event_loop()
        tracks = await loop.run_in_executor(None, fetch_info, query)

    queue = get_queue(ctx.guild.id)
    for t in tracks:
        queue.append(t)

    if len(tracks) > 1:
        await ctx.send(f"📋 Added **{len(tracks)}** tracks to queue.")
    else:
        await ctx.send(f"📋 Queued: **{tracks[0]['title']}**")

    if not vc.is_playing() and not vc.is_paused():
        await play_next(ctx)


@bot.command()
async def skip(ctx: commands.Context):
    """Skip current track."""
    vc = ctx.voice_client
    if vc and vc.is_playing():
        vc.stop()
        await ctx.send("⏭️ Skipped.")
    else:
        await ctx.send("Nothing playing.")


@bot.command()
async def pause(ctx: commands.Context):
    """Pause playback."""
    vc = ctx.voice_client
    if vc and vc.is_playing():
        vc.pause()
        await ctx.send("⏸️ Paused.")


@bot.command()
async def resume(ctx: commands.Context):
    """Resume playback."""
    vc = ctx.voice_client
    if vc and vc.is_paused():
        vc.resume()
        await ctx.send("▶️ Resumed.")


@bot.command(aliases=["vol"])
async def volume(ctx: commands.Context, vol: int):
    """Set volume 0–100."""
    vc = ctx.voice_client
    if not vc or not vc.source:
        return await ctx.send("Nothing playing.")
    if not 0 <= vol <= 100:
        return await ctx.send("Volume must be 0–100.")
    vc.source.volume = vol / 100
    await ctx.send(f"🔊 Volume: {vol}%")


@bot.command(aliases=["q"])
async def queue(ctx: commands.Context):
    """Show the queue."""
    guild_id = ctx.guild.id
    q = get_queue(guild_id)
    np = now_playing.get(guild_id)

    lines = []
    if np:
        lines.append(f"▶️ **Now:** {np['title']} `{format_duration(np.get('duration', 0))}`")
    if q:
        lines.append("**Up next:**")
        for i, t in enumerate(list(q)[:10], 1):
            lines.append(f"`{i}.` {t['title']} `{format_duration(t.get('duration', 0))}`")
        if len(q) > 10:
            lines.append(f"… and {len(q) - 10} more")
    else:
        lines.append("Queue empty.")

    await ctx.send("\n".join(lines))


@bot.command()
async def clear(ctx: commands.Context):
    """Clear the queue."""
    get_queue(ctx.guild.id).clear()
    await ctx.send("🗑️ Queue cleared.")


@bot.command()
async def stop(ctx: commands.Context):
    """Stop playback and disconnect."""
    guild_id = ctx.guild.id
    get_queue(guild_id).clear()
    now_playing.pop(guild_id, None)
    vc = ctx.voice_client
    if vc:
        await vc.disconnect()
    await ctx.send("⏹️ Stopped and disconnected.")


@bot.command()
async def np(ctx: commands.Context):
    """Show now playing."""
    track = now_playing.get(ctx.guild.id)
    if track:
        await ctx.send(f"▶️ **{track['title']}** `{format_duration(track.get('duration', 0))}`\n🔗 {track.get('webpage_url', '')}")
    else:
        await ctx.send("Nothing playing.")


# ── Error handler ─────────────────────────────────────────────────────────────
@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.MissingRequiredArgument):
        await ctx.send(f"❌ Missing argument. `!help {ctx.command}`")
    elif isinstance(error, commands.CommandNotFound):
        pass
    else:
        await ctx.send(f"❌ Error: {error}")
        raise error


@bot.event
async def on_ready():
    print(f"✅ Logged in as {bot.user} ({bot.user.id})")


# ── Run ───────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import os
    token = os.environ.get("DISCORD_TOKEN")
    if not token:
        raise ValueError("Set DISCORD_TOKEN env var")
    bot.run(token)
