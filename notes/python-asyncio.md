# Python asyncio

- `asyncio.run()` starts the event loop.
- Use `asyncio.gather()` to run coroutines concurrently.
- Never block the loop with `time.sleep()`; use `await asyncio.sleep()`.
