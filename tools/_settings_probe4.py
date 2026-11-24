import asyncio, sys
sys.path.insert(0,"src")
from phantombox.chat import PhantomChat, SettingsModal
async def main():
    app=PhantomChat("(no model selected)",8080)
    async with app.run_test(size=(100,40)) as pilot:
        await pilot.pause(); app.push_screen(SettingsModal()); await pilot.pause()
        ol=app.screen.query_one("#settings-options")
        print("virtual", ol.virtual_size, "size", ol.size)
        for y in range(min(12, ol.size.height)):
            line=ol.render_line(y)
            print(y, repr(str(line.text)[:100]))
asyncio.run(main())
