import asyncio
import itertools
import json
import threading
import websockets

# Lokal brygga mellan Cueify och Spotify-appen i offlineläget. Cueify startar en
# websocket-server på 127.0.0.1 och Spicetify-tillägget spicetify/cueify-bridge.js
# ansluter dit från Spotify. Inget lämnar datorn, så det fungerar utan internet.

BRIDGE_PORT = 8974


class BridgeError(Exception):
    pass


class Bridge:

    def __init__(self, port=BRIDGE_PORT):

        self.port = port
        self.client = None
        self.pending = {}
        self.ids = itertools.count(1)
        self.start_error = None
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()

        # Servern körs i en egen tråd, eftersom Streamlit kör om skriptet vid varje klick
        threading.Thread(target=self.run, daemon=True).start()
        self.ready.wait(5)

    def run(self):

        asyncio.set_event_loop(self.loop)

        try:
            self.loop.run_until_complete(self.serve())
        except OSError as error:
            self.start_error = error
            self.ready.set()

    async def serve(self):

        async with websockets.serve(self.handle, "127.0.0.1", self.port):
            self.ready.set()
            await asyncio.Future()

    async def handle(self, socket):

        # Ett nyare tillägg, t.ex. efter omstart av Spotify, ersätter det gamla
        self.client = socket

        try:
            async for message in socket:
                reply = json.loads(message)
                future = self.pending.get(reply.get("id"))
                if future and not future.done():
                    future.set_result(reply)
        except websockets.ConnectionClosed:
            pass
        finally:
            if self.client is socket:
                self.client = None

    @property
    def connected(self):
        return self.client is not None

    def request(self, cmd, timeout=5, **args):

        if self.start_error:
            raise BridgeError(
                f"Cueify kunde inte öppna port {self.port} ({self.start_error}). "
                "Är Cueify redan igång i ett annat fönster?"
            )

        client = self.client

        if client is None:
            raise BridgeError(
                "Spotify är inte anslutet. Starta Spotify-appen med Cueify-tillägget installerat via Spicetify."
            )

        async def exchange():

            request_id = next(self.ids)
            future = self.loop.create_future()
            self.pending[request_id] = future

            try:
                await client.send(json.dumps({"id": request_id, "cmd": cmd, **args}))
                return await asyncio.wait_for(future, timeout)
            finally:
                self.pending.pop(request_id, None)

        try:
            reply = asyncio.run_coroutine_threadsafe(exchange(), self.loop).result(timeout + 1)
        except TimeoutError:
            raise BridgeError("Spotify svarade inte i tid.")
        except websockets.ConnectionClosed:
            raise BridgeError("Anslutningen till Spotify bröts.")

        if "error" in reply:
            raise BridgeError(reply["error"])

        return reply
