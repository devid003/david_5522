"""AI voice assistant: the bot joins a chosen voice channel when someone enters, greets them out
loud, and answers questions typed in that voice channel's chat - spoken with text-to-speech and
also posted as text. It leaves when the channel is empty.

Settings (per server, set on the dashboard "AI voice assistant" page):
  aiv_on:<gid>       "1" to enable
  aiv_channel:<gid>  the voice channel ID
  aiv_voice:<gid>    edge-tts voice name (e.g. en-US-AriaNeural, fil-PH-BlessicaNeural)
  aiv_about:<gid>    what the assistant should know (rules, FAQ, links)
The AI uses the Ticket AI key/model when configured, otherwise a free Groq or Gemini key.
"""
from __future__ import annotations

import asyncio
import logging
import os
import tempfile
import time

import aiohttp
import discord

import db
import apikeys  # dashboard keys (API keys page), Render as fallback
from discord_bot import bot, run

log = logging.getLogger("ai_voice")

VOICES = {
    "en-US-AriaNeural": "English (US), female",
    "en-US-GuyNeural": "English (US), male",
    "en-GB-SoniaNeural": "English (UK), female",
    "fil-PH-BlessicaNeural": "Filipino, female",
    "fil-PH-AngeloNeural": "Filipino, male",
}
DEFAULT_VOICE = "en-US-AriaNeural"
COOLDOWN = 15            # seconds between questions per member
LEAVE_AFTER = 60         # seconds to wait before leaving an empty channel
MAX_SPOKEN = 600         # characters spoken per answer

_last_ask: dict[int, float] = {}
LAST_ERROR = {"msg": ""}   # shown on the dashboard when answers fail
LAST_SPOKE = {"at": 0.0, "text": ""}
VOICE_STATE = {"dave_version": None, "can_encrypt": None, "at": 0.0}
_queues: dict[int, asyncio.Queue] = {}
_workers: dict[int, asyncio.Task] = {}
_leave_tasks: dict[int, asyncio.Task] = {}
_active: set[int] = set()   # servers where the assistant (not music) holds the voice connection
GREETING = ("Hi {name}! I'm the syndicate assistant. Type your question in this voice channel's chat "
            "and I'll answer out loud.")

# Languages members can pick with /ai: label, edge-tts voice, greeting read out loud.
LANGS = {
    "en": ("English", "en-US-AriaNeural", "Hi {name}! I'm the syndicate assistant. Type your question in this voice channel's chat and I'll answer out loud."),
    "tl": ("Tagalog", "fil-PH-BlessicaNeural", "Hi {name}! Ako ang syndicate assistant. I-type mo ang tanong mo sa chat ng voice channel na ito at sasagutin kita nang malakas."),
    "taglish": ("Taglish", "fil-PH-BlessicaNeural", "Hi {name}! Ako ang syndicate assistant. Type mo lang ang question mo sa chat ng voice channel na ito, sasagutin ko out loud."),
    "zh": ("Chinese (Mandarin)", "zh-CN-XiaoxiaoNeural", "{name}，你好！我是 syndicate 助手。请在这个语音频道的聊天里输入你的问题，我会大声回答。"),
    "ja": ("Japanese", "ja-JP-NanamiNeural", "{name}さん、こんにちは！syndicate アシスタントです。このボイスチャンネルのチャットに質問を書いてください。声で答えます。"),
    "ko": ("Korean", "ko-KR-SunHiNeural", "{name}님, 안녕하세요! syndicate 어시스턴트예요. 이 음성 채널 채팅에 질문을 입력하면 소리로 답해 드릴게요."),
    "es": ("Spanish", "es-MX-DaliaNeural", "¡Hola {name}! Soy el asistente de syndicate. Escribe tu pregunta en el chat de este canal de voz y te respondo en voz alta."),
    "id": ("Indonesian", "id-ID-GadisNeural", "Hai {name}! Saya asisten syndicate. Ketik pertanyaanmu di chat channel suara ini, nanti saya jawab dengan suara."),
    "vi": ("Vietnamese", "vi-VN-HoaiMyNeural", "Chào {name}! Mình là trợ lý syndicate. Hãy gõ câu hỏi vào khung chat của kênh thoại này, mình sẽ trả lời bằng giọng nói."),
    "th": ("Thai", "th-TH-PremwadeeNeural", "สวัสดี {name}! ฉันคือผู้ช่วย syndicate พิมพ์คำถามในแชทของห้องเสียงนี้ แล้วฉันจะตอบออกเสียงให้"),
    "hi": ("Hindi", "hi-IN-SwaraNeural", "नमस्ते {name}! मैं syndicate असिस्टेंट हूँ। इस वॉइस चैनल की चैट में अपना सवाल लिखिए, मैं बोलकर जवाब दूँगी।"),
    "ar": ("Arabic", "ar-SA-ZariyahNeural", "مرحباً {name}! أنا مساعد syndicate. اكتب سؤالك في دردشة هذه القناة الصوتية وسأجيبك بصوت عالٍ."),
    "fr": ("French", "fr-FR-DeniseNeural", "Salut {name} ! Je suis l'assistant syndicate. Écris ta question dans le chat de ce salon vocal et je te réponds à voix haute."),
    "pt": ("Portuguese", "pt-BR-FranciscaNeural", "Oi {name}! Eu sou o assistente do syndicate. Escreva sua pergunta no chat deste canal de voz e eu respondo em voz alta."),
}
_lang: dict[int, str] = {}   # server -> language picked with /ai for the current session


