import os
import requests
from datetime import datetime, timedelta
import pytz
import icalendar
import recurring_ical_events

# --- EINSTELLUNGEN FÜR EURE GEMEINDE ---
BESCHREIBUNG = "Herzlich willkommen zum Livestream unserer Gemeinde!"
STUNDEN_VORHER_OEFFENTLICH = 24  # 24 Stunden vor Beginn auf "public" schalten
MAX_TAGE_OEFFENTLICH_DANACH = 2  # Nach spätestens 2 Tagen wieder auf "unlisted" setzen

EINBETTEN_ERLAUBEN = False
ZURUECKSPULEN_ERLAUBEN = False
STATISTIK_SICHTBAR = False
STREAM_AUFZEICHNEN = True
LATENZ = "normal"
KATEGORIE_ID = "29"
# ---------------------------------------

client_id = os.environ["CLIENT_ID"]
client_secret = os.environ["CLIENT_SECRET"]
refresh_token = os.environ["REFRESH_TOKEN"]
ical_url = os.environ["ICAL_URL"]

tz = pytz.timezone("Europe/Berlin")
now = datetime.now(tz)

token_url = "https://oauth2.googleapis" + ".com/token"
token_res = requests.post(token_url, data={
    "client_id": client_id,
    "client_secret": client_secret,
    "refresh_token": refresh_token,
    "grant_type": "refresh_token"
}).json()

if "access_token" not in token_res:
    raise Exception(f"Token-Fehler: {token_res}")

access_token = token_res["access_token"]
headers = {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}
yt_base = "https://www.googleapis" + ".com/youtube/v3"

cal_res = requests.get(ical_url)
cal_res.raise_for_status()
calendar = icalendar.Calendar.from_ical(cal_res.content)
events = recurring_ical_events.of(calendar).between(now, now + timedelta(days=14))

def get_start(event):
    dt = event.get("DTSTART").dt
    if not isinstance(dt, datetime):
        dt = datetime.combine(dt, datetime.min.time())
    return dt.astimezone(tz) if dt.tzinfo else tz.localize(dt)

neuer_stream_wird_oeffentlich = False
video_id = None
titel = "Gottesdienst Livestream"

if events:
    next_event = min(events, key=get_start)
    start_time = get_start(next_event)
    datum_str = start_time.strftime("%d.%m.%Y")
    iso_start_time = start_time.isoformat()
    kalendertitel = str(next_event.get("SUMMARY", "Gottesdienst"))
    titel = f"{kalendertitel} ({datum_str})"

    stunden_bis_start = (start_time - now).total_seconds() / 3600
    neuer_stream_wird_oeffentlich = (stunden_bis_start <= STUNDEN_VORHER_OEFFENTLICH)
    ziel_status = "public" if neuer_stream_wird_oeffentlich else "unlisted"

    upcoming_res = requests.get(
        f"{yt_base}/liveBroadcasts?part=snippet,status&broadcastStatus=upcoming&broadcastType=all",
        headers=headers
    ).json()

    aktueller_status = None
    for item in upcoming_res.get("items", []):
        existing_start = item["snippet"].get("scheduledStartTime", "")
        if existing_start.startswith(start_time.strftime("%Y-%m-%dT%H:%M")):
            video_id = item["id"]
            aktueller_status = item["status"].get("privacyStatus")
            break

    if not video_id:
        streams_res = requests.get(f"{yt_base}/liveStreams?part=id,snippet&mine=true", headers=headers).json()
        if not streams_res.get("items"):
            raise Exception("Kein Stream-Schlüssel im YouTube Studio gefunden!")
        stream_id = streams_res["items"][0]["id"]

        broadcast_data = {
            "snippet": {"title": titel, "description": BESCHREIBUNG, "scheduledStartTime": iso_start_time},
            "status": {"privacyStatus": ziel_status, "selfDeclaredMadeForKids": False},
            "contentDetails": {
                "enableAutoStart": True,
                "enableAutoStop": True,
                "latencyPreference": LATENZ,
                "enableDvr": ZURUECKSPULEN_ERLAUBEN,
                "recordFromStart": STREAM_AUFZEICHNEN,
                "enableEmbed": EINBETTEN_ERLAUBEN
            }
        }
        broadcast_res = requests.post(
            f"{yt_base}/liveBroadcasts?part=snippet,status,contentDetails",
            headers=headers,
            json=broadcast_data
        ).json()

        if "id" not in broadcast_res:
            raise Exception(f"Fehler beim Erstellen: {broadcast_res}")
        video_id = broadcast_res["id"]

        requests.post(
            f"{yt_base}/liveBroadcasts/bind?id={video_id}&part=id,contentDetails&streamId={stream_id}",
            headers=headers
        ).raise_for_status()

        if os.path.exists("thumbnail.jpg"):
            with open("thumbnail.jpg", "rb") as img_file:
                thumb_headers = {"Authorization": f"Bearer {access_token}", "Content-Type": "image/jpeg"}
                thumb_url = "https://www.googleapis" + f".com/upload/youtube/v3/thumbnails/set?videoId={video_id}&uploadType=media"
                requests.post(thumb_url, headers=thumb_headers, data=img_file)

        aktueller_status = None

    if aktueller_status != ziel_status:
        video_update_data = {
            "id": video_id,
            "snippet": {
                "title": titel,
                "description": BESCHREIBUNG,
                "categoryId": KATEGORIE_ID,
                "defaultLanguage": "de",
                "defaultAudioLanguage": "de"
            },
            "status": {
                "privacyStatus": ziel_status,
                "embeddable": EINBETTEN_ERLAUBEN,
                "publicStatsViewable": STATISTIK_SICHTBAR,
                "license": "youtube",
                "selfDeclaredMadeForKids": False
            }
        }
        requests.put(f"{yt_base}/videos?part=snippet,status", headers=headers, json=video_update_data).raise_for_status()

