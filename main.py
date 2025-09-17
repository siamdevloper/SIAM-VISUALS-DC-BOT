# Importing libraries and modules
import os
import discord
from discord.ext import commands
from discord import app_commands
from dotenv import load_dotenv
import yt_dlp
from collections import deque
import asyncio
from discord.ui import View, Button
import random
import time

# Environment variables for tokens and other sensitive data
load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")

# Create the structure for queueing songs - Dictionary of queues
SONG_QUEUES = {}
AUTOPLAY = {}  # Autoplay toggle per guild
RECENT_TITLES = {}  # Track last played songs to avoid repeats
CURRENT_VOLUME = 100
LAST_PANEL_TITLE = {}
# We keep no persistent autoplay cache; autoplay will find related songs on-demand.
RECENT_IDS = {}  # guild_id -> deque of recent played video ids

def _gid(guild_id):
    """Normalize guild id to string for dictionary keys."""
    return str(guild_id)

def set_autoplay(guild_id, value: bool):
    gid = _gid(guild_id)
    AUTOPLAY[gid] = bool(value)
    print(f"[Autoplay] Guild {gid} set to {AUTOPLAY[gid]}")

def get_autoplay(guild_id):
    """Return True only if autoplay is explicitly enabled for the guild."""
    return AUTOPLAY.get(_gid(guild_id), False) is True

# Fast yt-dlp options for minimal processing
FAST_YDL_OPTIONS = {
    "format": "bestaudio[abr<=96]/bestaudio/best",
    "noplaylist": True,
    "extract_flat": True,  # Fast extraction, minimal info
    "skip_download": True,
    "youtube_include_dash_manifest": False,
    "youtube_include_hls_manifest": False,
    "writeinfojson": False,
    "writethumbnail": False,
    "writesubtitles": False,
    "writeautomaticsub": False,
    "ignoreerrors": True,
    "no_warnings": True,
    "quiet": True,
}

# Detailed options only when needed
DETAILED_YDL_OPTIONS = {
    "format": "bestaudio[abr<=96]/bestaudio/best",
    "noplaylist": True,
    "extract_flat": False,
    "youtube_include_dash_manifest": False,
    "youtube_include_hls_manifest": False,
    "writeinfojson": False,
    "writethumbnail": False,
    "writesubtitles": False,
    "writeautomaticsub": False,
    "ignoreerrors": True,
    "no_warnings": True,
    "quiet": True,
}

async def search_ytdlp_async(query, ydl_opts):
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, lambda: _extract(query, ydl_opts))

def _extract(query, ydl_opts):
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        return ydl.extract_info(query, download=False)

async def get_audio_url_fast(video_id_or_url):
    """Quickly get just the audio URL for a video"""
    try:
        if not video_id_or_url.startswith('http'):
            url = f"https://www.youtube.com/watch?v={video_id_or_url}"
        else:
            url = video_id_or_url
            
        result = await search_ytdlp_async(url, DETAILED_YDL_OPTIONS)
        return result.get('url'), result.get('title', 'Untitled'), result
    except Exception as e:
        print(f"[Fast URL] Error getting audio URL: {e}")
        return None, None, None


