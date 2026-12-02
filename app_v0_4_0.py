import streamlit as st
import spotipy
from spotipy.oauth2 import SpotifyOAuth, SpotifyOauthError
from spotipy.cache_handler import CacheHandler
from pathlib import Path
import base64
import hashlib
import hmac
import html
import json
import re
import requests
import secrets
import sys
import time
from cueify_bridge import Bridge, BridgeError

# Cueify styr en Spotify-enhet via Web API. Själva ljudet spelas i Spotify-appen
# (dator, telefon, högtalare) som är vald som enhet.

# Varje besökare loggar in med sitt eget Spotify-konto via appens Client ID. Inloggningen
# finns bara i besökarens session och sparas aldrig på disk eller i datarepot.
# Spotify släpper bara in konton vars e-post finns under User Management i dashboarden.

# Startas appen med "-- offline" (se Cueify offline.bat) styrs Spotify-appen på samma
# dator via Spicetify-tillägget i stället, utan inloggning och utan internet.
OFFLINE = "offline" in sys.argv[1:]

APP_VERSION = "0.7.0"
MAX_TRACKS = 20
LOCAL_CUES_DIR = Path(__file__).parent / "cues"
SCOPE = " ".join([
    "user-read-playback-state",
    "user-modify-playback-state",
    "playlist-read-private",
    "playlist-read-collaborative"
])

# Hur länge en påbörjad inloggning hos Spotify får ta innan den räknas som ogiltig
LOGIN_STATE_SECONDS = 600

# Mellanslag som kommer tätare än så här räknas som studs och ignoreras
SPACE_DEBOUNCE_SECONDS = 0.6

# En Spotify-app som inte spelat något sedan start tar emot kommandon men ignorerar play
DEVICE_IDLE_HINT = (
    "Spela valfri låt en kort stund direkt i Spotify-appen på enheten "
    "(eller starta om Spotify) och tryck mellanslag igen."
)

st.set_page_config(page_title="Cueify", page_icon="🎵", layout="wide")


# =====================================
# INLOGGNING
# =====================================

class SessionCacheHandler(CacheHandler):

    # Spotipy sparar och förnyar token här, så att den följer besökarens session
    def get_cached_token(self):
        return st.session_state.get("token")

    def save_token_to_cache(self, token_info):
        st.session_state["token"] = token_info


def get_auth():

    if "auth" not in st.session_state:
        st.session_state["auth"] = SpotifyOAuth(
            client_id=st.secrets["SPOTIFY_CLIENT_ID"],
            client_secret=st.secrets["SPOTIFY_CLIENT_SECRET"],
            redirect_uri=st.secrets["SPOTIFY_REDIRECT_URI"],
            scope=SCOPE,
            cache_handler=SessionCacheHandler(),
            open_browser=False
        )

    return st.session_state["auth"]


def sign(text):
    return hmac.new(
        st.secrets["SPOTIFY_CLIENT_SECRET"].encode("utf-8"),
        text.encode("utf-8"),
        hashlib.sha256
    ).hexdigest()[:32]


def make_login_state():

    # Sessionen byts ut när Spotify skickar tillbaka besökaren, så state-värdet
    # kontrolleras med en signatur i stället för att sparas i sessionen
    payload = f"{secrets.token_urlsafe(16)}.{int(time.time())}"
    return f"{payload}.{sign(payload)}"


def valid_login_state(state):

    try:
        nonce, issued, signature = state.split(".")
        issued = int(issued)
    except (AttributeError, ValueError):
        return False

    return (
        hmac.compare_digest(signature, sign(f"{nonce}.{issued}"))
        and time.time() - issued < LOGIN_STATE_SECONDS
    )


def handle_login_callback():

    params = st.query_params

    if "code" not in params and "error" not in params:
        return

    code = params.get("code")
    state = params.get("state")
    error = params.get("error")

    st.query_params.clear()

    if error:
        st.session_state["login_error"] = "Inloggningen avbröts hos Spotify."
    elif not valid_login_state(state):
        st.session_state["login_error"] = "Inloggningen kunde inte verifieras. Försök igen."
    else:
        try:
            get_auth().get_access_token(code, as_dict=False, check_cache=False)
        except SpotifyOauthError as oauth_error:
            st.session_state["login_error"] = f"Spotify godkände inte inloggningen ({oauth_error.error_description or oauth_error})."


