import discord
from discord.ext import commands
import asyncio
import threading
import re
import os
import concurrent.futures
from flask import Flask, render_template_string, request, jsonify

# --- HTML unchanged, paste your HTML_TEMPLATE here ---

app = Flask(__name__)

# Bot state lives on a single controller so Flask never touches the loop directly
class BotController:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run_loop, daemon=True)
        self.thread.start()
        self.client = None
        self.vc = None
        self.lock = threading.Lock()

    def _run_loop(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def submit(self, coro, timeout=25):
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)
        return fut.result(timeout=timeout)

    async def stop_existing(self):
        if self.vc is not None:
            try:
                await self.vc.disconnect(force=True)
            except Exception:
                pass
            self.vc = None
        if self.client is not None:
            try:
                await self.client.close()
            except Exception:
                pass
            self.client = None
            await asyncio.sleep(0.5)

    async def connect_and_join(self, token, invite_url):
        await self.stop_existing()

        intents = discord.Intents.default()
        intents.message_content = True
        intents.guilds = True
        intents.voice_states = True
        intents.guild_messages = False

        client = commands.Bot(command_prefix=".", intents=intents, self_bot=True)
        self.client = client

        try:
            # self_bot=True → do NOT pass bot=True
            await client.login(token)
        except discord.LoginFailure:
            raise RuntimeError("Invalid token (LoginFailure / 401 Unauthorized)")
        except Exception as e:
            raise RuntimeError(f"Login failed: {e}")

        # Give the gateway a moment to be ready
        if not client.is_ready():
            await asyncio.wait_for(client.wait_for("ready"), timeout=15)

        try:
            invite = await client.fetch_invite(invite_url, with_counts=True)
        except Exception as e:
            raise RuntimeError(f"Could not fetch invite: {e}")

        # Join the guild if we're not a member yet
        guild = invite.guild
        if guild is None or client.get_guild(guild.id) is None:
            try:
                await client.accept_invite(invite_url)
            except discord.HTTPException as e:
                raise RuntimeError(f"Could not accept invite: {e}")
            await asyncio.sleep(1.5)

        channel = invite.channel
        if channel is None:
            raise RuntimeError("Invite does not resolve to a channel")

        if not isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
            raise RuntimeError("Invite does not point to a voice channel")

        try:
            vc = await channel.connect(timeout=20, reconnect=True)
        except RuntimeError as e:
            # PyNaCl missing
            raise RuntimeError(f"Voice connect failed: {e}")
        except Exception as e:
            raise RuntimeError(f"Voice connect failed: {e}")

        self.vc = vc
        try:
            await client.change_presence(activity=discord.Game(name="Online via Web"))
        except Exception:
            pass
        return f"Connected as {client.user.name} to {channel.name}"

    async def shutdown(self):
        await self.stop_existing()
        self.loop.call_soon_threadsafe(self.loop.stop)


controller = BotController()


@app.route("/")
def index():
    return render_template_string(HTML_TEMPLATE)


@app.route("/connect", methods=["POST"])
def connect_endpoint():
    data = request.get_json(silent=True) or {}
    token = (data.get("token") or "").strip()
    link = (data.get("link") or "").strip()

    if not token:
        return jsonify({"status": "error", "message": "No token provided"})
    if not link:
        return jsonify({"status": "error", "message": "No invite link provided"})

    # Accept discord.gg/, discord.com/invite/, discordapp.com/invite/
    m = re.search(r"discord(?:app)?\.(?:gg|com)/invite/([A-Za-z0-9-]+)", link)
    if not m:
        return jsonify({"status": "error", "message": "Invalid invite link format"})
    invite_url = f"https://discord.gg/{m.group(1)}"

    try:
        message = controller.submit(controller.connect_and_join(token, invite_url), timeout=40)
        return jsonify({"status": "success", "message": message})
    except concurrent.futures.TimeoutError:
        return jsonify({"status": "error", "message": "Timed out connecting to Discord"})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)})


@app.route("/disconnect", methods=["POST"])
def disconnect_endpoint():
    try:
        controller.submit(controller.stop_existing(), timeout=20)
        return jsonify({"status": "success", "message": "Disconnected"})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 10000)), threaded=True)