def session_lang(gid: int):
    """(label, voice) for this session, or None when no language was picked (follow the dashboard voice)."""
    code = _lang.get(gid)
    if code in LANGS:
        return LANGS[code][0], LANGS[code][1]
    return None


def cfg(gid: int) -> dict:
    ch = db.get_setting(f"aiv_channel:{gid}", "")
    return {"on": db.get_setting(f"aiv_on:{gid}", "0") == "1",
            "channel": int(ch) if ch.isdigit() else 0,
            "voice": db.get_setting(f"aiv_voice:{gid}", DEFAULT_VOICE) or DEFAULT_VOICE,
            "auto": db.get_setting(f"aiv_auto:{gid}", "0") == "1",
            "about": db.get_setting(f"aiv_about:{gid}", "")}


# ------------------------- AI -------------------------
def _system(about: str) -> str:
    return ("You are a helpful voice assistant in the $yndicate Discord community, a group of YouTube and "
            "Facebook creators (YTA/FBA, commentary, clipping, faceless channels, editing). Your answer is "
            "read aloud, so reply in 1 to 4 short, natural spoken sentences. No markdown, no lists, no emoji, "
            "no links. Answer in the language the member used (English, Filipino or Taglish).\n"
            "Answer any normal question directly and practically: growing views, niches, scripts, editing, "
            "thumbnails, titles, uploading, tools, general knowledge, small talk. Give real tips.\n"
            "Only for facts about $yndicate itself (its rules, prices, payouts, approvals, members), use the "
            "notes below and don't invent anything; if the notes don't cover it, say you're not sure and that "
            "an admin can confirm. Mention a support ticket only when someone has an account, payment or "
            "access problem that only staff can fix.\n\n"
            "Notes about $yndicate:\n" + (about.strip() or "(no notes yet)"))


_GROQ_MODELS: dict = {"at": 0.0, "list": []}
_GROQ_PREFER = ("llama-3.3-70b", "gpt-oss-120b", "gpt-oss-20b", "llama-4", "llama", "qwen", "gemma", "mixtral")
_GROQ_SKIP = ("whisper", "tts", "guard", "playai", "orpheus", "prompt-guard", "distil", "compound")


async def _groq_models(key: str) -> list:
    """Chat models this Groq key can use right now, best first (cached for 6 hours)."""
    if _GROQ_MODELS["list"] and time.time() - _GROQ_MODELS["at"] < 6 * 3600:
        return _GROQ_MODELS["list"]
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as s:
            async with s.get("https://api.groq.com/openai/v1/models",
                             headers={"Authorization": f"Bearer {key}"}) as r:
                if r.status != 200:
                    return []
                data = (await r.json()).get("data") or []
    except Exception:
        log.exception("AI voice: could not list Groq models")
        return []
    ids = [d.get("id", "") for d in data if d.get("active", True) is not False]
    ids = [i for i in ids if i and not any(k in i.lower() for k in _GROQ_SKIP)]

    def rank(i: str) -> int:
        low = i.lower()
        return next((n for n, p in enumerate(_GROQ_PREFER) if p in low), len(_GROQ_PREFER))
    ids.sort(key=rank)
    _GROQ_MODELS.update(at=time.time(), list=ids)
    log.info("AI voice: Groq models available: %s", ", ".join(ids[:8]))
    return ids


