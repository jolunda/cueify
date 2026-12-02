// Cueify-brygga för Spicetify.
//
// Låter Cueify på samma dator styra Spotify-appen utan internet. Tillägget ansluter till
// Cueify på 127.0.0.1 och tar emot kommandon (hämta spellista, spela från tid, pausa).
// All trafik stannar på datorn, så nedladdade låtar fungerar i Spotifys offlineläge.

(async function cueifyBridge() {

    if (!Spicetify?.Player?.playUri || !Spicetify?.Platform?.PlaylistAPI) {
        setTimeout(cueifyBridge, 500);
        return;
    }

    const CUEIFY_URL = "ws://127.0.0.1:8974";
    const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
    const player = Spicetify.Player;
    const currentUri = () => player.data?.item?.uri ?? player.data?.track?.uri;

    async function waitFor(check, timeout = 3000) {
        const deadline = Date.now() + timeout;
        while (Date.now() < deadline) {
            if (check()) return true;
            await sleep(40);
        }
        return false;
    }

    // Spicetify tolkar värden ≤ 1 som andel av låten, så de första millisekunderna blir början
    const seek = (ms) => player.seek(ms < 2 ? 0 : ms);

    // Låten startas tyst och flyttas till starttiden innan ljudet slås på igen,
    // så att låtens början aldrig hörs
    async function startMuted(uri, positionMs) {

        const wasMuted = player.getMute();
        player.setMute(true);

        try {
            await player.playUri(uri);

            if (!await waitFor(() => currentUri() === uri && player.isPlaying())) {
                throw new Error("Spotify startade inte låten. Är den nedladdad och är Spotify igång?");
            }

            seek(positionMs);
            await waitFor(() => Math.abs(player.getProgress() - positionMs) < 1500, 1500);

        } catch (error) {
            player.setMute(wasMuted);
            throw error;
        }

        return wasMuted;
    }

    const handlers = {

        ping: async () => ({}),

        status: async () => ({
            playing: player.isPlaying(),
            uri: currentUri(),
            progress_ms: player.getProgress()
        }),

        pause: async () => {
            player.pause();
            return {};
        },

        resume: async () => {
            player.play();
            return {};
        },

        play: async ({ uri, position_ms }) => {
            player.setMute(await startMuted(uri, position_ms));
            return {};
        },

        // Lämnar låten pausad på starttiden, så att GO bara behöver återuppta
        prep: async ({ uri, position_ms }) => {
            const wasMuted = await startMuted(uri, position_ms);
            player.pause();
            await waitFor(() => !player.isPlaying(), 1500);
            seek(position_ms);
            await sleep(100);
            player.setMute(wasMuted);
            return {};
        },

        // Läser spellistan direkt ur Spotify-appen, så det fungerar offline och
        // även för spellistor som någon annan äger
        playlist: async ({ uri, limit }) => {

            const api = Spicetify.Platform.PlaylistAPI;
            const contents = await api.getContents(uri, { limit });

            let name = "Spellista";
            try {
                name = (await api.getMetadata(uri))?.name ?? name;
            } catch (error) {
                // Namnet är bara för visning, låtarna räcker
            }

            const tracks = (contents?.items ?? [])
                .filter((item) => item.uri?.startsWith("spotify:track:") && !item.isLocal)
                .slice(0, limit)
                .map((item) => ({
                    uri: item.uri,
                    name: item.name,
                    artist: (item.artists ?? []).map((artist) => artist.name).join(", "),
                    duration_ms: item.duration?.milliseconds ?? item.duration ?? 0
                }));

            return { name, tracks };
        }
    };

    function connect() {

        const socket = new WebSocket(CUEIFY_URL);

        socket.onopen = () => socket.send(JSON.stringify({ hello: "cueify-bridge", version: 1 }));

        socket.onmessage = async (event) => {

            const message = JSON.parse(event.data);
            const handler = handlers[message.cmd];
            let reply;

            try {
                reply = handler
                    ? { ...(await handler(message)), ok: true }
                    : { error: `Okänt kommando: ${message.cmd}` };
            } catch (error) {
                reply = { error: String(error?.message ?? error) };
            }

            socket.send(JSON.stringify({ id: message.id, ...reply }));
        };

        // Cueify kan startas före eller efter Spotify, så anslutningen försöks igen tills den lyckas
        socket.onclose = () => setTimeout(connect, 2000);
        socket.onerror = () => socket.close();
    }

    connect();
})();