def logout():
    for key in ("token", "user", "cues", "cues_sha", "playlist", "show"):
        st.session_state.pop(key, None)


def render_login():

    st.title("Cueify")
    st.write("Spela upp låtar från en Spotify-spellista på exakta starttider, med mellanslag som GO och STOPP.")

    if "login_error" in st.session_state:
        st.error(st.session_state.pop("login_error"))

    url = get_auth().get_authorize_url(state=make_login_state())

    # Streamlit Clouds ram får inte byta sida i hela fönstret, bara öppna nya flikar,
    # så inloggningen öppnas i en ny flik och Spotify skickar tillbaka besökaren dit
    st.link_button("Logga in med Spotify", url, type="primary")

    st.caption(
        "Inloggningen öppnas i en ny flik, fortsätt sedan i den. Du behöver Spotify Premium, "
        "och e-postadressen för ditt Spotify-konto måste vara godkänd för Cueify av den som driver appen."
    )


def login():

    handle_login_callback()

    auth = get_auth()

    if not auth.validate_token(auth.cache_handler.get_cached_token()):
        render_login()
        st.stop()

    client = spotipy.Spotify(auth_manager=auth)

    if "user" not in st.session_state:
        try:
            st.session_state["user"] = client.me()
        except spotipy.SpotifyException as error:
            logout()
            if error.http_status == 403:
                st.session_state["login_error"] = (
                    "Ditt Spotify-konto är inte godkänt för Cueify. Be den som driver appen "
                    "lägga till e-postadressen för ditt Spotify-konto."
                )
            else:
                st.session_state["login_error"] = f"Kunde inte läsa ditt Spotify-konto ({error.msg})."
            st.rerun()

    return client


@st.cache_resource
def get_bridge():
    return Bridge()


if OFFLINE:
    sp = None
    bridge = get_bridge()
    user = {"id": "offline", "display_name": "Offline"}
else:
    sp = login()
    bridge = None
    user = st.session_state["user"]

# Fel från Spotify Web API (online) eller från Spicetify-bryggan (offline)
PLAYER_ERRORS = (spotipy.SpotifyException, BridgeError)


# =====================================
# SPOTIFY
# =====================================

def spotify_error_text(error):

    if isinstance(error, BridgeError):
        return str(error)

    if error.reason == "PREMIUM_REQUIRED":
        return "Ditt Spotify-konto behöver Premium för att Cueify ska kunna styra uppspelningen."

    return f"Spotify svarade med fel: {error.msg}"


def playlist_id_from_link(link):

    link = link.strip()

    # Klarar både webblänk (open.spotify.com/playlist/ID?si=...) och URI (spotify:playlist:ID)
    match = re.search(r"playlist[/:]([A-Za-z0-9]+)", link)

    if match:
        return match.group(1)

    if re.fullmatch(r"[A-Za-z0-9]{22}", link):
        return link

    return None


def load_playlist(playlist_id):

    meta = sp.playlist(playlist_id, fields="name,owner.display_name")

    # Sedan Spotifys ändringar 2026 finns låtarna bara under /items, och för appar i
    # utvecklingsläge bara i spellistor som den inloggade äger eller samarbetar på
    page = sp._get(f"playlists/{playlist_id}/items", limit=MAX_TRACKS, additional_types="track")

    tracks = []

    for entry in page["items"]:

        track = entry.get("item") or entry.get("track")

        # Lokala filer och borttagna låtar går inte att spela via API:t
        if not track or not track.get("uri") or track.get("is_local"):
            continue

        tracks.append({
            "uri": track["uri"],
            "name": track["name"],
            "artist": ", ".join(a["name"] for a in track["artists"]),
            "duration_ms": track["duration_ms"]
        })

    return meta["name"], tracks


def load_playlist_offline(playlist_id):
    reply = bridge.request("playlist", uri=f"spotify:playlist:{playlist_id}", limit=MAX_TRACKS, timeout=15)
    return reply["name"], reply["tracks"]


def get_devices():
    try:
        return sp.devices()["devices"]
    except spotipy.SpotifyException as error:
        st.error(f"Kunde inte hämta Spotify-enheter: {error.msg}")
        return []