async def ask_ai(gid: int, question: str, about: str) -> str | None:
    sl = session_lang(gid)
    system = _system(about) + (f"\n\nIMPORTANT: Always answer in {sl[0]}, even if the question is written in "
                               f"another language." if sl else "")
    messages = [{"role": "system", "content": system},
                {"role": "user", "content": (question or "")[:800]}]
    # 1) the Ticket AI key/model, when the owner configured one
    try:
        import autoedit
        import tickets
        key, model = await run(tickets.ai_key, gid), await run(tickets.ai_model, gid)
        if key and model and autoedit.good_key(key):
            status, j, _ = await autoedit.monid_call(key, "POST", "/v1/chat/completions",
                                                     {"model": model, "stream": False, "messages": messages},
                                                     timeout=45)
            if status == 200 and isinstance(j, dict):
                text = ((j.get("choices") or [{}])[0].get("message") or {}).get("content")
                if isinstance(text, str) and text.strip():
                    return text.strip()
    except Exception:
        log.exception("AI voice: ticket AI call failed")
    # 2) Free providers with your own key: Google Gemini (free key at aistudio.google.com) or
    #    Groq (free key at console.groq.com). Pollinations is not used: its free service reads
    #    its own notices and ads into the answer, so the bot spoke them out loud.
    gemini = (apikeys.get("gemini") or "").strip()
    groq = apikeys.env("GROQ_API_KEY")
    attempts = []
    if gemini:
        attempts.append(("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
                         {"model": os.getenv("GEMINI_MODEL", "gemini-2.5-flash"), "messages": messages}, gemini))
    if groq:
        # Use the models this key can actually reach (Groq retires models over time), asking Groq
        # for its current list once; fall back to a few known names if the list can't be read.
        models = [m for m in dict.fromkeys([os.getenv("GROQ_MODEL", "").strip()] + await _groq_models(groq)
                                           + ["llama-3.3-70b-versatile", "openai/gpt-oss-20b",
                                              "llama-3.1-8b-instant"]) if m][:4]
        for m in models:
            attempts.append(("https://api.groq.com/openai/v1/chat/completions",
                             {"model": m, "messages": messages, "max_tokens": 200}, groq))
    if not attempts:
        LAST_ERROR["msg"] = ("No AI key set. Add a free GROQ_API_KEY (console.groq.com) or GEMINI_API_KEY "
                             "(aistudio.google.com) on Render, then redeploy")
        return None
    errors = []
    for url, body, key in attempts:
        try:
            headers = {"Content-Type": "application/json"}
            if key:
                headers["Authorization"] = f"Bearer {key}"
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=45)) as s:
                async with s.post(url, headers=headers, json=body) as r:
                    raw = await r.text()
                    if r.status == 200:
                        try:
                            import json as _json
                            j = _json.loads(raw)
                            text = ((j.get("choices") or [{}])[0].get("message") or {}).get("content")
                        except ValueError:
                            text = raw            # some endpoints answer with plain text
                        if isinstance(text, str) and text.strip():
                            return text.strip()
                    log.warning("AI voice: %s answered HTTP %s: %s", url, r.status, raw[:300])
                    errors.append(f"{url.split('/')[2]} ({body.get('model')}) HTTP {r.status}: {raw[:200]}")
        except Exception as ex:
            log.exception("AI voice: %s failed", url)
            errors.append(f"{url.split('/')[2]}: {type(ex).__name__}")
    if errors:
        LAST_ERROR["msg"] = " | ".join(errors)[:600] + (
            "" if (gemini and groq) else "  Tip: add the other free key too (GROQ_API_KEY or GEMINI_API_KEY) as a backup.")
    return None


# ------------------------- speaking -------------------------
async def _tts_file(text: str, voice: str) -> str:
    import edge_tts
    fd, path = tempfile.mkstemp(suffix=".mp3")
    os.close(fd)
    await edge_tts.Communicate(text[:MAX_SPOKEN], voice).save(path)
    return path


