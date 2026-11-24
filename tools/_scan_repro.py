"""Reproduce: /server scan and /server scan --global freeze after the result."""
import asyncio
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, "src")
sys.stdout.reconfigure(encoding="utf-8")

import phantombox.config as C

C.CONFIG_FILE = Path(tempfile.mkdtemp()) / "config.json"
import phantombox.providers as P

P.CATALOG_CACHE_FILE = Path(tempfile.mkdtemp()) / "cat.json"

import phantombox.server as S

# Fake discovery: one LAN server, no cloud, a saved remote, one reachable host.
S.discover_lan_servers = lambda timeout_seconds=2.0: [
    {"server_name": "lan-box", "ip": "192.168.1.20", "port": 8443, "device_type": "laptop"}
]
S.get_cloud_info = lambda: {"is_cloud": False, "cloud": "", "public_ip": ""}
S.list_remote_servers = lambda: {"vps": {"ip": "203.0.113.5", "port": 8443}}


from phantombox.chat import PhantomChat


async def probe_remote_info(self, host, port):
    if host == "203.0.113.5":
        return {"app": "phantombox", "name": "vps-box", "device_type": "server", "signup_mode": "open"}
    return None


PhantomChat._probe_remote_info = probe_remote_info

# Record every connect-flow invocation (the scan flow continues into it).
_calls = []


async def fake_connect(self, hostport, preset_user="", preset_pass=""):
    _calls.append(hostport)


PhantomChat._run_server_connect_flow = fake_connect


async def run(global_scan: bool):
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

        cmd = label
        prompt = app.query_one("#welcome-prompt")
        prompt.text = cmd
        prompt.posted = None
        prompt.post_message(prompt.Submitted(cmd))
        await pilot.pause()
        await asyncio.sleep(3.5)

        print(f"\n=== {label} ===")
        print("  pending confirmation:", app._pending_confirmation is not None)
        print("  result printed:", any("Select a server" in p for p in printed))
        # Second scan in the same session, then look for a frozen UI.
        printed.clear()
        p2 = app.query_one("#dock-prompt") if not app.in_welcome_mode else app.query_one("#welcome-prompt")
        p2.focus()
        p2.post_message(p2.Submitted(cmd))
        await pilot.pause()
        await asyncio.sleep(3.5)
        # Hex 01 (Ctrl-A) is not an index, not a host and is not a slash command:
        # the scan must still be waiting for a real answer after it.
        printed.clear()
        p2.post_message(p2.Submitted("\x01"))
        await pilot.pause()
        await asyncio.sleep(0.5)
        print("  still waiting after junk:", app._prompt_is_pending())
        print("  re-prompted:", any("is not in the list" in p for p in printed))
        await pilot.pause()
        await asyncio.sleep(0.2)
        print("  workers after 2nd scan:", [(w.name, w.state.name) for w in app.workers])
        print("  workers:", [(w.name, w.state.name) for w in app.workers])

        # A second, unrelated command must still run.
        printed.clear()
        prompt = app.query_one("#dock-prompt") if not app.in_welcome_mode else app.query_one("#welcome-prompt")
        prompt.focus()
        prompt.post_message(prompt.Submitted("\x01"))
        await pilot.pause()
        await asyncio.sleep(0.8)
        print("  next command ran:", bool(printed))
        if printed:
            print("   ", printed[-1].replace("\n", " | ")[:100])
        else:
            print("  *** UI FROZE ***")


asyncio.run(run(False))
asyncio.run(run(True))
