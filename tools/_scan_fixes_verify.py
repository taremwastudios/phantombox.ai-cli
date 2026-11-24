"""Verify the /server scan freeze fixes end to end (headless Textual app)."""
import asyncio
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, "src")
sys.stdout.reconfigure(encoding="utf-8")

import phantombox.config as C

C.CONFIG_FILE = Path(tempfile.mkdtemp()) / "config.json"
import phantombox.providers as P

P.CATALOG_CACHE_FILE = Path(tempfile.mkdtemp()) / "cat.json"

import phantombox.server as S

S.discover_lan_servers = lambda timeout_seconds=2.0: [
    {"server_name": "lan-box", "ip": "192.168.1.20", "port": 8443, "device_type": "laptop"}
]
S.get_cloud_info = lambda: {"is_cloud": False, "cloud": "", "public_ip": ""}
S.list_remote_servers = lambda: {"vps": {"ip": "203.0.113.5", "port": 8443}}

from phantombox.chat import PhantomChat

connected = []


async def probe_remote_info(self, host, port):
    if host == "203.0.113.5":
        return {"app": "phantombox", "name": "vps-box", "device_type": "server", "signup_mode": "open"}
    return None


async def fake_connect(self, hostport, preset_user="", preset_pass=""):
    connected.append(hostport)


PhantomChat._probe_remote_info = probe_remote_info
PhantomChat._run_server_connect_flow = fake_connect


def prompt(app):
    return app.query_one("#dock-prompt") if not app.in_welcome_mode else app.query_one("#welcome-prompt")


async def submit(app, pilot, text):
    p = prompt(app)
    p.focus()
    p.post_message(p.Submitted(text))
    await pilot.pause()
    await asyncio.sleep(3.2)


async def check(global_scan):
    label = "/server scan --global" if global_scan else "/server scan"
    app = PhantomChat("phantombox/router", 8080)
    async with app.run_test(size=(120, 60)) as pilot:
        await pilot.pause()
        printed = []
        orig = app._add_system_message

        async def spy(t):
            printed.append(t)
            await orig(t)

        app._add_system_message = spy

        print(f"\n=== {label} ===")
        await submit(app, pilot, label)
        print("  result shown:", any("Select a server" in m for m in printed))
        print("  prompt waiting:", app._prompt_is_pending())

        # 1) A bad answer re-prompts instead of silently cancelling.
        printed.clear()
        await submit(app, pilot, "zzz")
        print("  1. re-prompts on bad input:", any("is not in the list" in m for m in printed))
        print("     still waiting:", app._prompt_is_pending())

        # 2) A slash command typed at the prompt is not eaten by the prompt.
        printed.clear()
        await submit(app, pilot, "/server")
        print("  2. slash command ran at prompt:", any("PhantomBox AI Server" in m for m in printed))
        print("     scan still waiting:", app._prompt_is_pending())

        # 3) A valid index answers the *original* scan prompt.
        before = len(connected)
        await submit(app, pilot, "G1" if global_scan else "1")
        print("  3. connect flow started:", len(connected) > before, connected[-1:] if len(connected) > before else "")
        print("     prompt released:", not app._prompt_is_pending())

        # 4) Re-running the scan in the same session still works.
        printed.clear()
        await submit(app, pilot, label)
        print("  4. second scan works:", any("Select a server" in m for m in printed))

        # 5) Enter (empty) cancels cleanly, no lingering pending prompt.
        printed.clear()
        p = prompt(app)
        p.focus()
        p.post_message(p.Submitted(""))  # an empty box posts nothing
        await pilot.pause()
        app.action_stop_generation()
        await asyncio.sleep(0.4)
        print("  5. Esc cancels the prompt:", not app._prompt_is_pending())


asyncio.run(check(False))
asyncio.run(check(True))