async def _speaker(guild: discord.Guild):
    q = _queues[guild.id]
    while True:
        text, voice = await q.get()
        path = None
        try:
            vc = guild.voice_client
            if vc is None or not vc.is_connected():
                LAST_ERROR["msg"] = "Speaking skipped: the bot wasn't connected to the voice channel (use /ai again)."
                continue
            try:
                path = await _tts_file(text, voice)
            except Exception as ex:
                LAST_ERROR["msg"] = f"Making the speech audio failed (text-to-speech): {type(ex).__name__}: {ex}"[:220]
                log.exception("AI voice: TTS failed")
                continue
            import music
            done = asyncio.Event()
            loop = asyncio.get_running_loop()
            while vc.is_playing():
                await asyncio.sleep(0.3)
            # Discord's voice is end-to-end encrypted (DAVE). Audio sent before the encryption keys are
            # ready is dropped by every listener, so wait for it, and record the state for the dashboard.
            conn = getattr(vc, "_connection", None)
            dave_v = getattr(conn, "dave_protocol_version", 0) if conn else 0
            for _ in range(20):
                if not dave_v or getattr(conn, "can_encrypt", False):
                    break
                await asyncio.sleep(0.5)
            VOICE_STATE.update(dave_version=dave_v, can_encrypt=bool(getattr(conn, "can_encrypt", False)),
                               at=time.time())
            log.info("AI voice: speaking with DAVE v%s, encryption ready=%s", dave_v, VOICE_STATE["can_encrypt"])
            # FFmpegOpusAudio: ffmpeg encodes Opus itself, so the system libopus library (missing on
            # Render's Python environment) isn't needed. PCM audio would need libopus and fail silently.
            src = discord.FFmpegOpusAudio(path, executable=music.FFMPEG)

            def _after(err):
                if err:
                    LAST_ERROR["msg"] = f"Speaking failed: {type(err).__name__}: {err}"[:200]
                loop.call_soon_threadsafe(done.set)

            vc.play(src, after=_after)
            await asyncio.wait_for(done.wait(), timeout=120)
            LAST_SPOKE.update(at=time.time(), text=text[:120])
        except Exception as ex:
            LAST_ERROR["msg"] = f"Speaking failed: {type(ex).__name__}: {ex}"[:200]
            log.exception("AI voice: could not speak in %s", guild.id)
        finally:
            if path:
                try:
                    os.remove(path)
                except OSError:
                    pass


def say(guild: discord.Guild, text: str, voice: str) -> None:
    if guild.id not in _queues:
        _queues[guild.id] = asyncio.Queue(maxsize=10)
    if guild.id not in _workers or _workers[guild.id].done():
        _workers[guild.id] = asyncio.create_task(_speaker(guild))
    try:
        _queues[guild.id].put_nowait((text, voice))
    except asyncio.QueueFull:
        pass


def _humans(channel) -> int:
    return sum(1 for m in getattr(channel, "members", []) if not m.bot)


async def _leave_later(guild: discord.Guild, channel_id: int):
    await asyncio.sleep(LEAVE_AFTER)
    vc = guild.voice_client
    if vc and vc.channel and vc.channel.id == channel_id and _humans(vc.channel) == 0:
        await vc.disconnect(force=True)
        _active.discard(guild.id)
        _lang.pop(guild.id, None)
        log.info("AI voice: left empty channel in %s", guild.id)


# ------------------------- events -------------------------
async def on_voice_state_update(member: discord.Member, before, after):
    if member.bot:
        return
    guild = member.guild
    c = await run(cfg, guild.id)
    if not c["on"]:
        return
    vc = guild.voice_client
    # Leave a minute after the channel the assistant is in becomes empty (joined by /ai or auto).
    if before.channel is not None and vc is not None and vc.is_connected() and vc.channel and \
            vc.channel.id == before.channel.id and guild.id in _active and _humans(before.channel) == 0:
        _leave_tasks[guild.id] = asyncio.create_task(_leave_later(guild, before.channel.id))
    if not c["auto"] or not c["channel"]:
        return          # auto-join is off: members call the assistant with /ai
    entered = after.channel is not None and after.channel.id == c["channel"] and \
        (before.channel is None or before.channel.id != c["channel"])
    if entered:
        t = _leave_tasks.pop(guild.id, None)
        if t:
            t.cancel()
        vc = guild.voice_client
        if vc is not None and vc.is_connected() and vc.channel.id != c["channel"]:
            return  # the bot is busy elsewhere (e.g. playing music); don't steal it
        if vc is None or not vc.is_connected():
            try:
                await after.channel.connect(self_deaf=True)
            except Exception:
                log.exception("AI voice: could not join the voice channel in %s", guild.id)
                return
        _active.add(guild.id)
        say(guild, GREETING.format(name=member.display_name), c["voice"])


async def _react(message, emoji: str) -> None:
    try:
        await message.add_reaction(emoji)
    except discord.HTTPException:
        pass


