import asyncio, sys
sys.path.insert(0,"src")
from phantombox.chat import PhantomChat
async def main():
    app=PhantomChat("(no model selected)",8080)
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/help")
        await pilot.pause()
        print("exceptions:", app._exception)
        cv=app.query_one("#chat-view")
        print("messages:", len(cv.query("ChatMessage")))
        for m in cv.query("ChatMessage"):
            print(m.role, repr(m.content[:120]))
asyncio.run(main())