async def find_related_song(guild_id, last_info):
    """Find a related song on-demand using last_info. Returns (audio_url, title, full_info) or (None, None, None)."""
    try:
        # 1) Try detailed related recommendations from the video's page
        gid = _gid(guild_id)

        if last_info and last_info.get('id'):
            try:
                vid = last_info.get('id')
                detailed = await search_ytdlp_async(f"https://www.youtube.com/watch?v={vid}", DETAILED_YDL_OPTIONS)
                rel = detailed.get('related_videos') or detailed.get('recommendations') or detailed.get('entries')
                if rel and isinstance(rel, list):
                    for r in rel:
                        rvid = r.get('id')
                        if not rvid:
                            continue
                        # skip recently played ids (normalized key)
                        if gid in RECENT_IDS and rvid in RECENT_IDS[gid]:
                            continue
                        audio_url, title, info = await get_audio_url_fast(rvid)
                        if audio_url:
                            # record chosen id to recent list to avoid immediate repeats
                            if gid not in RECENT_IDS:
                                RECENT_IDS[gid] = deque(maxlen=10)
                            RECENT_IDS[gid].append(rvid)
                            print(f"[Autoplay] Found related via detailed info: {title} (id={rvid})")
                            return audio_url, title, info
            except Exception as e:
                print(f"[Autoplay] detailed related fetch error: {e}")

        # 2) Search by uploader and keywords
        queries = []
        if last_info:
            uploader = last_info.get('uploader')
            if uploader:
                queries.append(f"ytsearch5: {uploader}")
            title = last_info.get('title', '')
            if title:
                words = [w for w in title.lower().replace('-', ' ').split() if len(w) > 3]
                if words:
                    queries.append(f"ytsearch5: {' '.join(words[:3])}")

        # add some general fallbacks
        queries.extend(["ytsearch5: popular songs", "ytsearch5: trending music"]) 

        for q in queries:
            try:
                results = await search_ytdlp_async(q, FAST_YDL_OPTIONS)
                entries = results.get('entries', []) if results else []
                best = None
                best_score = -1
                for track in entries:
                    tid = track.get('id')
                    if not tid:
                        continue
                    if gid in RECENT_IDS and tid in RECENT_IDS[gid]:
                        continue
                    # score heuristic: keyword overlap and viewcount
                    score = 0
                    if last_info and last_info.get('title'):
                        lw = set([w for w in last_info.get('title','').lower().split() if len(w)>3])
                        tw = set([w for w in (track.get('title') or '').lower().split() if len(w)>3])
                        score += len(lw & tw) * 2
                    try:
                        score += int(track.get('view_count') or 0) // 100000
                    except Exception:
                        pass
                    if score > best_score:
                        best_score = score
                        best = track
                if best and best.get('id'):
                    # append to recent ids
                    bid = best.get('id')
                    if gid not in RECENT_IDS:
                        RECENT_IDS[gid] = deque(maxlen=10)
                    RECENT_IDS[gid].append(bid)
                    return await get_audio_url_fast(bid)
            except Exception as e:
                print(f"[Autoplay] query {q} error: {e}")

    except Exception as e:
        print(f"[Autoplay] find_related_song error: {e}")

    return None, None, None

# Setup of intents
intents = discord.Intents.default()
intents.message_content = True

# Bot setup
bot = commands.Bot(command_prefix="!", intents=intents)

# Suppress CommandNotFound errors
from discord.ext.commands import CommandNotFound

@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, CommandNotFound):
        return  # Ignore CommandNotFound errors silently
    raise error

# Text command handler
@bot.event
async def on_message(message):
    if message.author.bot:
        return
    content = message.content.strip()
    ctx = await bot.get_context(message)
    lowered = content.lower()
    
    # Support both -song and !song as prefixes
    import re
    match = re.match(r'^[-!]song\s+(.+)', content, re.IGNORECASE)
    if match:
        song_query = match.group(1).strip()
        if not song_query:
            await message.channel.send('Please provide a song name after -song or !song.')
            return
        
        class DummyFollowup:
            def __init__(self, channel):
                self.channel = channel
            async def send(self, msg):
                await self.channel.send(msg)
                
        class DummyInteraction:
            def __init__(self, message):
                self.user = message.author
                self.guild = message.guild
                self.channel = message.channel
                self.guild_id = message.guild.id
                self.response = self
                self.followup = DummyFollowup(message.channel)
            async def defer(self): pass
            
        interaction = DummyInteraction(message)
        await play.callback(interaction, song_query)
        return

    # Other commands remain the same...
    if lowered.startswith('-skip') or lowered.startswith('!skip'):
        class DummyInteraction:
            def __init__(self, message):
                self.guild = message.guild
                self.guild_id = message.guild.id
                self.response = self
            async def send_message(self, msg): await message.channel.send(msg)
        interaction = DummyInteraction(message)
        await skip.callback(interaction)
        return

    if lowered.startswith('-leave') or lowered.startswith('!leave') or lowered.startswith('-stop') or lowered.startswith('!stop'):
        class DummyResponse:
            def __init__(self, channel):
                self.channel = channel
            async def send_message(self, msg):
                await self.channel.send(msg)
                
        class DummyInteraction:
            def __init__(self, message):
                self.guild = message.guild
                self.guild_id = message.guild.id
                self.response = DummyResponse(message.channel)
            
        interaction = DummyInteraction(message)
        await stop.callback(interaction)
        return

    # Volume control
    match = re.match(r'^[-!]v\s+(\d+)', content, re.IGNORECASE)
    if match:
        try:
            vol = int(match.group(1))
            vol = max(1, min(200, vol))
        except Exception:
            await message.channel.send('Usage: -v <1-200>')
            return
        global CURRENT_VOLUME
        CURRENT_VOLUME = vol
        await message.channel.send(f'🔊 Volume set to {vol}')
        return

    # Autoplay toggle
    if lowered.startswith('-autoplay') or lowered.startswith('!autoplay'):
        parts = content.split()
        if len(parts) < 2 or parts[1].lower() not in ('on', 'off'):
            await message.channel.send("Usage: -autoplay on/off or !autoplay on/off")
            return
        mode = parts[1].lower()
        
        class DummyResponse:
            def __init__(self, channel):
                self.channel = channel
            async def send_message(self, msg):
                await self.channel.send(msg)
                
        class DummyInteraction:
            def __init__(self, message):
                self.guild = message.guild
                self.guild_id = message.guild.id
                self.response = DummyResponse(message.channel)
            
        interaction = DummyInteraction(message)
        await autoplay.callback(interaction, mode)
        return
    
    await bot.process_commands(message)