completed_res = requests.get(
    f"{yt_base}/liveBroadcasts?part=snippet,status&broadcastStatus=completed&broadcastType=all",
    headers=headers
).json()

for item in completed_res.get("items", []):
    alt_id = item["id"]
    alt_status = item["status"].get("privacyStatus")
    alt_start_str = item["snippet"].get("actualStartTime") or item["snippet"].get("scheduledStartTime")

    if alt_status == "public" and alt_start_str:
        alt_start = datetime.fromisoformat(alt_start_str.replace("Z", "+00:00")).astimezone(tz)
        tage_vergangen = (now - alt_start).total_seconds() / 86400

        if neuer_stream_wird_oeffentlich or tage_vergangen >= MAX_TAGE_OEFFENTLICH_DANACH:
            video_res = requests.get(f"{yt_base}/videos?part=snippet,status&id={alt_id}", headers=headers).json()
            if video_res.get("items"):
                v_item = video_res["items"][0]
                v_item["status"]["privacyStatus"] = "unlisted"
                requests.put(
                    f"{yt_base}/videos?part=snippet,status",
                    headers=headers,
                    json={"id": alt_id, "snippet": v_item["snippet"], "status": v_item["status"]}
                ).raise_for_status()

if video_id and (neuer_stream_wird_oeffentlich or not os.path.exists("index.html")):
    yt_url = "https://youtu" + f".be/{video_id}"
    L, R = chr(60), chr(62)
    html_content = (
        f"{L}!DOCTYPE html{R}\n"
        f"{L}html lang=\"de\"{R}\n"
        f"{L}head{R}\n"
        f"  {L}meta charset=\"UTF-8\"{R}\n"
        f"  {L}title{R}{titel}{L}/title{R}\n"
        f"  {L}meta http-equiv=\"refresh\" content=\"0; url={yt_url}\"{R}\n"
        f"  {L}script{R}window.location.href = \"{yt_url}\";{L}/script{R}\n"
        f"{L}/head{R}\n"
        f"{L}body{R}\n"
        f"  {L}p{R}Du wirst zum Livestream ({titel}) weitergeleitet. "
        f"Falls nichts passiert, {L}a href=\"{yt_url}\"{R}klicke bitte hier{L}/a{R}.{L}/p{R}\n"
        f"{L}/body{R}\n"
        f"{L}/html{R}\n"
    )
    with open("index.html", "w", encoding="utf-8") as f:
        f.write(html_content)