async def on_message(message: discord.Message):
    if message.author.bot or message.guild is None:
        return
    gid = message.guild.id
    vc = message.guild.voice_client
    here = vc.channel.id if (vc and vc.is_connected() and vc.channel and gid in _active) else 0
    if not here or message.channel.id != here:
        return          # only questions typed in the chat of the voice channel the assistant is in
    c = await run(cfg, gid)
    if not c["on"]:
        return
    if not (message.content or "").strip():
        if not message.attachments and not message.stickers:
            # Discord hides message text from bots without the Message Content Intent.
            LAST_ERROR.update(msg="The bot can't read messages: turn on Message Content Intent in the "
                                  "Discord Developer Portal (Bot → Privileged Gateway Intents)", at=time.time())
            await _react(message, "⚠️")
        return
    now = time.time()
    if now - _last_ask.get(message.author.id, 0) < COOLDOWN:
        await _react(message, "⏳")   # wait a few seconds between questions
        return
    _last_ask[message.author.id] = now
    await _react(message, "👂")       # heard it, thinking (no text reply, voice only)
    answer = await ask_ai(gid, message.content, c["about"])
    if not answer:
        # Stay quiet in the call; the reason is shown on the dashboard's AI voice page.
        log.warning("AI voice: no answer for %s in %s (%s)", message.author, gid, LAST_ERROR.get("msg"))
        await _react(message, "⚠️")
        return
    LAST_ERROR["msg"] = ""
    # Voice only: no text messages in the call chat.
    if here and message.channel.id == here:
        say(message.guild, answer, (session_lang(gid) or (None, c["voice"]))[1])


def _install(name: str, handler) -> None:
    """discord.Client allows one handler per event, so chain onto whatever is there."""
    existing = getattr(bot, name, None)

    async def chained(*args, **kw):
        if existing is not None:
            try:
                await existing(*args, **kw)
            except Exception:
                log.exception("%s (previous handler) failed", name)
        try:
            await handler(*args, **kw)
        except Exception:
            log.exception("%s (AI voice) failed", name)

    chained.__name__ = name
    setattr(bot, name, chained)


# ------------------------- /ai and /aileave -------------------------
from discord import app_commands  # noqa: E402


