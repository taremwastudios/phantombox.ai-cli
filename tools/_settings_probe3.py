import asyncio, sys
sys.path.insert(0,"src")
from phantombox.chat import PhantomChat, SettingsModal
async def main():
    app=PhantomChat("(no model selected)",8080)
    async with app.run_test(size=(100,40)) as pilot:
        await pilot.pause(); app.push_screen(SettingsModal()); await pilot.pause()
        ol=app.screen.query_one("#settings-options")
        for i in range(ol.option_count):
            v=ol._get_visual(ol.get_option_at_index(i))
            print(i, "h=",v.get_height(ol.styles,80), repr(v.plain[:60]))
        print("styles color", ol.styles.color, "bg", ol.styles.background)
        print("option style", ol.styles.get_component_styles("option-list--option") if hasattr(ol.styles,'get_component_styles') else 'n/a')
asyncio.run(main())
