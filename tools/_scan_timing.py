import asyncio, sys, time
sys.path.insert(0, 'src')
from phantombox.server import discover_lan_servers

async def main():
    t = time.time()
    found = await asyncio.to_thread(discover_lan_servers, 2.0)
    print('async lan scan %.2fs, found %d' % (time.time() - t, len(found)))

asyncio.run(main())