def pause(device_id):

    if OFFLINE:
        bridge.request("pause")
        return

    # Spotify svarar "Restriction violated" när spelaren redan står still,
    # t.ex. om låten tagit slut eller pausats direkt i Spotify. Målet är då redan nått.
    try:
        sp.pause_playback(device_id=device_id)
    except spotipy.SpotifyException as error:
        if "restriction violated" not in str(error).lower():
            raise


def wait_until_playing(timeout=2.0):

    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        state = bridge.request("status") if OFFLINE else sp.current_playback()
        if state and (state.get("playing") if OFFLINE else state.get("is_playing")):
            return True
        time.sleep(0.15)

    return False


# =====================================
# TIDER
# =====================================

def time_to_ms(text):

    # Tillåter "1:23", "1:23.5", "83" och "83.5"
    text = str(text).strip().replace(",", ".")

    if not text:
        return 0

    match = re.fullmatch(r"(?:(\d+):)?(\d+(?:\.\d+)?)", text)

    if not match:
        return None

    mins = int(match.group(1) or 0)
    secs = float(match.group(2))

    return int((mins * 60 + secs) * 1000)


def ms_to_time(ms):

    secs = ms / 1000
    mins = int(secs // 60)
    rest = secs - mins * 60

    if abs(rest - round(rest)) < 0.05:
        return f"{mins}:{int(round(rest)):02d}"

    return f"{mins}:{rest:04.1f}"


# =====================================
# SPARADE CUE-TIDER
# =====================================

# Varje Spotify-konto har en egen fil. Med DATA_REPO i secrets sparas den i ett
# GitHub-repo som i Navet (Streamlit Cloud raderar lokala filer vid omstart),
# annars i mappen cues bredvid appen. Filen innehåller bara spellist-ID, låt-URI:er och tider.

def cues_file_name():
    return re.sub(r"[^A-Za-z0-9_-]", "_", user["id"]) + ".json"


def use_data_repo():
    return not OFFLINE and "DATA_REPO" in st.secrets


def data_repo_url(path):
    return f"https://api.github.com/repos/{st.secrets['DATA_REPO']}/contents/cues/{path}"


def data_repo_headers():
    return {
        "Authorization": f"Bearer {st.secrets['DATA_REPO_TOKEN']}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }


def read_cues_from_repo():

    response = requests.get(data_repo_url(cues_file_name()), headers=data_repo_headers(), timeout=15)

    # Filen finns inte förrän användaren sparat första gången
    if response.status_code == 404:
        return {}, None

    response.raise_for_status()
    body = response.json()

    return json.loads(base64.b64decode(body["content"]).decode("utf-8")), body["sha"]


def write_cues_to_repo(cues):

    content = json.dumps(cues, ensure_ascii=False, indent=1, sort_keys=True) + "\n"

    for attempt in range(2):

        body = {
            "message": "Cueify: spara cue-tider",
            "content": base64.b64encode(content.encode("utf-8")).decode("ascii")
        }

        if st.session_state.get("cues_sha"):
            body["sha"] = st.session_state["cues_sha"]

        response = requests.put(data_repo_url(cues_file_name()), headers=data_repo_headers(), json=body, timeout=15)

        # Har filen sparats från en annan flik sedan den lästes, hämtas aktuell version om
        if response.status_code in (409, 422) and attempt == 0:
            st.session_state["cues_sha"] = read_cues_from_repo()[1]
            continue

        response.raise_for_status()
        st.session_state["cues_sha"] = response.json()["content"]["sha"]
        return


def read_cues():

    # Läses en gång per session och hålls sedan i minnet
    if "cues" not in st.session_state:

        if use_data_repo():
            cues, sha = read_cues_from_repo()
            st.session_state["cues_sha"] = sha
        else:
            path = LOCAL_CUES_DIR / cues_file_name()
            cues = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

        st.session_state["cues"] = cues

    return st.session_state["cues"]


def save_cues(playlist_id, starts):

    cues = {**read_cues(), playlist_id: starts}

    if use_data_repo():
        write_cues_to_repo(cues)
    else:
        LOCAL_CUES_DIR.mkdir(exist_ok=True)
        (LOCAL_CUES_DIR / cues_file_name()).write_text(
            json.dumps(cues, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    st.session_state["cues"] = cues


# =====================================
# SHOWLÄGE
# =====================================

def play_cue(show, cue):

    if OFFLINE:
        bridge.request("play", uri=cue["uri"], position_ms=cue["start_ms"], timeout=8)
        return

    # Startas låten som lös URI tömmer Spotify-appen spelaren i stället för att spela,
    # så den startas alltid inifrån spellistan
    sp.start_playback(
        device_id=show["device_id"],
        context_uri=show["playlist_uri"],
        offset={"uri": cue["uri"]},
        position_ms=cue["start_ms"]
    )


def prep_current():

    # Förladdar aktuell låt pausad på starttiden med volym 0, så att GO bara behöver
    # återuppta uppspelningen. Kräver att enheten tillåter volymstyrning.
    show = st.session_state["show"]
    cue = show["cues"][show["index"]]
    device_id = show["device_id"]

    show["prepped"] = None

    if not show["preload"]:
        return

    # Offline startar tillägget låten tyst och lämnar den pausad på starttiden
    if OFFLINE:
        try:
            bridge.request("prep", uri=cue["uri"], position_ms=cue["start_ms"], timeout=8)
            show["prepped"] = cue["uri"]
        except BridgeError as error:
            show["message"] = f"Förladdning misslyckades, låten startas direkt vid GO ({error})"
        return

    # Volymen återställs alltid till nivån från showstarten, så att ett misslyckat
    # försök aldrig lämnar kvar volym 0 till nästa
    try:
        sp.volume(0, device_id=device_id)
        play_cue(show, cue)

        # Pausas den innan enheten hunnit starta svarar Spotify med fel
        if wait_until_playing():
            pause(device_id)
            sp.seek_track(cue["start_ms"], device_id=device_id)
            show["prepped"] = cue["uri"]
        else:
            show["message"] = f"Förladdning misslyckades. {DEVICE_IDLE_HINT}"

    except spotipy.SpotifyException as error:
        show["message"] = f"Förladdning misslyckades, låten startas direkt vid GO ({error.msg})"

    finally:
        try:
            sp.volume(show["volume"], device_id=device_id)
        except spotipy.SpotifyException:
            pass


def on_space():

    show = st.session_state["show"]

    now = time.monotonic()
    if now - show["last_space"] < SPACE_DEBOUNCE_SECONDS:
        return
    show["last_space"] = now

    device_id = show["device_id"]
    show["message"] = ""

    try:

        if show["playing"]:

            pause(device_id)
            show["playing"] = False

            # En låt som klickats fram under uppspelningen går före nästa i listan
            chosen = show.pop("next_index", None)

            if chosen is not None:
                show["index"] = chosen
                prep_current()
            elif show["index"] < len(show["cues"]) - 1:
                show["index"] += 1
                prep_current()
            else:
                show["finished"] = True

        elif not show["finished"]:

            cue = show["cues"][show["index"]]

            if show["prepped"] == cue["uri"]:
                if OFFLINE:
                    bridge.request("resume")
                else:
                    sp.start_playback(device_id=device_id)
            else:
                play_cue(show, cue)

            # Spotify svarar OK även när enheten struntar i kommandot, så kontrollera
            # att den faktiskt spelar innan showen visar SPELAR
            if wait_until_playing():
                show["playing"] = True
            else:
                show["prepped"] = None
                show["message"] = f"Spotify tog emot GO men enheten startade inte. {DEVICE_IDLE_HINT}"

    except PLAYER_ERRORS as error:
        show["message"] = spotify_error_text(error)


def select_cue(i):

    show = st.session_state["show"]
    show["message"] = ""

    # Under uppspelning blir den valda låten nästa, så att den spelande inte avbryts.
    # Annars ställs showen direkt på den valda låten.
    if show["playing"]:
        show["next_index"] = None if i == show["index"] else i
        return

    show["index"] = i
    show["finished"] = False
    show["next_index"] = None
    prep_current()


def enter_show(playlist_id, cues, device_id, preload, volume):

    st.session_state["show"] = {
        "playlist_uri": f"spotify:playlist:{playlist_id}",
        "cues": cues,
        "device_id": device_id,
        "preload": preload,
        "index": 0,
        "playing": False,
        "finished": False,
        "prepped": None,
        "next_index": None,
        "volume": volume or 100,
        "last_space": 0.0,
        "message": ""
    }

    # Väcker enheten så att första GO inte fastnar på "ingen aktiv enhet"
    if not OFFLINE:
        try:
            sp.transfer_playback(device_id, force_play=False)
        except spotipy.SpotifyException:
            pass

    prep_current()


def exit_show():

    show = st.session_state.pop("show")

    if show["playing"]:
        try:
            pause(show["device_id"])
        except PLAYER_ERRORS:
            pass


def render_show():

    show = st.session_state["show"]
    cues = show["cues"]
    cue = cues[show["index"]]

    # Låtlistan till höger får egen rullning och fyller skärmhöjden, så att logiken
    # till vänster alltid syns. Raderna markeras via nyckeln på sin container.
    st.markdown(
        """
        <style>
        [data-testid="stHeader"] { display: none; }
        [data-testid="stMainBlockContainer"] { padding-top: 1.5rem; padding-bottom: 1rem; }
        .cue-card { padding: 2rem; border-radius: 1rem; margin-bottom: 1rem; color: #fff; }
        .cue-ready { background: #1f6f3f; }
        .cue-playing { background: #b3261e; }
        .cue-done { background: #444; }
        .cue-title { font-size: 2.2rem; font-weight: 700; line-height: 1.1; margin-bottom: 0.4rem; }
        .cue-meta { font-size: 1.3rem; opacity: 0.9; }
        .cue-start { font-size: 2rem; font-weight: 700; margin-top: 1rem; }
        .cue-head-row { display: flex; font-size: 0.8rem; letter-spacing: 0.1em; opacity: 0.6;
                        border-bottom: 1px solid rgba(127, 127, 127, 0.35);
                        overflow: hidden; scrollbar-gutter: stable; }
        [data-testid="stMarkdownContainer"]:has(> .cue-head-row) { margin-bottom: 0; }
        .cue-head-row > div { padding: 0.4rem 0.6rem; }
        .cue-head-row > div:not(:last-child) { border-right: 1px solid rgba(127, 127, 127, 0.18); }
        [data-testid="stLayoutWrapper"]:has(> .st-key-cue_list) {
            flex: 0 0 calc(100vh - 7.5rem) !important; height: calc(100vh - 7.5rem) !important;
        }
        .st-key-cue_list button { justify-content: flex-start; text-align: left; width: 100%; }
        .st-key-cue_list button > div { justify-content: flex-start; }
        .st-key-cue_table { border: 1px solid rgba(127, 127, 127, 0.25); border-radius: 0.4rem; gap: 0; overflow: hidden; }
        .st-key-cue_list { gap: 0; }
        [class*="st-key-row_"] { border-bottom: 1px solid rgba(127, 127, 127, 0.18); }
        [class*="st-key-row_"] [data-testid="stHorizontalBlock"] { gap: 0; }
        [class*="st-key-row_"] [data-testid="stColumn"] { padding: 0.3rem 0.6rem; align-self: stretch; justify-content: center; }
        [class*="st-key-row_"] [data-testid="stColumn"]:not(:last-child) { border-right: 1px solid rgba(127, 127, 127, 0.18); }
        [class*="st-key-row_"][class*="_current"] { background: rgba(31, 111, 63, 0.25); }
        [class*="st-key-row_"][class*="_playing"] { background: rgba(179, 38, 30, 0.25); }
        [class*="st-key-row_"][class*="_next"] { background: rgba(127, 127, 127, 0.25); }
        [class*="st-key-row_"][class*="_past"] { opacity: 0.45; }
        </style>
        """,
        unsafe_allow_html=True
    )

    chosen = show.get("next_index")

    if show["finished"]:
        state_class, hint = "cue-done", "Alla cues är spelade – klicka på en låt för att fortsätta"
    elif show["playing"] and chosen is not None:
        state_class = "cue-playing"
        hint = f"Mellanslag = STOPP och ladda {chosen + 1}. {cues[chosen]['name']}"
    elif show["playing"]:
        state_class, hint = "cue-playing", "Mellanslag = STOPP och ladda nästa"
    else:
        state_class, hint = "cue-ready", "Mellanslag = GO"

    logic_col, list_col = st.columns([1, 2], gap="large")

    with logic_col:

        st.markdown(
            f"""
            <div class="cue-card {state_class}">
                <div class="cue-title">{html.escape(cue['name'])}</div>
                <div class="cue-meta">{html.escape(cue['artist'])}</div>
                <div class="cue-start">Starttid: {ms_to_time(cue['start_ms'])}</div>
            </div>
            """,
            unsafe_allow_html=True
        )

        st.button(
            f"␣  {hint}",
            key="space_btn",
            on_click=on_space,
            shortcut="Space",
            type="primary",
            width="stretch",
            disabled=show["finished"]
        )

        if show["message"]:
            st.warning(show["message"])

        if chosen is not None:
            st.info(f"Nästa: {chosen + 1}. {cues[chosen]['name']} – {cues[chosen]['artist']}")

        st.caption(
            "Klicka på en låt i listan för att köra den härnäst. Under uppspelning laddas den vid nästa STOPP."
        )

        st.divider()

        # Upplåsningen kräver två steg så att den inte går att trigga av misstag under show
        with st.expander("🔒 Lås upp"):
            confirm = st.checkbox("Jag vill lämna showläget")
            st.button("Avsluta showläge", on_click=exit_show, disabled=not confirm)

    with list_col:

        with st.container(key="cue_table"):

            # Rubriken ritas som HTML med samma kolumnbredder som raderna (1 : 8 : 1,5),
            # eftersom Streamlits kolumner trycks ihop ovanför den rullande listan
            st.markdown(
                """
                <div class="cue-head-row">
                    <div style="flex: 0 0 9.52%">#</div>
                    <div style="flex: 0 0 76.19%">LÅT – ARTIST</div>
                    <div style="flex: 1 1 auto">START</div>
                </div>
                """,
                unsafe_allow_html=True
            )

            cue_list = st.container(height=600, key="cue_list", border=False)

        with cue_list:

            for i, c in enumerate(cues):

                if i == show["index"]:
                    row_state, marker = ("playing" if show["playing"] else "current"), "▶"
                elif i == chosen:
                    row_state, marker = "next", "⏭"
                elif i < show["index"]:
                    row_state, marker = "past", "✓"
                else:
                    row_state, marker = "todo", ""

                with st.container(key=f"row_{i}_{row_state}"):

                    num_col, track_col, start_col = st.columns([1, 8, 1.5], vertical_alignment="center")

                    num_col.markdown(f"{marker} **{i + 1}**".strip())

                    track_col.button(
                        f"**{c['name']}** – {c['artist']}",
                        key=f"cue_{i}",
                        on_click=select_cue,
                        args=(i,),
                        type="tertiary",
                        width="stretch"
                    )

                    start_col.markdown(ms_to_time(c["start_ms"]))

    # En klickad knapp behåller annars fokus, och då skulle mellanslag även klicka på den
    st.html(
        """
        <script>
        if (!window.cueifyBlur) {
            window.cueifyBlur = true;
            document.addEventListener("click", (event) => {
                const button = event.target.closest("button");
                if (button) setTimeout(() => button.blur(), 0);
            }, true);
        }
        </script>
        """,
        unsafe_allow_javascript=True
    )


# =====================================
# GUI
# =====================================

if "show" in st.session_state:
    render_show()
    st.stop()

title_col, user_col = st.columns([4, 1], vertical_alignment="center")

with title_col:
    st.title(f"Cueify v{APP_VERSION}")

with user_col:
    if OFFLINE:
        st.caption("**Offlineläge** · " + ("🟢 Spotify anslutet" if bridge.connected else "🔴 Spotify inte anslutet"))
        st.button("🔄 Kolla anslutning")
    else:
        st.caption(f"Inloggad som **{user.get('display_name') or user['id']}**")
        st.button("Logga ut", on_click=logout)

if OFFLINE and not bridge.connected:
    st.info(
        "Väntar på Spotify. Starta Spotify-appen på den här datorn – Cueify-tillägget ansluter "
        "av sig självt inom några sekunder. Tryck sedan på 🔄 Kolla anslutning."
    )

link = st.text_input("Länk till Spotify-spellista", placeholder="https://open.spotify.com/playlist/...")

if st.button("Hämta spellista"):

    playlist_id = playlist_id_from_link(link)

    if playlist_id is None:
        st.error("Känner inte igen länken som en Spotify-spellista.")

    else:
        try:
            name, tracks = load_playlist_offline(playlist_id) if OFFLINE else load_playlist(playlist_id)
            st.session_state["playlist"] = {"id": playlist_id, "name": name, "tracks": tracks}
        except BridgeError as error:
            st.error(f"Kunde inte hämta spellistan från Spotify-appen: {error}")
        except spotipy.SpotifyException as error:
            if error.http_status == 403:
                st.error(
                    "Spotify låter bara Cueify läsa spellistor som du själv äger eller samarbetar på. "
                    "Gör en egen kopia: öppna spellistan i Spotify, markera alla låtar (Ctrl+A), "
                    "högerklicka och välj **Lägg till i spellista → Ny spellista**. Använd sedan länken till kopian."
                )
            else:
                st.error(f"Kunde inte hämta spellistan: {error.msg}")

if "playlist" not in st.session_state:
    st.stop()

playlist = st.session_state["playlist"]
tracks = playlist["tracks"]

st.subheader(playlist["name"])

if not tracks:
    st.warning("Spellistan innehåller inga spelbara låtar.")
    st.stop()

st.caption(f"Visar de första {MAX_TRACKS} låtarna. Ange starttid som m:ss, t.ex. 1:23 eller 1:23.5.")

try:
    saved = read_cues().get(playlist["id"], {})
except requests.RequestException as error:
    st.warning(f"Kunde inte läsa sparade cue-tider ({error}). Tiderna sparas inte den här gången.")
    saved = None

edited = st.data_editor(
    [
        {
            "Låt": t["name"],
            "Artist": t["artist"],
            "Längd": ms_to_time(t["duration_ms"]),
            "Start": (saved or {}).get(t["uri"], "0:00")
        }
        for t in tracks
    ],
    column_config={
        "Låt": st.column_config.TextColumn(disabled=True),
        "Artist": st.column_config.TextColumn(disabled=True),
        "Längd": st.column_config.TextColumn(disabled=True, width="small"),
        "Start": st.column_config.TextColumn(width="small")
    },
    hide_index=False,
    width="stretch",
    key=f"editor_{playlist['id']}"
)

cues = []
errors = []

for track, row in zip(tracks, edited):

    start_ms = time_to_ms(row["Start"])

    if start_ms is None:
        errors.append(f"{track['name']}: \"{row['Start']}\" är ingen giltig tid")
    elif start_ms >= track["duration_ms"]:
        errors.append(f"{track['name']}: starttiden är efter låtens slut")
    else:
        cues.append({**track, "start_ms": start_ms})

for error in errors:
    st.error(error)

starts = {t["uri"]: row["Start"] for t, row in zip(tracks, edited)}

# Kunde de sparade tiderna inte läsas skrivs inget, så att de inte ersätts med nollor
if saved is not None and starts != saved:
    try:
        save_cues(playlist["id"], starts)
    except requests.RequestException as error:
        st.warning(f"Kunde inte spara cue-tiderna ({error}).")

st.divider()

# Offline spelar alltid Spotify-appen på den här datorn, så inget enhetsval behövs
if OFFLINE:

    preload = st.checkbox(
        "Förladda nästa låt pausad i bakgrunden",
        value=True,
        help="Startar låten tyst, pausar på starttiden och slår på ljudet igen, så att GO startar direkt."
    )

    if st.button("🔒 Starta showläge", type="primary", disabled=bool(errors) or not bridge.connected):
        enter_show(playlist["id"], cues, None, preload, None)
        st.rerun()

    st.stop()

devices = get_devices()

if st.button("🔄 Uppdatera enheter"):
    st.rerun()

if not devices:
    st.info("Ingen Spotify-enhet hittades. Öppna Spotify på den dator eller högtalare som ska spela.")
    st.stop()

device_names = [f"{d['name']} ({d['type']})" for d in devices]

active_index = next((i for i, d in enumerate(devices) if d["is_active"]), 0)

device_choice = st.radio("Spotify-enhet", device_names, index=active_index)
device = devices[device_names.index(device_choice)]

preload = st.checkbox(
    "Förladda nästa låt pausad i bakgrunden",
    help=(
        "Laddar låten på starttiden med volym 0 och pausar, så att GO startar snabbare. "
        "Fungerar bara på enheter som tillåter volymstyrning (t.ex. Spotify på datorn)."
    ),
    disabled=not device.get("supports_volume", True)
)

if st.button("🔒 Starta showläge", type="primary", disabled=bool(errors)):
    enter_show(playlist["id"], cues, device["id"], preload, device.get("volume_percent"))
    st.rerun()
