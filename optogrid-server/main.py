import asyncio
from server import Server


async def main():
    server = Server()
    try:
        await server.run()
    except KeyboardInterrupt:
        print("\nShutting down...")
    finally:
        await server.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
