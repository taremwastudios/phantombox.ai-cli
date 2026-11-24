import asyncio, sys
sys.path.insert(0,"src")
from phantombox.chat import PhantomChat, SettingsModal, ModelPickerModal
async def main():
    app=PhantomChat("(no model selected)",8080)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.push_screen(SettingsModal())
        await pilot.pause()
        print("settings exception:", app._exception)
asyncio.run(main())