@bot.tree.command(name="ai", description="Bring the AI assistant into your voice channel")
@app_commands.guild_only()
@app_commands.describe(language="Which language should the assistant speak?")
@app_commands.choices(language=[app_commands.Choice(name=v[0], value=k) for k, v in LANGS.items()])
async def ai_cmd(interaction: discord.Interaction, language: app_commands.Choice[str]):
    guild = interaction.guild
    c = await run(cfg, guild.id)
    if not c["on"]:
        await interaction.response.send_message("The AI voice assistant is turned off on the dashboard.", ephemeral=True)
        return
    vs = getattr(interaction.user, "voice", None)
    if vs is None or vs.channel is None:
        await interaction.response.send_message("Join a voice channel first, then use /ai.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    vc = guild.voice_client
    if vc is not None and vc.is_connected() and guild.id not in _active and vc.channel.id != vs.channel.id:
        await interaction.followup.send("I'm busy playing music in another channel right now.", ephemeral=True)
        return
    try:
        if vc is None or not vc.is_connected():
            await vs.channel.connect(self_deaf=True)
        elif vc.channel.id != vs.channel.id:
            await vc.move_to(vs.channel)
    except Exception:
        log.exception("AI voice: /ai could not join in %s", guild.id)
        await interaction.followup.send("I couldn't join that voice channel. I need Connect and Speak there.",
                                        ephemeral=True)
        return
    _active.add(guild.id)
    t = _leave_tasks.pop(guild.id, None)
    if t:
        t.cancel()
    code = language.value if language.value in LANGS else "en"
    _lang[guild.id] = code
    label, voice, greet = LANGS[code]
    say(guild, greet.format(name=interaction.user.display_name), voice)
    await interaction.followup.send(f"I'm in **{vs.channel.name}** and I'll speak **{label}**. Type your questions in "
                                    "that voice channel's chat and I'll answer out loud. Use /aileave when you're done "
                                    "(or /ai again to change the language).", ephemeral=True)


import collections as _collections
import logging as _logging

DAVE_LOG = _collections.deque(maxlen=25)


class _DaveLogHandler(_logging.Handler):
    KEYS = ("MLS", "DAVE", "transition", "binary", "ecover", "dave", "Traceback", "rror")

    def emit(self, record):
        try:
            msg = record.getMessage()
            if record.exc_info:
                msg += " | " + repr(record.exc_info[1])
            if any(k in msg for k in self.KEYS) or record.levelno >= _logging.WARNING:
                DAVE_LOG.append(time.strftime("%H:%M:%S") + " " + msg[:180])
        except Exception:
            pass


for _name in ("discord.gateway", "discord.voice_state", "discord.voice_client"):
    _lg = _logging.getLogger(_name)
    _lg.setLevel(_logging.DEBUG)
    _lg.addHandler(_DaveLogHandler(_logging.DEBUG))


def _voice_report(vc) -> str:
    conn = getattr(vc, "_connection", None)
    dave_v = getattr(conn, "dave_protocol_version", 0) if conn else 0
    ready = bool(getattr(conn, "can_encrypt", False)) if conn else False
    sess = getattr(conn, "dave_session", None) if conn else None
    stats = ""
    try:
        if sess is not None:
            st = sess.get_encryption_stats()
            stats = (f"\nEncrypted frames: {st.successes} ok, {st.failures} failed, "
                     f"{st.missing_keys} missing keys")
    except Exception as ex:
        stats = f"\nEncryption stats unavailable ({type(ex).__name__})"
    return (f"Connected: {vc.is_connected()} · channel: {getattr(vc.channel, 'name', '?')}\n"
            f"Voice encryption (DAVE): {'version ' + str(dave_v) if dave_v else 'not used'} · "
            f"{'ready' if ready else ('NOT ready' if dave_v else 'n/a')}{stats}")


@bot.tree.command(name="voicecheck", description="Play a test beep and show the bot's voice status (only you see it)")
@app_commands.guild_only()
async def voicecheck_cmd(interaction: discord.Interaction):
    guild = interaction.guild
    vs = getattr(interaction.user, "voice", None)
    if vs is None or vs.channel is None:
        await interaction.response.send_message("Join a voice channel first, then use /voicecheck.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    vc = guild.voice_client
    try:
        if vc is None or not vc.is_connected():
            vc = await vs.channel.connect(self_deaf=True)
            _active.add(guild.id)
        elif vc.channel.id != vs.channel.id:
            await vc.move_to(vs.channel)
    except Exception as ex:
        await interaction.followup.send(f"Couldn't join: {type(ex).__name__}: {ex}", ephemeral=True)
        return
    import music
    for _ in range(20):
        conn = getattr(vc, "_connection", None)
        if not getattr(conn, "dave_protocol_version", 0) or getattr(conn, "can_encrypt", False):
            break
        await asyncio.sleep(0.5)
    before = _voice_report(vc)
    try:
        if vc.is_playing():
            vc.stop()
        done = asyncio.Event()
        loop = asyncio.get_running_loop()
        vc.play(discord.FFmpegOpusAudio("sine=frequency=660:duration=3", executable=music.FFMPEG,
                                        before_options="-f lavfi"),
                after=lambda e: loop.call_soon_threadsafe(done.set))
        await asyncio.wait_for(done.wait(), timeout=15)
        played = "Played a 3-second beep."
    except Exception as ex:
        played = f"Playing the beep failed: {type(ex).__name__}: {ex}"
    await interaction.followup.send(f"**Voice check**\n{played}\n\nBefore:\n{before}\n\nAfter:\n{_voice_report(vc)}"
                                    "\n\nLast AI problem: " + (LAST_ERROR.get("msg") or "none") + "\n\nDid you hear a beep?\n\nVoice log:\n```" + ("\n".join(list(DAVE_LOG)[-15:]) or "(empty)")[-1500:] + "```", ephemeral=True)


@bot.tree.command(name="aileave", description="Send the AI assistant out of the voice channel")
@app_commands.guild_only()
async def aileave_cmd(interaction: discord.Interaction):
    guild = interaction.guild
    vc = guild.voice_client
    if vc is None or not vc.is_connected() or guild.id not in _active:
        await interaction.response.send_message("The AI assistant isn't in a voice channel.", ephemeral=True)
        return
    await vc.disconnect(force=True)
    _active.discard(guild.id)
    _lang.pop(guild.id, None)
    await interaction.response.send_message("The AI assistant left the voice channel.", ephemeral=True)


_install("on_voice_state_update", on_voice_state_update)
_install("on_message", on_message)