@bot.event
async def on_ready():
    await bot.tree.sync()
    print(f"{bot.user} is online!")

@bot.tree.command(name="skip", description="Skips the current playing song")
async def skip(interaction: discord.Interaction):
    if interaction.guild.voice_client and (interaction.guild.voice_client.is_playing() or interaction.guild.voice_client.is_paused()):
        interaction.guild.voice_client.stop()
        await interaction.response.send_message("Skipped the current song.")
    else:
        await interaction.response.send_message("Not playing anything to skip.")

@bot.tree.command(name="pause", description="Pause the currently playing song.")
async def pause(interaction: discord.Interaction):
    voice_client = interaction.guild.voice_client
    if voice_client is None:
        return await interaction.response.send_message("I'm not in a voice channel.")
    if not voice_client.is_playing():
        return await interaction.response.send_message("Nothing is currently playing.")
    voice_client.pause()
    await interaction.response.send_message("Playback paused!")

@bot.tree.command(name="resume", description="Resume the currently paused song.")
async def resume(interaction: discord.Interaction):
    voice_client = interaction.guild.voice_client
    if voice_client is None:
        return await interaction.response.send_message("I'm not in a voice channel.")
    if not voice_client.is_paused():
        return await interaction.response.send_message("I'm not paused right now.")
    voice_client.resume()
    await interaction.response.send_message("Playback resumed!")

@bot.tree.command(name="stop", description="Stop playback and clear the queue.")
async def stop(interaction: discord.Interaction):
    voice_client = interaction.guild.voice_client
    if not voice_client or not voice_client.is_connected():
        return await interaction.response.send_message("I'm not connected to any voice channel.")
    
    guild_id_str = str(interaction.guild_id)
    if guild_id_str in SONG_QUEUES:
        SONG_QUEUES[guild_id_str].clear()
    
    if voice_client.is_playing() or voice_client.is_paused():
        voice_client.stop()
    
    await voice_client.disconnect()
    await interaction.response.send_message("Stopped playback and disconnected!")

