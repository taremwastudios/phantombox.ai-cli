import asyncio, sys
sys.path.insert(0,"src")
from phantombox.chat import PhantomChat, SettingsModal, ModelPickerModal
async def main():
    app=PhantomChat("(no model selected)",8080)
    async with app.run_test(size=(100,40)) as pilot:
        await pilot.pause()
        app.push_screen(SettingsModal())
        await pilot.pause()
        svg=app.export_screenshot()
        open("tools/_settings.svg","w",encoding="utf-8").write(svg)
        ol=app.screen.query_one("#settings-options")
        print("count", ol.option_count, "size", ol.size, "region", ol.region)
        for i in range(min(3,ol.option_count)):
            print(repr(ol.get_option_at_index(i).prompt))
asyncio.run(main())