@bot.tree.command(name="play", description="Play a song or add it to the queue.")
@app_commands.describe(song_query="Search query")
async def play(interaction: discord.Interaction, song_query: str):
    await interaction.response.defer()
    
    if not interaction.user.voice or not interaction.user.voice.channel:
        await interaction.followup.send("You must be in a voice channel.")
        return
    
    voice_channel = interaction.user.voice.channel
    voice_client = interaction.guild.voice_client
    
    if voice_client is None:
        voice_client = await voice_channel.connect()
    elif voice_channel != voice_client.channel:
        await voice_client.move_to(voice_channel)

    query = "ytsearch1: " + song_query
    
    try:
        # Get basic info first
        results = await search_ytdlp_async(query, FAST_YDL_OPTIONS)
        tracks = results.get("entries", [])
        if not tracks:
            await interaction.followup.send("No results found.")
            return

        first_track = tracks[0]
        video_id = first_track.get("id")
        basic_title = first_track.get("title", "Untitled")
        
        if not video_id:
            await interaction.followup.send("Could not extract video ID.")
            return

        # Get detailed info and audio URL
        audio_url, title, full_info = await get_audio_url_fast(video_id)
        if not audio_url:
            await interaction.followup.send("Could not extract audio URL.")
            return

        guild_id = _gid(interaction.guild_id)
        if SONG_QUEUES.get(guild_id) is None:
            SONG_QUEUES[guild_id] = deque()

        # Store full track info for autoplay
        SONG_QUEUES[guild_id].append((audio_url, title, full_info))

        # Start building cache for autoplay while playing (only if explicitly enabled)
        # No background cache building; autoplay will find related songs on-demand when needed

        if voice_client.is_playing() or voice_client.is_paused():
            await interaction.followup.send(f"Added to queue: **{title}**")
        else:
            await interaction.followup.send(f"Now playing: **{title}**")
            await play_next_song(voice_client, guild_id, interaction.channel, last_title=title, last_info=full_info)
    
    except Exception as e:
        print(f"Error in play command: {e}")
        await interaction.followup.send(f"An error occurred: {str(e)}")

@bot.tree.command(name="autoplay", description="Toggle autoplay mode (auto plays related songs).")
@app_commands.describe(mode="Type 'on' or 'off'")
async def autoplay(interaction: discord.Interaction, mode: str):
    guild_id = interaction.guild_id
    if mode.lower() == "on":
        set_autoplay(guild_id, True)
        await interaction.response.send_message("✅ Autoplay is now **enabled**.")
    elif mode.lower() == "off":
        set_autoplay(guild_id, False)
        await interaction.response.send_message("❌ Autoplay is now **disabled**.")
    else:
        await interaction.response.send_message("⚠️ Please use `/autoplay on` or `/autoplay off`.")

async def build_autoplay_cache(guild_id, last_info):
    """No-op placeholder kept for compatibility: caching was removed.
    The bot uses on-demand related searches via find_related_song. This function
    is kept to avoid errors if code paths call it; it returns immediately.
    """
    return

async def get_next_autoplay_song(guild_id, last_info=None):
    """On-demand next autoplay selection. Uses find_related_song to pick a suitable next track.
    Returns (audio_url, title, info) or (None, None, None).
    """
    try:
        audio_url, title, info = await find_related_song(guild_id, last_info)
        return audio_url, title, info
    except Exception as e:
        print(f"[Autoplay] get_next_autoplay_song error: {e}")
        return None, None, None

async def play_next_song(voice_client, guild_id, channel, last_title: str = None, last_info=None, force_play: bool = False):
    global CURRENT_VOLUME
    gid = _gid(guild_id)

    if SONG_QUEUES.get(gid) and SONG_QUEUES[gid]:
        # Play next song from queue
        item = SONG_QUEUES[gid].popleft()
        if len(item) == 3:
            audio_url, title, info = item
        else:
            audio_url, title = item
            info = None
            
        # Update recent history
        if gid not in RECENT_TITLES:
            RECENT_TITLES[gid] = deque(maxlen=5)
        RECENT_TITLES[gid].append(title)
        # Also track recent ids to avoid repeats
        try:
            vid = info.get('id') if info and isinstance(info, dict) else None
            if gid not in RECENT_IDS:
                RECENT_IDS[gid] = deque(maxlen=10)
            if vid:
                RECENT_IDS[gid].append(vid)
        except Exception:
            pass

        await play_audio(voice_client, gid, channel, audio_url, title, info, last_title, last_info, force_play)
        
    else:
        # Queue is empty, try autoplay
        autoplay_setting = get_autoplay(guild_id)
        print(f"[Autoplay] check for guild {gid}: setting={autoplay_setting!r}")
        # Only autoplay if explicitly enabled (True). This avoids accidental enables from unexpected values.
        if autoplay_setting is True:
            print(f"[Autoplay] Starting fast autoplay")
            start_time = time.time()
            
            try:
                # Get next song from cache or search quickly
                audio_url, title, next_info = await get_next_autoplay_song(guild_id, last_info)
                
                if audio_url and title:
                    elapsed = time.time() - start_time
                    print(f"[Autoplay] Found song in {elapsed:.2f}s: {title}")
                    
                    # Update recent history
                    if gid not in RECENT_TITLES:
                        RECENT_TITLES[gid] = deque(maxlen=5)
                    RECENT_TITLES[gid].append(title)
                    # Record chosen id into RECENT_IDS to avoid immediate repeats (use normalized key)
                    try:
                        vid = None
                        if next_info and isinstance(next_info, dict):
                            vid = next_info.get('id')
                        if vid:
                            if gid not in RECENT_IDS:
                                RECENT_IDS[gid] = deque(maxlen=10)
                            RECENT_IDS[gid].append(vid)
                    except Exception:
                        pass

                    await play_audio(voice_client, gid, channel, audio_url, title, next_info, title, next_info, force_play=True)
                    return
                else:
                    print("[Autoplay] No songs found")
                    
            except Exception as e:
                print(f"[Autoplay] Error: {e}")

        # No autoplay or failed -> wait a short grace period before disconnecting
        if voice_client and voice_client.is_connected():
            # Give users a brief window to add more songs or enable autoplay
            wait_seconds = 30
            check_interval = 2
            elapsed = 0
            try:
                await channel.send(f"⏳ Queue empty. I'll stay connected for {wait_seconds}s in case you add more songs...")
            except Exception:
                pass

            while elapsed < wait_seconds:
                # If new songs were added to the queue, play them
                if SONG_QUEUES.get(gid) and SONG_QUEUES[gid]:
                    # Start playback again
                    return await play_next_song(voice_client, gid, channel, last_title=last_title, last_info=last_info, force_play=force_play)

                # If autoplay was enabled during the wait, trigger autoplay flow
                if get_autoplay(gid):
                    return await play_next_song(voice_client, gid, channel, last_title=last_title, last_info=last_info, force_play=force_play)

                # If there are no non-bot listeners left in the voice channel, disconnect early
                try:
                    non_bot_members = [m for m in voice_client.channel.members if not m.bot]
                    if not non_bot_members:
                        try:
                            await voice_client.disconnect()
                        except Exception:
                            pass
                        try:
                            await channel.send("No listeners left — disconnecting.")
                        except Exception:
                            pass
                        return
                except Exception:
                    # channel data may be unavailable; continue waiting
                    pass

                await asyncio.sleep(check_interval)
                elapsed += check_interval

            # Time expired: disconnect
            try:
                await voice_client.disconnect()
                await channel.send("🎵 Playlist ended. Use `/play` to start again!")
            except Exception:
                pass

async def play_audio(voice_client, guild_id, channel, audio_url, title, info, last_title=None, last_info=None, force_play=False):
    global CURRENT_VOLUME
    gid = _gid(guild_id)
    
    try:
        if not voice_client or not voice_client.is_connected():
            await channel.send(f"⚠️ Could not play **{title}**. Error: Not connected to voice.")
            return

        if (voice_client.is_playing() or voice_client.is_paused()) and not force_play:
            return

        ffmpeg_options = {
            "before_options": "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5",
            "options": f"-vn -filter:a volume={CURRENT_VOLUME/100:.2f}"
        }

        source = discord.FFmpegOpusAudio(audio_url, **ffmpeg_options)
        
        def after_play(error):
            if error:
                print(f"Error playing {title}: {error}")
                if error and "voice" in str(error).lower():
                    if gid in SONG_QUEUES:
                        SONG_QUEUES[gid].clear()
                    return
            
            # Continue to next song
            asyncio.run_coroutine_threadsafe(
                play_next_song(voice_client, gid, channel, last_title=title, last_info=info, force_play=True), 
                bot.loop
            )

        voice_client.play(source, after=after_play)

        # Send embed panel
        embed = discord.Embed(title="Now Playing", description=f"**{title}**", color=0x1DB954)
        
        if info:
            url = info.get("webpage_url")
            if url:
                embed.add_field(name="Link", value=f"[Open in YouTube]({url})", inline=False)
            
            thumb = info.get("thumbnail")
            if thumb:
                embed.set_thumbnail(url=thumb)
            
            duration = info.get("duration")
            if duration:
                mins, secs = divmod(int(duration), 60)
                embed.add_field(name="Duration", value=f"{mins}:{secs:02d}", inline=True)
            
            uploader = info.get("uploader")
            if uploader:
                embed.add_field(name="Channel", value=uploader, inline=True)

            # Add autoplay status
            autoplay_status = "ON" if get_autoplay(guild_id) else "OFF"
            embed.add_field(name="Autoplay", value=f"{autoplay_status}", inline=True)
            embed.set_footer(text="Fast autoplay enabled • Use buttons to control")

        class MusicPanel(View):
            def __init__(self, timeout=300):
                super().__init__(timeout=timeout)

            @discord.ui.button(label="⏸ Pause", style=discord.ButtonStyle.secondary)
            async def pause_btn(self, interaction, button):
                vc = interaction.guild.voice_client
                if vc and vc.is_playing():
                    vc.pause()
                    await interaction.response.send_message("Paused!", ephemeral=True)
                else:
                    await interaction.response.send_message("Nothing is playing!", ephemeral=True)

            @discord.ui.button(label="▶ Resume", style=discord.ButtonStyle.secondary)
            async def resume_btn(self, interaction, button):
                vc = interaction.guild.voice_client
                if vc and vc.is_paused():
                    vc.resume()
                    await interaction.response.send_message("Resumed!", ephemeral=True)
                else:
                    await interaction.response.send_message("Nothing is paused!", ephemeral=True)

            @discord.ui.button(label="⏹ Stop", style=discord.ButtonStyle.danger)
            async def stop_btn(self, interaction, button):
                vc = interaction.guild.voice_client
                if not vc or not vc.is_connected():
                    await interaction.response.send_message("⚠️ Not connected to voice.", ephemeral=True)
                    return
                
                guild_id_str = str(interaction.guild_id)
                if guild_id_str in SONG_QUEUES:
                    SONG_QUEUES[guild_id_str].clear()
                
                if vc.is_playing() or vc.is_paused():
                    vc.stop()
                
                await vc.disconnect()
                await interaction.response.send_message("Stopped and disconnected!", ephemeral=True)

            @discord.ui.button(label="⭐ Skip", style=discord.ButtonStyle.primary)
            async def skip_btn(self, interaction, button):
                vc = interaction.guild.voice_client
                if not vc or not vc.is_connected():
                    await interaction.response.send_message("⚠️ Not connected to voice.", ephemeral=True)
                    return
                
                if vc.is_playing() or vc.is_paused():
                    vc.stop()  # This triggers after_play callback
                    await interaction.response.send_message("⚡ Skipped! Next song loading...", ephemeral=True)
                else:
                    await interaction.response.send_message("Nothing is playing to skip!", ephemeral=True)

            @discord.ui.button(label="🔀 Autoplay", style=discord.ButtonStyle.success)
            async def autoplay_btn(self, interaction, button):
                # Do not toggle autoplay directly from the panel to avoid accidental enables.
                gid = str(interaction.guild_id)
                current = get_autoplay(gid)
                status = "enabled" if current else "disabled"
                await interaction.response.send_message(
                    f"Autoplay is currently **{status}**. Use `/autoplay on` or `/autoplay off` to change this setting.",
                    ephemeral=True
                )

            @discord.ui.button(label="🔉 Vol -", style=discord.ButtonStyle.secondary)
            async def vol_down_btn(self, interaction, button):
                global CURRENT_VOLUME
                CURRENT_VOLUME = max(1, CURRENT_VOLUME - 10)
                await interaction.response.send_message(f"Volume: {CURRENT_VOLUME}", ephemeral=True)

            @discord.ui.button(label="🔊 Vol +", style=discord.ButtonStyle.secondary)
            async def vol_up_btn(self, interaction, button):
                global CURRENT_VOLUME
                CURRENT_VOLUME = min(200, CURRENT_VOLUME + 10)
                await interaction.response.send_message(f"Volume: {CURRENT_VOLUME}", ephemeral=True)

        # Send the embed with controls
        try:
            await channel.send(embed=embed, view=MusicPanel())
        except Exception as e:
            print(f"Error sending embed: {e}")
            await channel.send(f"🎵 Now playing: **{title}**")

    except Exception as e:
        await channel.send(f"⚠️ Could not play **{title}**. Error: `{e}`")
        print(f"Audio playback error: {e}")



# Run the bot
bot.run(TOKEN)
print("This bot is made by siam") 