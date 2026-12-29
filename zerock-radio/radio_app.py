#!/usr/bin/env python3
"""
ZeRock Radio — Web interface & show scheduler
Runs on port 5000. Communicates with Liquidsoap via telnet on port 1234.
"""

import os, glob, json, random, re, socket, threading, time, shutil, hashlib, secrets, calendar as _calendar, subprocess, tempfile
import concurrent.futures
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import requests as _requests
from datetime import datetime, timedelta, date as _date
from flask import Flask, render_template, request, jsonify, redirect, url_for, send_file, Response

_lq_lock = threading.Lock()

# ─── Config ───────────────────────────────────────────────────────────────────
RADIO_DIR    = "/home/roy/zerock-radio"
LOCAL_TEMP   = f"{RADIO_DIR}/shows"          # fast local landing pad for uploads
NAS_TEMP     = "/mnt/nas/Music/ZeRock_Temp"  # final destination on NAS
SCHEDULE_FILE = f"{RADIO_DIR}/schedule.json"
BOARD_CANCELLATIONS_FILE = f"{RADIO_DIR}/board_cancellations.json"

# Master kill switch for the entire Mitsad (chart/poll/Palash) pipeline —
# touch/remove this file to pause/resume, no code change or deploy needed.
# Checked by: _weekly_poll_renew_loop, api_polls_weekly_renew,
# api_matzad_chart_create_from_poll, api_poll_set_next_palash,
# palash_form_page, api_palash_form_submit, and send_vote_wa.sh (cron).
MITSAD_HOLD_FILE = f"{RADIO_DIR}/.mitsad_on_hold"

def _mitsad_on_hold():
    return os.path.exists(MITSAD_HOLD_FILE)

# Shows that only appear on the weekly board when an episode is queued (uploaded).
# All other shows with a fixed day appear every week automatically.
QUEUE_ONLY_BOARD_SHOWS = {'al_harocker', 'erev_albumim'}
NOW_PLAYING_FILE = f"{RADIO_DIR}/now_playing.txt"
HISTORY_FILE  = f"{RADIO_DIR}/play_history.json"
JINGLES_DIR  = "/mnt/nas/Music/Music Reorganized/jingles"
QUIET_JINGLE = f"{JINGLES_DIR}/quiet.wav"   # played at zikaron mode start/end
LQ_HOST      = "127.0.0.1"
LQ_PORT      = 1234

PLAYLIST_DIR     = f"{RADIO_DIR}/playlists"
ENGLISH_PLAYLIST = f"{PLAYLIST_DIR}/english.m3u"   # canonical full list (for the audit + as the
HEBREW_PLAYLIST  = f"{PLAYLIST_DIR}/hebrew.m3u"    # source the per-slot files below are derived from)
JINGLES_PLAYLIST = f"{PLAYLIST_DIR}/jingles.m3u"
ZIKARON_PLAYLIST = f"{PLAYLIST_DIR}/zikaron.m3u"
# Per-rotation-slot derived files — each is the canonical list above reordered
# with artist-spacing (see _artist_spaced_order), independently reshuffled so
# the 3 parallel english slots (and 2 hebrew slots) diverge from each other.
# Liquidsoap plays these in file order (mode="normal"), trusting the spacing;
# see _reshuffle_split_playlists, run after every rebuild and hourly after.
ENGLISH_PLAYLIST_SLOTS = [f"{PLAYLIST_DIR}/english_1.m3u", f"{PLAYLIST_DIR}/english_2.m3u", f"{PLAYLIST_DIR}/english_3.m3u"]
HEBREW_PLAYLIST_SLOTS  = [f"{PLAYLIST_DIR}/hebrew_1.m3u",  f"{PLAYLIST_DIR}/hebrew_2.m3u"]
ENGLISH_MUSIC_DIR = "/mnt/nas/Music/Music Reorganized/New_English"
HEBREW_MUSIC_DIR  = "/mnt/nas/Music/Music Reorganized/New_Israeli"
ZIKARON_DIR      = "/mnt/nas/Music/Zikaron"
EXCLUDED_FILE    = f"{RADIO_DIR}/excluded_tracks.json"
ZIKARON_FILE     = f"{RADIO_DIR}/zikaron_schedule.json"
STREAM_STATES_FILE = f"{RADIO_DIR}/stream_states.json"
MITZAD_DIR       = "/mnt/nas/Music/mitsad"

# פל"ש insertion points: after מקום N → use פל"ש index (0-based)
MATZAD_PALASH_AFTER = {17: 0, 14: 1, 11: 2, 7: 3, 4: 4}
MATZAD_OPENING_JINGLE = "מצעד שבועי ג_ינגל.mp3"   # opening jingle + replayed before מקום 10

# Badge jingles played after MAKAOM N and before the song
MATZAD_BADGE_FILES = {
    'aliya':     'העלייה הגבוהה.mp3',
    'yerida':    'הירידה הגדולה.mp3',
    'knisa':     'הכניסה הגבוהה.mp3',
    'knisa_new': 'כניסה חדשה.mp3',
    'vatik':     'השיר הותיק.mp3',
}

UPLOADER_URL      = "http://192.168.1.114:3001/api/upload"
UPLOADER_BASE_URL = "http://192.168.1.114:3001"

# ─── WordPress direct API (for WP post creation/verification without re-upload) ─
WP_URL      = os.environ.get('WP_URL',      'https://zerockradio.com')
WP_USERNAME = os.environ.get('WP_USERNAME', '')
WP_APP_PASS = os.environ.get('WP_APP_PASSWORD', '')

# Mirrored from server.js — slug prefix and featured image media ID per show name
_WP_SHOW_SLUGS = {
    'Beat-oN מקומי':      'beat-on',
    'Black Parade':        'black-parade',
    'On Air':              'on-air',
    'On the Mend':         'mend',
    'Oy Vavoy':            'oy-vavoy',
    'RockTrip':            'rocktrip',
    'Shabi on the Rocks':  'sotr',
    'Stage Dive':          'stage-dive',
    'The Breakdown':       'breakdown',
    'Time Warp':           'time-warp',
    'אני לא בפסקול':      'pascal',
    'האחות':               'nurse',
    'השאלטר':              'hash',
    'זה רוק פורטה':        'forte',
    'נגד כיוון הזיפים':   'zifim',
    'עוד יום':             'od-yom',
    'Rusty Wounds - פצעים חלודים': 'rusty-wounds',
    'סינגלס':              'singles',
    'סן פטרוק':            'patrock',
    'על הרוקר':            'al-harocker',
    'פטרוק לילה':          'patrock',
}
# Hosts that share a show name but need their own WP episode slug: (show name, broadcaster) -> (prefix, strftime format)
_WP_SLUG_BY_HOST = {
    ('זה רוק פורטה', 'ערן הר-פז'): ('forte-eran', '%d%m%Y'),     # forte-eran-DDMMYYYY
}
def _wp_episode_slug(show_name, broadcaster, dt):
    """Canonical WP slug for an episode, or None when the show has no slug rule."""
    ov = _WP_SLUG_BY_HOST.get((show_name, (broadcaster or '').strip()))
    if ov:
        return f"{ov[0]}-{dt.strftime(ov[1])}"
    pfx = _WP_SHOW_SLUGS.get(show_name)
    return f"{pfx}-{dt.strftime('%d%m%y')}" if pfx else None

_WP_FEATURED_IMAGES = {
    'Beat-oN מקומי':          14326,
    'Black Parade':            375,
    'ON AIR':                  10872,
    'On Air':                  10872,
    'On the Mend':             14312,
    'Oy Vavoy':                8064,
    'RockTrip':                14447,
    'Shabi On The Rocks':      563,
    'Shabi on the Rocks':      563,
    'Stage Dive':              12842,
    'The Breakdown':           8062,
    'Time Warp':               12266,
    'אני לא בפסקול':          461,
    'האחות':                   12987,
    'השאלטר':                  10875,
    'זה רוק פורטה':            15645,   # WhatsApp Image 2026-10-14 (all Forte hosts)
    'מצעד הרוק של ישראל':     389,
    'נגד כיוון הזיפים':       450,
    'עוד יום':                 15575,
    'רכבת לילה':               15675,   # rakevet-laila.jpg (2026-10-25)
    'Rusty Wounds - פצעים חלודים': 15606,
    'סינגלס':                  374,
    'סן פטרוק':                389,
    'על הרוקר':                769,
    'פטרוק לילה':              388,
}
# Show name → homepage artwork URL (resolved from _WP_FEATURED_IMAGES media IDs).
# Used by the "Now Broadcasting" homepage widget: the baked .hp-live-now <img> is a
# static 2021 image (neged43.png), and the live JS patch only rewrites the TEXT — so
# the picture never changed. The injected script now also swaps the image from this map.
_WP_SHOW_ART_URLS = {
    'Beat-oN מקומי':      'https://zerockradio.com/wp-content/uploads/2025/11/WhatsApp-Image-2025-11-26-at-17.45.41_ce0ca9bf.jpg',
    'Black Parade':       'https://zerockradio.com/wp-content/uploads/2021/01/d8ad-9104-497f-beab-6a17d86c5b5e.png',
    'ON AIR':             'https://zerockradio.com/wp-content/uploads/2023/12/סופי.png',
    'On Air':             'https://zerockradio.com/wp-content/uploads/2023/12/סופי.png',
    'On the Mend':        'https://zerockradio.com/wp-content/uploads/2025/11/587946253_18533853658002294_8507185344894509609_n.jpg',
    'Oy Vavoy':           'https://zerockradio.com/wp-content/uploads/2022/12/Untitled-3-03.png',
    'RockTrip':           'https://zerockradio.com/wp-content/uploads/2026/01/Rocktrip-logo-with-bg.png',
    'Shabi On The Rocks': 'https://zerockradio.com/wp-content/uploads/2021/01/shabi3.png',
    'Shabi on the Rocks': 'https://zerockradio.com/wp-content/uploads/2021/01/shabi3.png',
    'Stage Dive':         'https://zerockradio.com/wp-content/uploads/2024/12/1-1-FINAL.png',
    'The Breakdown':      'https://zerockradio.com/wp-content/uploads/2022/12/Untitled-3-01.png',
    'Time Warp':          'https://zerockradio.com/wp-content/uploads/2024/08/WhatsApp-Image-2024-08-03-at-19.39.50_6d61c758.jpg',
    'אני לא בפסקול':      'https://zerockradio.com/wp-content/uploads/2021/01/ani-lo.png',
    'האחות':              'https://zerockradio.com/wp-content/uploads/2024/12/האחות.jpg',
    'השאלטר':             'https://zerockradio.com/wp-content/uploads/2023/12/סופי-scaled.jpg',
    'זה רוק פורטה':       'https://zerockradio.com/wp-content/uploads/2026/10/WhatsApp-Image-2026-10-14-at-22.02.23.jpeg',
    'מצעד הרוק של ישראל': 'https://zerockradio.com/wp-content/uploads/2021/01/San-Patrock-clean.png',
    'נגד כיוון הזיפים':   'https://zerockradio.com/wp-content/uploads/2021/01/neged43.png',
    'סינגלס':             'https://zerockradio.com/wp-content/uploads/2021/01/8718-2c2d-43c5-a2a0-184992764b9f.png',
    'סן פטרוק':           'https://zerockradio.com/wp-content/uploads/2021/01/San-Patrock-clean.png',
    'עוד יום':            'https://zerockradio.com/wp-content/uploads/2026/09/WhatsApp-Image-2026-09-29-at-00.18.25-1.jpeg',
    'רכבת לילה':          'https://zerockradio.com/wp-content/uploads/2026/10/rakevet-laila.jpg',
    'Rusty Wounds - פצעים חלודים': 'https://zerockradio.com/wp-content/uploads/2026/10/WhatsApp-Image-2026-10-05-at-23.15.06.jpeg',
    'על הרוקר':           'https://zerockradio.com/wp-content/uploads/2021/02/Al-Ha-rocker4.gif',
    'פטרוק לילה':         'https://zerockradio.com/wp-content/uploads/2021/01/Night-Patrock-v2.png',
}
_WP_SHOW_ART_DEFAULT = 'https://zerockradio.com/wp-content/uploads/2020/11/logo.png'
# WP shows taxonomy term IDs (from /wp-json/wp/v2/shows)
_WP_SHOW_IDS = {
    'Beat-oN מקומי':          317,
    'Black Parade':            49,
    'ON AIR':                  305,
    'On Air':                  305,
    'On the Mend':             316,
    'Oy Vavoy':                71,
    'RockTrip':                318,
    'Shabi On The Rocks':      53,
    'Shabi on the Rocks':      53,
    'Stage Dive':              313,
    'The Breakdown':           253,
    'Time Warp':               308,
    'אני לא בפסקול':          43,
    'האחות':                   314,
    'השאלטר':                  306,
    'זה רוק פורטה':            45,
    'מצעד הרוק של ישראל':     58,
    'נגד כיוון הזיפים':       42,
    'עוד יום':                 41,
    'רכבת לילה':               161,   # added 2026-11-16: 2026 episodes were posted without a Show term
    'Rusty Wounds - פצעים חלודים': 327,
    'סינגלס':                  48,
    'סן פטרוק':                44,
    'ערב של אלבומים':          60,
    'על הרוקר':                38,
    'פטרוק לילה':              50,
}

# WP 'broadcasters' taxonomy term IDs (from /wp-json/wp/v2/broadcasters).
# Broadcasters without a WP term (e.g. the פטרוק לילה / סן פטרוק hosts) are
# simply absent — lookups fall back to '' and the taxonomy is left unset.
_WP_BROADCASTER_IDS = {
    'יובל יוספסון':            37,
    'ירון חכם':                39,
    'ערן הר-פז':               63,
    'ליאת בלו':                65,
    'רועי ויינברג':            67,
    'ירון הורינג':             72,
    'יותם "דפיילר" אבני':     75,
    'אלעד אביגן':              76,
    'גלית קורני':              77,
    'דוד שאבי':                78,
    'טל סיון ובר קציר':        79,
    'אחיעד לוק':               83,
    'שיר אסולין':              84,
    'יובל ביטון':              85,
    'מתן בכור':                87,
    'עופר פרוינד':             168,
    "ג'קי שרגא":               187,
    'עדן גולן':                255,
    'סיון פישמן':              262,
    'טל אופיר':                263,
    'רועי קופרמן':             304,
    'נופר נירן':               310,
    'דורית אורן':              312,
    'אפרת קוטגרו':             315,
}

# Podbean API credentials (for fetching CDN media_url when WP post needs to be created)
PODBEAN_CLIENT_ID     = os.environ.get('PODBEAN_CLIENT_ID', '')
PODBEAN_CLIENT_SECRET = os.environ.get('PODBEAN_CLIENT_SECRET', '')

# Spotify Client Credentials — used to resolve poll songs to direct track URLs
SPOTIFY_CLIENT_ID     = os.environ.get('SPOTIFY_CLIENT_ID', '6b6d99c885f543f9b383bd5994720cc1')
SPOTIFY_CLIENT_SECRET = os.environ.get('SPOTIFY_CLIENT_SECRET', '7099b2bcbb3e44e4a0cb8cb2dba7dbab')
# Spotify OAuth refresh token — needed for playlist modification (user scope)
SPOTIFY_REFRESH_TOKEN = os.environ.get('SPOTIFY_REFRESH_TOKEN', '')
# Weekly poll Spotify playlist IDs to update on renewal (owned by Roy Kuperman)
SPOTIFY_PALASH_PLAYLIST  = '5NMCfgaWkLrFpusbgrMhU4'
SPOTIFY_TOP20_PLAYLIST   = '1ifvWserGDqUQUH6Ows5oA'

# ─── Al HaRoker self-service scheduling ───────────────────────────────────────
AL_HAROKER_BOOKINGS_FILE    = f"{RADIO_DIR}/al_haroker_bookings.json"
AL_HAROKER_SUBSCRIBERS_FILE = f"{RADIO_DIR}/al_haroker_subscribers.json"
ONE_TIME_LINKS_FILE         = f"{RADIO_DIR}/one_time_links.json"
POLLS_FILE                  = f"{RADIO_DIR}/polls.json"
POLL_VOTES_FILE             = f"{RADIO_DIR}/poll_votes.json"
PALASH_CANDIDATES_FILE      = f"{RADIO_DIR}/palash_form_candidates.json"
PALASH_UPLOAD_DIR           = f"{RADIO_DIR}/static/palash_candidates"
PALASH_SONGS_DIR            = f"{RADIO_DIR}/static/palash_songs"
LISTENER_STATS_FILE         = f"{RADIO_DIR}/listener_stats.json"
ROCKY_AUDIT_FILE            = f"{RADIO_DIR}/rocky_audit.json"
ROCKY_MIN_SEC               = 120    # 2 min
ROCKY_MAX_SEC               = 600    # 10 min
ROCKY_ARTIST_GAP_H          = 3
POLL_CODES_FILE             = f"{RADIO_DIR}/poll_codes.json"
AL_HAROKER_MONTHLY_SENT_FILE= f"{RADIO_DIR}/al_haroker_monthly_sent.json"
AL_HAROKER_WA_SENT_FILE     = f"{RADIO_DIR}/al_haroker_wa_monthly_sent.json"
UNSUBSCRIBE_TOKENS_FILE     = f"{RADIO_DIR}/unsubscribe_tokens.json"
UNSUBSCRIBED_EMAILS_FILE    = f"{RADIO_DIR}/unsubscribed_emails.json"
AL_HAROKER_SCHEDULE_START   = _date(2026, 5, 1)   # first bookable date
AL_HAROKER_BROADCAST_HOUR   = 7                   # 07:00
AL_HAROKER_UPLOAD_HOUR      = 8                   # 08:00
# Python weekday: Mon=0 Tue=1 Wed=2 Thu=3 Fri=4 Sat=5 Sun=6
AL_HAROKER_AVAILABLE_WEEKDAYS = {6, 0, 1, 2, 3}   # Sun–Thu

# ─── Erev Albumim self-service scheduling ─────────────────────────────────────
EREV_ALBUMIM_BOOKINGS_FILE  = f"{RADIO_DIR}/erev_albumim_bookings.json"
EREV_ALBUMIM_SCHEDULE_START = _date(2026, 6, 12)   # first bookable Friday

# Email config — set on the Rocky server via environment variables:
#   export ZEROCK_SMTP_HOST=smtp.gmail.com
#   export ZEROCK_SMTP_PORT=587
#   export ZEROCK_SMTP_USER=radio@zerockradio.com
#   export ZEROCK_SMTP_PASS=your_app_password
#   export ZEROCK_SMTP_FROM=ZeRock Radio <radio@zerockradio.com>
#   export ZEROCK_PUBLIC_URL=http://zerock.kupernet.com:5000
SMTP_HOST         = os.environ.get('ZEROCK_SMTP_HOST', 'smtp.gmail.com')
SMTP_PORT         = int(os.environ.get('ZEROCK_SMTP_PORT', '587'))
SMTP_USER         = os.environ.get('ZEROCK_SMTP_USER', '')
SMTP_PASS         = os.environ.get('ZEROCK_SMTP_PASS', '')
SMTP_FROM_ADDR    = os.environ.get('ZEROCK_SMTP_FROM', 'ZeRock Radio <radio@zerockradio.com>')
ZEROCK_PUBLIC_URL = os.environ.get('ZEROCK_PUBLIC_URL', 'http://zerock.kupernet.com:5000')

# Shows excluded from the auto-rerun feature (no Podbean episodes to pull from)
# forte_eran: its slot must never be filled with another Forte host's episode (the auto-rerun picks the latest 'זה רוק פורטה' of ANY host)
AUTO_RERUN_EXCLUDED = {'al_harocker', 'erev_albumim', 'matzad_harok', 'forte_eran'}
# Shows that must NEVER be uploaded to Podbean or WordPress, regardless of submitted mode.
# This is a hard override applied at every layer: upload ingestion, trigger, and WP publish.
NEVER_UPLOAD_SHOWS = {'erev_albumim'}
# Auth token for zerock uploader API (SHA-256 of the login password)
_UPLOADER_AUTH = hashlib.sha256(b'YudaKaka2026!').hexdigest()

app = Flask(__name__, template_folder=f"{RADIO_DIR}/templates")
app.config['TEMPLATES_AUTO_RELOAD'] = True   # pick up template changes without restart
os.makedirs(LOCAL_TEMP, exist_ok=True)
os.makedirs(NAS_TEMP, exist_ok=True)


@app.after_request
def _inject_site_logo(resp):
    """Show the ZeRock logo (/static/logo.png) at the top of every HTML page.
    Pages that already render that logo themselves are left alone. The injected
    CSS stacks the page vertically so pages that centre their card with a flex
    row (live stream / one-time upload) get the logo ABOVE the card, not beside it."""
    try:
        if (not resp.direct_passthrough
                and 'text/html' in (resp.headers.get('Content-Type') or '')):
            body = resp.get_data(as_text=True)
            m = re.search(r'<body[^>]*>', body, re.I)
            if m and 'zr-top-logo' not in body and '/static/logo.png' not in body:
                logo = (
                    '<style>body{flex-direction:column}'
                    '#zr-top-logo{width:100%;text-align:center;padding:14px 0 6px;flex:0 0 auto}'
                    '#zr-top-logo img{height:60px;width:auto;opacity:.92}</style>'
                    '<div id="zr-top-logo"><img src="/static/logo.png" alt="ZeRock Radio"></div>'
                )
                resp.set_data(body[:m.end()] + logo + body[m.end():])
    except Exception:
        pass
    return resp


@app.after_request
def _inject_kupernet_footer(resp):
    """Append a 'נוצר ע״י Kupernet Systems' credit to the bottom of every HTML page."""
    try:
        if (not resp.direct_passthrough
                and 'text/html' in (resp.headers.get('Content-Type') or '')):
            body = resp.get_data(as_text=True)
            if '</body>' in body and 'kupernet-credit' not in body:
                footer = (
                    '<div class="kupernet-credit" dir="rtl" '
                    'style="text-align:center;padding:16px 8px;margin-top:24px;'
                    'font-size:12px;color:#888;font-family:Arial,sans-serif;'
                    'opacity:.7">נוצר ע״י Kupernet Systems</div>'
                )
                resp.set_data(body.replace('</body>', footer + '</body>', 1))
    except Exception:
        pass
    return resp

# ─── Show broadcast schedule ──────────────────────────────────────────────────
# day: 0=Mon 1=Tue 2=Wed 3=Thu 4=Fri 5=Sat 6=Sun  None=manual date
# rerun_days_offset: days after first broadcast (0=same day, None=no rerun)
# wp_show_id: WordPress show taxonomy term ID (fill in from WP admin)
SHOW_SCHEDULE = [
    {'key': 'al_harocker',          'name': 'על הרוקר',           'broadcaster': '',              'day': None, 'time': '07:00', 'upload_time': '08:00', 'rerun_days_offset': None, 'rerun_time': None,  'wp_show_id': ''},
    {'key': 'rocktrip',             'name': 'RockTrip',            'broadcaster': 'אלעד אביגן',   'day': 3,    'time': '09:00', 'upload_time': '10:00', 'rerun_days_offset': 3,    'rerun_time': '14:00','wp_show_id': ''},   # rerun moved Sun 08:00 -> 14:00 (owner request 2026-11-10)
    {'key': 'zifim',                'name': 'נגד כיוון הזיפים',   'broadcaster': 'אחיעד לוק',    'day': 1,    'time': '11:00', 'upload_time': '13:00', 'rerun_days_offset': 5,    'rerun_time': '10:00','wp_show_id': ''},   # moved Sun 10:00 -> Tue 11:00 (rerun Tue 11:00 -> following Sun 10:00) 2026-12-27
    {'key': 'black_parade',         'name': 'Black Parade',        'broadcaster': 'מתן בכור',     'day': 6,    'time': '13:00', 'upload_time': '14:00', 'rerun_days_offset': 3,    'rerun_time': '10:00','wp_show_id': ''},
    {'key': 'pascal',               'name': 'אני לא בפסקול',      'broadcaster': 'שיר אסולין',   'day': 6,    'time': '17:00', 'upload_time': '19:00', 'rerun_days_offset': 3,    'rerun_time': '14:00','wp_show_id': ''},
    {'key': 'patrock_laila_eliran', 'name': 'פטרוק לילה',         'broadcaster': 'אלירן קטנוב',  'day': 1,    'time': '19:00', 'upload_time': '20:00', 'rerun_days_offset': 4,    'rerun_time': '12:00','wp_show_id': ''},
    {'key': 'patrock_laila_meir',   'name': 'פטרוק לילה',         'broadcaster': 'מאיר הוברמן',  'day': 2,    'time': '20:00', 'upload_time': '21:00', 'rerun_days_offset': 3,    'rerun_time': '13:00','wp_show_id': ''},
    {'key': 'hashulter',            'name': 'השאלטר',              'broadcaster': 'דוד שאבי',     'day': 0,    'time': '09:00', 'upload_time': '10:00', 'rerun_days_offset': 3,    'rerun_time': '12:00','wp_show_id': ''},
    {'key': 'oy_vavoy',             'name': 'Oy Vavoy',            'broadcaster': 'יותם "דפיילר" אבני', 'day': 0,    'time': '11:00', 'upload_time': '12:00', 'rerun_days_offset': 2,    'rerun_time': '12:00','wp_show_id': ''},
    {'key': 'san_patrock_assaf',    'name': 'סן פטרוק',            'broadcaster': 'אסף פלג',      'day': 0,    'time': '19:00', 'upload_time': '20:00', 'rerun_days_offset': 5,    'rerun_time': '10:00','wp_show_id': ''},
    {'key': 'san_patrock_itamar',   'name': 'סן פטרוק',            'broadcaster': 'איתמר עדן',    'day': 0,    'time': '20:00', 'upload_time': '21:00', 'rerun_days_offset': 5,    'rerun_time': '11:00','wp_show_id': ''},
    {'key': 'san_patrock_roi',      'name': 'סן פטרוק',            'broadcaster': 'רועי כנפו',    'day': 3,    'time': '19:00', 'upload_time': '20:00', 'rerun_days_offset': 2,    'rerun_time': '14:00','wp_show_id': ''},
    {'key': 'san_patrock_rivka',    'name': 'סן פטרוק',            'broadcaster': 'רבקה סיגל',    'day': 1,    'time': '20:00', 'upload_time': '21:00', 'rerun_days_offset': 4,    'rerun_time': '16:00','wp_show_id': ''},
    {'key': 'time_warp',            'name': 'Time Warp',           'broadcaster': 'רועי קופרמן',  'day': 1,    'time': '08:00', 'upload_time': '09:00', 'rerun_days_offset': 6,    'rerun_time': '13:00','wp_show_id': ''},
    {'key': 'breakdown',            'name': 'The Breakdown',       'broadcaster': 'עדן גולן',     'day': 1,    'time': '10:00', 'upload_time': '11:00', 'rerun_days_offset': 1,    'rerun_time': '11:00','wp_show_id': ''},
    {'key': 'singles',              'name': 'סינגלס',              'broadcaster': 'יובל ביטון',   'day': 1,    'time': '13:00', 'upload_time': '14:00', 'rerun_days_offset': 2,    'rerun_time': '11:00','wp_show_id': ''},
    {'key': 'haachot',              'name': 'האחות',               'broadcaster': 'אפרת קוטגרו',  'day': 2,    'time': '09:00', 'upload_time': '10:00', 'rerun_days_offset': 6,    'rerun_time': '15:00','wp_show_id': ''},
    {'key': 'on_the_mend',          'name': 'On the Mend',         'broadcaster': 'נופר נירן',    'day': 2,    'time': '17:00', 'upload_time': '18:00', 'rerun_days_offset': 1,    'rerun_time': '10:00','wp_show_id': ''},
    {'key': 'shabi',                'name': 'Shabi on the Rocks',  'broadcaster': 'דוד שאבי',     'day': 2,    'time': '19:00', 'upload_time': '20:00', 'rerun_days_offset': 5,    'rerun_time': '18:00','wp_show_id': ''},
    {'key': 'forte',                'name': 'זה רוק פורטה',        'broadcaster': 'אחיעד לוק',    'day': 3,    'time': '08:00', 'upload_time': '09:00', 'rerun_days_offset': 0,    'rerun_time': '16:00','wp_show_id': ''},
    {'key': 'beat_on',              'name': 'Beat-oN מקומי',       'broadcaster': 'יובל ביטון',   'day': 3,    'time': '15:00', 'upload_time': '16:00', 'rerun_days_offset': 4,    'rerun_time': '10:00','wp_show_id': '317'},
    {'key': 'stage_dive',           'name': 'Stage Dive',          'broadcaster': 'עדן גולן',     'day': 3,    'time': '18:00', 'upload_time': '19:00', 'rerun_days_offset': 3,    'rerun_time': '12:00','wp_show_id': ''},
    {'key': 'erev_albumim',         'name': 'ערב של אלבומים',      'broadcaster': '',              'day': 4,    'time': '17:00', 'upload_time': '17:00', 'rerun_days_offset': None,  'rerun_time': None,  'wp_show_id': '', 'no_podbean': True},
    {'key': 'matzad_harok',         'name': 'מצעד הרוק של ישראל', 'broadcaster': '',              'day': 3,    'time': '13:00', 'upload_time': '15:00', 'rerun_days_offset': 1,    'rerun_time': '10:00','wp_show_id': '', 'no_wp': True, 'board_hidden': True},   # removed from the WP board 2026-10-22 (still airs / still runs the weekly poll)

    # ── Prepared but not yet announced (board_hidden) — upload links are live,
    # but these are excluded from the public WP weekly board until confirmed go-live ──
    {'key': 'forte_tal',            'name': 'זה רוק פורטה',        'broadcaster': 'טל אופיר',     'day': 0,    'time': '08:00', 'upload_time': '09:00', 'rerun_days_offset': 0,    'rerun_time': '16:00','wp_show_id': '45'},
    {'key': 'forte_roy',            'name': 'זה רוק פורטה',        'broadcaster': 'רועי קופרמן',  'day': 6,    'time': '08:00', 'upload_time': '09:00', 'rerun_days_offset': 0,    'rerun_time': '16:00','wp_show_id': '45', 'board_hidden_until': '2026-11-14T23:00:00'},   # unhidden from the Saturday 2026-11-14 midnight board refresh (owner request 2026-11-10)
    {'key': 'forte_eran',           'name': 'זה רוק פורטה',        'broadcaster': 'ערן הר-פז',    'day': 2,    'time': '08:00', 'upload_time': '09:00', 'rerun_days_offset': 0,    'rerun_time': '16:00','wp_show_id': '45'},
    {'key': 'rakevet_laila',        'name': 'רכבת לילה',           'broadcaster': 'יובל יוספסון', 'day': 3,    'time': '21:00', 'upload_time': '22:30', 'rerun_days_offset': 6,    'rerun_time': '21:00','wp_show_id': ''},   # shown on the board 2026-10-24; moved Sun->Thu 21:00 2026-11-29 (rerun stays Wed 21:00 -> offset 6)
    {'key': 'od_yom',               'name': 'עוד יום',             'broadcaster': 'יובל יוספסון', 'day': 6,    'time': '09:00', 'upload_time': '10:00', 'rerun_days_offset': 3,    'rerun_time': '18:00','wp_show_id': '41', 'board_hidden_until': '2026-10-03T23:00:00'},
    {'key': 'ptzaim_haludim',       'name': 'Rusty Wounds - פצעים חלודים', 'broadcaster': 'יובל יוספסון', 'day': 1,    'time': '17:00', 'upload_time': '18:00', 'rerun_days_offset': 2,    'rerun_time': '17:00','wp_show_id': '327', 'board_hidden_until': '2026-10-11T13:00:00'},
]

DAY_NAMES = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']

def _next_broadcast_dt(show_cfg, manual_date_str=None):
    """Return the next datetime for a show's first broadcast."""
    h, m = map(int, show_cfg['time'].split(':'))
    if show_cfg['day'] is None:
        # Manual date
        if not manual_date_str:
            return None
        d = datetime.strptime(manual_date_str, '%Y-%m-%d')
        return d.replace(hour=h, minute=m, second=0, microsecond=0)
    target_wd = show_cfg['day']
    now = datetime.now()
    days_ahead = (target_wd - now.weekday()) % 7
    if days_ahead == 0:
        candidate = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if now >= candidate:
            days_ahead = 7
    target_date = (now + timedelta(days=days_ahead)).date()
    return datetime(target_date.year, target_date.month, target_date.day, h, m)

def _calc_upload_dt(broadcast_dt, show_cfg):
    h, m = map(int, show_cfg['upload_time'].split(':'))
    return broadcast_dt.replace(hour=h, minute=m, second=0, microsecond=0)

def _upload_time_reached(show, show_cfg=None) -> bool:
    """Return True if the upload_time for this show has passed (safe to upload now).
    If no upload_time restriction, always returns True."""
    if show_cfg is None:
        show_cfg = next((s for s in SHOW_SCHEDULE if s['key'] == show.get('show_key')), None)
    if not show_cfg or not show_cfg.get('upload_time'):
        return True
    try:
        broadcast_dt = datetime.fromisoformat(show['scheduled_time'])
        upload_dt    = _calc_upload_dt(broadcast_dt, show_cfg)
        return datetime.now() >= upload_dt
    except Exception:
        return True   # on parse error, don't block

def _calc_rerun_dt(broadcast_dt, show_cfg):
    if show_cfg['rerun_days_offset'] is None:
        return None
    h, m = map(int, show_cfg['rerun_time'].split(':'))
    d = (broadcast_dt + timedelta(days=show_cfg['rerun_days_offset'])).date()
    return datetime(d.year, d.month, d.day, h, m)

def _show_label(s):
    return f"{s['name']} — {s['broadcaster']}" if s['broadcaster'] else s['name']

def _show_slug(s):
    """Generate a URL slug: {name}-{broadcaster} with spaces→hyphens."""
    parts = [s['name']]
    if s['broadcaster']:
        parts.append(s['broadcaster'])
    return '-'.join(parts).replace(' ', '-')

def _slug_en(s):
    """Short English slug derived from the show key (underscores→hyphens)."""
    return s['key'].replace('_', '-')

def _resolve_broadcaster(show_cfg):
    """Return the fixed broadcaster for a show config, or empty string."""
    return show_cfg.get('broadcaster', '') if show_cfg else ''

def _make_rerun_entry(show):
    """Build a rerun schedule entry from an original show entry. Returns None if no rerun."""
    if not show.get('rerun_time'):
        return None
    rerun_id = str(int(time.time() * 1000) + 1)
    # Fall back to show_cfg broadcaster if the entry itself has an empty one
    _skey = show.get('show_key', '')
    _scfg = next((s for s in SHOW_SCHEDULE if s['key'] == _skey), None)
    broadcaster = show.get('broadcaster') or _resolve_broadcaster(_scfg)
    return {
        'id':             rerun_id,
        'name':           show['name'],
        'show_key':       _skey,
        'broadcaster':    broadcaster,
        'mode':           'queue_only',         # reruns skip Podbean/WP upload
        'episode_num':    show.get('episode_num', ''),
        'description':    show.get('description', ''),
        'scheduled_time': show['rerun_time'],
        'upload_time':    None,
        'rerun_time':     None,
        'file_path':      show.get('file_path', ''),
        'nas_path':       show.get('nas_path', ''),
        'nas_ready':      show.get('nas_ready', False),
        'original_name':  show.get('original_name', ''),
        'triggered':      False,
        'rerun_scheduled':False,
        'upload_done':    False,
        'is_rerun':       True,
        'added_at':       datetime.now().isoformat(),
    }

# ─── Schedule helpers ─────────────────────────────────────────────────────────

def load_schedule():
    if not os.path.exists(SCHEDULE_FILE):
        return []
    try:
        with open(SCHEDULE_FILE) as f:
            return json.load(f)
    except Exception as e:
        # Root cause of the 2026-08-29 orphaned-NAS-files incident (136 files,
        # 11.6GB, ~4 months): a corrupt/unreadable schedule.json used to come
        # back here as a silent []. Since save_schedule() used to write
        # non-atomically, ANY interruption mid-write (crash, disk-full moment,
        # a restart racing a write) could leave a truncated/corrupt file — the
        # next load_schedule() call would then silently see "[]", and whatever
        # called it would happily save that empty list right back out,
        # permanently erasing the entire schedule with no error, no crash, no
        # trace. Now logs loudly instead of silently vanishing.
        print(f"[Schedule] CRITICAL: schedule.json failed to parse ({e}) — "
              f"returning [] to avoid crashing, but NOT overwriting the file. "
              f"Investigate {SCHEDULE_FILE} immediately — a caller that saves "
              f"this empty result back would wipe the real schedule.", flush=True)
        return []

def save_schedule(data):
    # Atomic write (temp file + os.replace) — os.replace is atomic on POSIX, so
    # a concurrent reader (or a crash mid-write) can only ever see the fully-old
    # or fully-new file, never a truncated/corrupt intermediate one. See
    # load_schedule()'s comment for the incident this prevents.
    tmp_path = f"{SCHEDULE_FILE}.tmp-{os.getpid()}"
    with open(tmp_path, 'w') as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, SCHEDULE_FILE)

_schedule_lock = threading.Lock()

def _move_to_nas(show_id, local_path, nas_path):
    """Background: copy file from local temp to NAS, then update schedule."""
    try:
        shutil.copy2(local_path, nas_path)
        os.remove(local_path)
        print(f"[NAS] Moved show {show_id} to NAS: {nas_path}")
        with _schedule_lock:
            schedule = load_schedule()
            for s in schedule:
                # Update the original AND any rerun that shares the same nas_path
                if s['id'] == show_id or s.get('nas_path') == nas_path:
                    s['file_path'] = nas_path
                    s['nas_ready'] = True
            save_schedule(schedule)
    except Exception as e:
        print(f"[NAS] Error moving {local_path} to NAS: {e}")
        # Keep local path as fallback — show can still play from local

# ─── Liquidsoap telnet ────────────────────────────────────────────────────────

def _lq_connect_send(commands, timeout=5):
    """Internal: connect to Liquidsoap telnet, send commands, return response strings."""
    s = socket.socket()
    s.settimeout(timeout)
    s.connect((LQ_HOST, LQ_PORT))
    # Drain banner
    time.sleep(0.15)
    try:
        s.recv(8192)
    except Exception:
        pass
    results = []
    for cmd in commands:
        s.sendall((cmd + "\n").encode())
        # Read until the END terminator Liquidsoap appends to every response.
        # The previous sleep(0.3)+0.5s-timeout reader dropped trailing commands
        # whenever Liquidsoap responded slowly (typical during the source-switch
        # transition right after a push): the loop finished early, sent `quit`
        # and closed the socket while later commands were still unprocessed —
        # silently losing e.g. the closing-jingle push of every show.
        raw = b""
        s.settimeout(0.5)
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                chunk = s.recv(4096)
                if not chunk:
                    break
                raw += chunk
                if b"\nEND" in raw or b"\rEND" in raw or raw.startswith(b"END"):
                    break
            except socket.timeout:
                continue
            except Exception:
                break
        s.settimeout(timeout)
        results.append(raw.decode(errors='replace'))
    try:
        s.sendall(b"quit\n")
        s.close()
    except Exception:
        pass
    return results

def lq_send(commands):
    """Send commands to Liquidsoap (serialized via lock). Returns joined response."""
    with _lq_lock:
        try:
            return "\n".join(_lq_connect_send(commands))
        except Exception as e:
            return f"ERROR: {e}"

def lq_query(commands):
    """Send commands and return list of clean response lines per command."""
    with _lq_lock:
        try:
            raw_list = _lq_connect_send(commands)
            results = []
            for raw in raw_list:
                lines = [l.strip() for l in raw.splitlines()
                         if l.strip() and not l.strip().upper().startswith("END")]
                results.append(lines)
            return results
        except Exception:
            return [[] for _ in commands]

def lq_send_direct(commands):
    """Send commands directly without the shared lock — for time-sensitive calls like skip."""
    try:
        return "\n".join(_lq_connect_send(commands))
    except Exception as e:
        return f"ERROR: {e}"

def _fix_encoding(s):
    """Fix Hebrew strings double-encoded as CP1255 bytes → Latin-1 → UTF-8."""
    if not s:
        return s
    try:
        s.encode('ascii')
        return s   # pure ASCII, no fix needed
    except UnicodeEncodeError:
        pass
    try:
        return s.encode('latin-1').decode('cp1255')
    except Exception:
        return s

def _decode_tag(b):
    """Decode a metadata tag byte string: try UTF-8 first, fall back to CP1255."""
    if not b:
        return ""
    try:
        return _fix_encoding(b.decode('utf-8'))
    except UnicodeDecodeError:
        return _fix_encoding(b.decode('cp1255', errors='replace'))

def _read_now_playing_file():
    """Parse now_playing.txt → (title, artist, full_path).
    Reads as binary so Hebrew CP1255 ID3 tags don't crash UTF-8 decode.
    """
    try:
        if os.path.exists(NOW_PLAYING_FILE):
            with open(NOW_PLAYING_FILE, 'rb') as f:
                raw = f.read().rstrip(b'\r\n')
            parts = raw.split(b'\t')
            if len(parts) >= 3:
                title  = _decode_tag(parts[0])
                artist = _decode_tag(parts[1])
                path   = parts[2].decode('utf-8', errors='replace')
                if not title and path:
                    title = os.path.splitext(os.path.basename(path))[0]
                return title or "Rocky", artist, path
            elif parts and parts[0]:
                return _decode_tag(parts[0]), "", ""
    except Exception:
        pass
    return "Rocky", "", ""

# ── Background now-playing cache (no telnet — uses file + elapsed time) ───────
_np_cache = {"title": "Rocky", "artist": "", "filename": "",
             "duration": 0.0, "remaining": 0.0, "elapsed": 0.0}
_np_cache_lock    = threading.Lock()
_np_last_path     = ""   # last path seen (reset on skip to force duration re-read)
_np_last_dur      = 0.0
_np_track_start   = None   # datetime when current track was first detected

def _np_updater():
    global _np_last_path, _np_last_dur, _np_track_start
    while True:
        try:
            now = datetime.now()

            # now_playing.txt is written by Liquidsoap's on_track callback instantly
            # on every track start — authoritative for path detection.
            np_title, np_artist, np_path = _read_now_playing_file()

            # Queue cache (3-second poll) adds richer metadata when it has caught up.
            with _queue_cache_lock:
                on_air = _queue_cache.get('on_air')

            oa_uri = (on_air.get('uri') or '') if on_air else ''

            if oa_uri and oa_uri == np_path:
                # Queue cache is current — use its enriched ID3 title/artist
                title     = on_air.get('title') or on_air.get('label') or np_title
                artist    = on_air.get('artist') or np_artist
                full_path = oa_uri
            elif on_air and (oa_uri or on_air.get('title')) and not np_path:
                # No Liquidsoap file yet — fall back to queue cache (e.g. shows.push items)
                title     = on_air.get('title') or on_air.get('label', 'Rocky')
                artist    = on_air.get('artist', '')
                full_path = oa_uri
                if not title and full_path:
                    title = os.path.splitext(os.path.basename(full_path))[0]
            else:
                # Liquidsoap file is ahead of queue cache (short tracks like jingles).
                # Trust the file — queue cache will catch up on its next cycle.
                title, artist, full_path = np_title, np_artist, np_path

            if full_path != _np_last_path:
                # Track changed (or skip reset _np_last_path) — re-read duration
                duration = 0.0
                if full_path and os.path.exists(full_path):
                    try:
                        from mutagen import File as MFile
                        audio = MFile(full_path)
                        if audio is not None and hasattr(audio, 'info') and hasattr(audio.info, 'length'):
                            duration = float(audio.info.length)
                    except Exception:
                        pass
                _np_last_path   = full_path
                _np_last_dur    = duration
                _np_track_start = now
                # Log every path change to history (full_path != _np_last_path already guards this)
                if full_path:
                    log_title     = title
                    log_artist    = artist
                    log_auto_rerun = False
                    # For show files, use the scheduled show name (not the MP3's ID3 tags)
                    if full_path.startswith(LOCAL_TEMP) or NAS_TEMP in full_path:
                        try:
                            sched = load_schedule()
                            match = next((s for s in sched
                                          if s.get('file_path') == full_path
                                          or s.get('nas_path') == full_path), None)
                            if match:
                                log_title      = match.get('name', title)
                                log_artist     = match.get('broadcaster', artist)
                                log_auto_rerun = bool(match.get('auto_rerun'))
                                # Also override display title/artist so _np_cache
                                # shows the show name, not the file's ID3 tags.
                                title  = log_title
                                artist = log_artist
                        except Exception:
                            pass
                    _append_history(log_title, log_artist, os.path.basename(full_path),
                                    full_path, auto_rerun=log_auto_rerun)
            else:
                duration = _np_last_dur

            # Compute elapsed/remaining from wall-clock time — no telnet needed
            if _np_track_start and duration > 0:
                elapsed   = min(duration, (now - _np_track_start).total_seconds())
                remaining = max(0.0, duration - elapsed)
            else:
                elapsed = remaining = 0.0

            with _np_cache_lock:
                _np_cache.update({
                    "title":     title,
                    "artist":    artist,
                    "filename":  os.path.basename(full_path) if full_path else "",
                    "full_path": full_path or "",
                    "duration":  duration,
                    "remaining": remaining,
                    "elapsed":   elapsed,
                })
        except Exception:
            pass
        time.sleep(1)

def get_now_playing():
    with _np_cache_lock:
        return dict(_np_cache)

# ── Play history ──────────────────────────────────────────────────────────────
_history_lock = threading.Lock()

def _append_history(title, artist, filename, full_path="", auto_rerun=False):
    # Classify track type from its path
    if full_path.startswith(LOCAL_TEMP) or NAS_TEMP in full_path:
        track_type = "show"
    elif JINGLES_DIR in full_path or "/jingles" in full_path.lower():
        track_type = "jingle"
    else:
        track_type = "rocky"
    with _history_lock:
        try:
            history = []
            if os.path.exists(HISTORY_FILE):
                with open(HISTORY_FILE) as f:
                    history = json.load(f)
        except Exception:
            history = []
        entry = {
            "title":     title,
            "artist":    artist,
            "filename":  filename,
            "full_path": full_path,
            "type":      track_type,
            "played_at": datetime.now().isoformat()
        }
        if auto_rerun:
            entry["auto_rerun"] = True
        history.append(entry)
        # Keep only last 7 days worth (cap at 5000 entries)
        history = history[-5000:]
        try:
            with open(HISTORY_FILE, 'w') as f:
                json.dump(history, f, ensure_ascii=False)
        except Exception:
            pass

def get_history_24h():
    cutoff = (datetime.now() - timedelta(hours=48)).isoformat()
    with _history_lock:
        try:
            if not os.path.exists(HISTORY_FILE):
                return []
            with open(HISTORY_FILE) as f:
                history = json.load(f)
            return [e for e in history if e.get("played_at", "") >= cutoff]
        except Exception:
            return []

threading.Thread(target=_np_updater, daemon=True).start()

def get_stream_states():
    """Return (local_active, ext_active) in one lockless telnet connection."""
    def _parse_bool(raw):
        for line in raw.splitlines():
            line = line.strip().lower()
            if line in ("true", "false"):
                return line == "true"
        return False
    try:
        results = _lq_connect_send(["var.get local_active", "var.get ext_active"])
        local = _parse_bool(results[0]) if results else False
        ext   = _parse_bool(results[1]) if len(results) > 1 else False
        return local, ext
    except Exception:
        return False, False

def get_stream_active():
    """Check if local stream is active."""
    local, _ = get_stream_states()
    return local

def liquidsoap_running():
    """Check if Liquidsoap telnet is responsive."""
    try:
        s = socket.socket()
        s.settimeout(2)
        s.connect((LQ_HOST, LQ_PORT))
        s.sendall(b"quit\n")
        s.close()
        return True
    except Exception:
        return False

# ─── Playlist rebuild ────────────────────────────────────────────────────────

# Dedicated pool for playlist scans. A single stuck/corrupted file on the NAS can
# make os.walk() block forever inside an uninterruptible kernel I/O wait (no Python
# exception ever fires — nothing to catch). Running each root's scan in its own
# worker with a hard timeout means a hang there just leaks one thread instead of
# freezing the nightly loop, the 5-min RockyEnforcer, and the manual rebuild button
# (all three call rebuild_playlists() directly) for anyone else on the same host.
_PLAYLIST_SCAN_POOL    = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix='pl-scan')
_PLAYLIST_SCAN_TIMEOUT = 90  # seconds per root — generous vs. a normal ~20k-file NAS walk

_rocky_last_scan = {}   # {'english': [paths], 'hebrew': [paths]} — cache of the last
                        # cooldown-filtered NAS scan, so hourly reshuffles don't need
                        # to re-walk the NAS (see _reshuffle_split_playlists).
_rocky_last_scan_lock = threading.Lock()

def _artist_spaced_order(tracks, seed=None):
    """Reorder tracks so same-artist tracks land as far apart as possible,
    instead of a flat shuffle that can cluster an artist's songs close
    together purely by chance (round-robin across artist groups, each
    internally shuffled). Falls back to the folder-derived artist name via
    _rocky_track_meta when tags are missing — same logic the cooldown filter
    already relies on, so an un-tagged track still gets reasonable spacing."""
    rng = random.Random(seed)
    groups = {}
    for t in tracks:
        try:
            artist = (_rocky_track_meta(t).get('artist') or '').strip().lower()
        except Exception:
            artist = ''
        groups.setdefault(artist or '__unknown__', []).append(t)
    group_list = list(groups.values())
    for g in group_list:
        rng.shuffle(g)
    rng.shuffle(group_list)
    cursors   = [0] * len(group_list)
    remaining = len(tracks)
    result    = []
    while remaining > 0:
        progressed = False
        for gi, g in enumerate(group_list):
            if cursors[gi] < len(g):
                result.append(g[cursors[gi]])
                cursors[gi] += 1
                remaining -= 1
                progressed = True
        if not progressed:
            break
    return result

def _reshuffle_split_playlists():
    """Regenerate the per-rotation-slot playlist files from the last known
    (already NAS-scanned, cooldown-filtered) track lists, each independently
    artist-spaced and reshuffled. No NAS walk — safe to call hourly."""
    with _rocky_last_scan_lock:
        snapshot = dict(_rocky_last_scan)
    for name, dest_files in (('english', ENGLISH_PLAYLIST_SLOTS), ('hebrew', HEBREW_PLAYLIST_SLOTS)):
        tracks = snapshot.get(name)
        if not tracks:
            continue
        for i, dest_file in enumerate(dest_files):
            try:
                ordered = _artist_spaced_order(tracks, seed=f"{name}-{i}-{time.time()}")
                os.makedirs(os.path.dirname(dest_file), exist_ok=True)
                with open(dest_file, 'w', encoding='utf-8') as f:
                    f.write('\n'.join(ordered) + '\n')
            except Exception as e:
                print(f"[reshuffle_split_playlists] {name} slot {i} failed: {e}", flush=True)
    print(f"[reshuffle_split_playlists] done — "
          f"english={len(snapshot.get('english', []))} hebrew={len(snapshot.get('hebrew', []))}", flush=True)

def _hourly_reshuffle_loop():
    """Keeps the per-slot artist-spaced playlists fresh between full nightly
    rebuilds — matches Liquidsoap's own reload cadence (reload=3600) so each
    hourly reload gets a newly-spaced shuffle, not the exact same order."""
    while True:
        time.sleep(3600)
        try:
            _reshuffle_split_playlists()
        except Exception as e:
            print(f"[HourlyReshuffle] Error: {e}", flush=True)

threading.Thread(target=_hourly_reshuffle_loop, daemon=True).start()

# ─── Rocky volume normalization (see rocky_loudness.py) ──────────────────────
# english_liq.m3u / hebrew_liq.m3u are what Liquidsoap plays: the same songs as
# english.m3u / hebrew.m3u, each line carrying the gain that brings that song to the
# station level. Songs are measured once in the background and cached.
try:
    import rocky_loudness as _rocky_loudness
except Exception as _rl_e:                       # never let this break the app
    _rocky_loudness = None
    print(f"[Loudness] module unavailable: {_rl_e}", flush=True)
_loudness_thread_lock = threading.Lock()

def _loudness_refresh_async(reason=''):
    """Write the gain playlists now (fast, from cache), then measure any songs that
    are not measured yet in a low-priority background thread and rewrite again."""
    if _rocky_loudness is None:
        return
    try:
        _rocky_loudness.write_all()
    except Exception as e:
        print(f"[Loudness] write failed: {e}", flush=True)
    def _work():
        if not _loudness_thread_lock.acquire(blocking=False):
            return                                # a scan is already running
        try:
            n = _rocky_loudness.scan(_rocky_loudness._all_tracks(), workers=1,
                                     log=lambda m: print(m, flush=True))
            try:                                  # ending/opening analysis for smart transitions (new songs only)
                import rocky_transitions as _rt_scan
                n += _rt_scan.scan(_rt_scan.all_tracks(), workers=1, log=lambda m: print(m, flush=True))
            except Exception as e:
                print(f"[Transitions] scan error: {e}", flush=True)
            if n:
                _rocky_loudness.write_all()
                print(f"[Loudness] {n} new song(s) measured, gain playlists updated ({reason})", flush=True)
        except Exception as e:
            print(f"[Loudness] scan error: {e}", flush=True)
        finally:
            _loudness_thread_lock.release()
    threading.Thread(target=_work, daemon=True, name='loudness-scan').start()

# make sure the gain playlists exist (and new songs get measured) shortly after every start
threading.Timer(90, lambda: _loudness_refresh_async('startup')).start()


def rebuild_playlists():
    """Rescan NAS music folders and rewrite the M3U playlist files.
    Respects the excluded_tracks list. Safe to call while Liquidsoap is playing —
    it re-reads the file on its next poll cycle (≤1 hour), no restart needed.

    Each root is scanned with a wall-clock timeout (see _PLAYLIST_SCAN_TIMEOUT). If a
    root's scan doesn't finish in time — e.g. a dead/corrupted file wedges the NAS
    walk — that root's existing M3U is left untouched (Liquidsoap keeps the last
    good playlist) rather than being overwritten with an empty or partial list."""
    AUDIO_EXTS = {'.mp3', '.flac', '.ogg', '.wav', '.aac', '.m4a'}
    try:
        excluded = []
        if os.path.exists(EXCLUDED_FILE):
            with open(EXCLUDED_FILE) as f:
                excluded = json.load(f)
        excluded_set = set(excluded)
    except Exception:
        excluded_set = set()

    # Artists currently on cooldown (from recent play history)
    with _rocky_meta_lock:
        cache_ready = len(_rocky_meta_cache) >= 10
    cooldown_artists = frozenset(_rocky_recent_artists().keys()) if cache_ready else frozenset()

    def scan_dir(root):
        tracks = []
        for dirpath, _, filenames in os.walk(root):
            for fn in filenames:
                # Skip dotfiles — macOS Finder drops "._<name>.mp3" AppleDouble
                # metadata sidecars (not real audio) onto any SMB share it writes
                # to; they pass the extension check and, once in the m3u, make
                # Liquidsoap try to decode a garbage/tiny file as a real track.
                if fn.startswith('.'):
                    continue
                if os.path.splitext(fn)[1].lower() in AUDIO_EXTS:
                    full = os.path.join(dirpath, fn)
                    if full in excluded_set:
                        continue
                    if cooldown_artists:
                        with _rocky_meta_lock:
                            cached = _rocky_meta_cache.get(full)
                        if cached:
                            a = (cached.get('artist') or '').strip().lower()
                            if a and a in cooldown_artists:
                                continue
                    tracks.append(full)
        tracks.sort()
        return tracks

    results = {}
    for name, src_dir, dest_file in [
        ('english', ENGLISH_MUSIC_DIR, ENGLISH_PLAYLIST),
        ('hebrew',  HEBREW_MUSIC_DIR,  HEBREW_PLAYLIST),
        ('jingles', JINGLES_DIR,       JINGLES_PLAYLIST),
        ('zikaron', ZIKARON_DIR,       ZIKARON_PLAYLIST),
    ]:
        try:
            future = _PLAYLIST_SCAN_POOL.submit(scan_dir, src_dir)
            try:
                tracks = future.result(timeout=_PLAYLIST_SCAN_TIMEOUT)
            except concurrent.futures.TimeoutError:
                # Scan is stuck (likely a dead file wedging the NAS walk) — leave the
                # worker thread running in the background (harmless leak) and keep
                # whatever playlist Liquidsoap already has instead of truncating it.
                results[name] = 'TIMEOUT: scan exceeded %ds — kept previous playlist' % _PLAYLIST_SCAN_TIMEOUT
                print(f"[rebuild_playlists] {name}: scan stuck >{_PLAYLIST_SCAN_TIMEOUT}s "
                      f"(NAS hang / dead file?) — leaving {dest_file} unchanged", flush=True)
                continue
            # A silently-vanished/unmounted NAS share makes os.walk() return cleanly
            # empty (no exception at all) rather than erroring — so an empty scan
            # result is NOT proof the folder is actually empty. Refuse to clobber an
            # existing non-empty playlist with zero tracks; only write empty when
            # there's no prior playlist to protect (e.g. first run for a new root).
            if not tracks and os.path.exists(dest_file) and os.path.getsize(dest_file) > 0:
                results[name] = 'EMPTY: scan found 0 tracks — kept previous playlist (mount likely down)'
                print(f"[rebuild_playlists] {name}: scan returned 0 tracks for {src_dir} "
                      f"(mount down/unmounted?) — leaving {dest_file} unchanged", flush=True)
                continue
            os.makedirs(os.path.dirname(dest_file), exist_ok=True)
            with open(dest_file, 'w', encoding='utf-8') as f:
                f.write('\n'.join(tracks) + '\n')
            results[name] = len(tracks)
            print(f"[rebuild_playlists] {name}: {len(tracks)} tracks → {dest_file}", flush=True)
            if name in ('english', 'hebrew'):
                with _rocky_last_scan_lock:
                    _rocky_last_scan[name] = tracks
        except Exception as e:
            results[name] = f'ERROR: {e}'
            print(f"[rebuild_playlists] {name} failed: {e}", flush=True)
    try:
        _reshuffle_split_playlists()
    except Exception as e:
        print(f"[rebuild_playlists] split-playlist reshuffle failed: {e}", flush=True)
    _loudness_refresh_async('after rebuild')
    return results

# ─── Rocky rules enforcement ─────────────────────────────────────────────────
# Caches mutagen artist tags so we don't re-read on every rebuild.
_rocky_meta_cache  = {}   # {path: {'artist': str, 'title': str, 'duration': float}}
_rocky_meta_lock   = threading.Lock()
_rocky_audit_lock  = threading.Lock()
_rocky_audit_state = {'state': 'idle', 'progress': 0, 'total': 0, 'started': None}

def _rocky_track_meta(path):
    """Return {'artist','title','duration'} for a path, using in-memory cache."""
    with _rocky_meta_lock:
        if path in _rocky_meta_cache:
            return _rocky_meta_cache[path]
    try:
        from mutagen import File as MFile
        audio = MFile(path, easy=True)
        if audio is None:
            raise ValueError('unreadable')
        artist = ''
        title  = ''
        if hasattr(audio, 'tags') and audio.tags:
            artist = str((audio.tags.get('artist') or [''])[0]).strip()
            title  = str((audio.tags.get('title')  or [''])[0]).strip()
        dur = float(audio.info.length) if hasattr(audio, 'info') and hasattr(audio.info, 'length') else 0.0
    except Exception:
        artist, title, dur = '', '', 0.0
    if not artist:
        # Derive from filesystem path: "Artist/Album/Track.mp3" → "Artist"
        parts = path.replace('\\', '/').split('/')
        # Look for the part just after the music root dir name
        for i, p in enumerate(parts):
            if p in ('English', 'Hebrew') and i + 1 < len(parts):
                artist = parts[i + 1]
                break
    meta = {'artist': artist, 'title': title, 'duration': dur}
    with _rocky_meta_lock:
        _rocky_meta_cache[path] = meta
    return meta


def _rocky_recent_artists(hours=ROCKY_ARTIST_GAP_H):
    """Return {artist_lower: last_played_iso} for Rocky tracks in the last N hours."""
    cutoff = (datetime.now() - timedelta(hours=hours)).isoformat()
    recent = {}
    with _history_lock:
        try:
            with open(HISTORY_FILE) as f:
                history = json.load(f)
        except Exception:
            history = []
    for e in history:
        if e.get('played_at', '') < cutoff:
            continue
        if e.get('type') != 'rocky':
            continue
        artist = (e.get('artist') or '').strip().lower()
        if artist:
            ts = e.get('played_at', '')
            if artist not in recent or ts > recent[artist]:
                recent[artist] = ts
    return recent


def _run_rocky_audit():
    """Background: scan all Rocky playlist tracks for duration violations.
    Populates _rocky_meta_cache and saves violations to rocky_audit.json."""
    global _rocky_audit_state
    with _rocky_audit_lock:
        _rocky_audit_state = {'state': 'running', 'progress': 0, 'total': 0,
                               'started': datetime.now().isoformat()}
    try:
        tracks = []
        for playlist in (ENGLISH_PLAYLIST, HEBREW_PLAYLIST):
            try:
                with open(playlist) as f:
                    for line in f:
                        p = line.strip()
                        if p and not p.startswith('#') and os.path.isfile(p):
                            tracks.append(p)
            except Exception:
                pass

        total = len(tracks)
        with _rocky_audit_lock:
            _rocky_audit_state['total'] = total

        violations = []
        for i, path in enumerate(tracks):
            try:
                meta = _rocky_track_meta(path)
                dur  = meta['duration']
                if dur == 0.0:
                    dur = get_audio_duration(path)
                    with _rocky_meta_lock:
                        _rocky_meta_cache[path]['duration'] = dur

                if 0 < dur < ROCKY_MIN_SEC:
                    violations.append({'path': path, 'duration': round(dur, 1),
                                       'type': 'too_short',
                                       'artist': meta['artist'], 'title': meta['title']})
                elif dur > ROCKY_MAX_SEC:
                    violations.append({'path': path, 'duration': round(dur, 1),
                                       'type': 'too_long',
                                       'artist': meta['artist'], 'title': meta['title']})
            except Exception:
                pass
            if i % 50 == 0:
                with _rocky_audit_lock:
                    _rocky_audit_state['progress'] = i

        audit_data = {
            'scanned_at': datetime.now().isoformat(),
            'total_tracks': total,
            'violations': violations,
        }
        with open(ROCKY_AUDIT_FILE, 'w') as f:
            json.dump(audit_data, f, ensure_ascii=False, indent=2)

        with _rocky_audit_lock:
            _rocky_audit_state = {'state': 'done', 'progress': total, 'total': total,
                                   'started': _rocky_audit_state['started']}
        print(f'[RockyAudit] Done: {len(violations)} violations in {total} tracks', flush=True)
    except Exception as e:
        with _rocky_audit_lock:
            _rocky_audit_state['state'] = 'error'
        print(f'[RockyAudit] Error: {e}', flush=True)


def _rocky_enforcer():
    """Background thread: every 5 min, if recently-played artists changed,
    rebuild playlists to enforce the 3-hour artist gap."""
    _prev_recent = frozenset()
    while True:
        time.sleep(300)
        try:
            recent = frozenset(_rocky_recent_artists().keys())
            if recent == _prev_recent:
                continue
            _prev_recent = recent
            # Rebuild only if meta cache is populated (scan has run at least once)
            with _rocky_meta_lock:
                cache_size = len(_rocky_meta_cache)
            if cache_size < 10:
                continue
            # Rebuild with artist filter applied inside rebuild_playlists
            rebuild_playlists()
            print(f'[RockyEnforcer] Rebuilt playlists, {len(recent)} artists on cooldown', flush=True)
        except Exception as e:
            print(f'[RockyEnforcer] Error: {e}', flush=True)

threading.Thread(target=_rocky_enforcer, daemon=True).start()


@app.route('/api/rocky/audit')
def api_rocky_audit():
    """Return current audit results + artist cooldown status."""
    with _rocky_audit_lock:
        state = dict(_rocky_audit_state)
    try:
        with open(ROCKY_AUDIT_FILE) as f:
            audit = json.load(f)
    except Exception:
        audit = {'scanned_at': None, 'total_tracks': 0, 'violations': []}
    recent_artists = _rocky_recent_artists()
    return jsonify({
        'scan_state':    state,
        'audit':         audit,
        'recent_artists': [
            {'artist': a, 'last_played': ts,
             'cooldown_remaining_min': max(0, round(
                 (ROCKY_ARTIST_GAP_H * 3600 -
                  (datetime.now() - datetime.fromisoformat(ts)).total_seconds()) / 60
             ))}
            for a, ts in sorted(recent_artists.items(), key=lambda x: -
                (datetime.now() - datetime.fromisoformat(x[1])).total_seconds())
        ],
    })


@app.route('/api/rocky/audit/start', methods=['POST'])
def api_rocky_audit_start():
    with _rocky_audit_lock:
        if _rocky_audit_state.get('state') == 'running':
            return jsonify({'ok': False, 'error': 'scan already running'})
    threading.Thread(target=_run_rocky_audit, daemon=True).start()
    return jsonify({'ok': True})


@app.route('/api/rocky/exclude-violation', methods=['POST'])
def api_rocky_exclude_violation():
    """Exclude a track path from playlists (duration violation)."""
    data = request.get_json(silent=True) or {}
    path = (data.get('path') or '').strip()
    if not path:
        return jsonify({'error': 'path required'}), 400
    try:
        with open(EXCLUDED_FILE) as f:
            excluded = json.load(f)
    except Exception:
        excluded = []
    if path not in excluded:
        excluded.append(path)
        with open(EXCLUDED_FILE, 'w') as f:
            json.dump(excluded, f, ensure_ascii=False)
    return jsonify({'ok': True})


# ─── Show triggering ──────────────────────────────────────────────────────────

def get_random_jingle(min_duration=10.0):
    """Pick a random jingle >= min_duration seconds from the NAS."""
    patterns = [
        f"{JINGLES_DIR}/**/*.mp3",
        f"{JINGLES_DIR}/**/*.wav",
        f"{JINGLES_DIR}/*.mp3",
        f"{JINGLES_DIR}/*.wav",
    ]
    files = []
    for p in patterns:
        files.extend(glob.glob(p, recursive=True))

    valid = []
    for f in files:
        try:
            from mutagen import File as MFile
            audio = MFile(f)
            if audio is not None and hasattr(audio, 'info') and hasattr(audio.info, 'length'):
                if audio.info.length >= min_duration:
                    valid.append(f)
            else:
                valid.append(f)   # include if duration unreadable
        except Exception:
            valid.append(f)

    candidates = valid if valid else files
    return random.choice(candidates) if candidates else None

def get_mitzad_jingle():
    """Pick a random jingle from the mitzad folder (excludes MAKAOM announcement files)."""
    try:
        files = glob.glob(f"{MITZAD_DIR}/*.mp3") + glob.glob(f"{MITZAD_DIR}/*.wav")
        jingles = [f for f in files if not os.path.basename(f).upper().startswith("MAKAOM")]
        if jingles:
            return random.choice(jingles)
    except Exception:
        pass
    return get_random_jingle()

def get_makaom_file(slot_num):
    """Return path to MAKAOM N.mp3 announcement file, or None if not found."""
    path = os.path.join(MITZAD_DIR, f"MAKAOM {slot_num}.mp3")
    return path if os.path.exists(path) else None

def get_audio_duration(path):
    """Return audio file duration in seconds via ffprobe (accurate for VBR/non-standard rates).
    Falls back to mutagen, then 3600s if both fail."""
    try:
        result = subprocess.run(
            ['ffprobe', '-v', 'quiet', '-show_entries', 'format=duration',
             '-of', 'default=noprint_wrappers=1:nokey=1', path],
            capture_output=True, text=True, timeout=15)
        val = result.stdout.strip()
        if val:
            return float(val)
    except Exception:
        pass
    # mutagen fallback
    try:
        from mutagen import File as MFile
        audio = MFile(path)
        if audio is not None and hasattr(audio, 'info') and hasattr(audio.info, 'length'):
            return float(audio.info.length)
    except Exception:
        pass
    return 3600.0

def _rewrite_cmds_for_resume(cmds, resume_from_seconds):
    """Given a fully-built liquidsoap push-command list (as trigger_show builds
    for any show type — regular/album/playlist, including Mitsad's interleaved
    makaom/badge/פל"ש announcements), drop everything that would have already
    played during `resume_from_seconds` of downtime, ffmpeg-trim the one file
    straddling that point, and return a new cmds list starting from there.
    Returns None if the resume point is beyond all the content (show has
    already fully finished — nothing left to resume into)."""
    push_paths = [c[len('shows.push '):] for c in cmds if c.startswith('shows.push ')]
    cursor = 0.0
    for i, path in enumerate(push_paths):
        if not os.path.exists(path):
            continue
        dur = get_audio_duration(path)
        if cursor + dur > resume_from_seconds:
            offset = max(resume_from_seconds - cursor, 0.0)
            _, ext = os.path.splitext(os.path.basename(path))
            resume_path = os.path.join(NAS_TEMP, f'_resume_{int(time.time() * 1000)}{ext or ".mp3"}')
            try:
                result = subprocess.run(
                    ['ffmpeg', '-y', '-ss', str(offset), '-i', path, '-c', 'copy', resume_path],
                    capture_output=True, timeout=20)
                if result.returncode != 0 or not os.path.exists(resume_path):
                    return None
            except Exception:
                return None
            remaining = push_paths[i + 1:]
            return (['shows.flush_and_skip', f'shows.push {resume_path}']
                    + [f'shows.push {p}' for p in remaining])
        cursor += dur
    return None  # resume point is beyond all available content


def trigger_show(show, resume_from_seconds=None):
    """Push show content to Liquidsoap shows queue.

    Album show (ערב של אלבומים):
      Jingle → Album1 tracks → Jingle → Album2 tracks → … → AlbumN tracks → Jingle

    Regular show:
      Jingle → show file → Jingle

    Always flushes the queue first so shows start exactly on their scheduled time,
    even if a previous show is still playing (e.g. a recovery episode).

    resume_from_seconds: if set, skip the first N seconds of the show's full
    playback sequence instead of starting from the beginning — used to recover
    a show that should already be airing (e.g. the server rebooted mid-broadcast
    and Liquidsoap's in-memory queue was lost) without replaying it from scratch
    or silently ceding the slot to Rocky. See scheduler_loop's trigger section.
    """
    # Flush any remaining items from the previous show so this one starts immediately
    cmds = ['shows.flush_and_skip']
    all_tracks = []

    albums         = show.get('albums')
    playlist_files = show.get('playlist_files')
    if albums:
        # ── Album evening: jingle before each album, final jingle at end ──────
        for album_idx, album_tracks in enumerate(albums):
            existing = [f for f in album_tracks if f and os.path.exists(f)]
            if not existing:
                print(f"[Scheduler] WARNING: Album {album_idx + 1} has no files, skipping")
                continue
            j = get_random_jingle()
            if j and os.path.exists(j):
                cmds.append(f"shows.push {j}")
            for f in existing:
                cmds.append(f"shows.push {f}")
                all_tracks.append(f)
        # Final jingle after last album
        j_end = get_random_jingle()
        if j_end and os.path.exists(j_end):
            cmds.append(f"shows.push {j_end}")
    elif playlist_files is not None or show.get('palash_files') is not None:
        # ── Playlist show: jingle → מקום 20…1 (with announcements) → פל"ש 1…5 → jingle ──
        is_matzad   = show.get('show_key') == 'matzad_harok'
        slots       = show.get('playlist_slots') or []
        pl_files    = playlist_files or []
        pa_existing = [f for f in (show.get('palash_files') or []) if f and os.path.exists(f)]

        # Pair each path with its slot number; keep only existing files; sort descending (20 first)
        pl_pairs = sorted(
            [(slots[i] if i < len(slots) else (i + 1), f)
             for i, f in enumerate(pl_files) if f and os.path.exists(f)],
            key=lambda x: x[0], reverse=True
        )

        if not pl_pairs and not pa_existing:
            print(f"[Scheduler] ERROR: No playlist tracks found for '{show['name']}'")
            return False

        if is_matzad:
            # ── מצעד: iterate slots 20→1, insert פל"ש at defined positions ──
            pina_file    = os.path.join(MITZAD_DIR, "הפינה לשיפוטכם.mp3")
            jingle_file  = os.path.join(MITZAD_DIR, MATZAD_OPENING_JINGLE)
            slot_to_file = {slot: f for slot, f in pl_pairs}
            badges_list  = show.get('playlist_badges') or []
            # Opening jingle (מצעד שבועי)
            if os.path.exists(jingle_file):
                cmds.append(f"shows.push {jingle_file}")
            for slot_num in range(20, 0, -1):
                # Replay the מצעד שבועי jingle before מקום 10
                if slot_num == 10 and os.path.exists(jingle_file):
                    cmds.append(f"shows.push {jingle_file}")
                f = slot_to_file.get(slot_num)
                if f:
                    makaom = get_makaom_file(slot_num)
                    if makaom:
                        cmds.append(f"shows.push {makaom}")
                    # Badge jingles: after MAKAOM, before the song
                    slot_idx     = slot_num - 1   # 0-based index into badges_list
                    slot_badges  = badges_list[slot_idx] if slot_idx < len(badges_list) else []
                    for badge in slot_badges:
                        badge_fname = MATZAD_BADGE_FILES.get(badge)
                        if badge_fname:
                            badge_path = os.path.join(MITZAD_DIR, badge_fname)
                            if os.path.exists(badge_path):
                                cmds.append(f"shows.push {badge_path}")
                    cmds.append(f"shows.push {f}")
                # Insert פל"ש after this slot if defined
                palash_idx = MATZAD_PALASH_AFTER.get(slot_num)
                if palash_idx is not None and palash_idx < len(pa_existing):
                    if os.path.exists(pina_file):
                        cmds.append(f"shows.push {pina_file}")
                    cmds.append(f"shows.push {pa_existing[palash_idx]}")
            # Closing random jingle — marks the Mitsad's end before Rocky resumes
            # (the other show types already end with one)
            j_end = get_random_jingle()
            if j_end and os.path.exists(j_end):
                cmds.append(f"shows.push {j_end}")
            all_tracks = list(slot_to_file.values()) + pa_existing
        else:
            # ── Regular playlist show ─────────────────────────────────────────
            j1 = get_random_jingle()
            if j1 and os.path.exists(j1):
                cmds.append(f"shows.push {j1}")
            for slot_num, f in pl_pairs:
                cmds.append(f"shows.push {f}")
            for f in pa_existing:
                cmds.append(f"shows.push {f}")
            j2 = get_random_jingle()
            if j2 and os.path.exists(j2):
                cmds.append(f"shows.push {j2}")
            all_tracks = [f for _, f in pl_pairs] + pa_existing
    else:
        # ── Regular single-file show: jingle → show → jingle ─────────────────
        j1 = get_random_jingle()
        j2 = get_random_jingle()
        show_file = show.get('file_path', '')
        if not show_file or not os.path.exists(show_file):
            print(f"[Scheduler] ERROR: Show file not found: {show_file}")
            return False
        if j1 and os.path.exists(j1):
            cmds.append(f"shows.push {j1}")
        cmds.append(f"shows.push {show_file}")
        if j2 and os.path.exists(j2):
            cmds.append(f"shows.push {j2}")
        all_tracks = [show_file]

    if not all_tracks:
        print(f"[Scheduler] ERROR: No playable tracks found for '{show['name']}'")
        return False

    if resume_from_seconds and resume_from_seconds > 0:
        new_cmds = _rewrite_cmds_for_resume(cmds, resume_from_seconds)
        if new_cmds is None:
            print(f"[Scheduler] Resume point (+{resume_from_seconds:.0f}s) is beyond "
                  f"'{show['name']}'s full runtime — nothing left to resume into", flush=True)
            # Distinct from a normal False: this is definitive (elapsed time only
            # grows, so retrying later can't help) — the caller treats None as
            # "give up on airing this live, but still let WP/rerun proceed as if
            # it had" instead of retrying every scheduler tick forever.
            return None
        cmds = new_cmds
        print(f"[Scheduler] Resuming '{show['name']}' at +{resume_from_seconds:.0f}s "
              f"(missed the normal trigger window — likely a server reboot mid-show)", flush=True)

    print(f"[Scheduler] Pushing {len(cmds)} items to queue for '{show['name']}'")
    for cmd in cmds:
        print(f"  {cmd}")

    resp = lq_send(cmds)
    success = "ERROR" not in resp
    print(f"[Scheduler] Result: {resp.strip()[:200]}")

    if success:
        total_duration = sum(get_audio_duration(f) for f in all_tracks)
        show['delete_after'] = (datetime.now() + timedelta(seconds=total_duration + 600)).isoformat()

    return success

# ─── Background scheduler ─────────────────────────────────────────────────────

_podbean_token_cache = {'token': None, 'expires': 0.0}

def _get_podbean_access_token():
    """Return a cached Podbean OAuth2 client-credentials token."""
    now = time.time()
    if _podbean_token_cache['token'] and now < _podbean_token_cache['expires'] - 60:
        return _podbean_token_cache['token']
    if not PODBEAN_CLIENT_ID or not PODBEAN_CLIENT_SECRET:
        return None
    try:
        resp = _requests.post(
            'https://api.podbean.com/v1/oauth/token',
            data={'grant_type': 'client_credentials'},
            auth=(PODBEAN_CLIENT_ID, PODBEAN_CLIENT_SECRET),
            timeout=15
        )
        data = resp.json()
        token = data.get('access_token')
        expires_in = data.get('expires_in', 3600)
        if token:
            _podbean_token_cache['token']   = token
            _podbean_token_cache['expires'] = now + expires_in
        return token
    except Exception as e:
        print(f"[Podbean] Token error: {e}", flush=True)
        return None

def _get_podbean_media_url(podbean_permalink: str) -> str:
    """Given a Podbean episode permalink URL, return the direct CDN audio URL.
    Searches recent episodes (up to 100) for a permalink match.
    Returns None if not found or credentials unavailable."""
    if not podbean_permalink:
        return None
    token = _get_podbean_access_token()
    if not token:
        return None
    needle = podbean_permalink.rstrip('/')
    try:
        for offset in range(0, 100, 20):
            resp = _requests.get(
                'https://api.podbean.com/v1/episodes',
                params={'access_token': token, 'limit': 20, 'offset': offset},
                timeout=15
            )
            episodes = resp.json().get('episodes', [])
            if not episodes:
                break
            for ep in episodes:
                if ep.get('permalink_url', '').rstrip('/') == needle:
                    return ep.get('media_url')
    except Exception as e:
        print(f"[Podbean] media_url lookup error: {e}", flush=True)
    return None


def _get_latest_podbean_episode_for_show(show_name: str, random_choice: bool = False,
                                         broadcaster: str = '', max_scan: int = 300,
                                         return_all: bool = False) -> tuple:
    """Search Podbean for episode(s) whose title contains show_name.
    Searches up to 300 episodes with NO recency filter — so old episodes are found too.

    By default returns the single most recent match (media_url, episode_title) —
    used when we need a SPECIFIC/correct episode (e.g. backfilling a missing WP
    podbean_link for an episode that actually aired).

    If random_choice=True, collects every match across the full search instead of
    stopping at the first, then returns one picked uniformly at random — used for
    auto-rerun, so a missed upload doesn't always replay the same latest episode.

    Returns (None, None) if nothing matched."""
    token = _get_podbean_access_token()
    if not token:
        return None, None
    name_lower = show_name.strip().lower()
    matches = []
    try:
        for offset in range(0, max_scan, 20):
            resp = _requests.get(
                'https://api.podbean.com/v1/episodes',
                params={'access_token': token, 'limit': 20, 'offset': offset},
                timeout=15
            )
            episodes = resp.json().get('episodes', [])
            if not episodes:
                break
            for ep in episodes:
                title = ep.get('title', '')
                if name_lower in title.lower():
                    # Shows that several hosts share (e.g. זה רוק פורטה) must only
                    # replay an episode of the SAME host (2026-11-23).
                    if broadcaster and broadcaster.strip().lower() not in title.lower():
                        continue
                    media_url = ep.get('media_url')
                    if media_url:
                        if not random_choice and not return_all:
                            print(f"[Podbean] Found episode for '{show_name}': {title}", flush=True)
                            return media_url, title
                        matches.append((media_url, title))
    except Exception as e:
        print(f"[Podbean] episode lookup error for '{show_name}': {e}", flush=True)
        if return_all:
            return matches
        return None, None
    if return_all:
        return matches
    if random_choice and matches:
        media_url, title = random.choice(matches)
        print(f"[Podbean] Randomly picked 1 of {len(matches)} past episodes for "
              f"'{show_name}': {title}", flush=True)
        return media_url, title
    return None, None


AUTORERUN_RECENT_FILE = f"{RADIO_DIR}/autorerun_recent.json"
_AUTORERUN_AVOID_LAST = 3   # never repeat any of the last N auto-rerun picks of a show (if the pool allows)

def _ep_key(url: str) -> str:
    """Stable identity of an episode file: last path segment of its media URL, lowercased."""
    return (url or '').split('?')[0].rstrip('/').rsplit('/', 1)[-1].lower()

def _wp_episode_pool(show_cfg, broadcaster_filter: str = '') -> list:
    """Every published WP episode of this show (by Show term) that has a Podbean media link.
    Catches episodes whose Podbean title does not contain the show name, or that are
    older than the Podbean scan window. Returns [(media_url, title), ...]."""
    import base64
    if not WP_USERNAME or not WP_APP_PASS:
        return []
    try:
        term = int(show_cfg.get('wp_show_id') or _WP_SHOW_IDS.get(show_cfg['name']) or 0)
    except (TypeError, ValueError):
        term = 0
    if not term:
        return []
    creds = base64.b64encode(f"{WP_USERNAME}:{WP_APP_PASS}".encode()).decode()
    out = []
    try:
        for page in range(1, 6):
            r = _requests.get(f"{WP_URL.rstrip('/')}/wp-json/wp/v2/episodes",
                              params={'shows': term, 'per_page': 100, 'page': page,
                                      'status': 'publish', 'context': 'edit'},
                              headers={'Authorization': f'Basic {creds}'}, timeout=30)
            if r.status_code != 200:
                break
            rows = r.json()
            if not rows:
                break
            for e in rows:
                url = (((e.get('acf') or {}).get('podbean_link') if isinstance(e.get('acf'), dict) else '')
                       or (e.get('meta') or {}).get('podbean_link') or '').strip()
                title = ((e.get('title') or {}).get('raw') or (e.get('title') or {}).get('rendered') or '')
                if not url.lower().startswith('http') or '.mp3' not in url.lower():
                    continue
                if broadcaster_filter and broadcaster_filter.strip().lower() not in title.lower():
                    continue
                out.append((url, title))
            if len(rows) < 100:
                break
    except Exception as e:
        print(f"[AutoRerun] WP episode pool error for '{show_cfg['name']}': {e}", flush=True)
    return out

def _pick_rerun_episode(show_cfg, broadcaster_filter: str = '') -> tuple:
    """Pick a past episode for an unfilled slot of ANY show: uniformly at random from the
    union of Podbean title matches and the show's WP episodes, excluding the last few picks
    for this show so the same episode is not replayed week after week.
    Returns (media_url, title, pool_size) or (None, None, 0)."""
    show_name, show_key = show_cfg['name'], show_cfg['key']
    pool = {}
    for url, title in _get_latest_podbean_episode_for_show(
            show_name, broadcaster=broadcaster_filter, max_scan=600, return_all=True):
        pool.setdefault(_ep_key(url), (url, title))
    for url, title in _wp_episode_pool(show_cfg, broadcaster_filter):
        pool.setdefault(_ep_key(url), (url, title))
    if not pool:
        return None, None, 0
    try:
        recent = json.load(open(AUTORERUN_RECENT_FILE)).get(show_key, [])
    except Exception:
        recent = []
    avoid = set(recent[-_AUTORERUN_AVOID_LAST:]) if len(pool) > 1 else set()
    if len(avoid) >= len(pool):                      # pool smaller than the memory: only avoid the very last
        avoid = set(recent[-1:])
    choices = [v for k, v in pool.items() if k not in avoid] or list(pool.values())
    url, title = random.choice(choices)
    try:
        try:
            allr = json.load(open(AUTORERUN_RECENT_FILE))
        except Exception:
            allr = {}
        allr[show_key] = (recent + [_ep_key(url)])[-10:]
        tmp = AUTORERUN_RECENT_FILE + '.tmp'
        json.dump(allr, open(tmp, 'w'))
        os.replace(tmp, AUTORERUN_RECENT_FILE)
    except Exception as e:
        print(f"[AutoRerun] could not record recent pick: {e}", flush=True)
    print(f"[AutoRerun] '{show_name}': picked '{title}' at random from {len(pool)} past episodes "
          f"(excluded {len(avoid)} recent)", flush=True)
    return url, title, len(pool)


def _create_wp_post_direct(show) -> tuple:
    """Create a WordPress episode post directly via REST API (no audio re-upload).
    Used when the uploader's WP call failed but Podbean succeeded, or as a fallback
    at trigger time when no wp_post_id exists.
    Returns (success: bool, wp_post_id: int|None)."""
    import base64
    if not WP_USERNAME or not WP_APP_PASS:
        print("[WP-Direct] Credentials not set — skipping direct WP creation", flush=True)
        return False, None
    try:
        show_cfg = next((s for s in SHOW_SCHEDULE if s['key'] == show.get('show_key')), None)
        if not show_cfg:
            print(f"[WP-Direct] Unknown show_key: {show.get('show_key')}", flush=True)
            return False, None
        if show_cfg.get('no_wp'):
            print(f"[WP-Direct] Skipping WP post for '{show_cfg['name']}' (no_wp=True)", flush=True)
            return False, None
        show_name  = show_cfg['name']
        broadcaster = (show.get('broadcaster') or show_cfg.get('broadcaster', ''))
        broadcast_dt = datetime.fromisoformat(show['scheduled_time'])
        date_str   = broadcast_dt.strftime('%Y-%m-%d')   # YYYY-MM-DD
        d, m, y    = broadcast_dt.strftime('%d'), broadcast_dt.strftime('%m'), broadcast_dt.strftime('%Y')
        fmt_date   = f"{d}/{m}/{y[2:]}"                  # DD/MM/YY for title
        episode_num      = show.get('episode_num', '')
        episode_subtitle = show.get('episode_subtitle', '')
        title = _compose_episode_title(show_name, episode_num, episode_subtitle, broadcaster, fmt_date, show.get('season', ''))

        playlist = show.get('description', '')
        content  = '\n'.join([
            f'<strong>Show:</strong> {show_name}',
            f'<strong>Episode:</strong> {episode_num}',
            f'<strong>Broadcaster:</strong> {broadcaster}',
            f'<strong>Date:</strong> {fmt_date}',
            '',
            '<strong>Playlist:</strong>',
            playlist.replace('\n', '<br/>')
        ])

        # Publish time: same logic as _do_podbean_wp_upload
        if show_cfg.get('day') is None and show_cfg.get('upload_time'):
            _uh, _um = map(int, show_cfg['upload_time'].split(':'))
            pub_dt = broadcast_dt.replace(hour=_uh, minute=_um, second=0, microsecond=0)
        else:
            pub_dt = broadcast_dt
        now_ts  = int(datetime.now().timestamp())
        pub_ts  = int(pub_dt.timestamp())
        status  = 'future' if pub_ts > now_ts + 60 else 'publish'

        body = {'title': title, 'content': content, 'status': status}
        if status == 'future':
            # pub_dt is a naive local-time datetime; convert to UTC before sending as date_gmt
            body['date_gmt'] = datetime.utcfromtimestamp(pub_dt.timestamp()).strftime('%Y-%m-%dT%H:%M:%S')

        _slug_new = _wp_episode_slug(show_name, broadcaster, broadcast_dt)
        if _slug_new:
            body['slug'] = _slug_new

        featured = _WP_FEATURED_IMAGES.get(show_name)
        if featured:
            body['featured_media'] = featured

        # Show taxonomy — prefer hardcoded map over the (often empty) wp_show_id field
        show_tax_id = _WP_SHOW_IDS.get(show_name) or (int(show_cfg['wp_show_id']) if show_cfg.get('wp_show_id') else None)
        if show_tax_id:
            body['shows'] = [show_tax_id]

        # Broadcasters taxonomy
        bc_tax_id = _WP_BROADCASTER_IDS.get((broadcaster or '').strip())
        if bc_tax_id:
            body['broadcasters'] = [bc_tax_id]

        # podbean_link must be the direct CDN audio URL (not the episode page URL)
        # so the WP theme can embed the audio player.
        podbean_permalink = show.get('podbean_url', '')
        media_url = _get_podbean_media_url(podbean_permalink) if podbean_permalink else None
        body['acf'] = {
            'date': date_str.replace('-', ''),   # YYYYMMDD
        }
        if media_url:
            body['acf']['podbean_link'] = media_url
        elif podbean_permalink:
            # Fallback: store permalink — better than nothing, but audio player won't work
            body['acf']['podbean_link'] = podbean_permalink
            print(f"[WP-Direct] Warning: using permalink as podbean_link (media_url lookup failed)", flush=True)

        creds = base64.b64encode(f"{WP_USERNAME}:{WP_APP_PASS}".encode()).decode()
        headers = {'Authorization': f'Basic {creds}', 'Content-Type': 'application/json'}
        resp = _requests.post(
            f"{WP_URL}/wp-json/wp/v2/episodes",
            json=body, headers=headers, timeout=30
        )
        if resp.status_code in (200, 201):
            data = resp.json()
            wp_id = data.get('id')
            link  = data.get('link', '')
            wp_post_status = data.get('status', '')
            print(f"[WP-Direct] Created post {wp_id} → {link} (status={wp_post_status})", flush=True)
            # If the post was created as 'future', mark the schedule entry so
            # _check_wp_posts can flip it to 'publish' once air time passes.
            if wp_post_status == 'future':
                try:
                    with _schedule_lock:
                        sched = load_schedule()
                        for _s in sched:
                            if _s.get('id') == show.get('id'):
                                _s['wp_future_pending'] = True
                                break
                        save_schedule(sched)
                except Exception as _fe:
                    print(f"[WP-Direct] Could not set wp_future_pending: {_fe}", flush=True)
            # ── Post-creation verification (60s delay to let WP settle) ────────
            _v_wp_id   = wp_id
            _v_name    = show_name
            _v_bcast   = broadcast_dt
            _v_podbean = podbean_permalink or ''
            def _run_direct_verify():
                time.sleep(60)
                _verify_and_fix_wp_post(_v_wp_id, _v_name, _v_bcast, _v_podbean)
            threading.Thread(target=_run_direct_verify, daemon=True).start()
            return True, wp_id
        else:
            print(f"[WP-Direct] HTTP {resp.status_code}: {resp.text[:300]}", flush=True)
            return False, None
    except Exception as e:
        print(f"[WP-Direct] Error: {e}", flush=True)
        return False, None


# Shows whose titles carry a season: "<name> - עונה S פרק E - <broadcaster> DD/MM/YY"
_SEASON_SHOWS = {'rakevet_laila': '4', 'ptzaim_haludim': '1'}   # key -> default season shown in the upload form

def _compose_episode_title(show_name, episode_num='', episode_subtitle='', broadcaster='', fmt_date='', season=''):
    season = str(season or '').strip()
    episode_num = str(episode_num or '').strip()
    if season:
        head = f"{show_name} - עונה {season}"
        if episode_num:
            head += f" פרק {episode_num}"
        parts = [head]
    else:
        parts = [show_name]
        if episode_num:
            parts.append(episode_num)
    if episode_subtitle:
        parts.append(f"- {episode_subtitle}")
    parts.append(f"- {broadcaster} {fmt_date}" if broadcaster else f"- {fmt_date}")
    return ' '.join(p for p in parts if p)

def _verify_and_fix_wp_post(wp_post_id: int, show_name: str, broadcast_dt, podbean_url: str = '',
                             episode_subtitle: str = '', broadcaster: str = '',
                             episode_num: str = '', season: str = '') -> bool:
    """Check a WP episode post for missing required fields and auto-fix what we can.
    Returns True if all fields OK (or fixed), False if anything remains broken."""
    import base64 as _b64_v
    if not WP_USERNAME or not WP_APP_PASS or not wp_post_id:
        return False
    # Normalise show_name: if it carries a broadcaster suffix ("ShowName — Broadcaster")
    # strip it so _WP_SHOW_IDS / _WP_FEATURED_IMAGES lookups work correctly.
    _canon_name = show_name
    if ' — ' in show_name or ' - ' in show_name:
        _sep = ' — ' if ' — ' in show_name else ' - '
        _base = show_name.split(_sep)[0].strip()
        if _base in _WP_SHOW_IDS or _base in _WP_FEATURED_IMAGES:
            _canon_name = _base
    show_name = _canon_name   # use canonical name for all lookups below
    # Skip WP verification for shows that should never have a WP post
    _scfg_v = next((s for s in SHOW_SCHEDULE if s['name'] == show_name), None)
    if _scfg_v and _scfg_v.get('no_wp'):
        print(f"[WP-Verify] Skipping verification for '{show_name}' (no_wp=True)", flush=True)
        return True
    try:
        _creds = _b64_v.b64encode(f"{WP_USERNAME}:{WP_APP_PASS}".encode()).decode()
        _hdrs  = {'Authorization': f'Basic {_creds}', 'Content-Type': 'application/json'}

        # ── 1. Fetch current post state ──────────────────────────────────────────
        resp = _requests.get(f"{WP_URL}/wp-json/wp/v2/episodes/{wp_post_id}",
                             headers=_hdrs, timeout=15)
        if resp.status_code != 200:
            print(f"[WP-Verify] Could not fetch post {wp_post_id}: HTTP {resp.status_code}", flush=True)
            return False
        post = resp.json()
        acf  = post.get('acf', {}) or {}

        fixes = {}   # accumulated PATCH payload
        issues = []  # human-readable list for logging

        # ── 2. status: must be 'publish' once broadcast time has passed ──────────
        if post.get('status') == 'future' and broadcast_dt and broadcast_dt <= datetime.now():
            fixes['status'] = 'publish'
            issues.append('status=future→publish')

        # ── 3. featured_media ────────────────────────────────────────────────────
        if not post.get('featured_media'):
            fi = _WP_FEATURED_IMAGES.get(show_name)
            if fi:
                fixes['featured_media'] = fi
                issues.append(f'featured_media={fi}')

        # ── 4. shows taxonomy ────────────────────────────────────────────────────
        if not post.get('shows'):
            sid = _WP_SHOW_IDS.get(show_name)
            if sid:
                fixes['shows'] = [sid]
                issues.append(f'shows=[{sid}]')

        # ── 5. ACF date ──────────────────────────────────────────────────────────
        if not acf.get('date') and broadcast_dt:
            if 'acf' not in fixes:
                fixes['acf'] = {}
            fixes['acf']['date'] = broadcast_dt.strftime('%Y%m%d')
            issues.append(f'date={broadcast_dt.strftime("%Y%m%d")}')

        # ── 6. podbean_link ──────────────────────────────────────────────────────
        if not acf.get('podbean_link'):
            media_url = None
            # Try resolving from the passed podbean permalink first
            if podbean_url and podbean_url.startswith('http'):
                media_url = _get_podbean_media_url(podbean_url) if 'podbean.com' in podbean_url else None
                if not media_url and podbean_url.startswith('https://mcdn.podbean.com'):
                    media_url = podbean_url   # already a CDN URL
            # Fallback: search Podbean API by show name
            if not media_url:
                media_url, _ep_title = _get_latest_podbean_episode_for_show(show_name)
            if media_url:
                if 'acf' not in fixes:
                    fixes['acf'] = {}
                fixes['acf']['podbean_link'] = media_url
                issues.append(f'podbean_link set')
            else:
                issues.append('podbean_link MISSING (Podbean lookup failed)')

        # ── 7. title — rebuild if episode_subtitle is set but missing from title, or a season is set but missing ──
        if (episode_subtitle or season) and broadcast_dt:
            _fmt_date       = broadcast_dt.strftime('%d/%m/%y')
            _expected_title = _compose_episode_title(show_name, episode_num, episode_subtitle, broadcaster, _fmt_date, season)
            _current_title  = (post.get('title') or {}).get('raw', '')
            if (episode_subtitle and episode_subtitle not in _current_title) or (season and 'עונה' not in _current_title):
                fixes['title'] = _expected_title
                issues.append(f'title updated with subtitle/season')

        # ── 8. slug — set canonical prefix-DDMMYY if it looks wrong ─────────────
        if broadcast_dt:
            _expected_slug = _wp_episode_slug(show_name, broadcaster, broadcast_dt)
            if _expected_slug:
                _current_slug  = post.get('slug', '')
                if _current_slug != _expected_slug:
                    fixes['slug'] = _expected_slug
                    issues.append(f'slug={_expected_slug}')

        if not fixes:
            print(f"[WP-Verify] Post {wp_post_id} ({show_name}): all fields OK ✓", flush=True)
            return True

        # ── 9. Apply fixes in one PATCH ──────────────────────────────────────────
        patch = _requests.post(f"{WP_URL}/wp-json/wp/v2/episodes/{wp_post_id}",
                               json=fixes, headers=_hdrs, timeout=20)
        if patch.status_code in (200, 201):
            print(f"[WP-Verify] Post {wp_post_id} ({show_name}): fixed [{', '.join(issues)}] ✓", flush=True)
            return 'podbean_link MISSING' not in ' '.join(issues)
        else:
            print(f"[WP-Verify] Post {wp_post_id}: PATCH failed HTTP {patch.status_code}: {patch.text[:200]}", flush=True)
            return False
    except Exception as e:
        print(f"[WP-Verify] Post {wp_post_id} error: {e}", flush=True)
        return False


def _do_podbean_wp_upload(show):
    """POST show file + metadata to the uploader server for Podbean & WordPress."""
    # Use NAS copy only when fully written (nas_ready=True); otherwise use local file.
    # This prevents sending a half-written NAS file when _move_to_nas races with upload.
    nas   = show.get('nas_path', '')
    local = show.get('file_path', '')
    if show.get('nas_ready') and nas and os.path.exists(nas):
        file_path = nas
    elif local and os.path.exists(local):
        file_path = local
    elif nas and os.path.exists(nas):
        file_path = nas   # last resort: nas exists but nas_ready not set
    else:
        print(f"[Upload] File not found: nas={nas} local={local}", flush=True)
        return False, None, None
    show_cfg = next((s for s in SHOW_SCHEDULE if s['key'] == show.get('show_key')), None)
    if not show_cfg:
        print(f"[Upload] Unknown show_key: {show.get('show_key')}", flush=True)
        return False, None, None
    broadcast_dt = datetime.fromisoformat(show['scheduled_time'])
    # broadcaster is required by the uploader; fall back to show's fixed host if set,
    # otherwise leave blank (do NOT fall back to show name — that corrupts the WP field)
    _FIXED_HOSTS = {
        'zifim':        'אחיעד לוק',
        'black_parade': 'מתן בכור',
        'pascal':       'שיר אסולין',
        'hashulter':    'דוד שאבי',
        'on_air':       'רועי קופרמן',
        'oy_vavoy':     'יותם "דפיילר" אבני',
        'haachot':      'אפרת קוטגרו',
        'on_the_mend':  'נופר נירן',
        'shabi':        'דוד שאבי',
        'forte':        'אחיעד לוק',
        'beat_on':      'יובל ביטון',
        'stage_dive':   'עדן גולן',
        'time_warp':    'רועי קופרמן',
        'breakdown':    'עדן גולן',
        'singles':      'יובל ביטון',
        'rocktrip':     'אלעד אביגן',
        'matzad_harok': 'ערן הר-פז',
    }
    broadcaster = (show.get('broadcaster')
                   or show_cfg.get('broadcaster', '')
                   or _FIXED_HOSTS.get(show_cfg['key'], ''))
    # Always publish immediately at upload time — never create WP/Podbean posts as
    # 'future'. Using broadcast_dt in the past caused WP to create posts in 'future'
    # status (since broadcast_dt > now), which then clears the shows taxonomy on flip.
    publish_ts = str(int(datetime.now().timestamp()))
    # ── Convert WAV → MP3 before upload to avoid huge files timing out ──────────
    upload_path   = file_path
    upload_name   = show.get('original_name', 'show.mp3')
    _tmp_mp3      = None
    if file_path.lower().endswith('.wav'):
        _tmp_mp3 = file_path[:-4] + '_upload.mp3'
        try:
            print(f"[Upload] Converting WAV→MP3 for upload: {os.path.basename(file_path)}", flush=True)
            _conv = subprocess.run(
                ['ffmpeg', '-y', '-i', file_path, '-codec:a', 'libmp3lame',
                 '-qscale:a', '2', '-ar', '44100', '-ac', '2', _tmp_mp3],
                capture_output=True, timeout=600
            )
            if _conv.returncode == 0 and os.path.exists(_tmp_mp3):
                upload_path = _tmp_mp3
                upload_name = os.path.splitext(upload_name)[0] + '.mp3'
                print(f"[Upload] Converted to MP3: {os.path.getsize(_tmp_mp3)//1024//1024}MB", flush=True)
            else:
                print(f"[Upload] WAV→MP3 conversion failed, using original WAV", flush=True)
                _tmp_mp3 = None
        except Exception as _ce:
            print(f"[Upload] WAV→MP3 conversion error: {_ce} — using original WAV", flush=True)
            _tmp_mp3 = None
    try:
        with open(upload_path, 'rb') as f:
            files  = {'audioFile': (upload_name, f, 'audio/mpeg')}
            data   = {
                'showName':        show_cfg['name'],
                'broadcaster':     broadcaster,
                'date':            broadcast_dt.strftime('%Y-%m-%d'),
                'scheduleTime':    broadcast_dt.strftime('%H:%M'),
                'episodeNumber':   show.get('episode_num', ''),
                'playlist':        show.get('description', ''),
                'publishTimestamp': publish_ts,
                'wpShowId':        str(_WP_SHOW_IDS.get(show_cfg['name'], '')) or show_cfg.get('wp_show_id', ''),
                'wpBroadcasterId': str(_WP_BROADCASTER_IDS.get((broadcaster or '').strip(), '') or ''),
                'scheduleToSam':   '0',
                'samOnly':         '0',
                'skipWP':          '1' if (show.get('skip_wp') or show_cfg.get('no_wp')) else '0',
            }
            resp = _requests.post(
                UPLOADER_URL, files=files, data=data, timeout=600, stream=True,
                cookies={'auth': _UPLOADER_AUTH}
            )
            if resp.status_code != 200:
                print(f"[Upload] HTTP {resp.status_code} from uploader: {resp.text[:300]}", flush=True)
                return False, None, None
            wp_post_id  = None
            podbean_url = None
            had_error   = False
            for line in resp.iter_lines():
                if line:
                    try:
                        msg = json.loads(line).get('message', '')
                        print(f"[Upload] {msg}", flush=True)
                        if msg.startswith('ERROR:'):
                            had_error = True
                        # Parse Podbean URL + WP post ID from SCHEDULED or SUCCESS line
                        # Format: "SCHEDULED:podbeanUrl|timestamp|wpPostId"
                        #      or "SUCCESS:Episode published! URL: podbeanUrl|wpPostId"
                        for prefix in ('SCHEDULED:', 'SUCCESS:'):
                            if msg.startswith(prefix):
                                parts = msg[len(prefix):].split('|')
                                # SCHEDULED: parts[0]=url, parts[1]=ts, parts[2]=wpId
                                # SUCCESS:   parts[0]="Episode published! URL: url", parts[1]=wpId
                                raw_url = parts[0]
                                if raw_url.startswith('Episode published! URL: '):
                                    raw_url = raw_url[len('Episode published! URL: '):]
                                if raw_url.startswith('http'):
                                    podbean_url = raw_url.strip()
                                if len(parts) >= 3 and parts[2].isdigit():
                                    wp_post_id = int(parts[2])
                                elif len(parts) == 2 and parts[1].isdigit():
                                    wp_post_id = int(parts[1])
                    except Exception:
                        pass
            if had_error:
                return False, None, None
        return True, wp_post_id, podbean_url
    except Exception as e:
        print(f"[Upload] Error: {e}", flush=True)
        return False, None, None
    finally:
        # Clean up temp MP3 if we created one
        if _tmp_mp3 and os.path.exists(_tmp_mp3):
            try:
                os.remove(_tmp_mp3)
            except Exception:
                pass

_WA_GROUP_SHOWS  = '972547464415-1621406038@g.us'  # הודעות וקישורים זה רוק
_WA_GROUP_MATZAD = '972523434878-1563868107@g.us'  # מצעד שבועי
_WA_GROUP_LISTENERS_DJS = '972523434878-1572274826@g.us'  # מאזיני ושדרני רדיו זה רוק
_WA_GROUP_MIFGASHIM     = '972558817101-1602873938@g.us'  # מפגשים

def _notify_whatsapp_matzad(show, podbean_url=''):
    """Fire-and-forget: notify the 'מצעד שבועי' WhatsApp group who is presenting
    this week's מצעד. Fires when the מצעד episode is queued (independent of any
    Podbean upload). Just announces the broadcaster + date."""
    try:
        broadcaster = (show.get('broadcaster') or '').strip() or 'ערן הר-פז'
        try:
            date_str = datetime.fromisoformat(show['scheduled_time']).strftime('%d/%m/%y')
        except Exception:
            date_str = ''
        ep = (show.get('episode_num') or '').strip()
        title = 'מצעד הרוק של ישראל'
        if ep:
            title += f' {ep}'
        # Resolve the episode permalink to the DIRECT MCDN MP3 URL (the group wants
        # the raw .mp3 file link, not the episode page).
        mp3 = podbean_url
        if podbean_url and 'mcdn.podbean.com' not in podbean_url:
            try:
                resolved = _get_podbean_media_url(podbean_url)
                if resolved:
                    mp3 = resolved
            except Exception as _re:
                print(f"[WA-Matzad] media-url resolve failed: {_re}", flush=True)
        message = f"🎶 {title} {date_str}\nבהגשת: {broadcaster}".strip()
        if mp3:
            message += f"\n{mp3}"
        _requests.post(
            'http://127.0.0.1:7733/send',
            json={'to': _WA_GROUP_MATZAD, 'message': message},
            timeout=10,
        )
        print(f"[WA-Matzad] Sent to מצעד שבועי group ({broadcaster}{' + MP3' if mp3 else ''})", flush=True)
    except Exception as e:
        print(f"[WA-Matzad] Failed: {e}", flush=True)

def _notify_whatsapp_upload(show, wp_post_id):
    """Fire-and-forget: send WP show link to WhatsApp group via local bridge."""
    try:
        name = show.get('name', 'שידור חדש')

        wp_link = None
        if wp_post_id and WP_USERNAME and WP_APP_PASS:
            import base64 as _b64wa
            _creds = _b64wa.b64encode(f"{WP_USERNAME}:{WP_APP_PASS}".encode()).decode()
            try:
                _r = _requests.get(
                    f"{WP_URL}/wp-json/wp/v2/episodes/{wp_post_id}",
                    headers={'Authorization': f'Basic {_creds}'},
                    timeout=10,
                )
                if _r.ok:
                    wp_link = _r.json().get('link')
            except Exception:
                pass

        title = _make_show_title(show)
        parts = [f"🎙️  {title}"]
        if wp_link:
            parts.append(wp_link)
        message = '\n'.join(parts)
        _requests.post(
            'http://127.0.0.1:7733/send',
            json={'to': _WA_GROUP_SHOWS, 'message': message},
            timeout=10,
        )
        print(f"[WA-Notify] Sent for '{name}'", flush=True)
    except Exception as e:
        print(f"[WA-Notify] Failed: {e}", flush=True)


def _upload_and_mark_done(show_id):
    """Run upload in background thread; update schedule with result (success or retry)."""
    with _schedule_lock:
        schedule = load_schedule()
    show = next((s for s in schedule if s.get('id') == show_id), None)
    if not show:
        print(f"[Upload] Show {show_id} not found in schedule", flush=True)
        return
    success, wp_post_id, podbean_url = _do_podbean_wp_upload(show)
    with _schedule_lock:
        schedule = load_schedule()
        for s in schedule:
            if s.get('id') == show_id:
                s['upload_in_progress'] = False
                if success:
                    s['upload_done'] = True
                    s['upload_done_at'] = datetime.now().isoformat()
                    if podbean_url:
                        s['podbean_url'] = podbean_url
                    if wp_post_id:
                        s['wp_post_id'] = wp_post_id
                        s.pop('wp_post_missing', None)  # clear flag if WP succeeded
                        # If the upload happened before the broadcast time, the WP post
                        # was created with status='future'. Mark it so _check_wp_posts
                        # can flip it to 'publish' once the air time passes.
                        try:
                            _bcast_dt = datetime.fromisoformat(s.get('scheduled_time', ''))
                            if _bcast_dt > datetime.now():
                                s['wp_future_pending'] = True
                        except Exception:
                            _bcast_dt = None
                        # ── Verify & auto-fix WP post fields (60s delay to let WP settle) ──
                        # Use canonical show name from SHOW_SCHEDULE (not schedule entry name
                        # which may include broadcaster suffix e.g. "פטרוק לילה — אלירן קטנוב")
                        _scfg_v = next((sc for sc in SHOW_SCHEDULE if sc['key'] == s.get('show_key')), None)
                        _verify_show_name    = _scfg_v['name'] if _scfg_v else s.get('name', '')
                        _verify_podbean      = podbean_url or ''
                        _verify_bcast        = _bcast_dt
                        _verify_wp_id        = wp_post_id
                        _verify_subtitle     = s.get('episode_subtitle', '')
                        _verify_broadcaster  = s.get('broadcaster') or (_scfg_v.get('broadcaster', '') if _scfg_v else '')
                        _verify_ep_num       = s.get('episode_num', '')
                        _verify_season       = s.get('season', '')
                        _wa_show = show
                        def _run_verify():
                            time.sleep(60)
                            # Verify (and auto-fix) the WP post. Retry a few times so a slow
                            # Podbean-link propagation doesn't permanently block the WhatsApp.
                            # _verify_and_fix_wp_post returns False if the post is wrong, the
                            # PATCH failed, or the podbean_link is still missing.
                            _verified = False
                            for _attempt in range(3):
                                _verified = _verify_and_fix_wp_post(
                                    _verify_wp_id, _verify_show_name, _verify_bcast, _verify_podbean,
                                    episode_subtitle=_verify_subtitle,
                                    broadcaster=_verify_broadcaster,
                                    episode_num=_verify_ep_num,
                                    season=_verify_season,
                                )
                                if _verified:
                                    break
                                time.sleep(60)
                            # WhatsApp fires ONLY after verification confirms the episode is on
                            # Podbean + WP correctly. This is tied to the UPLOAD event (this
                            # thread runs right after _do_podbean_wp_upload), never to air time.
                            if _verified:
                                _notify_whatsapp_upload(_wa_show, _verify_wp_id)
                            else:
                                print(f"[WA-Notify] Skipped for '{_wa_show.get('name')}' — "
                                      f"Podbean/WP verification did not pass after retries", flush=True)
                        threading.Thread(target=_run_verify, daemon=True).start()
                    elif show.get('show_key') == 'matzad_harok':
                        # מצעד is Podbean-only (no_wp). Notify the 'מצעד שבועי' group with
                        # the broadcaster + the Podbean link, now that the upload is done.
                        _ms_pb = podbean_url or s.get('podbean_url') or ''
                        _ms_show = show
                        threading.Thread(target=_notify_whatsapp_matzad,
                                         args=(_ms_show, _ms_pb), daemon=True).start()
                    else:
                        # Podbean OK but WP creation failed — flag for retry
                        s['wp_post_missing'] = True
                        print(f"[Upload] ⚠ WP post missing for '{show.get('name')}' — flagged for retry", flush=True)
                    print(f"[Upload] Complete: '{show.get('name')}' wp_post_id={wp_post_id}", flush=True)
                else:
                    attempts = s.get('upload_attempts', 0) + 1
                    s['upload_attempts'] = attempts
                    print(f"[Upload] Failed (attempt {attempts}): '{show.get('name')}'", flush=True)
                    if attempts >= 3:
                        s['upload_done'] = True   # give up after 3 failures
                        s['upload_failed'] = True
                break
        save_schedule(schedule)

def _make_show_title(show, broadcast_dt=None):
    """Build the episode title string, matching _create_wp_post_direct format.
    Falls back gracefully if show_cfg is not found."""
    show_cfg = next((s for s in SHOW_SCHEDULE if s['key'] == show.get('show_key')), None)
    show_name   = show_cfg['name'] if show_cfg else show.get('name', '')
    broadcaster = show.get('broadcaster') or (show_cfg.get('broadcaster', '') if show_cfg else '')
    if broadcast_dt is None:
        try:
            broadcast_dt = datetime.fromisoformat(show['scheduled_time'])
        except Exception:
            broadcast_dt = datetime.now()
    fmt_date    = broadcast_dt.strftime('%d/%m/%y')   # DD/MM/YY
    episode_num      = show.get('episode_num', '')
    episode_subtitle = show.get('episode_subtitle', '')
    return _compose_episode_title(show_name, episode_num, episode_subtitle, broadcaster, fmt_date, show.get('season', ''))


def _update_wp_title(wp_post_id, new_title):
    """PATCH a WordPress episode post's title via REST API. Non-fatal."""
    import base64
    if not WP_USERNAME or not WP_APP_PASS:
        return
    try:
        creds   = base64.b64encode(f"{WP_USERNAME}:{WP_APP_PASS}".encode()).decode()
        headers = {'Authorization': f'Basic {creds}', 'Content-Type': 'application/json'}
        resp = _requests.post(
            f"{WP_URL}/wp-json/wp/v2/episodes/{wp_post_id}",
            json={'title': new_title},
            headers=headers,
            timeout=20
        )
        if resp.status_code in (200, 201):
            print(f"[WP] Updated title for post {wp_post_id} → {new_title}", flush=True)
        else:
            print(f"[WP] Title update failed ({resp.status_code}): {resp.text[:200]}", flush=True)
    except Exception as e:
        print(f"[WP] Title update error: {e}", flush=True)


def _update_podbean_title(podbean_url, new_title):
    """Update a Podbean episode's title via API. Non-fatal."""
    if not podbean_url:
        return
    try:
        token = _get_podbean_access_token()
        if not token:
            return
        needle = podbean_url.rstrip('/')
        for offset in range(0, 100, 20):
            resp = _requests.get(
                'https://api.podbean.com/v1/episodes',
                params={'access_token': token, 'limit': 20, 'offset': offset},
                timeout=15
            )
            episodes = resp.json().get('episodes', [])
            if not episodes:
                break
            for ep in episodes:
                if ep.get('permalink_url', '').rstrip('/') == needle:
                    ep_id = ep.get('id')
                    patch = _requests.post(
                        f"https://api.podbean.com/v1/episodes/{ep_id}",
                        data={'access_token': token, 'title': new_title},
                        timeout=15
                    )
                    if patch.status_code in (200, 201):
                        print(f"[Podbean] Updated title for episode {ep_id} → {new_title}", flush=True)
                    else:
                        print(f"[Podbean] Title update failed ({patch.status_code}): {patch.text[:200]}", flush=True)
                    return
        print(f"[Podbean] Episode not found for URL: {podbean_url}", flush=True)
    except Exception as e:
        print(f"[Podbean] Title update error: {e}", flush=True)


def _publish_wp_post(show_id, wp_post_id=None, show_name=None, broadcast_date=None):
    """Explicitly publish a WP episode post to 'publish' at air time, bypassing wp-cron.
    Calls the WP REST API directly — does NOT go through the uploader server.
    If no wp_post_id exists, falls back to creating a new post directly via REST API."""
    import base64 as _b64
    try:
        if wp_post_id:
            # Call WP REST API directly to flip status to 'publish'
            _creds = _b64.b64encode(f"{WP_USERNAME}:{WP_APP_PASS}".encode()).decode()
            _hdrs  = {'Authorization': f'Basic {_creds}', 'Content-Type': 'application/json'}
            resp = _requests.post(
                f"{WP_URL}/wp-json/wp/v2/episodes/{wp_post_id}",
                json={'status': 'publish'}, headers=_hdrs, timeout=30
            )
            if resp.status_code in (200, 201):
                data = resp.json()
                print(f"[WP] Published post {wp_post_id} → {data.get('link','')} "
                      f"(status={data.get('status')})", flush=True)
                # Clear wp_future_pending flag if set
                with _schedule_lock:
                    sched = load_schedule()
                    for s in sched:
                        if s.get('id') == show_id:
                            s.pop('wp_future_pending', None)
                            break
                    save_schedule(sched)
            else:
                print(f"[WP] Publish returned {resp.status_code}: {resp.text[:200]}", flush=True)
        else:
            # No WP post exists — create one directly via REST API
            with _schedule_lock:
                schedule = load_schedule()
            show = next((s for s in schedule if s.get('id') == show_id), None)
            if not show:
                print(f"[WP] Cannot create post: show {show_id} not in schedule", flush=True)
                return
            print(f"[WP] No wp_post_id for '{show.get('name')}' — creating via direct API", flush=True)
            ok, new_wp_id = _create_wp_post_direct(show)
            if ok and new_wp_id:
                with _schedule_lock:
                    schedule = load_schedule()
                    for s in schedule:
                        if s.get('id') == show_id:
                            s['wp_post_id'] = new_wp_id
                            s.pop('wp_post_missing', None)
                            break
                    save_schedule(schedule)
    except Exception as e:
        print(f"[WP] Publish error for show {show_id}: {e}", flush=True)

# ─── Zikaron (Memorial/Holocaust Day) mode ────────────────────────────────────

def load_zikaron_schedule():
    """Load zikaron schedule.
    Returns {holocaust: {from,until}, memorial: {from,until}}.
    Migrates old single-window format {from, until} → memorial automatically."""
    empty = {'holocaust':  {'from': None, 'until': None},
             'memorial':   {'from': None, 'until': None}}
    try:
        if os.path.exists(ZIKARON_FILE):
            with open(ZIKARON_FILE) as f:
                data = json.load(f)
            # Migrate old single-window format → memorial
            if 'from' in data or 'until' in data:
                migrated = {'holocaust':  {'from': None, 'until': None},
                            'memorial':   {'from': data.get('from'), 'until': data.get('until')}}
                save_zikaron_schedule(migrated)
                return migrated
            # Ensure all keys exist
            data.setdefault('holocaust',  {'from': None, 'until': None})
            data.setdefault('memorial',   {'from': None, 'until': None})
            data.pop('yom_kippur', None)
            return data
    except Exception:
        pass
    return empty

def save_zikaron_schedule(data):
    with open(ZIKARON_FILE, 'w') as f:
        json.dump(data, f, ensure_ascii=False)

def is_oct7_window():
    """October 7 commemoration — recurring every year automatically (unlike
    the other zikaron types, which need a fresh from/until set each year).
    Pure month/day/time check, no stored date needed."""
    now = datetime.now()
    if now.month != 10 or now.day != 7:
        return False
    start = now.replace(hour=6, minute=29, second=0, microsecond=0)
    end   = now.replace(hour=23, minute=58, second=0, microsecond=0)
    return start <= now <= end

def get_zikaron_type():
    """Return 'holocaust', 'memorial', 'oct7', or None based on current time."""
    if is_oct7_window():
        return 'oct7'
    try:
        s = load_zikaron_schedule()
        now = datetime.now()
        for ztype in ('holocaust', 'memorial'):
            w = s.get(ztype, {})
            if w.get('from') and w.get('until'):
                if datetime.fromisoformat(w['from']) <= now <= datetime.fromisoformat(w['until']):
                    return ztype
    except Exception:
        pass
    return None

def is_zikaron_window():
    """Return True if current time is within any configured zikaron window."""
    return get_zikaron_type() is not None

def _zikaron_type_for_date(d):
    """Like get_zikaron_type(), but for an arbitrary calendar date rather than
    'now' — used by the WP board renderer so a day later in the current week
    (e.g. checking Monday's board and seeing Wednesday is Oct 7) already shows
    the Zikaron notice in advance, not only once it's actually happening."""
    if d.month == 10 and d.day == 7:
        return 'oct7'
    try:
        s = load_zikaron_schedule()
        for ztype in ('holocaust', 'memorial'):
            w = s.get(ztype, {})
            if w.get('from') and w.get('until'):
                d_from  = datetime.fromisoformat(w['from']).date()
                d_until = datetime.fromisoformat(w['until']).date()
                if d_from <= d <= d_until:
                    return ztype
    except Exception:
        pass
    return None

# WP board text shown in place of the regular weekly grid while each zikaron
# type is active (see _build_wp_schedule_html).
_ZIKARON_BOARD_MESSAGES = {
    'oct7':      "יום הזיכרון לאירועי 7 באוקטובר - מוזיקה שקטה",
    'memorial':  "יום הזיכרון לחללי מערכות ישראל ונפגעי פעולות האיבה - מוזיקה שקטה",
    'holocaust': "יום הזיכרון לשואה ולגבורה - מוזיקה שקטה",
}

_zikaron_lq_state = None   # last value sent to Liquidsoap

def _save_stream_states(local, ext):
    try:
        with open(STREAM_STATES_FILE, 'w') as f:
            json.dump({'local_active': local, 'ext_active': ext}, f)
    except Exception as e:
        print(f"[StreamState] Save failed: {e}", flush=True)

def _load_stream_states():
    try:
        if os.path.exists(STREAM_STATES_FILE):
            with open(STREAM_STATES_FILE) as f:
                return json.load(f)
    except Exception:
        pass
    return {'local_active': True, 'ext_active': False}

def _restore_stream_states():
    """Called after Liquidsoap restarts — re-applies saved stream states."""
    s = _load_stream_states()
    cmds = []
    cmds.append('var.set local_active = ' + ('true' if s['local_active'] else 'false'))
    cmds.append('var.set ext_active = '   + ('true' if s['ext_active']   else 'false'))
    try:
        _lq_connect_send(cmds)
        print(f"[StreamState] Restored: local={s['local_active']} ext={s['ext_active']}", flush=True)
    except Exception as e:
        print(f"[StreamState] Restore failed: {e}", flush=True)

def _sync_zikaron_to_lq():
    """Send var.set zikaron_active to Liquidsoap only when state changes.
    Plays the quiet jingle at the transition (both entering and exiting Zikaron mode)."""
    global _zikaron_lq_state
    should_be = is_zikaron_window()
    if should_be == _zikaron_lq_state:
        return
    # _zikaron_lq_state is a plain process-local global, reset to None by every
    # zerock-radio-web restart (for ANY reason — a deploy, a crash, etc.), not just
    # by an actual zikaron entry/exit. On that first sync after a fresh start there
    # is nothing to "transition" from — we're only establishing Liquidsoap's actual
    # var to match reality. Do that silently (no quiet-jingle interrupt pushed into
    # `shows`, which would otherwise audibly cut into whatever happened to be
    # playing at that moment — confirmed happening on every restart during today's
    # unrelated board-CSS deploy/restart cycle, even though zikaron was off the
    # whole time and never actually changed).
    is_first_sync_this_process = _zikaron_lq_state is None
    val = 'true' if should_be else 'false'
    try:
        if is_first_sync_this_process:
            _lq_connect_send([f'var.set zikaron_active = {val}'])
            _zikaron_lq_state = should_be
            print(f"[Zikaron] Startup sync: zikaron_active={val} (type={get_zikaron_type()}), no jingle", flush=True)
            return
        # Push quiet jingle first (shows queue has top priority — it plays immediately
        # regardless of zikaron state, bridging the transition cleanly).
        cmds = [
            f'shows.push {QUIET_JINGLE}',
            f'var.set zikaron_active = {val}',
        ]
        _lq_connect_send(cmds)
        _zikaron_lq_state = should_be
        print(f"[Zikaron] Set zikaron_active={val} + quiet jingle (type={get_zikaron_type()})", flush=True)
        # Reload jingle source after zikaron transition — the show/queue interaction
        # can cause rotate() to lose the pre-fetched jingle track.
        threading.Timer(5.0, _reload_jingle_source, args=('after zikaron transition',)).start()
        # Refresh the WP board immediately on entry AND exit — don't wait for the
        # weekly Saturday-midnight snapshot, since a zikaron day can fall any day
        # of the week and must flip the board message on/off same-day.
        _sync_wp_board(force=True)
    except Exception as e:
        print(f"[Zikaron] Telnet error: {e}", flush=True)

# ─── Fixed broadcaster map (mirrors _do_podbean_wp_upload) ───────────────────
_SHOW_FIXED_HOSTS = {
    'zifim':        'אחיעד לוק',
    'black_parade': 'מתן בכור',
    'pascal':       'שיר אסולין',
    'hashulter':    'דוד שאבי',
    'on_air':       'רועי קופרמן',
    'oy_vavoy':     'יותם "דפיילר" אבני',
    'haachot':      'אפרת קוטגרו',
    'on_the_mend':  'נופר נירן',
    'shabi':        'דוד שאבי',
    'forte':        'אחיעד לוק',
    'beat_on':      'יובל ביטון',
    'stage_dive':   'עדן גולן',
    'time_warp':    'רועי קופרמן',
    'breakdown':    'עדן גולן',
    'singles':      'יובל ביטון',
    'rocktrip':     'אלעד אביגן',
}

def _resolve_broadcaster(show_cfg):
    """Return the effective broadcaster name for a show (same logic as uploader)."""
    return (show_cfg.get('broadcaster', '')
            or _SHOW_FIXED_HOSTS.get(show_cfg['key'], ''))


# ─── Auto-rerun: fetch latest Podbean episode when no upload exists ───────────

def _fetch_and_schedule_auto_rerun(show_cfg, broadcast_dt, placeholder_id):
    """Background thread: download latest Podbean episode for this specific show,
    populate the main broadcast entry and create a rerun entry at the regular rerun time.
    No Podbean/WP upload — the episode already exists on Podbean.
    """
    show_key    = show_cfg['key']
    bcast_iso   = broadcast_dt.isoformat()
    show_name   = show_cfg['name']
    broadcaster = _resolve_broadcaster(show_cfg)

    try:
        # Search Podbean directly for a past episode of this show. random_choice=True
        # picks uniformly among ALL matches (not just the latest) so a missed upload
        # doesn't always replay the same episode — searches up to 300 episodes total.
        _shared = sum(1 for _c in SHOW_SCHEDULE if _c['name'] == show_name) > 1
        _host_filter = broadcaster if (_shared and broadcaster) else ''
        media_url, ep_title, _pool_n = _pick_rerun_episode(show_cfg, _host_filter)
        if not media_url:
            raise Exception(f"No Podbean episodes found for '{show_name}'"
                            + (f" by '{_host_filter}'" if _host_filter else ''))
        ep_title = ep_title or show_name

        # Download the MP3 to NAS_TEMP
        safe_key = show_key.replace('/', '_')
        filename = f"autorerun_{safe_key}_{int(time.time())}.mp3"
        nas_path = os.path.join(NAS_TEMP, filename)
        print(f"[AutoRerun] Downloading '{ep_title}' → {nas_path}", flush=True)

        dl = _requests.get(media_url, timeout=600, stream=True)
        dl.raise_for_status()
        with open(nas_path, 'wb') as fout:
            for chunk in dl.iter_content(chunk_size=65536):
                if chunk:
                    fout.write(chunk)

        file_size_mb = os.path.getsize(nas_path) / 1024 / 1024
        print(f"[AutoRerun] Downloaded {file_size_mb:.1f} MB — '{ep_title}'", flush=True)

        # Calculate rerun time from SHOW_SCHEDULE offsets
        rerun_iso = None
        if show_cfg.get('rerun_days_offset') is not None and show_cfg.get('rerun_time'):
            rh, rm  = map(int, show_cfg['rerun_time'].split(':'))
            rerun_d = (broadcast_dt + timedelta(days=show_cfg['rerun_days_offset'])).date()
            rerun_iso = datetime(rerun_d.year, rerun_d.month, rerun_d.day, rh, rm).isoformat()

        with _schedule_lock:
            sched = load_schedule()

            # Update the main (broadcast-time) placeholder:
            # - is_rerun stays False — it plays at the primary broadcast time
            # - wp_published = True   → skip WP publish (old episode, already on Podbean)
            # - upload_done  = True   → skip Podbean/WP upload retry
            # - rerun_scheduled = True → suppress automatic rerun creation at trigger time
            #                            (we create the rerun entry explicitly below)
            for s in sched:
                if s['id'] == placeholder_id:
                    s['file_path']          = nas_path
                    s['nas_path']           = nas_path
                    s['nas_ready']          = True
                    s['original_name']      = filename
                    s['auto_rerun_status']  = 'ready'
                    s['auto_rerun_title']   = ep_title
                    s['wp_published']       = True
                    s['upload_done']        = True
                    s['rerun_scheduled']    = True
                    break

            # Create explicit rerun entry at the show's regular rerun time
            if rerun_iso:
                _rerun_name = f"{show_name} — {broadcaster}" if broadcaster else show_name
                rerun_entry = {
                    'id':                       str(int(time.time() * 1000) + 1),
                    'show_key':                 show_key,
                    'name':                     _rerun_name,
                    'broadcaster':              broadcaster,
                    'scheduled_time':           rerun_iso,
                    'auto_rerun_for_broadcast': bcast_iso,   # links back to main entry
                    'upload_time':              None,
                    'rerun_time':               None,
                    'mode':                     'queue_only',
                    'is_rerun':                 True,
                    'auto_rerun':               True,
                    'auto_rerun_status':        'ready',
                    'auto_rerun_title':         ep_title,
                    'triggered':                False,
                    'rerun_scheduled':          False,
                    'upload_done':              True,
                    'nas_ready':                True,
                    'file_path':                nas_path,
                    'nas_path':                 nas_path,
                    'original_name':            filename,
                    'added_at':                 datetime.now().isoformat(),
                }
                sched.append(rerun_entry)
                print(f"[AutoRerun] Rerun entry created for {rerun_iso}", flush=True)

            save_schedule(sched)

        print(f"[AutoRerun] Ready: '{show_name}' broadcast={bcast_iso} "
              f"rerun={rerun_iso or 'none'} — '{ep_title}'", flush=True)

    except Exception as e:
        print(f"[AutoRerun] FAILED for '{show_name}': {e}", flush=True)
        with _schedule_lock:
            sched = load_schedule()
            for s in sched:
                if s['id'] == placeholder_id:
                    s['auto_rerun_status'] = 'failed'
                    s['auto_rerun_error']  = str(e)[:300]
                    break
            save_schedule(sched)


def _check_auto_reruns(schedule, now):
    """
    Called each scheduler cycle.

    Two passes:
    1. CANCEL: if a real upload now exists for a slot that had auto-rerun entries,
       remove those auto-rerun entries (and their downloaded files) so they don't
       double-trigger alongside the real show.
    2. CREATE: for shows airing in ~60 min with no real upload, fetch the latest
       Podbean episode and schedule it at the broadcast time + the regular rerun time.

    Shows in AUTO_RERUN_EXCLUDED or with day=None are always skipped.
    """
    # ── Pass 1: cancel auto-reruns that have been superseded by a real upload ──
    cancel_ids = set()
    for s in schedule:
        if not s.get('auto_rerun') or s.get('triggered'):
            continue
        show_key  = s.get('show_key')
        # Both main and rerun auto entries store the original broadcast time
        bcast_ref = s.get('auto_rerun_for_broadcast') or s.get('scheduled_time')
        has_real_upload = any(
            r.get('show_key') == show_key
            and r.get('scheduled_time') == bcast_ref
            and not r.get('auto_rerun')
            and not r.get('is_rerun')
            for r in schedule
        )
        if has_real_upload:
            cancel_ids.add(s['id'])

    if cancel_ids:
        with _schedule_lock:
            sched = load_schedule()
            for s in sched:
                if s['id'] in cancel_ids:
                    # Delete the downloaded file if it exists and no other entry uses it
                    for fpath in (s.get('file_path', ''), s.get('nas_path', '')):
                        if not fpath or not os.path.exists(fpath):
                            continue
                        still_needed = any(
                            r['id'] not in cancel_ids
                            and (r.get('file_path') == fpath or r.get('nas_path') == fpath)
                            for r in sched if r['id'] != s['id']
                        )
                        if not still_needed:
                            try:
                                os.remove(fpath)
                                print(f"[AutoRerun] Cancelled — deleted {fpath}", flush=True)
                            except Exception as e:
                                print(f"[AutoRerun] Cancel file delete error: {e}", flush=True)
            sched = [s for s in sched if s['id'] not in cancel_ids]
            save_schedule(sched)
        print(f"[AutoRerun] Cancelled {len(cancel_ids)} auto-rerun entries (real upload arrived)",
              flush=True)
        # Refresh schedule for pass 2
        with _schedule_lock:
            schedule = load_schedule()

    # ── Pass 2: create auto-reruns for shows with no upload at T-60min ─────────
    # During Zikaron mode the station plays memorial music — skip auto-reruns entirely.
    if is_zikaron_window():
        return

    for show_cfg in SHOW_SCHEDULE:
        if show_cfg['key'] in AUTO_RERUN_EXCLUDED:
            continue
        if show_cfg.get('day') is None:
            continue
        # A show that is hidden from the board is "prepared but not announced": never fill its
        # slot with a stand-in rerun (2026-10-18: new forte_roy slot aired Ahiad's episode at
        # 08:00 with nobody expecting it). Real uploads for it still work normally.
        if show_cfg.get('board_hidden'):
            continue
        _hu = show_cfg.get('board_hidden_until')
        if _hu:
            try:
                if now < datetime.fromisoformat(_hu):
                    continue
            except Exception:
                pass

        next_bcast = _next_broadcast_dt(show_cfg)
        if next_bcast is None:
            continue

        mins_until = (next_bcast - now).total_seconds() / 60
        # Window: 46–61 minutes before broadcast (one 15-second scheduler band wide enough)
        if not (46 <= mins_until <= 61):
            continue

        bcast_iso = next_bcast.isoformat()

        # Is there a REAL (non-auto) upload for this slot?
        slot_has_real = any(
            s.get('show_key') == show_cfg['key']
            and s.get('scheduled_time') == bcast_iso
            and not s.get('auto_rerun')
            and not s.get('is_rerun')
            for s in schedule
        )
        if slot_has_real:
            continue  # Real upload exists — use normal routine

        # Is there already an auto-rerun placeholder or entry for this slot?
        auto_exists = any(
            s.get('auto_rerun')
            and s.get('show_key') == show_cfg['key']
            and (s.get('scheduled_time') == bcast_iso
                 or s.get('auto_rerun_for_broadcast') == bcast_iso)
            for s in schedule
        )
        if auto_exists:
            continue  # Already being handled

        # Insert placeholder at the broadcast time (is_rerun=False — it IS the main broadcast)
        placeholder_id = str(int(time.time() * 1000))
        _ph_broadcaster = _resolve_broadcaster(show_cfg)
        _ph_name = f"{show_cfg['name']} — {_ph_broadcaster}" if _ph_broadcaster else show_cfg['name']
        placeholder = {
            'id':                       placeholder_id,
            'show_key':                 show_cfg['key'],
            'name':                     _ph_name,
            'broadcaster':              _ph_broadcaster,
            'scheduled_time':           bcast_iso,
            'auto_rerun_for_broadcast': bcast_iso,
            'upload_time':              None,
            'rerun_time':               None,
            'mode':                     'queue_only',
            'is_rerun':                 False,   # plays at the primary broadcast slot
            'auto_rerun':               True,
            'auto_rerun_status':        'fetching',
            'triggered':                False,
            'rerun_scheduled':          True,    # rerun created explicitly by fetch thread
            'upload_done':              True,    # no Podbean upload needed
            'wp_published':             True,    # no WP post needed (old episode)
            'nas_ready':                False,
            'file_path':                '',
            'nas_path':                 '',
            'original_name':            '',
            'added_at':                 now.isoformat(),
        }
        with _schedule_lock:
            sched = load_schedule()
            sched.append(placeholder)
            save_schedule(sched)

        print(f"[AutoRerun] No upload for '{show_cfg['name']}' at {bcast_iso} "
              f"(T-{mins_until:.0f}min) — fetching latest from Podbean…", flush=True)

        threading.Thread(
            target=_fetch_and_schedule_auto_rerun,
            args=(show_cfg, next_bcast, placeholder_id),
            daemon=True
        ).start()


def _reload_jingle_source(reason=''):
    """Reload the Liquidsoap jingle playlist source (src_j).
    Called after show/zikaron transitions that can cause the rotate() to lose
    the pre-fetched jingle track, resulting in silent skips for that slot."""
    try:
        lq_send(['src_j.reload'])
        print(f"[Health] src_j reloaded{' — ' + reason if reason else ''}", flush=True)
    except Exception:
        pass


_last_wp_check        = 0.0   # epoch time of last WP post verification run
_last_board_sync      = 0.0   # epoch time of last periodic WP board sync

def _safe_dt(iso_str):
    """Parse an ISO datetime string, returning None on failure."""
    try:
        return datetime.fromisoformat(iso_str) if iso_str else None
    except Exception:
        return None

def _check_wp_posts(schedule):
    """Scan schedule for shows whose Podbean upload succeeded but WP post is missing,
    and for shows whose WP post was created with status='future' but air time has passed.
    Runs at most every 30 minutes (throttled by _last_wp_check).

    Candidates for missing WP: queue_to_broadcast, not a rerun, upload_done, wp_post_missing,
                                not already abandoned (upload_failed + 3 attempts).
    Candidates for future→publish: any entry with wp_future_pending=True and scheduled_time
                                   at least 10 minutes in the past."""
    global _last_wp_check
    import base64 as _b64
    now = time.time()
    if now - _last_wp_check < 1800:   # 30-minute throttle
        return
    _last_wp_check = now   # set upfront so we don't spam on errors

    changed = False

    # ── Pass 1: flip WP 'future' posts to 'publish' ──────────────────────────
    # Scan ALL recent queue_to_broadcast episodes that have a wp_post_id and
    # aired in the past 3 days — no flag needed.  Also catches episodes created
    # before wp_future_pending tracking was introduced.
    cutoff_past  = datetime.now() - timedelta(days=3)
    cutoff_early = datetime.now() - timedelta(minutes=10)   # must have aired
    future_candidates = [
        s for s in schedule
        if (s.get('wp_post_id')
            and s.get('upload_done')
            and s.get('mode') == 'queue_to_broadcast'
            and not s.get('is_rerun')
            and not s.get('auto_rerun')
            and not s.get('upload_failed'))
        and _safe_dt(s.get('scheduled_time')) is not None
        and cutoff_past <= _safe_dt(s.get('scheduled_time')) <= cutoff_early
    ]
    if future_candidates:
        print(f"[WP-Check] Verifying {len(future_candidates)} recent post(s) for future→publish…", flush=True)
        _creds = _b64.b64encode(f"{WP_USERNAME}:{WP_APP_PASS}".encode()).decode()
        _hdrs = {'Authorization': f'Basic {_creds}', 'Content-Type': 'application/json'}
        for show in future_candidates:
            wp_id = show['wp_post_id']
            try:
                resp = _requests.get(
                    f"{WP_URL}/wp-json/wp/v2/episodes/{wp_id}",
                    headers=_hdrs, timeout=15
                )
                if resp.status_code != 200:
                    print(f"[WP-Check] Could not fetch post {wp_id}: HTTP {resp.status_code}", flush=True)
                    continue
                post_data = resp.json()
                wp_status = post_data.get('status', '')
                # Always build a patch that re-asserts shows + featured_media
                # in addition to the status flip — some WP hooks clear taxonomy
                # on status transitions, so we send them together.
                _scfg_chk = next((s for s in SHOW_SCHEDULE if s.get('key') == show.get('show_key')), None)
                _tax_id   = _WP_SHOW_IDS.get(_scfg_chk['name']) if _scfg_chk else None
                _feat_id  = _WP_FEATURED_IMAGES.get(_scfg_chk['name']) if _scfg_chk else None
                patch_body = {}
                if wp_status == 'future':
                    patch_body['status'] = 'publish'
                # Re-assert shows if missing or wrong
                if _tax_id and post_data.get('shows') != [_tax_id]:
                    patch_body['shows'] = [_tax_id]
                # Re-assert featured_media if missing
                if _feat_id and not post_data.get('featured_media'):
                    patch_body['featured_media'] = _feat_id
                if patch_body:
                    upd = _requests.post(
                        f"{WP_URL}/wp-json/wp/v2/episodes/{wp_id}",
                        json=patch_body, headers=_hdrs, timeout=15
                    )
                    if upd.status_code in (200, 201):
                        print(f"[WP-Check] ✓ Post {wp_id} patched {list(patch_body.keys())} for '{show.get('name')}'", flush=True)
                        if 'status' in patch_body:
                            changed = True
                    else:
                        print(f"[WP-Check] ✗ Failed to patch post {wp_id}: HTTP {upd.status_code}", flush=True)
                elif wp_status == 'future':
                    print(f"[WP-Check] Post {wp_id} still future but no patch needed", flush=True)
                    continue
                elif wp_status not in ('publish', 'future'):
                    print(f"[WP-Check] Post {wp_id} status={wp_status!r} — skipping", flush=True)
                    continue

                # Clear wp_future_pending flag if present
                if show.get('wp_future_pending'):
                    with _schedule_lock:
                        sched = load_schedule()
                        for s in sched:
                            if s.get('id') == show['id']:
                                s.pop('wp_future_pending', None)
                                break
                        save_schedule(sched)
            except Exception as e:
                print(f"[WP-Check] Error checking post {wp_id}: {e}", flush=True)

    # ── Pass 2: create missing WP posts ──────────────────────────────────────
    candidates = [
        s for s in schedule
        if (s.get('wp_post_missing')
            and s.get('upload_done')
            and not s.get('is_rerun')
            and not s.get('upload_failed')
            and s.get('mode') == 'queue_to_broadcast')
    ]
    if not candidates:
        return changed
    print(f"[WP-Check] {len(candidates)} show(s) missing WP post — retrying…", flush=True)
    for show in candidates:
        ok, wp_id = _create_wp_post_direct(show)
        if ok and wp_id:
            with _schedule_lock:
                schedule_fresh = load_schedule()
                for s in schedule_fresh:
                    if s.get('id') == show['id']:
                        s['wp_post_id'] = wp_id
                        s.pop('wp_post_missing', None)
                        break
                save_schedule(schedule_fresh)
            print(f"[WP-Check] ✓ Created WP post {wp_id} for '{show.get('name')}'", flush=True)
            changed = True
        else:
            print(f"[WP-Check] ✗ Still failed for '{show.get('name')}' — will retry later", flush=True)

    # ── Pass 3: verify ALL recent posts for missing taxonomy/media/date/podbean ──
    # This is the safety net — catches anything missed at upload time.
    # Runs on every show with a wp_post_id that aired within the last 3 days.
    verify_candidates = [
        s for s in schedule
        if (s.get('wp_post_id')
            and s.get('upload_done')
            and s.get('mode') == 'queue_to_broadcast'
            and not s.get('is_rerun')
            and not s.get('auto_rerun')
            and not s.get('upload_failed'))
        and _safe_dt(s.get('scheduled_time')) is not None
        and cutoff_past <= _safe_dt(s.get('scheduled_time')) <= datetime.now()
    ]
    # Deduplicate by wp_post_id (multiple schedule entries may share one post)
    seen_wp_ids = set()
    for show in verify_candidates:
        wp_id = show.get('wp_post_id')
        if wp_id in seen_wp_ids:
            continue
        seen_wp_ids.add(wp_id)
        show_cfg_v = next((sc for sc in SHOW_SCHEDULE if sc['key'] == show.get('show_key')), None)
        show_name_v = show_cfg_v['name'] if show_cfg_v else show.get('name', '')
        try:
            bcast_v = datetime.fromisoformat(show['scheduled_time'])
        except Exception:
            bcast_v = None
        _verify_and_fix_wp_post(wp_id, show_name_v, bcast_v, show.get('podbean_url', ''))

    return changed


def scheduler_loop():
    """Every 15s: trigger broadcasts, auto-schedule reruns, trigger Podbean/WP uploads."""
    _lq_was_running = False
    while True:
        try:
            with _schedule_lock:
                schedule = load_schedule()
            # Snapshot the on-disk state at load time. The scheduler's iteration
            # mutates `schedule` in-memory and saves it later — but background
            # threads (AutoRerun fetch, API endpoints) can write to schedule.json
            # in the meantime. At save time we re-read disk and apply ONLY the
            # field-level deltas we actually changed (vs. this snapshot), so
            # concurrent updates aren't clobbered. See merge-save below.
            _orig_by_id = {s['id']: dict(s) for s in schedule}
            now = datetime.now()
            changed = False
            to_add = []

            for show in schedule:
                # ── Trigger first broadcast ────────────────────────────────────
                if not show.get('triggered'):
                    # Erev Albumim registration placeholder: board-display only, has no
                    # audio — never attempt to play it (a real upload supersedes it).
                    if show.get('ea_registration') and not show.get('nas_ready'):
                        continue
                    try:
                        show_time = datetime.fromisoformat(show['scheduled_time'])
                    except Exception as e:
                        print(f"[Scheduler] Bad time for '{show.get('name')}': {e}")
                        continue
                    diff = (show_time - now).total_seconds()
                    if show.get('show_key'):  # only log scheduled shows
                        print(f"[Scheduler] '{show['name']}' in {diff:.0f}s")
                    # Normal window: -600..45s around the scheduled start. Extended window:
                    # up to 6h late — this only ever matters right after the server/app
                    # restarts and finds a show whose start time already passed, because
                    # a restart wipes Liquidsoap's in-memory "shows" queue entirely (the
                    # normal 10-min catch-up window closes long before most reboots are
                    # even noticed). Rather than silently ceding the rest of the slot to
                    # Rocky, resume from the correct elapsed position — see trigger_show's
                    # resume_from_seconds and _rewrite_cmds_for_resume. Beyond 6h we give up
                    # for good (matches the old behavior for genuinely stale entries).
                    _resume_seconds = -diff if diff < -600 else None
                    if -21600 <= diff <= 45:
                        # Skip reruns during zikaron window — station plays memorial music only
                        if show.get('is_rerun', False) and is_zikaron_window():
                            print(f"[Scheduler] Skipping rerun '{show['name']}' — zikaron mode active", flush=True)
                            continue
                        # Skip auto-rerun entries whose file is still downloading
                        if show.get('auto_rerun') and show.get('auto_rerun_status') in ('fetching', 'failed'):
                            print(f"[Scheduler] Auto-rerun '{show['name']}' not ready "
                                  f"(status={show.get('auto_rerun_status')}) — skipping trigger")
                            continue
                        if _resume_seconds:
                            print(f"[Scheduler] >>> '{show['name']}' missed its trigger window "
                                  f"({_resume_seconds:.0f}s late) — attempting resume", flush=True)
                        else:
                            print(f"[Scheduler] >>> Triggering '{show['name']}'!")
                        _trigger_result = trigger_show(show, resume_from_seconds=_resume_seconds)
                        if _trigger_result is None and _resume_seconds:
                            # Definitively too late to resume live (the whole show's
                            # runtime elapsed during the gap) — don't retry every 15s
                            # forever. The content is still real, so let WP-publish and
                            # rerun-scheduling below proceed as if it had aired; the
                            # rerun will play it in full at its normal time.
                            print(f"[Scheduler] '{show['name']}' — resume window closed; "
                                  f"marking as triggered so its rerun/WP post still happen", flush=True)
                            show['resume_failed_too_late'] = True
                            _trigger_result = True
                        if _trigger_result:
                            show['triggered']    = True
                            show['triggered_at'] = now.isoformat()
                            if _resume_seconds:
                                show['resumed_after_gap'] = True
                            changed = True
                            # Reload jingle source after show trigger — rotate() can lose
                            # the pre-fetched jingle track when shows queue interrupts.
                            threading.Timer(10.0, _reload_jingle_source, args=('after show trigger',)).start()
                            # NOTE: board is NOT synced on track change. The weekly board is a
                            # weekly snapshot (refreshed Saturday midnight + on Al Haroker/Erev
                            # Albumim upload). WP "now playing" derives from that board only.

                            # Publish WP post at air time — don't rely on wp-cron.
                            # Skip for queue_only shows, shows with no_podbean flag,
                            # and any show in NEVER_UPLOAD_SHOWS (hard block).
                            _skey_wp  = show.get('show_key', '')
                            _scfg_wp  = next((s for s in SHOW_SCHEDULE if s['key'] == _skey_wp), None)
                            _skip_wp  = (_skey_wp in NEVER_UPLOAD_SHOWS
                                         or show.get('mode') == 'queue_only'
                                         or (_scfg_wp and _scfg_wp.get('no_podbean'))
                                         or (_scfg_wp and _scfg_wp.get('no_wp')))
                            if not show.get('is_rerun') and not show.get('wp_published') and not _skip_wp:
                                wp_id   = show.get('wp_post_id')
                                sname   = show.get('show_key', '')
                                # derive broadcast date for slug fallback
                                try:
                                    bdate = datetime.fromisoformat(show['scheduled_time']).strftime('%Y-%m-%d')
                                except Exception:
                                    bdate = None
                                show_cfg_wp = next((s for s in SHOW_SCHEDULE if s['key'] == sname), None)
                                wp_show_name = show_cfg_wp['name'] if show_cfg_wp else None
                                # Only publish/create WP post at air time if one already exists
                                # (flip future→publish) or the upload is already done.
                                # If upload is still pending (time-gated), the upload thread
                                # will create the WP post — creating one here causes duplicates.
                                _upload_pending = (show.get('mode') == 'queue_to_broadcast'
                                                   and not show.get('upload_done'))
                                if wp_id or not _upload_pending:
                                    threading.Thread(
                                        target=_publish_wp_post,
                                        args=(show['id'],),
                                        kwargs={'wp_post_id': wp_id, 'show_name': wp_show_name, 'broadcast_date': bdate},
                                        daemon=True
                                    ).start()
                                show['wp_published'] = True

                            # Auto-schedule rerun (only for first-broadcast shows with rerun info)
                            if show.get('rerun_time') and not show.get('rerun_scheduled'):
                                rerun_id   = str(int(time.time() * 1000) + 1)
                                rerun_show = {
                                    'id':             rerun_id,
                                    'name':           show['name'],
                                    'show_key':       show.get('show_key', ''),
                                    'broadcaster':    show.get('broadcaster', ''),
                                    'scheduled_time': show['rerun_time'],
                                    'file_path':      show.get('file_path', ''),
                                    'nas_path':       show.get('nas_path', ''),
                                    'nas_ready':      show.get('nas_ready', False),
                                    'original_name':  show.get('original_name', ''),
                                    'is_rerun':       True,
                                    'triggered':      False,
                                    'added_at':       now.isoformat(),
                                }
                                to_add.append(rerun_show)
                                show['rerun_scheduled'] = True
                                print(f"[Scheduler] Rerun scheduled for {show['rerun_time']}")

                # ── Retry Podbean/WP upload (if immediate upload failed) ────────
                # The primary upload fires from api_add_show at schedule time.
                # The scheduler retries if that failed (upload_in_progress cleared by thread).
                if (show.get('mode') == 'queue_to_broadcast'
                        and not show.get('is_rerun')
                        and not show.get('upload_done')
                        and not show.get('upload_in_progress')
                        and show.get('upload_attempts', 0) < 3
                        and show.get('added_at')):
                    try:
                        added_at = datetime.fromisoformat(show['added_at'])
                        if now >= added_at + timedelta(minutes=5):
                            # Respect upload_time gate — don't upload before the configured time
                            if not _upload_time_reached(show):
                                _show_cfg_ut = next((s for s in SHOW_SCHEDULE if s['key'] == show.get('show_key')), None)
                                _ut = _show_cfg_ut.get('upload_time', '?') if _show_cfg_ut else '?'
                                print(f"[Scheduler] '{show['name']}' upload held — waiting until {_ut}", flush=True)
                            else:
                                print(f"[Scheduler] Podbean/WP retry upload for '{show['name']}'")
                                show['upload_in_progress'] = True
                                changed = True
                                threading.Thread(
                                    target=_upload_and_mark_done, args=(show['id'],), daemon=True
                                ).start()
                    except Exception as e:
                        print(f"[Scheduler] Upload trigger error: {e}")

            # Append auto-scheduled reruns
            if to_add:
                schedule.extend(to_add)
                changed = True

            if changed:
                with _schedule_lock:
                    # Merge-save: re-read latest disk state and apply only the
                    # field-level changes scheduler made (vs. _orig_by_id snapshot).
                    # This preserves concurrent updates from background threads
                    # (e.g. AutoRerun fetch saving placeholder→ready + appending the
                    # rerun entry) that landed between our load and this save.
                    disk_sched = load_schedule()
                    disk_by_id = {s['id']: s for s in disk_sched}
                    for s in schedule:
                        sid = s['id']
                        if sid not in disk_by_id:
                            # New entry that scheduler added in-memory (e.g. to_add
                            # auto-scheduled rerun) and not yet on disk → append.
                            if sid not in _orig_by_id:
                                disk_sched.append(s)
                            # else: was on disk at load, deleted by another thread —
                            # respect that deletion, don't resurrect.
                            continue
                        orig = _orig_by_id.get(sid, {})
                        d = disk_by_id[sid]
                        for k, v in s.items():
                            if orig.get(k) != v:
                                d[k] = v
                    save_schedule(disk_sched)

            # ── Auto-rerun: schedule latest Podbean episode if no upload at T-60min ──
            # Runs outside the lock — _check_auto_reruns manages its own locking
            try:
                _check_auto_reruns(schedule, now)
            except Exception as e:
                print(f"[AutoRerun] Check error: {e}", flush=True)

            # ── WP post verification: retry creation for shows missing WP post ──
            # Throttled internally to once per 30 min; no-op if nothing is missing.
            try:
                _check_wp_posts(schedule)
            except Exception as e:
                print(f"[WP-Check] Error: {e}", flush=True)

            # ── Cleanup: delete show files after play + buffer ─────────────────
            for show in schedule:
                if (show.get('triggered') and show.get('delete_after')
                        and not show.get('file_deleted')):
                    delete_after = datetime.fromisoformat(show['delete_after'])
                    # Don't delete before upload is done (keep file until upload_time + 10 min)
                    if show.get('upload_time') and not show.get('upload_done'):
                        try:
                            upload_dt = datetime.fromisoformat(show['upload_time'])
                            delete_after = max(delete_after, upload_dt + timedelta(minutes=10))
                        except Exception:
                            pass
                    if now >= delete_after:
                        # ── Guard: don't delete if Podbean upload failed — retry first ──
                        # Applies only to primary queue_to_broadcast episodes (not reruns,
                        # auto-reruns, queue_only, or shows with no_podbean flag).
                        if (show.get('upload_failed')
                                and show.get('mode') == 'queue_to_broadcast'
                                and not show.get('is_rerun')
                                and not show.get('auto_rerun')
                                and not show.get('upload_in_progress')):
                            _up_scfg = next(
                                (s for s in SHOW_SCHEDULE if s['key'] == show.get('show_key')),
                                None)
                            _needs_podbean = (show.get('show_key') not in NEVER_UPLOAD_SHOWS
                                              and not (_up_scfg and _up_scfg.get('no_podbean')))
                            if _needs_podbean:
                                # Check retry cooldown (avoid hammering uploader every 15 s)
                                _retry_after = show.get('podbean_retry_after')
                                _retry_due = True
                                if _retry_after:
                                    try:
                                        _retry_due = now >= datetime.fromisoformat(_retry_after)
                                    except Exception:
                                        pass
                                # Check that the file actually still exists
                                _fpath_chk = show.get('nas_path') or show.get('file_path', '')
                                _file_ok = bool(_fpath_chk and os.path.exists(_fpath_chk))
                                if _file_ok and _retry_due:
                                    print(
                                        f"[Cleanup] Upload failed for '{show.get('name')}' "
                                        f"— keeping file, retrying Podbean upload…", flush=True)
                                    show['upload_done']        = False
                                    show['upload_failed']      = False
                                    show['upload_attempts']    = 0
                                    show['upload_in_progress'] = True
                                    show['podbean_retry_after'] = (
                                        now + timedelta(minutes=30)).isoformat()
                                    changed = True
                                    threading.Thread(
                                        target=_upload_and_mark_done,
                                        args=(show['id'],), daemon=True).start()
                                elif _file_ok:
                                    print(
                                        f"[Cleanup] Keeping '{show.get('name')}' "
                                        f"— upload retry pending (due at {_retry_after})",
                                        flush=True)
                                else:
                                    print(
                                        f"[Cleanup] Upload failed for '{show.get('name')}' "
                                        f"and file is missing — cannot retry, marking deleted",
                                        flush=True)
                                    show['file_deleted'] = True
                                    changed = True
                                continue  # skip normal deletion logic for this show

                        # Collect all file paths (single-file and multi-file album shows)
                        paths_to_delete = set()
                        for fpath in [show.get('file_path', ''), show.get('nas_path', '')]:
                            if fpath:
                                paths_to_delete.add(fpath)
                        for fpath in (show.get('files') or []):
                            if fpath:
                                paths_to_delete.add(fpath)
                        for fpath in paths_to_delete:
                            if not os.path.exists(fpath):
                                continue
                            # Don't delete if a pending rerun still references this file.
                            # A rerun is still "live" if it hasn't been triggered yet,
                            # OR if it was triggered but its own delete_after hasn't passed yet
                            # (i.e. the file is still actively playing).
                            def _rerun_still_needs_file(s):
                                if s['id'] == show['id']:
                                    return False
                                if s.get('file_deleted'):
                                    return False
                                if not (s.get('file_path') == fpath or s.get('nas_path') == fpath):
                                    return False
                                if not s.get('triggered'):
                                    return True   # hasn't played yet — always keep
                                # triggered — keep until its delete_after passes.
                                # If delete_after is not set yet, the rerun just
                                # triggered this loop iteration (trigger_show hasn't
                                # returned yet to set it) — keep the file.
                                da = s.get('delete_after')
                                if not da:
                                    return True  # just triggered, delete_after pending
                                try:
                                    return now < datetime.fromisoformat(da)
                                except Exception:
                                    return True  # parse error → play it safe
                            rerun_pending = any(_rerun_still_needs_file(s) for s in schedule)
                            if rerun_pending:
                                print(f"[Cleanup] Keeping {fpath} — rerun pending")
                                continue
                            try:
                                os.remove(fpath)
                                print(f"[Cleanup] Deleted: {fpath}")
                            except Exception as e:
                                print(f"[Cleanup] Error: {e}")
                        show['file_deleted'] = True
                        changed = True

        except Exception as e:
            print(f"[Scheduler] Error: {e}")

        # Detect Liquidsoap (re)start and restore stream states
        lq_now = liquidsoap_running()
        if lq_now and not _lq_was_running:
            print("[Scheduler] Liquidsoap came online — restoring stream states", flush=True)
            time.sleep(2)   # give LQ a moment to finish initialising
            _restore_stream_states()
            # Liquidsoap's own zikaron_active resets to its code default (false) on
            # restart — force a re-push here even if our cached _zikaron_lq_state
            # already matches "should be active", since our cache tracks OUR last
            # send, not Liquidsoap's actual variable (which just got reset under us).
            global _zikaron_lq_state
            _zikaron_lq_state = None
        _lq_was_running = lq_now

        _sync_zikaron_to_lq()   # handles holocaust, memorial, oct7 (auto, recurring)

        # NOTE: periodic 30-min board sync REMOVED (2026-06). The weekly board is a
        # weekly snapshot — it refreshes only at Saturday midnight (new broadcast
        # week) and when Al Haroker / Erev Albumim episodes are uploaded.

        time.sleep(15)

threading.Thread(target=scheduler_loop, daemon=True).start()

# NOTE: startup board sync REMOVED (2026-06). The board lives in WP and persists
# across restarts; re-syncing on startup would overwrite the weekly snapshot
# mid-week. It refreshes only Saturday midnight + on Al Haroker/Erev upload.

# ── Nightly playlist rebuild (midnight) ───────────────────────────────────────
def _nightly_rebuild_loop():
    """Rebuilds M3U playlists from NAS once per day at midnight.
    Also syncs the WP schedule board every Saturday midnight (new week starts Sunday)."""
    while True:
        now = datetime.now()
        # Seconds until next midnight
        next_midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        time.sleep((next_midnight - now).total_seconds())
        print("[Nightly] Rebuilding playlists…", flush=True)
        try:
            results = rebuild_playlists()
            print(f"[Nightly] Playlist rebuild complete: {results}", flush=True)
        except Exception as e:
            print(f"[Nightly] Playlist rebuild failed: {e}", flush=True)
        # Saturday night → Sunday midnight: new broadcast week starts; refresh WP board
        # (weekday()==6 at midnight = Sunday 00:00 = end of Saturday)
        if datetime.now().weekday() == 6:  # Sunday = 6
            print("[Nightly] Saturday midnight — syncing WP schedule board for new week…", flush=True)
            try:
                _sync_wp_board(force=True)
                print("[Nightly] WP board sync complete.", flush=True)
            except Exception as e:
                print(f"[Nightly] WP board sync failed: {e}", flush=True)

threading.Thread(target=_nightly_rebuild_loop, daemon=True).start()


# ── Weekly poll auto-renew (every Thursday 15:00) ─────────────────────────────
_subscribers_lock = threading.Lock()

def _sync_poll_voters_to_subscribers():
    """Add any new voter emails (from all polls) to subscribers.json, skipping duplicates."""
    fake_domains = {'forms-import.zerockradio.com', 'admin.zerockradio.com'}
    _subs_path = os.path.join(RADIO_DIR, 'subscribers.json')
    try:
        with _subscribers_lock:
            try:
                with open(_subs_path) as f:
                    subs = json.load(f)
            except Exception:
                subs = []
            existing_emails = {s.get('email', '').strip().lower() for s in subs}
            added = 0
            for v in _load_poll_votes():
                email = (v.get('email') or '').strip().lower()
                name  = (v.get('name')  or '').strip()
                if not email or '@' not in email:
                    continue
                if email.split('@')[-1] in fake_domains:
                    continue
                if email in existing_emails:
                    continue
                if _is_unsubscribed(email):
                    continue
                subs.append({
                    'email':   email,
                    'name':    name,
                    'active':  True,
                    'source':  'poll_vote',
                    'added_at': datetime.now().isoformat(),
                })
                existing_emails.add(email)
                added += 1
            if added:
                with open(_subs_path, 'w') as f:
                    json.dump(subs, f, ensure_ascii=False, indent=2)
                print(f"[WeeklyPoll] Added {added} new subscriber(s) from poll votes", flush=True)
            else:
                print("[WeeklyPoll] No new subscribers to add", flush=True)
    except Exception as e:
        print(f"[WeeklyPoll] Subscriber sync error: {e}", flush=True)


def _weekly_poll_renew_loop():
    """Every Thursday at 15:00: snapshot old poll results → renew poll → update WP vote button."""
    _already_renewed_week = [None]   # track which ISO-week we last renewed

    while True:
        now  = datetime.now()
        # Next Thursday 15:00
        days_until_thu = (3 - now.weekday()) % 7
        next_thu = (now + timedelta(days=days_until_thu)).replace(
            hour=15, minute=0, second=0, microsecond=0)
        if next_thu <= now:
            next_thu += timedelta(weeks=1)
        sleep_secs = (next_thu - now).total_seconds()
        print(f"[WeeklyPoll] Next auto-renew: {next_thu.strftime('%A %Y-%m-%d %H:%M')} "
              f"(in {sleep_secs/3600:.1f}h)", flush=True)
        time.sleep(sleep_secs)

        iso_week = datetime.now().isocalendar()[1]
        if _already_renewed_week[0] == iso_week:
            print("[WeeklyPoll] Already renewed this week — skipping", flush=True)
            time.sleep(600)
            continue

        # Mitsad on hold (indefinite, via MITSAD_HOLD_FILE) — behaves like a
        # standing _skip_dates entry: frees the chart number, never auto-resumes
        # on its own. Repeats this check every week until the file is removed.
        if _mitsad_on_hold():
            print("[WeeklyPoll] Mitsad on hold — skipping renewal", flush=True)
            _already_renewed_week[0] = iso_week
            try:
                _sp = _load_polls()
                if _sp:
                    _latest_sp = max(_sp, key=lambda p: p.get('closes_at', '') or '')
                    if not _latest_sp.get('skipped'):
                        _latest_sp['skipped'] = True
                        _save_polls(_sp)
                        print(f"[WeeklyPoll] Marked poll '{_latest_sp.get('id')}' as skipped (on hold)", flush=True)
            except Exception as _se:
                print(f"[WeeklyPoll] Could not mark skipped poll: {_se}", flush=True)
            time.sleep(600)
            continue

        # Postpone renew on specific dates WITHOUT freeing the chart number.
        # Unlike _skip_dates, the current poll stays live & keeps its number —
        # it simply renews a week later (e.g. downtime made up with extra voting).
        _postpone_dates = {'2026-08-06'}
        if datetime.now().strftime('%Y-%m-%d') in _postpone_dates:
            print("[WeeklyPoll] Postponing renew — chart held one more week (number kept)", flush=True)
            _already_renewed_week[0] = iso_week  # prevent retry this week
            time.sleep(600)
            continue

        # Skip renew on specific dates (no Mitsad this week)
        _skip_dates = {'2026-05-21'}
        if datetime.now().strftime('%Y-%m-%d') in _skip_dates:
            print("[WeeklyPoll] Skipping renew — no Mitsad this week", flush=True)
            _already_renewed_week[0] = iso_week  # prevent retry
            # Flag the poll that would have aired this week as 'skipped' so its
            # chart number is NOT consumed — the next renewal reuses it (numbering
            # stays continuous with what actually aired).
            try:
                _sp = _load_polls()
                if _sp:
                    _latest_sp = max(_sp, key=lambda p: p.get('closes_at', '') or '')
                    _latest_sp['skipped'] = True
                    _save_polls(_sp)
                    print(f"[WeeklyPoll] Marked poll '{_latest_sp.get('id')}' as skipped (number freed)", flush=True)
            except Exception as _se:
                print(f"[WeeklyPoll] Could not mark skipped poll: {_se}", flush=True)
            time.sleep(600)
            continue

        print("[WeeklyPoll] Thursday 15:00 — auto-renewing poll…", flush=True)
        try:
            r = _requests.post(
                'http://127.0.0.1:5000/api/polls/weekly-renew',
                timeout=30
            )
            print(f"[WeeklyPoll] Renewal result: {r.status_code} {r.text[:200]}", flush=True)
            if r.status_code == 200:
                _already_renewed_week[0] = iso_week
                # WA vote invitation → הודעות וקישורים + מאזיני ושדרני (added 2026-08-20)
                def _send_vote_invite_wa():
                    for _jid, _gname in ((_WA_GROUP_SHOWS, 'הודעות וקישורים'),
                                         (_WA_GROUP_LISTENERS_DJS, 'מאזיני ושדרני')):
                        try:
                            _requests.post(
                                'http://127.0.0.1:7733/send',
                                json={'to': _jid,
                                      'message': 'ההצבעה למצעד הרוק של ישראל פתוחה.\n'
                                                 'מוזמנות ומוזמנים להצביע ולהשפיע\n'
                                                 'https://linktr.ee/rockzerock'},
                                timeout=15,
                            )
                            print(f'[WeeklyPoll] WA vote invite sent to {_gname}', flush=True)
                        except Exception as _we:
                            print(f'[WeeklyPoll] WA vote invite to {_gname} failed: {_we}', flush=True)
                        time.sleep(1)
                threading.Thread(target=_send_vote_invite_wa, daemon=True).start()
                # Sync all-time voters into subscribers.json
                threading.Thread(target=_sync_poll_voters_to_subscribers, daemon=True).start()
                # Send chart-entry emails to palash artists who made the top-20
                try:
                    entered = r.json().get('palash_entered_top20') or []
                    if entered:
                        threading.Thread(
                            target=_send_palash_chart_entry_emails,
                            args=(entered,),
                            daemon=True,
                        ).start()
                except Exception as _e:
                    print(f"[WeeklyPoll] Chart-entry email parse error: {_e}", flush=True)
        except Exception as e:
            print(f"[WeeklyPoll] Renewal failed: {e}", flush=True)

        time.sleep(600)   # prevent double-fire within the same hour

threading.Thread(target=_weekly_poll_renew_loop, daemon=True).start()

# ── Weekly Hebrew-library sync from Google Drive (added 2026-08-29) ───────────
# Every Thursday 15:00: pull .mp3 files from the פל"ש submissions Drive folder
# into Rocky's Hebrew/allsorts collection, then rebuild playlists so new tracks
# enter rotation immediately. Idempotent by filename — a file already synced
# (or one that happens to already exist in allsorts) is never re-copied.
DRIVE_SYNC_FOLDER_URL  = 'https://drive.google.com/drive/folders/1WBQ70opLUxMru9_v_5kMxMBz0uE32t-Z'
DRIVE_SYNC_GDOWN_BIN   = '/home/roy/drive_sync_venv/bin/gdown'
DRIVE_SYNC_STAGING_DIR = f"{RADIO_DIR}/drive_sync_staging"
DRIVE_SYNC_STATE_FILE  = f"{RADIO_DIR}/drive_hebrew_sync_state.json"

def _load_drive_sync_state():
    try:
        with open(DRIVE_SYNC_STATE_FILE) as f:
            return json.load(f)
    except Exception:
        return {'synced_files': []}

def _save_drive_sync_state(state):
    with open(DRIVE_SYNC_STATE_FILE, 'w') as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

def _sync_drive_hebrew_folder():
    """Download the Drive folder, copy any new .mp3 files into HEBREW_MUSIC_DIR
    (allsorts), then rebuild playlists + reload liquidsoap. Returns a summary."""
    shutil.rmtree(DRIVE_SYNC_STAGING_DIR, ignore_errors=True)
    os.makedirs(DRIVE_SYNC_STAGING_DIR, exist_ok=True)
    try:
        result = subprocess.run(
            [DRIVE_SYNC_GDOWN_BIN, '--folder', DRIVE_SYNC_FOLDER_URL,
             '-O', DRIVE_SYNC_STAGING_DIR + '/'],
            capture_output=True, text=True, timeout=900,
        )
        if result.returncode != 0:
            print(f"[DriveSync] gdown failed: {result.stderr[-500:]}", flush=True)
            return {'ok': False, 'error': result.stderr[-500:]}
    except Exception as e:
        print(f"[DriveSync] gdown error: {e}", flush=True)
        return {'ok': False, 'error': str(e)}

    state  = _load_drive_sync_state()
    synced = set(state.get('synced_files', []))
    mp3_files = glob.glob(os.path.join(DRIVE_SYNC_STAGING_DIR, '**', '*.mp3'), recursive=True)
    added = []
    for src in mp3_files:
        fname = os.path.basename(src)
        dest  = os.path.join(HEBREW_MUSIC_DIR, fname)
        if fname in synced or os.path.exists(dest):
            synced.add(fname)   # already present either way — don't retry it
            continue
        try:
            shutil.copy2(src, dest)
            synced.add(fname)
            added.append(fname)
            print(f"[DriveSync] Added: {fname}", flush=True)
        except Exception as e:
            print(f"[DriveSync] Copy failed for {fname}: {e}", flush=True)

    state['synced_files'] = sorted(synced)
    state['last_run']     = datetime.now().isoformat()
    _save_drive_sync_state(state)
    shutil.rmtree(DRIVE_SYNC_STAGING_DIR, ignore_errors=True)

    if added:
        try:
            counts = rebuild_playlists()
            lq_send(["src_h1.reload", "src_h2.reload"])
            print(f"[DriveSync] Rebuilt playlists after adding {len(added)} track(s): {counts}", flush=True)
        except Exception as e:
            print(f"[DriveSync] Playlist rebuild error: {e}", flush=True)
    else:
        print("[DriveSync] No new .mp3 files this week", flush=True)
    return {'ok': True, 'added': added, 'total_mp3_in_folder': len(mp3_files)}


def _drive_hebrew_sync_loop():
    _already_synced_week = [None]
    while True:
        now = datetime.now()
        days_until_thu = (3 - now.weekday()) % 7
        next_thu = (now + timedelta(days=days_until_thu)).replace(
            hour=15, minute=0, second=0, microsecond=0)
        if next_thu <= now:
            next_thu += timedelta(weeks=1)
        sleep_secs = (next_thu - now).total_seconds()
        print(f"[DriveSync] Next sync: {next_thu.strftime('%A %Y-%m-%d %H:%M')} "
              f"(in {sleep_secs/3600:.1f}h)", flush=True)
        time.sleep(sleep_secs)

        iso_week = datetime.now().isocalendar()[1]
        if _already_synced_week[0] == iso_week:
            print("[DriveSync] Already synced this week — skipping", flush=True)
            time.sleep(600)
            continue

        print("[DriveSync] Thursday 15:00 — syncing Hebrew library from Drive…", flush=True)
        _sync_drive_hebrew_folder()
        _already_synced_week[0] = iso_week
        time.sleep(600)   # prevent double-fire within the same hour

threading.Thread(target=_drive_hebrew_sync_loop, daemon=True).start()


@app.route('/api/drive-sync/hebrew', methods=['POST'])
def api_drive_sync_hebrew():
    """Admin: manually trigger the Drive → Hebrew/allsorts sync on demand
    (same logic the Thursday 15:00 job runs)."""
    result = _sync_drive_hebrew_folder()
    return jsonify(result)


def _poll_close_watcher():
    """Background thread: watches for polls whose closes_at has passed and
    - sets open=False in polls.json
    - updates WP snippet #55 to show 'voting closed' text
    Checks every 60 seconds.  Safe to restart — idempotent."""
    _already_closed = set()
    while True:
        try:
            now = datetime.now()
            polls = _load_polls()
            for poll in polls:
                pid = poll.get('id')
                if pid in _already_closed:
                    continue
                if not _poll_is_open(poll, now) and poll.get('open'):
                    # Poll just crossed its close time — flip flag
                    polls2 = _load_polls()
                    changed = False
                    for p2 in polls2:
                        if p2.get('id') == pid and p2.get('open'):
                            p2['open'] = False
                            changed = True
                    if changed:
                        _save_polls(polls2)
                        print(f'[PollWatcher] Closed poll {pid}', flush=True)
                    _already_closed.add(pid)
                    # Update WP snippet to show closed state
                    threading.Thread(target=_update_wp_vote_snippet_closed, args=(pid,), daemon=True).start()
                    # Notify מצעד שבועי WA group with vote count + first place
                    threading.Thread(target=_notify_whatsapp_poll_results, args=(pid,), daemon=True).start()
        except Exception as e:
            print(f'[PollWatcher] Error: {e}', flush=True)
        time.sleep(60)


def _find_palash_candidate_image(label):
    """Find the Palash form candidate matching this song label (across any
    poll cycle — a song may have debuted as a Palash candidate weeks ago and
    only now reached #1) and return a public download URL for its uploaded
    photo, or None if there is no match or no photo on file."""
    label_norm = (label or '').strip()
    if not label_norm:
        return None
    try:
        for c in _load_palash_candidates():
            if (c.get('label') or '').strip() == label_norm and c.get('image_path'):
                full_path = os.path.join(RADIO_DIR, 'static', c['image_path'])
                if os.path.exists(full_path):
                    return f"{ZEROCK_PUBLIC_URL}/static/{c['image_path']}"
    except Exception:
        pass
    return None

def _notify_whatsapp_poll_results(poll_id):
    """Send 2 WA messages to מצעד שבועי when voting closes:
    1. Total voter count  2. First-place song label (+ a link to its
    Palash-form photo, if the winning song has one on file — sent as a URL
    rather than an attached image, since Baileys-sent images were getting
    stuck on 'waiting for this message' for the recipient)."""
    try:
        polls = _load_polls()
        poll  = next((p for p in polls if p['id'] == poll_id), None)
        if not poll:
            return
        votes = [v for v in _load_poll_votes() if v['poll_id'] == poll_id]
        total = len(votes)
        tally = {s['id']: 0 for s in poll.get('songs', [])}
        for v in votes:
            for sid in (v.get('song_ids') or []):
                if sid in tally:
                    tally[sid] += 1
        ranked = sorted(
            poll.get('songs', []),
            key=lambda x: (-tally.get(x['id'], 0),
                           -((x.get('slot') or 0) if x.get('group') == 'matzad' else 0))
        )
        _requests.post(
            'http://127.0.0.1:7733/send',
            json={'to': _WA_GROUP_MATZAD,
                  'message': f"🗳️ השבוע הצביעו {total} מצביעים במצעד הרוק של ישראל"},
            timeout=10,
        )
        if ranked:
            winner = ranked[0]
            label  = winner.get('label', '').strip()
            message = f"🥇 מקום ראשון: {label}"
            image_url = _find_palash_candidate_image(label)
            if image_url:
                message += f"\n\nתמונת זוכה:\n{image_url}"
            _requests.post('http://127.0.0.1:7733/send',
                            json={'to': _WA_GROUP_MATZAD, 'message': message},
                            timeout=10)
        winner_label = ranked[0].get('label', '?') if ranked else '?'
        print(f'[PollWatcher] WA results sent — {total} voters, winner: {winner_label}', flush=True)
    except Exception as e:
        print(f'[PollWatcher] WA results error: {e}', flush=True)


def _update_wp_vote_snippet_closed(poll_id):
    """Update WP snippet #55 to show 'voting closed' state."""
    if not WP_USERNAME or not WP_APP_PASS:
        return
    try:
        vote_url = f'{ZEROCK_PUBLIC_URL}/poll/{poll_id}'
        php_code = f"""add_action('wp_footer', function() {{
    echo '<script>
(function(){{
    function fixChartBtn() {{
        var btn = document.querySelector("a.chart-top-button");
        if (btn) {{
            btn.href = "{vote_url}";
            btn.textContent = "ההצבעה נסגרה — התוצאות ביום חמישי";
            btn.style.opacity = "0.6";
            btn.style.pointerEvents = "none";
        }}
    }}
    fixChartBtn();
    if (window.jQuery) {{ jQuery(document).on("ajaxComplete", fixChartBtn); }}
}})();
</script>';
}});"""
        import base64 as _b64c
        creds = _b64c.b64encode(f'{WP_USERNAME}:{WP_APP_PASS}'.encode()).decode()
        hdrs  = {'Authorization': f'Basic {creds}', 'Content-Type': 'application/json'}
        r = _requests.patch(
            f'{WP_URL}/wp-json/code-snippets/v1/snippets/55',
            json={'code': php_code, 'scope': 'front-end'},
            auth=(WP_USERNAME, WP_APP_PASS), timeout=15
        )
        print(f'[PollWatcher] WP snippet close update: {r.status_code}', flush=True)
    except Exception as e:
        print(f'[PollWatcher] WP snippet update error: {e}', flush=True)


threading.Thread(target=_poll_close_watcher, daemon=True).start()

# ── Background queue cache ────────────────────────────────────────────────────
# Rocky rotation order matches rocky.liq: rotate([english1, english2, hebrew1, english3, hebrew2, jingle])
# Each source has an explicit id= set in rocky.liq so these names are stable.
ROCKY_ROTATION = ['src_e1', 'src_e2', 'src_h1', 'src_e3', 'src_h2', 'src_j']

_queue_cache = {'queue': [], 'next_tracks': [], 'on_air': None, '_cycle': 0, '_updated': ''}
_queue_cache_lock = threading.Lock()

def _rid_label(meta_raw, rid):
    """Return (label, is_jingle) for a RID's metadata."""
    title  = _get_metadata_field(meta_raw, 'title')
    artist = _get_metadata_field(meta_raw, 'artist')
    uri    = _get_metadata_field(meta_raw, 'filename') or _get_metadata_field(meta_raw, 'uri')
    is_jingle = 'jingle' in (uri or '').lower()
    if is_jingle:
        label = title or os.path.splitext(os.path.basename(uri))[0] if uri else f"Item {rid}"
        return label, True
    if title and artist:
        label = f"{title} — {artist}"
    elif title:
        label = title
    elif uri:
        label = os.path.splitext(os.path.basename(uri))[0]
    else:
        label = ''
    return label, False

def _lq_session(commands):
    """Open one telnet connection, send all commands, collect responses delimited by END."""
    s = socket.socket()
    s.settimeout(5)
    s.connect((LQ_HOST, LQ_PORT))
    buf = b""
    # Drain banner (Liquidsoap sends one on connect)
    s.settimeout(1)
    try:
        buf = s.recv(8192)
    except Exception:
        pass

    results = []
    for cmd in commands:
        s.sendall((cmd + "\n").encode())
        # Read until END\r\n appears
        response = b""
        s.settimeout(3)
        deadline = time.time() + 3
        while time.time() < deadline:
            try:
                chunk = s.recv(4096)
                if not chunk:
                    break
                response += chunk
                if b"\nEND" in response or b"\rEND" in response:
                    break
            except socket.timeout:
                break
            except Exception:
                break
        results.append(response.decode(errors='replace'))

    try:
        s.sendall(b"quit\n")
        s.close()
    except Exception:
        pass
    return results

def _queue_updater():
    cycle = 0
    while True:
        cycle += 1
        try:
            # Single connection for phase 1
            raw = _lq_session(["shows.queue", "request.on_air", "request.all"])
            if len(raw) < 3:
                time.sleep(5)
                continue
            shows_raw, on_air_raw, all_raw = raw[0], raw[1], raw[2]

            queue_rids = [l.strip() for l in shows_raw.splitlines() if l.strip().isdigit()]
            on_air_ids = set(p for p in on_air_raw.split() if p.isdigit())
            shows_set  = set(queue_rids)
            rocky_rids = [p for p in all_raw.split()
                          if p.isdigit() and p not in shows_set]  # includes on_air

            # Fetch metadata for everything in one session
            all_rids = list(dict.fromkeys(queue_rids + rocky_rids))  # deduplicated
            meta_map = {}
            if all_rids:
                meta_results = _lq_session([f"request.metadata {r}" for r in all_rids])
                for i, rid in enumerate(all_rids):
                    meta_map[rid] = meta_results[i] if i < len(meta_results) else ""

            # Parse scheduled show queue items
            queue_items = []
            for rid in queue_rids:
                try:
                    meta_raw = meta_map.get(rid, "")
                    title = _get_metadata_field(meta_raw, 'title')
                    uri   = _get_metadata_field(meta_raw, 'filename') or _get_metadata_field(meta_raw, 'uri')
                    name  = title or (os.path.splitext(os.path.basename(uri))[0] if uri else f"Item {rid}")
                    queue_items.append(name)
                except Exception:
                    queue_items.append(f"Item {rid}")

            # Find next Rocky track using rotation order
            # 1. Find on-air source → 2. Step to next in rotation → 3. Find that RID
            next_tracks = []
            try:
                on_air_source = ''
                for rid in on_air_ids:
                    on_air_source = _get_metadata_field(meta_map.get(rid, ''), 'source')
                    if on_air_source:
                        break

                if on_air_source in ROCKY_ROTATION:
                    cur_idx  = ROCKY_ROTATION.index(on_air_source)
                    next_src = ROCKY_ROTATION[(cur_idx + 1) % len(ROCKY_ROTATION)]
                    # Find the buffered RID belonging to next_src
                    for rid in rocky_rids:
                        if rid in on_air_ids:
                            continue
                        src = _get_metadata_field(meta_map.get(rid, ''), 'source')
                        if src == next_src:
                            label, is_jingle = _rid_label(meta_map.get(rid, ''), rid)
                            if label:
                                next_tracks.append({'label': label, 'jingle': is_jingle})
                            break
                else:
                    # Rotation source IDs not yet updated (Liquidsoap not restarted yet)
                    # Fall back to first non-on-air candidate
                    for rid in rocky_rids:
                        if rid not in on_air_ids:
                            label, is_jingle = _rid_label(meta_map.get(rid, ''), rid)
                            if label:
                                next_tracks.append({'label': label, 'jingle': is_jingle})
                            break
            except Exception as e:
                print(f"[QUEUE] next-track lookup error: {e}", flush=True)

            # Build on-air entry (what's playing right now)
            # Also exposes title/artist/uri so _np_updater can stay in sync.
            # Priority: shows (0) > src_zikaron when active (1) > everything else (2).
            # Within same priority, prefer the most recently started RID.
            # Stale RIDs (on_air_timestamp > 4h ago) are skipped unless they're the only option.
            _zikaron_on = _zikaron_lq_state  # bool — is zikaron currently active in LQ
            _SRC_PRIORITY = {'shows': 0, 'src_zikaron': 1 if _zikaron_on else 99}
            _schedule     = load_schedule()   # for is_show corroboration + name lookup below
            _now_ts       = time.time()
            _STALE_SECS   = 4 * 3600   # 4 hours
            on_air_info   = None
            _best_pri     = 999
            _best_ts      = -1
            try:
                for rid in on_air_ids:
                    meta_raw  = meta_map.get(rid, '')
                    uri = (_get_metadata_field(meta_raw, 'filename')
                           or _get_metadata_field(meta_raw, 'uri'))
                    label, is_jingle = _rid_label(meta_raw, rid)
                    if not (label or uri):
                        continue
                    source = _get_metadata_field(meta_raw, 'source') or ''
                    pri = _SRC_PRIORITY.get(source, 2)
                    try:
                        ts = float(_get_metadata_field(meta_raw, 'on_air_timestamp') or '0')
                    except Exception:
                        ts = 0
                    # Skip RIDs that have been "on air" for more than 4 hours — they are
                    # stale Liquidsoap artifacts from a previous session/source
                    if ts > 0 and (_now_ts - ts) > _STALE_SECS:
                        continue
                    if pri < _best_pri or (pri == _best_pri and ts > _best_ts):
                        _best_pri  = pri
                        _best_ts   = ts
                        title_oa   = _get_metadata_field(meta_raw, 'title')
                        artist_oa  = _get_metadata_field(meta_raw, 'artist')
                        is_show_path = bool(uri) and (LOCAL_TEMP in uri or NAS_TEMP in uri)
                        raw_label  = label or (os.path.splitext(os.path.basename(uri))[0] if uri else '')
                        # A path under LOCAL_TEMP/NAS_TEMP is NOT on its own proof a show is
                        # airing — e.g. a leftover auto-rerun download can linger there as a
                        # stale/orphaned Liquidsoap request (esp. one with no on_air_timestamp,
                        # which skips the staleness filter above entirely). Require corroboration
                        # from an actually-triggered schedule entry before trusting is_show=True —
                        # this flag gates restart safety, so a false positive here is cheap
                        # (blocks a safe restart) but a false negative is not (allows one during
                        # a real show).
                        _best_show = None
                        if is_show_path:
                            try:
                                _now_for_seek = datetime.now()
                                _cutoff_seek  = _now_for_seek - timedelta(hours=6)
                                for _s in _schedule:
                                    _ta = _s.get('triggered_at')
                                    if not _ta:
                                        continue
                                    try:
                                        _ta_dt = datetime.fromisoformat(_ta)
                                    except Exception:
                                        continue
                                    if _ta_dt >= _cutoff_seek and _ta_dt <= _now_for_seek:
                                        if _best_show is None or _ta_dt > datetime.fromisoformat(_best_show.get('triggered_at','')):
                                            _best_show = _s
                                if _best_show:
                                    raw_label = _best_show.get('name') or _best_show.get('show_name') or raw_label
                            except Exception:
                                pass
                        is_show = is_show_path and _best_show is not None
                        on_air_info = {
                            'label':  raw_label,
                            'title':  title_oa,
                            'artist': artist_oa,
                            'uri':    uri,
                            'jingle': is_jingle,
                            'show':   is_show,
                        }
            except Exception as e:
                print(f"[QUEUE] on-air info error: {e}", flush=True)

            with _queue_cache_lock:
                _queue_cache['queue']       = queue_items
                _queue_cache['next_tracks'] = next_tracks
                _queue_cache['on_air']      = on_air_info
                _queue_cache['_cycle']      = cycle
                _queue_cache['_updated']    = datetime.now().isoformat()
        except Exception as e:
            print(f"[QUEUE] cycle {cycle} ERROR: {e}", flush=True)
        time.sleep(3)

threading.Thread(target=_queue_updater, daemon=True).start()

# Files uploaded via play-now that need cleanup after playing
_play_now_cleanup = []   # list of {'file': path, 'delete_after': datetime}
_play_now_lock = threading.Lock()

def _play_now_cleanup_loop():
    while True:
        time.sleep(30)
        now = datetime.now()
        with _play_now_lock:
            remaining = []
            for entry in _play_now_cleanup:
                if now >= entry['delete_after']:
                    try:
                        if os.path.exists(entry['file']):
                            os.remove(entry['file'])
                            print(f"[Cleanup] Deleted play-now file: {entry['file']}")
                    except Exception as e:
                        print(f"[Cleanup] Error deleting {entry['file']}: {e}")
                else:
                    remaining.append(entry)
            _play_now_cleanup[:] = remaining

threading.Thread(target=_play_now_cleanup_loop, daemon=True).start()

# ─── Routes ───────────────────────────────────────────────────────────────────

@app.route('/')
def index():
    schedule = load_schedule()
    now = datetime.now()
    upcoming = sorted(
        [s for s in schedule if not s.get('triggered') and
         datetime.fromisoformat(s['scheduled_time']) > now],
        key=lambda x: x['scheduled_time']
    )
    cutoff_7d = (now - timedelta(days=7)).isoformat()
    past = sorted(
        [s for s in schedule if s.get('triggered') and
         s.get('triggered_at', '') >= cutoff_7d],
        key=lambda x: x.get('triggered_at', ''),
        reverse=True
    )

    # Al HaRoker self-scheduling data for the admin panel
    all_bookings = _load_al_haroker_bookings()
    today_str    = now.date().isoformat()
    # Upcoming = not yet past, sorted by date
    ah_upcoming  = sorted(
        [b for b in all_bookings if b['date'] >= today_str],
        key=lambda b: b['date']
    )
    # Calendar link: show next month if we're in the last 3 days of current month
    if now.month == 12:
        last_day = datetime(now.year + 1, 1, 1) - timedelta(days=1)
        cal_year, cal_month = (now.year + 1, 1) if (last_day.date() - now.date()).days <= 2 else (now.year, 12)
    else:
        last_day = datetime(now.year, now.month + 1, 1) - timedelta(days=1)
        if (last_day.date() - now.date()).days <= 2:
            cal_year, cal_month = (now.year, now.month + 1) if now.month < 12 else (now.year + 1, 1)
        else:
            cal_year, cal_month = now.year, now.month
    # Clamp to schedule start
    if (cal_year, cal_month) < (AL_HAROKER_SCHEDULE_START.year, AL_HAROKER_SCHEDULE_START.month):
        cal_year, cal_month = AL_HAROKER_SCHEDULE_START.year, AL_HAROKER_SCHEDULE_START.month
    ah_calendar_url = f"{ZEROCK_PUBLIC_URL}/al-haroker-schedule/{cal_year}/{cal_month}"
    ah_upload_base  = ZEROCK_PUBLIC_URL

    # Erev Albumim calendar link — same month logic, clamped to schedule start
    ea_cal_year, ea_cal_month = cal_year, cal_month
    if (ea_cal_year, ea_cal_month) < (EREV_ALBUMIM_SCHEDULE_START.year, EREV_ALBUMIM_SCHEDULE_START.month):
        ea_cal_year, ea_cal_month = EREV_ALBUMIM_SCHEDULE_START.year, EREV_ALBUMIM_SCHEDULE_START.month
    ea_calendar_url = f"{ZEROCK_PUBLIC_URL}/erev-albumim-schedule/{ea_cal_year}/{ea_cal_month}"

    # Polls for matzad admin panel
    all_polls   = _load_polls()
    active_polls = sorted(
        [{**p, 'open': _poll_is_open(p, now)} for p in all_polls],
        key=lambda p: p.get('closes_at') or p.get('opens_at') or '',
        reverse=True
    )[:10]  # show last 10 polls

    from flask import make_response
    resp = make_response(render_template('index.html',
        upcoming=upcoming,
        past=past,
        lq_running=liquidsoap_running(),
        ah_upcoming=ah_upcoming,
        ah_calendar_url=ah_calendar_url,
        ah_upload_base=ah_upload_base,
        heb_months=_HEB_MONTHS,
        heb_days=_HEB_DAYS,
        active_polls=active_polls,
        zerock_public_url=ZEROCK_PUBLIC_URL,
        ea_calendar_url=ea_calendar_url,
    ))
    resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate'
    resp.headers['Pragma'] = 'no-cache'
    return resp

@app.route('/<path:slug>')
def show_upload_page(slug):
    show_cfg = next((s for s in SHOW_SCHEDULE if _show_slug(s) == slug or _slug_en(s) == slug), None)
    if not show_cfg:
        return "Show not found", 404
    broadcast_dt = _next_broadcast_dt(show_cfg)
    upload_dt    = _calc_upload_dt(broadcast_dt, show_cfg) if broadcast_dt else None
    rerun_dt     = _calc_rerun_dt(broadcast_dt, show_cfg)  if broadcast_dt else None
    return render_template('show_form.html',
        show      = show_cfg,
        season_default = _SEASON_SHOWS.get(show_cfg['key'], ''),
        label     = _show_label(show_cfg),
        broadcast = broadcast_dt.isoformat() if broadcast_dt else None,
        upload    = upload_dt.isoformat()    if upload_dt    else None,
        rerun     = rerun_dt.isoformat()     if rerun_dt     else None,
    )

@app.route('/api/nowplaying')
def api_nowplaying():
    np = get_now_playing()
    with _queue_cache_lock:
        on_air = _queue_cache.get('on_air')
    if on_air:
        np['on_air_label']  = on_air.get('label', '') or on_air.get('title', '')
        np['on_air_artist'] = on_air.get('artist', '')
        np['on_air_show']   = bool(on_air.get('show'))
        np['on_air_jingle'] = bool(on_air.get('jingle'))
    return jsonify(np)


# NOTE: /api/live-show was REMOVED (2026-06). WP "now playing" now pulls ONLY
# from the weekly board (zerock_now_playing_json), per the board-driven design.
# The live-stream override is intentionally gone — the board (refreshed Saturday
# midnight + on Al Haroker/Erev Albumim upload) is the single source of truth.


@app.route('/api/history')
def api_history():
    return jsonify(list(reversed(get_history_24h())))

@app.route('/api/exclude-track', methods=['POST'])
def api_exclude_track():
    """Remove a Rocky track from playlists so it never plays again.
    Accepts either a full path or just a filename (basename).
    If only a filename is given, the playlists are searched for a matching line.
    """
    data = request.get_json(silent=True) or {}
    track_path = data.get('path', '').strip()
    if not track_path:
        return jsonify({'error': 'path required'}), 400

    # If we only have a basename (no directory separator), search the playlists
    # to resolve it to a full path so we can remove the right line.
    if '/' not in track_path:
        basename = track_path
        for pl_path in [ENGLISH_PLAYLIST, HEBREW_PLAYLIST]:
            if not os.path.exists(pl_path):
                continue
            try:
                with open(pl_path) as f:
                    for line in f:
                        candidate = line.rstrip('\r\n')
                        if os.path.basename(candidate) == basename:
                            track_path = candidate
                            break
            except Exception:
                pass
            if '/' in track_path:
                break  # found

    # Load existing exclusion list
    try:
        if os.path.exists(EXCLUDED_FILE):
            with open(EXCLUDED_FILE) as f:
                excluded = json.load(f)
        else:
            excluded = []
    except Exception:
        excluded = []

    if track_path not in excluded:
        excluded.append(track_path)
        try:
            with open(EXCLUDED_FILE, 'w') as f:
                json.dump(excluded, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"[exclude-track] Failed to save excluded list: {e}")

    # Remove from playlist file(s) — match by full path OR by basename fallback
    removed_from = []
    basename_fallback = os.path.basename(track_path)
    for pl_path in [ENGLISH_PLAYLIST, HEBREW_PLAYLIST]:
        if not os.path.exists(pl_path):
            continue
        try:
            with open(pl_path) as f:
                lines = f.readlines()
            new_lines = [l for l in lines
                         if l.rstrip('\r\n') != track_path
                         and os.path.basename(l.rstrip('\r\n')) != basename_fallback]
            if len(new_lines) < len(lines):
                with open(pl_path, 'w') as f:
                    f.writelines(new_lines)
                removed_from.append(os.path.basename(pl_path))
                print(f"[exclude-track] Removed '{track_path}' from {pl_path}")
        except Exception as e:
            print(f"[exclude-track] Error modifying {pl_path}: {e}")

    # Reload Liquidsoap playlists so it picks up the change
    if removed_from:
        reload_cmds = ['src_e1.reload', 'src_e2.reload', 'src_h1.reload', 'src_e3.reload', 'src_h2.reload']
        lq_send(reload_cmds)

    return jsonify({'ok': True, 'removed_from': removed_from})

def get_external_stream_active():
    """Check if external stream is active."""
    _, ext = get_stream_states()
    return ext

@app.route('/api/status')
def api_status():
    lq = liquidsoap_running()
    local_active, ext_active = get_stream_states() if lq else (False, False)
    zikaron_sched = load_zikaron_schedule()
    zikaron_on    = is_zikaron_window()
    zikaron_type  = get_zikaron_type()
    np = get_now_playing()
    return jsonify({
        "liquidsoap":             lq,
        "stream_active":          local_active,
        "external_stream_active": ext_active,
        "now_playing":            np,
        "zikaron_active":         zikaron_on,
        "zikaron_type":           zikaron_type,
        "zikaron_schedule":       zikaron_sched,
    })

# ─── Read-only log access ─────────────────────────────────────────────────────
# Token-gated tail/grep endpoint over web/liquidsoap logs so we don't have to
# rely on SSH for after-the-fact investigation. Public via Caddy at
#   https://rocky.kupernet.com/logs/?token=...
_LOGS_TOKEN = os.environ.get('LOGS_TOKEN') or hashlib.sha256(b'YudaKaka2026!').hexdigest()[:24]
_LOG_FILES = {
    'web':                f"{RADIO_DIR}/logs/web.log",
    'liquidsoap':         f"{RADIO_DIR}/logs/liquidsoap.log",
    'liquidsoap-stderr':  f"{RADIO_DIR}/logs/liquidsoap-stderr.log",
    'liquidsoap-stdout':  f"{RADIO_DIR}/logs/liquidsoap-stdout.log",
    'now-playing':        f"{RADIO_DIR}/now_playing.txt",
}

@app.route('/logs/')
@app.route('/logs/<path:logfile>')
def admin_logs(logfile=None):
    """Tail/grep recent lines from a log file. Read-only.

    Auth: ?token=<LOGS_TOKEN>  (also accepts X-Logs-Token header)
    Params:
      n     — number of trailing lines (default 500, max 50000)
      grep  — Python regex; only lines matching are kept (applied before tail)
    Without a logfile name, returns a JSON listing of available logs.
    """
    token = request.args.get('token') or request.headers.get('X-Logs-Token', '')
    if token != _LOGS_TOKEN:
        return Response('Unauthorized\n', status=401, mimetype='text/plain')

    if not logfile:
        out = []
        for k, p in _LOG_FILES.items():
            try:
                st = os.stat(p)
                out.append({
                    'name':  k,
                    'path':  p,
                    'size':  st.st_size,
                    'mtime': datetime.fromtimestamp(st.st_mtime).isoformat(),
                })
            except FileNotFoundError:
                out.append({'name': k, 'path': p, 'missing': True})
        return jsonify(out)

    p = _LOG_FILES.get(logfile)
    if not p:
        return Response(f"unknown log: {logfile}\n", status=404, mimetype='text/plain')
    if not os.path.exists(p):
        return Response(f"log not present yet: {p}\n", status=404, mimetype='text/plain')

    try:
        n = max(1, min(int(request.args.get('n', 500)), 50000))
    except ValueError:
        return Response('n must be an integer\n', status=400, mimetype='text/plain')
    grep_pat = request.args.get('grep', '')
    rx = None
    if grep_pat:
        try:
            rx = re.compile(grep_pat)
        except re.error as e:
            return Response(f"bad regex: {e}\n", status=400, mimetype='text/plain')

    # Tail efficiently: read a bounded chunk from the end. If the user filtered
    # via grep, we need a wider window because matches may be sparse — so when
    # grep is set we read up to 8 MB from the tail; otherwise n*400 bytes.
    try:
        with open(p, 'rb') as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            window = 8 * 1024 * 1024 if rx else max(n * 400, 65536)
            f.seek(max(0, size - window))
            data = f.read().decode('utf-8', errors='replace')
        lines = data.splitlines()
        if rx is not None:
            lines = [l for l in lines if rx.search(l)]
        lines = lines[-n:]
        return Response('\n'.join(lines) + ('\n' if lines else ''),
                        mimetype='text/plain; charset=utf-8')
    except Exception as e:
        return Response(f"error reading log: {e}\n", status=500, mimetype='text/plain')


@app.route('/api/zikaron', methods=['GET'])
def api_zikaron_get():
    sched = load_zikaron_schedule()
    return jsonify({
        'schedule':    sched,
        'active':      is_zikaron_window(),
        'active_type': get_zikaron_type(),
    })

@app.route('/api/zikaron', methods=['POST'])
def api_zikaron_post():
    data  = request.get_json() or {}
    ztype = data.get('type', 'memorial')
    if ztype not in ('holocaust', 'memorial'):
        return jsonify({'error': 'type must be holocaust or memorial'}), 400

    sched = load_zikaron_schedule()

    if data.get('clear'):
        sched[ztype] = {'from': None, 'until': None}
        save_zikaron_schedule(sched)
        _sync_zikaron_to_lq()
        _sync_wp_board()
        return jsonify({'ok': True})

    from_iso  = data.get('from')
    until_iso = data.get('until')
    if not from_iso or not until_iso:
        return jsonify({'error': 'from and until are required'}), 400
    try:
        dt_from  = datetime.fromisoformat(from_iso)
        dt_until = datetime.fromisoformat(until_iso)
    except Exception:
        return jsonify({'error': 'Invalid datetime format'}), 400
    if dt_until <= dt_from:
        return jsonify({'error': 'until must be after from'}), 400

    sched[ztype] = {'from': dt_from.isoformat(), 'until': dt_until.isoformat()}
    save_zikaron_schedule(sched)
    _sync_zikaron_to_lq()
    _sync_wp_board()
    return jsonify({'ok': True, 'active': is_zikaron_window(), 'active_type': get_zikaron_type()})

def _get_metadata_field(meta_str, field):
    """Extract a metadata field value from Liquidsoap request.metadata output."""
    for line in meta_str.splitlines():
        line = line.strip()
        if line.lower().startswith(field + '='):
            return _fix_encoding(line.split('=', 1)[1].strip().strip('"'))
    return ''

@app.route('/api/on-air')
def api_on_air():
    """Real on-air check. NOTE: this route did not exist before 2026-08-18 —
    /api/on-air fell through to the '/<path:slug>' catch-all, which returns
    'Show not found' 404 for ANY unknown path. Every restart-guard that curled
    it therefore always saw 'Show not found' and treated live shows as safe.
    Guards should check: show_playing == false (or legacy: 'Show not found')."""
    with _queue_cache_lock:
        on_air = (_queue_cache.get('on_air') or {}).copy()
    show_playing = bool(on_air.get('show'))
    if not show_playing:
        # Legacy-compatible body: old guards grep for 'Show not found'
        return jsonify({'show_playing': False, 'note': 'Show not found', 'on_air': on_air})
    return jsonify({'show_playing': True, 'on_air': on_air})


@app.route('/api/queue-status')
def api_queue_status():
    """Return shows queue items + next buffered Rocky track (from background cache)."""
    with _queue_cache_lock:
        return jsonify(dict(_queue_cache))

def _update_stream_state(key, value):
    """Update one key in stream_states.json without a Liquidsoap read-back."""
    s = _load_stream_states()
    s[key] = value
    _save_stream_states(s['local_active'], s['ext_active'])

@app.route('/api/stream/stop', methods=['POST'])
def api_stream_stop():
    resp = lq_send(["var.set local_active = false"])
    _update_stream_state('local_active', False)
    return jsonify({"success": True, "response": resp.strip()[:200]})

@app.route('/api/stream/start', methods=['POST'])
def api_stream_start():
    resp = lq_send(["var.set local_active = true"])
    _update_stream_state('local_active', True)
    return jsonify({"success": True, "response": resp.strip()[:200]})

@app.route('/api/stream/external/start', methods=['POST'])
def api_stream_external_start():
    # Re-enable the source. The icecast output (declared fallible=true in
    # rocky.liq) auto-reconnects to icecast.live as soon as the source is
    # available again, reclaiming the /zerock mount.
    resp = lq_send(["var.set ext_active = true"])
    _update_stream_state('ext_active', True)
    return jsonify({"success": True, "response": resp.strip()[:200]})

@app.route('/api/stream/external/stop', methods=['POST'])
def api_stream_external_stop():
    # Mark the source unavailable. With fallible=true on the output (in
    # rocky.liq), Liquidsoap disconnects from icecast.live and releases the
    # /zerock mount so another broadcaster can take over.
    resp = lq_send(["var.set ext_active = false"])
    _update_stream_state('ext_active', False)
    return jsonify({"success": True, "response": resp.strip()[:200]})


# ─── Rocky smart transitions: review / preview / manual adjustment ─────────────
# (routes live in rocky_transitions_web.py so they can also be tested on their own)
try:
    import rocky_transitions_web as _rtw
    _rtw.register(app, RADIO_DIR, globals().get('_rocky_loudness'), lq_send)
except Exception as _rtw_e:
    print(f"[Transitions] web routes unavailable: {_rtw_e}", flush=True)


@app.route('/api/playlists/rebuild', methods=['POST'])
def api_playlists_rebuild():
    """Rescan NAS folders, rewrite M3U playlists, and tell Liquidsoap to reload them."""
    try:
        counts = rebuild_playlists()
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    reload_cmds = [
        "src_e1.reload", "src_e2.reload", "src_e3.reload",
        "src_h1.reload", "src_h2.reload", "src_j.reload",
        "src_zikaron.reload",
    ]
    lq_resp = lq_send(reload_cmds)
    errors = {k: v for k, v in counts.items() if isinstance(v, str)}
    if errors:
        return jsonify({"error": "Rebuild incomplete", "counts": counts, "liquidsoap": lq_resp[:300]}), 500
    return jsonify({"success": True, "counts": counts, "liquidsoap": lq_resp[:300]})


@app.route('/api/liquidsoap/restart', methods=['POST'])
def api_liquidsoap_restart():
    """Restart the Liquidsoap systemd unit. Brief stream drop is expected."""
    try:
        r = subprocess.run(
            ['sudo', '-n', 'systemctl', 'restart', 'zerock-liquidsoap'],
            capture_output=True, text=True, timeout=45,
        )
    except subprocess.TimeoutExpired:
        return jsonify({"error": "Restart timed out"}), 504
    if r.returncode != 0:
        err = (r.stderr or r.stdout or "restart failed").strip()
        return jsonify({"error": err[:400]}), 500
    st = subprocess.run(
        ['sudo', '-n', 'systemctl', 'is-active', 'zerock-liquidsoap'],
        capture_output=True, text=True, timeout=10,
    )
    return jsonify({"success": True, "status": (st.stdout or "").strip() or "restarted"})

@app.route('/live')
def live_stream_page():
    """Simple toggle page for external stream (live broadcast from remote location)."""
    _, ext = get_stream_states()
    return render_template('live_stream.html', ext_active=ext)

@app.route('/api/stream/external/status', methods=['GET'])
def api_stream_external_status():
    _, ext = get_stream_states()
    return jsonify({"ext_active": ext})

# ─── Listener count (Icecast stats) ───────────────────────────────────────────

_listener_history = []   # list of {"ts": float, "local": int|None, "ext": int|None}
_listener_history_lock = threading.Lock()
_LISTENER_HISTORY_MAX = 240   # ~1 hour of 15s readings

_listener_stats_lock = threading.Lock()

def _load_listener_stats():
    try:
        with open(LISTENER_STATS_FILE) as f:
            return json.load(f)
    except Exception:
        return []

def _save_listener_stats_locked(records):
    with open(LISTENER_STATS_FILE, 'w') as f:
        json.dump(records, f, separators=(',', ':'))

_ICECAST_LOCAL = 'http://localhost:8000/status-json.xsl'
_ICECAST_EXT   = 'http://icecast.live:8001/status-json.xsl'

def _parse_icecast_source(url, timeout=4):
    """Fetch Icecast status-json.xsl and return dict with listeners/peak/title, or None."""
    try:
        import urllib.request as _urllib_req
        r    = _urllib_req.urlopen(url, timeout=timeout)
        data = json.loads(r.read().decode('utf-8', errors='replace'))
        src  = data.get('icestats', {}).get('source', {})
        if isinstance(src, list):
            src = src[0] if src else {}
        if not src:
            return None
        return {
            'listeners': int(src.get('listeners', 0)),
            'peak':      int(src.get('listener_peak', 0)),
            'title':     src.get('title', ''),
        }
    except Exception:
        return None

@app.route('/api/listeners', methods=['GET'])
def api_listeners():
    import concurrent.futures as _cf
    now = time.time()

    # Fetch local + external in parallel
    with _cf.ThreadPoolExecutor(max_workers=2) as pool:
        f_local = pool.submit(_parse_icecast_source, _ICECAST_LOCAL, 4)
        f_ext   = pool.submit(_parse_icecast_source, _ICECAST_EXT,   5)
        local_stats = f_local.result()
        ext_stats   = f_ext.result()

    local_count = local_stats['listeners'] if local_stats else None
    ext_count   = ext_stats['listeners']   if ext_stats   else None

    # Record reading if at least one source responded
    if local_count is not None or ext_count is not None:
        with _listener_history_lock:
            _listener_history.append({
                'ts':    now,
                'local': local_count,
                'ext':   ext_count,
            })
            if len(_listener_history) > _LISTENER_HISTORY_MAX:
                del _listener_history[:-_LISTENER_HISTORY_MAX]

    with _listener_history_lock:
        history = list(_listener_history)

    return jsonify({
        'local':   local_stats,
        'ext':     ext_stats,
        'history': history,
        'ok':      local_stats is not None or ext_stats is not None,
    })

def _listener_stats_collector():
    """Background thread: sample listener counts every 15 min, persist to disk."""
    while True:
        try:
            now = datetime.now()
            minutes_to_next = 15 - (now.minute % 15)
            seconds_to_next = minutes_to_next * 60 - now.second
            time.sleep(max(1, seconds_to_next))

            import concurrent.futures as _cf2
            with _cf2.ThreadPoolExecutor(max_workers=2) as pool:
                f_local = pool.submit(_parse_icecast_source, _ICECAST_LOCAL, 4)
                f_ext   = pool.submit(_parse_icecast_source, _ICECAST_EXT,   5)
                local_s = f_local.result()
                ext_s   = f_ext.result()

            with _queue_cache_lock:
                _on_air = _queue_cache.get('on_air') or {}
            if _on_air.get('show'):
                # 1. URI key matching — works for autorerun_* and uploaded show files
                _uri = _on_air.get('uri', '')
                _bn  = os.path.splitext(os.path.basename(_uri))[0].lower() if _uri else ''
                show_name = None
                # 1a. (2026-11-23) Exact file match against the schedule entry that owns
                #     this audio file: its show_key/broadcaster are authoritative. The old
                #     substring match alone labelled every file containing "forte" (Roy's
                #     upload, autorerun_forte_tal_*) as the first 'forte' config = Ahiad.
                try:
                    _fn = os.path.basename(_uri) if _uri else ''
                    _own = None
                    if _fn:
                        for _s in load_schedule():
                            _fps = (os.path.basename(_s.get('file_path') or ''),
                                    os.path.basename(_s.get('nas_path') or ''))
                            if _fn in _fps and _s.get('triggered_at'):
                                if _own is None or _s['triggered_at'] > _own['triggered_at']:
                                    _own = _s
                    if _own:
                        _cfg = next((c for c in SHOW_SCHEDULE if c['key'] == _own.get('show_key')), None)
                        if _cfg:
                            _bc = ((_own.get('broadcaster') or '').strip()
                                   or _resolve_broadcaster(_cfg).strip())
                            show_name = f"{_cfg['name']} — {_bc}" if _bc else _cfg['name']
                except Exception:
                    show_name = None
                # 1b. Key-in-filename fallback: longest key wins ('forte_tal' beats 'forte')
                if not show_name:
                    for _sc in sorted(SHOW_SCHEDULE, key=lambda c: -len(c['key'])):
                        if _sc['key'].lower() in _bn:
                            _bc = (_sc.get('broadcaster') or '').strip()
                            show_name = f"{_sc['name']} — {_bc}" if _bc else _sc['name']
                            break
                # 2. Fallback: find the most recently triggered schedule entry (covers
                #    ערב של אלבומים and other shows whose track files lack the show key)
                if not show_name:
                    try:
                        _now_fb  = datetime.now()
                        _cut_fb  = _now_fb - timedelta(hours=6)
                        _best_fb = None
                        for _s in load_schedule():
                            _ta = _s.get('triggered_at')
                            if not _ta:
                                continue
                            _ta_dt = datetime.fromisoformat(_ta)
                            if _cut_fb <= _ta_dt <= _now_fb:
                                if _best_fb is None or _ta_dt > datetime.fromisoformat(_best_fb['triggered_at']):
                                    _best_fb = _s
                        if _best_fb:
                            _nm = (_best_fb.get('name') or '').strip()
                            _bc = (_best_fb.get('broadcaster') or '').strip()
                            show_name = f"{_nm} — {_bc}" if (_nm and _bc) else (_nm or None)
                    except Exception:
                        pass
                if not show_name:
                    show_name = 'Show'
            else:
                show_name = 'Rocky'
            record = {
                'ts':    datetime.now().strftime('%Y-%m-%dT%H:%M'),
                'local': local_s['listeners'] if local_s else None,
                'ext':   ext_s['listeners']   if ext_s   else None,
                'title': (local_s or ext_s or {}).get('title', ''),
                'show':  show_name,
            }
            with _listener_stats_lock:
                records = _load_listener_stats()
                records.append(record)
                cutoff  = (datetime.now() - timedelta(days=365)).strftime('%Y-%m-%dT%H:%M')
                records = [r for r in records if r.get('ts', '') >= cutoff]
                _save_listener_stats_locked(records)
            print(f"[ListenerStats] {record['ts']} local={record['local']} ext={record['ext']}", flush=True)
        except Exception as e:
            print(f'[ListenerStats] Error: {e}', flush=True)

threading.Thread(target=_listener_stats_collector, daemon=True).start()

# ── WhatsApp bridge watchdog (added 2026-08-26) ───────────────────────────────
# The bridge can silently lose its session (e.g. a reboot corrupting creds.json
# mid-write — happened 2026-08-23, went unnoticed for 3 days until a scheduled
# WA send failed) with no other visible symptom. Alerts by EMAIL, since "the
# bridge is down" is exactly the condition that rules out alerting via WhatsApp.
_WA_ALERT_EMAIL   = 'kuperoy@gmail.com'
_wa_watchdog_state = {'down_since': None, 'last_alert': None}

def _wa_bridge_watchdog():
    ALERT_AFTER_MIN = 20   # how long down before the first alert
    RE_ALERT_HOURS  = 4    # re-alert cadence while still down
    while True:
        time.sleep(300)   # check every 5 min
        try:
            r = _requests.get('http://127.0.0.1:7733/status', timeout=8)
            ready = bool(r.json().get('ready'))
        except Exception:
            ready = False
        now = datetime.now()
        if ready:
            if _wa_watchdog_state['down_since']:
                print('[WA-Watchdog] Bridge recovered', flush=True)
            _wa_watchdog_state['down_since'] = None
            _wa_watchdog_state['last_alert'] = None
            continue
        if _wa_watchdog_state['down_since'] is None:
            _wa_watchdog_state['down_since'] = now
        down_for_min = (now - _wa_watchdog_state['down_since']).total_seconds() / 60
        if down_for_min < ALERT_AFTER_MIN:
            continue
        last_alert = _wa_watchdog_state['last_alert']
        if last_alert and (now - last_alert).total_seconds() < RE_ALERT_HOURS * 3600:
            continue
        try:
            body = (
                f"WhatsApp bridge has been disconnected for {int(down_for_min)} minutes "
                f"(down since {_wa_watchdog_state['down_since'].strftime('%Y-%m-%d %H:%M')}).\n\n"
                f"It likely needs a fresh QR scan — open http://192.168.1.166:7734/ "
                f"from a device on the LAN and re-link it in WhatsApp (Settings → "
                f"Linked Devices → Link a Device).\n\n"
                f"Recent scheduled WhatsApp sends (poll results, vote invites, "
                f"show notifications) will silently fail until this is fixed."
            )
            msg = MIMEText(body, 'plain', 'utf-8')
            msg['Subject'] = '⚠️ ZeRock WhatsApp bridge is down'
            msg['From']    = SMTP_FROM_ADDR
            msg['To']      = _WA_ALERT_EMAIL
            with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as s:
                s.ehlo(); s.starttls()
                s.login(SMTP_USER, SMTP_PASS)
                s.sendmail(SMTP_FROM_ADDR, [_WA_ALERT_EMAIL], msg.as_bytes())
            _wa_watchdog_state['last_alert'] = now
            print(f'[WA-Watchdog] Alert email sent (down {int(down_for_min)} min)', flush=True)
        except Exception as e:
            print(f'[WA-Watchdog] Alert email failed: {e}', flush=True)

threading.Thread(target=_wa_bridge_watchdog, daemon=True).start()

# ── Stale local-temp file watchdog (added 2026-08-28) ─────────────────────────
# LOCAL_TEMP is meant to be a short-lived upload landing pad, but album/playlist
# uploads (Erev Albumim, Mitsad) are never moved off it, and a stuck Podbean-retry
# can also pin a regular show's local copy indefinitely (seen 2026-08-28: one
# entry retried 4,438 times over 4 weeks). Both silently eat local disk until it
# fills and uploads start failing with ENOSPC (the incident that prompted this).
# Alerts by WhatsApp so it's caught in days, not weeks.
_ROY_WA_NUMBER = '972546787932@s.whatsapp.net'
_temp_watchdog_state = {'last_alert': None}

def _local_temp_watchdog():
    CHECK_EVERY_SEC     = 1800   # 30 min
    ORPHAN_AGE_HOURS    = 48     # zero schedule reference — NEVER legitimate, flag fast
    REFERENCED_AGE_DAYS = 14     # still referenced but this old — reruns can legitimately
                                 # need a file for ~a week, so give real breathing room
                                 # before treating "old but referenced" as suspicious
                                 # (see the 2026-08-29 incident: 136 NAS files, 11.6GB,
                                 # orphaned ~4 months by a schedule.json data-loss bug —
                                 # this watchdog exists so a repeat is caught in days).
    LOW_DISK_FREE_GB    = 3.0
    RE_ALERT_HOURS      = 12
    while True:
        time.sleep(CHECK_EVERY_SEC)
        try:
            now = datetime.now()
            issues = []

            # 1. Low disk space — on BOTH the app's own filesystem (direct cause of
            # the 2026-08-28 crash) and the NAS mount (2026-08-29: 11.6GB of orphans
            # found there — not urgent that day only because the NAS had headroom).
            for label, path, threshold in (('דיסק מקומי', RADIO_DIR, LOW_DISK_FREE_GB),
                                            ('דיסק NAS', '/mnt/nas', 50.0)):
                try:
                    free_gb = shutil.disk_usage(path).free / (1024 ** 3)
                    if free_gb < threshold:
                        issues.append(f"⚠️ מקום פנוי נמוך ב{label}: {free_gb:.1f}GB בלבד")
                except Exception as e:
                    print(f"[TempWatchdog] disk_usage error ({path}): {e}", flush=True)

            # 2. Files stuck in LOCAL_TEMP or NAS_TEMP — cross-reference against
            # schedule.json to explain WHY each one is still there.
            sched = load_schedule()
            referenced = {}
            for e in sched:
                for k in ('file_path', 'nas_path'):
                    if e.get(k):
                        referenced.setdefault(e[k], e)
                for f in (e.get('files') or []):
                    if f: referenced.setdefault(f, e)
                for f in (e.get('playlist_files') or []) + (e.get('palash_files') or []):
                    if f: referenced.setdefault(f, e)
                for album in (e.get('albums') or []):
                    for f in album:
                        if f: referenced.setdefault(f, e)

            stale = []
            for temp_dir, dir_label in ((LOCAL_TEMP, 'shows/ המקומית'), (NAS_TEMP, 'NAS ZeRock_Temp')):
                try:
                    for fn in os.listdir(temp_dir):
                        fpath = os.path.join(temp_dir, fn)
                        if not os.path.isfile(fpath):
                            continue
                        age_h = (now.timestamp() - os.path.getmtime(fpath)) / 3600
                        e = referenced.get(fpath)
                        if not e:
                            # Orphan — no legitimate reason to exist regardless of age,
                            # but still apply a short grace period for in-flight uploads.
                            if age_h < ORPHAN_AGE_HOURS:
                                continue
                            reason = 'קובץ יתום — אין הפניה בלוח השידורים'
                        else:
                            if age_h < REFERENCED_AGE_DAYS * 24:
                                continue
                            if e.get('albums') or e.get('playlist_files'):
                                reason = f"{e.get('name', '?')} — שידור אלבומים/פלייליסט שלא זז לשרת (מגבלה ידועה)"
                            elif e.get('upload_failed'):
                                reason = f"{e.get('name', '?')} — תקוע בניסיון העלאה חוזר ({e.get('upload_attempts', 0)} ניסיונות)"
                            else:
                                reason = f"{e.get('name', '?')} — מוזכר בלוח אך ישן מ-{REFERENCED_AGE_DAYS} ימים, כדאי לבדוק"
                        stale.append((f"[{dir_label}] {fn}", age_h, reason))
                except Exception as e:
                    print(f"[TempWatchdog] scan error ({temp_dir}): {e}", flush=True)

            if stale:
                lines = [f"• {fn[:60]} ({age_h/24:.1f} ימים) — {reason}"
                         for fn, age_h, reason in stale[:8]]
                more = f"\n...ועוד {len(stale) - 8} קבצים" if len(stale) > 8 else ""
                issues.append(f"⚠️ {len(stale)} קבצים תקועים בתיקיות זמניות:\n"
                              + "\n".join(lines) + more)

            if not issues:
                continue
            last_alert = _temp_watchdog_state['last_alert']
            if last_alert and (now - last_alert).total_seconds() < RE_ALERT_HOURS * 3600:
                continue

            msg = "🗄️ ZeRock — בדיקת דיסק ותיקיית שידורים זמנית\n\n" + "\n\n".join(issues)
            _requests.post('http://127.0.0.1:7733/send',
                            json={'to': _ROY_WA_NUMBER, 'message': msg}, timeout=10)
            _temp_watchdog_state['last_alert'] = now
            print(f"[TempWatchdog] Alert sent — {len(stale)} stale file(s)", flush=True)
        except Exception as e:
            print(f"[TempWatchdog] Error: {e}", flush=True)

threading.Thread(target=_local_temp_watchdog, daemon=True).start()

def _palash_oauth_token_watchdog():
    """The Palash Drive OAuth app is still in Google's 'Testing' publishing
    status, which caps refresh tokens at 7 days regardless of use (confirmed
    2026-09-08: all Drive syncs silently failed with invalid_grant once the
    token crossed that line). Reminds Roy by WhatsApp to re-run the local
    re-auth script (reauth_drive.py) before it lapses, since re-auth needs an
    interactive browser consent this server can't do on its own."""
    CHECK_EVERY_SEC = 6 * 3600   # 6 hours
    WARN_AFTER_DAYS = 6          # 1-day buffer before the 7-day hard cutoff
    RE_ALERT_HOURS  = 24
    last_alert = None
    while True:
        time.sleep(CHECK_EVERY_SEC)
        try:
            age_days = (time.time() - os.path.getmtime(DRIVE_OAUTH_TOKEN_PATH)) / 86400
            if age_days < WARN_AFTER_DAYS:
                continue
            now = datetime.now()
            if last_alert and (now - last_alert).total_seconds() < RE_ALERT_HOURS * 3600:
                continue
            msg = (f"🔑 ZeRock — טוקן ה-Drive של הפל\"ש בן {age_days:.1f} ימים "
                   f"(פג תוקף אחרי 7 ימים כל עוד האפליקציה ב-Testing ב-Google Cloud).\n\n"
                   f"צריך לרענן אותו — הרץ reauth_drive.py במחשב (דורש דפדפן) "
                   f"ותעלה את הטוקן החדש לשרת.")
            _requests.post('http://127.0.0.1:7733/send',
                            json={'to': _ROY_WA_NUMBER, 'message': msg}, timeout=10)
            last_alert = now
            print(f"[OAuthWatchdog] Alert sent — token age {age_days:.1f}d", flush=True)
        except Exception as e:
            print(f"[OAuthWatchdog] Error: {e}", flush=True)

threading.Thread(target=_palash_oauth_token_watchdog, daemon=True).start()


@app.route('/api/listener-stats/history')
def api_listener_stats_history():
    date_str = (request.args.get('date') or '').strip()   # YYYY-MM-DD
    hour_str = (request.args.get('hour') or '').strip()   # 0-23 or ''
    with _listener_stats_lock:
        records = _load_listener_stats()
    if date_str:
        prefix = f"{date_str}T{int(hour_str):02d}" if hour_str != '' else date_str
        records = [r for r in records if r.get('ts', '').startswith(prefix)]
    return jsonify({'records': records})


@app.route('/api/listener-stats/by-show')
def api_listener_stats_by_show():
    """Aggregate peak/avg listeners per show name over the last N days."""
    try:
        days = max(1, int(request.args.get('days', 90)))
    except Exception:
        days = 90
    cutoff = (datetime.now() - timedelta(days=days)).strftime('%Y-%m-%dT%H:%M')
    with _listener_stats_lock:
        records = _load_listener_stats()
    records = [r for r in records if r.get('ts', '') >= cutoff]

    agg = {}
    for r in records:
        show = (r.get('show') or 'Rocky').strip() or 'Rocky'
        if show not in agg:
            agg[show] = {'local': [], 'ext': []}
        if r.get('local') is not None:
            agg[show]['local'].append(r['local'])
        if r.get('ext') is not None:
            agg[show]['ext'].append(r['ext'])

    result = []
    for show, data in agg.items():
        lv, ev = data['local'], data['ext']
        result.append({
            'show':       show,
            'peak_local': max(lv) if lv else 0,
            'peak_ext':   max(ev) if ev else 0,
            'avg_local':  round(sum(lv) / len(lv)) if lv else 0,
            'avg_ext':    round(sum(ev) / len(ev)) if ev else 0,
            'samples':    max(len(lv), len(ev)),
        })
    result.sort(key=lambda x: -(x['peak_local'] + x['peak_ext']))
    return jsonify({'shows': result, 'days': days})


# ─── WordPress schedule board sync ────────────────────────────────────────────

WP_REST_BASE  = "https://zerockradio.com/wp-json"
WP_USER       = "eranharpaz@gmail.com"
WP_APP_PASS   = "WPp6 TLRs oghX cTCo lpzV sR0C"
WP_SCHEDULE_PAGE_ID = 254

# WP show page slugs (used to build links in the schedule board)
_WP_SLUGS = {
    'al_harocker':          'al-harocker',
    'rocktrip':             'rocktrip',
    'zifim':                'zifim',
    'black_parade':         'black-parade',
    'pascal':               'lo-bapaskol',
    'patrock_laila_eliran': 'patrock-laila',
    'patrock_laila_meir':   'patrock-laila',
    'hashulter':            'theshulter',
    'on_air':               'onair',
    'oy_vavoy':             'oyvavoy',
    'san_patrock_assaf':    'st-patrock',
    'san_patrock_itamar':   'st-patrock',
    'san_patrock_roi':      'st-patrock',
    'san_patrock_rivka':    'st-patrock',
    'time_warp':            'timewarp',
    'breakdown':            'breakdown',
    'singles':              'singles',
    'haachot':              'nurse',
    'on_the_mend':          'onthemend',
    'shabi':                'sotr',
    'forte':                'forte',
    'forte_tal':            'forte',
    'forte_roy':            'forte',
    'forte_eran':           'forte',
    'od_yom':               'od-yom',
    'ptzaim_haludim':       'wounds',
    'beat_on':              'beat-on',
    'stage_dive':           'stage-dive',
    'erev_albumim':         'erev-albumim',
    'matzad_harok':         'mitzad-harok',
}

# Show durations in hours (used to calculate slot height + end time)
_SHOW_DURATIONS_H = {
    'al_harocker': 1, 'rocktrip': 1, 'zifim': 2, 'black_parade': 1,
    'pascal': 2, 'patrock_laila_eliran': 1,
    'patrock_laila_meir': 1, 'hashulter': 1, 'on_air': 1, 'oy_vavoy': 2,
    'san_patrock_assaf': 1, 'san_patrock_itamar': 1, 'san_patrock_roi': 1,
    'san_patrock_rivka': 1, 'time_warp': 1, 'breakdown': 1, 'singles': 1,
    'haachot': 1, 'on_the_mend': 1, 'shabi': 1, 'forte': 1,
    'beat_on': 1, 'stage_dive': 1, 'erev_albumim': 7, 'matzad_harok': 2,
    'forte_tal': 1, 'forte_roy': 1, 'forte_eran': 1, 'rakevet_laila': 1.5, 'od_yom': 1, 'ptzaim_haludim': 1,
}

# Broadcaster display prefix rules
_WP_BROADCASTER_PREFIX = {
    'al_harocker':          'בעריכת ',
    'erev_albumim':         'בעריכת ',
    'patrock_laila_eliran': 'בעריכת ',
    'patrock_laila_meir':   'בעריכת ',
    'san_patrock_assaf':    'בעריכת ',
    'san_patrock_itamar':   'בעריכת ',
    'san_patrock_roi':      'בעריכת ',
    'time_warp':            'רוק קלאסי עם ',
    'singles':              'רוק ישראלי חדש עם ',
}

def _wp_broadcaster_str(show_cfg, is_rerun=False, override=None):
    """Return the broadcaster display string for the WP board. `override` is
    this week's actual broadcaster for shows with no fixed host (e.g. מצעד),
    taken from the real schedule.json entry rather than the static config."""
    key  = show_cfg['key']
    name = (override or '').strip() or _resolve_broadcaster(show_cfg)
    if not name:
        name = 'רוקי'
    prefix = _WP_BROADCASTER_PREFIX.get(key, '')
    result = prefix + name
    if is_rerun:
        result += ' / ש.ח.'
    return result

# ─── Board cancellation helpers ───────────────────────────────────────────────
def _week_start_sunday():
    """ISO date string of the most-recent Sunday (start of broadcast week)."""
    today = datetime.now().date()
    days_since_sunday = (today.weekday() + 1) % 7   # Mon=1…Sat=6…Sun=0
    return (today - timedelta(days=days_since_sunday)).isoformat()

def _load_board_cancellations():
    """Return set of show_keys cancelled from the board for this week."""
    try:
        with open(BOARD_CANCELLATIONS_FILE) as f:
            data = json.load(f)
        if data.get('week_start') != _week_start_sunday():
            return set()   # stale — different week
        return set(data.get('cancelled', []))
    except Exception:
        return set()

def _cancel_show_on_board(show_key):
    """Mark show_key as cancelled on the board for the current week."""
    cancelled = _load_board_cancellations()
    cancelled.add(show_key)
    try:
        with open(BOARD_CANCELLATIONS_FILE, 'w') as f:
            json.dump({'week_start': _week_start_sunday(), 'cancelled': list(cancelled)}, f)
    except Exception:
        pass

def _clear_board_cancellations():
    """Clear all board cancellations (called on Sunday midnight)."""
    try:
        with open(BOARD_CANCELLATIONS_FILE, 'w') as f:
            json.dump({'week_start': _week_start_sunday(), 'cancelled': []}, f)
    except Exception:
        pass

def _build_wp_schedule_slots():
    """Build a dict of day_index → list of show slot dicts for the WP schedule board.

    day_index: 0=Sun, 1=Mon, ..., 6=Sat
    SHOW_SCHEDULE day: 0=Mon..6=Sun  →  WP day: {0:1, 1:2, 2:3, 3:4, 4:5, 5:6, 6:0}

    Rules:
      - All shows with a fixed day appear every week at their regular time.
      - QUEUE_ONLY_BOARD_SHOWS (על הרוקר, ערב של אלבומים) appear ONLY when an
        upcoming non-triggered episode is found in the queue within 14 days.
      - Shows manually removed (deleted) from Rocky this week are hidden
        (tracked in board_cancellations.json, cleared each Sunday midnight).
      - Queue overrides: if a primary episode is rescheduled to a different
        day/time, the board reflects the new time.
    """
    DAY_MAP = {0: 1, 1: 2, 2: 3, 3: 4, 4: 5, 5: 6, 6: 0}
    slots = {d: [] for d in range(7)}

    board_cancelled = _load_board_cancellations()

    # ── Scan queue for overrides + queue-only shows ────────────────────────────
    queue_overrides       = {}   # show_key → (wp_day, start_h)   for regular rescheduled shows
    broadcaster_overrides = {}   # show_key → broadcaster name    for regular shows with no fixed host (e.g. מצעד)
    queue_only_entries = {}   # show_key → LIST of {wp_day, start_h, broadcaster}  for QUEUE_ONLY_BOARD_SHOWS
    # Track the earliest (soonest) datetime seen per (key, wp_day) to deduplicate
    # episodes that land on the same weekday in different weeks within the 14-day window.
    _queue_only_day_seen = {}   # (key, wp_day) → earliest datetime
    try:
        queue = load_schedule()
        now   = datetime.now()
        for entry in sorted(queue, key=lambda e: e.get('scheduled_time', '')):
            # Allow triggered queue-only shows that are CURRENTLY ON AIR
            # (triggered within the last show-duration hours) so the WP
            # "now playing" widget reflects what's actually broadcasting.
            _is_triggered = entry.get('triggered') or entry.get('is_rerun', False)
            if _is_triggered:
                _key_t = entry.get('show_key', '')
                _dur_t = _SHOW_DURATIONS_H.get(_key_t, 1)
                try:
                    _t_t = datetime.fromisoformat(entry.get('scheduled_time', ''))
                    _on_air = (_t_t <= now) and (now < _t_t + timedelta(hours=_dur_t))
                except Exception:
                    _on_air = False
                if not (_is_triggered and _on_air and _key_t in QUEUE_ONLY_BOARD_SHOWS):
                    continue
            key = entry.get('show_key')
            if not key:
                continue
            show_cfg_q = next((s for s in SHOW_SCHEDULE if s['key'] == key), None)
            try:
                t = datetime.fromisoformat(entry['scheduled_time'])
                if t < now - timedelta(hours=2) or t > now + timedelta(days=14):
                    continue
                ep_wp_day  = DAY_MAP[t.weekday()]
                ep_start_h = t.hour + t.minute / 60.0
                if key in QUEUE_ONLY_BOARD_SHOWS or (show_cfg_q and show_cfg_q['day'] is None):
                    # Queue-only shows (e.g. על הרוקר) only appear if the episode
                    # falls within the CURRENT board week (Sun–Sat).  The board
                    # transitions to the next week on Saturday evening at 18:00 —
                    # before that, next week's episodes are not yet shown.
                    #
                    # days_since_sun: 0=Sun, 1=Mon, …, 6=Sat  (Python Mon=0 → (wd+1)%7)
                    _days_since_sun = (now.weekday() + 1) % 7
                    _board_week_end = (
                        now + timedelta(days=(6 - _days_since_sun))
                    ).replace(hour=23, minute=59, second=59, microsecond=999999)
                    # Saturday evening (≥18:00): extend window to cover next week too
                    if now.weekday() == 5 and now.hour >= 18:
                        _board_week_end += timedelta(days=7)
                    if t > _board_week_end:
                        continue
                    _day_key = (key, ep_wp_day)
                    # Only keep the soonest episode per (show, weekday) — prevents
                    # two consecutive weeks' episodes from overlapping on the grid.
                    if _day_key in _queue_only_day_seen:
                        continue
                    _queue_only_day_seen[_day_key] = t
                    _bc_raw = (entry.get('broadcaster', '')
                               or (show_cfg_q.get('broadcaster', '') if show_cfg_q else ''))
                    _bc_prefix = _WP_BROADCASTER_PREFIX.get(key, '')
                    queue_only_entries.setdefault(key, []).append({
                        'wp_day':      ep_wp_day,
                        'start_h':     ep_start_h,
                        'broadcaster': (_bc_prefix + _bc_raw) if _bc_raw else '',
                    })
                else:
                    if key not in queue_overrides:
                        queue_overrides[key] = (ep_wp_day, ep_start_h)
                    _entry_bc = (entry.get('broadcaster') or '').strip()
                    if _entry_bc and key not in broadcaster_overrides:
                        broadcaster_overrides[key] = _entry_bc
            except Exception:
                pass
    except Exception:
        pass

    # ── Erev Albumim: populate the board from the self-scheduling bookings ──────
    # The weekly board reflects registered ערב של אלבומים Friday slots directly from
    # erev_albumim_bookings.json (even before any audio is uploaded). Deduped against
    # any real schedule entry already captured above (uploaded audio wins).
    try:
        _ea_cfg = next((s for s in SHOW_SCHEDULE if s['key'] == 'erev_albumim'), None)
        _ea_start_h = 17.0
        if _ea_cfg and _ea_cfg.get('time'):
            _eh, _em = map(int, _ea_cfg['time'].split(':'))
            _ea_start_h = _eh + _em / 60.0
        _ea_pfx = _WP_BROADCASTER_PREFIX.get('erev_albumim', '')
        _dss = (now.weekday() + 1) % 7
        # Board week start (Sunday 00:00) — a booking stays visible for the rest
        # of its displayed week even after it airs, same as fixed-day shows,
        # instead of vanishing 2h after air time (was: `now - timedelta(hours=2)`).
        # On Saturday (any time, not just after 18:00 — matches the Zikaron
        # per-day board logic's Saturday-forward rule) the board already shows
        # the UPCOMING week, since the nightly auto-sync flips to it at Sunday
        # 00:00 anyway — a Saturday viewer should see the same thing early.
        if now.weekday() == 5:
            _bws = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            _bwe = (now + timedelta(days=7)).replace(hour=23, minute=59, second=59, microsecond=999999)
        else:
            _bws = (now - timedelta(days=_dss)).replace(hour=0, minute=0, second=0, microsecond=0)
            _bwe = (now + timedelta(days=(6 - _dss))).replace(
                hour=23, minute=59, second=59, microsecond=999999)
        for _b in (_load_erev_albumim_bookings() or []):
            try:
                _bt = datetime.strptime(_b.get('date', ''), '%Y-%m-%d').replace(
                    hour=int(_ea_start_h), minute=0)
            except Exception:
                continue
            if _bt < _bws or _bt > now + timedelta(days=14):
                continue
            if _bt > _bwe:
                continue
            _ea_day = DAY_MAP[_bt.weekday()]
            _dk = ('erev_albumim', _ea_day)
            if _dk in _queue_only_day_seen:
                continue   # a real (uploaded) schedule entry already covers this day
            _queue_only_day_seen[_dk] = _bt
            _ea_bc = (_b.get('name', '') or '').strip()
            queue_only_entries.setdefault('erev_albumim', []).append({
                'wp_day':      _ea_day,
                'start_h':     _ea_start_h,
                'broadcaster': (_ea_pfx + _ea_bc) if _ea_bc else '',
            })
    except Exception as _eae:
        print(f"[Board] Erev Albumim bookings inject error: {_eae}", flush=True)

    # ── Al Haroker: populate the board from the self-scheduling bookings ────────
    # The weekly board reflects registered על הרוקר slots directly from
    # al_haroker_bookings.json (even before any audio is uploaded). על הרוקר can be
    # booked on any weekday. Deduped against real (uploaded) schedule entries.
    try:
        _ah_cfg = next((s for s in SHOW_SCHEDULE if s['key'] == 'al_harocker'), None)
        _ah_start_h = 7.0
        if _ah_cfg and _ah_cfg.get('time'):
            _ah_h, _ah_m = map(int, _ah_cfg['time'].split(':'))
            _ah_start_h = _ah_h + _ah_m / 60.0
        _ah_pfx = _WP_BROADCASTER_PREFIX.get('al_harocker', '')
        _ah_dss = (now.weekday() + 1) % 7
        # Same rationale as Erev Albumim above — stay visible for the rest of the
        # displayed week instead of vanishing 2h after air time, and the same
        # Saturday-forward rule (any time on Saturday, not just after 18:00).
        if now.weekday() == 5:
            _ah_bws = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            _ah_bwe = (now + timedelta(days=7)).replace(hour=23, minute=59, second=59, microsecond=999999)
        else:
            _ah_bws = (now - timedelta(days=_ah_dss)).replace(hour=0, minute=0, second=0, microsecond=0)
            _ah_bwe = (now + timedelta(days=(6 - _ah_dss))).replace(
                hour=23, minute=59, second=59, microsecond=999999)
        for _b in (_load_al_haroker_bookings() or []):
            try:
                _bt = datetime.strptime(_b.get('date', ''), '%Y-%m-%d').replace(
                    hour=int(_ah_start_h), minute=0)
            except Exception:
                continue
            if _bt < _ah_bws or _bt > now + timedelta(days=14):
                continue
            if _bt > _ah_bwe:
                continue
            _ah_day = DAY_MAP[_bt.weekday()]
            _dk = ('al_harocker', _ah_day)
            if _dk in _queue_only_day_seen:
                continue   # a real (uploaded) schedule entry already covers this day
            _queue_only_day_seen[_dk] = _bt
            _ah_bc = (_b.get('broadcaster', '') or '').strip()
            queue_only_entries.setdefault('al_harocker', []).append({
                'wp_day':      _ah_day,
                'start_h':     _ah_start_h,
                'broadcaster': (_ah_pfx + _ah_bc) if _ah_bc else '',
            })
    except Exception as _ahe:
        print(f"[Board] Al Haroker bookings inject error: {_ahe}", flush=True)

    # ── Regular fixed-schedule shows ───────────────────────────────────────────
    for show in SHOW_SCHEDULE:
        if show['day'] is None:
            continue
        key = show['key']
        if key in QUEUE_ONLY_BOARD_SHOWS:
            continue   # handled via queue_only_entries below
        if key in board_cancelled:
            continue   # manually removed this week
        if show.get('board_hidden'):
            continue   # prepared but not yet announced — upload form works, board doesn't show it
        _bh_until = show.get('board_hidden_until')
        if _bh_until:
            try:
                if datetime.now() < datetime.fromisoformat(_bh_until):
                    continue   # self-expiring hide — visible again once this timestamp passes
            except Exception:
                pass

        dur  = _SHOW_DURATIONS_H.get(key, 1)
        slug = _WP_SLUGS.get(key, '')
        bc_override = broadcaster_overrides.get(key)

        override = queue_overrides.get(key)
        if override:
            wp_day, start_h = override
            is_queue_override = True
        else:
            h, m    = map(int, show['time'].split(':'))
            start_h = h + m / 60.0
            wp_day  = DAY_MAP[show['day']]
            is_queue_override = False

        end_h = start_h + dur
        slots[wp_day].append({
            'start_h':        start_h,
            'end_h':          end_h,
            'key':            key,
            'name':           show['name'],
            'slug':           slug,
            'broadcaster':    _wp_broadcaster_str(show, is_rerun=False, override=bc_override),
            'rerun':          False,
            'queue_override': is_queue_override,
        })

        if show['rerun_days_offset'] is not None and show['rerun_time']:
            r_day_raw = (show['day'] + show['rerun_days_offset']) % 7
            wp_rday = DAY_MAP[r_day_raw]
            rh, rm  = map(int, show['rerun_time'].split(':'))
            r_start = rh + rm / 60.0
            r_end   = r_start + dur
            slots[wp_rday].append({
                'start_h':        r_start,
                'end_h':          r_end,
                'key':            key,
                'name':           show['name'],
                'slug':           slug,
                'broadcaster':    _wp_broadcaster_str(show, is_rerun=True, override=bc_override),
                'rerun':          True,
                'queue_override': False,
            })

    # ── Queue-only shows (על הרוקר, ערב של אלבומים) + day=None shows ──────────
    # Each show_key can have multiple pending episodes within the 14-day window
    # (e.g. על הרוקר runs on many different weekdays), so we render each one.
    for show in SHOW_SCHEDULE:
        key = show['key']
        if show['day'] is not None and key not in QUEUE_ONLY_BOARD_SHOWS:
            continue
        infos = queue_only_entries.get(key) or []
        if not infos:
            continue
        dur  = _SHOW_DURATIONS_H.get(key, 1)
        slug = _WP_SLUGS.get(key, '')
        for info in infos:
            slots[info['wp_day']].append({
                'start_h':        info['start_h'],
                'end_h':          info['start_h'] + dur,
                'key':            key,
                'name':           show['name'],
                'slug':           slug,
                'broadcaster':    info['broadcaster'],
                'rerun':          False,
                'queue_override': True,
            })

    return slots


def _build_wp_now_playing_json():
    """Build a JSON-serializable view of the weekly schedule for the WordPress
    "Now Broadcasting" homepage widget.

    The homepage widget historically read from a hardcoded weekly schedule in
    the WP theme PHP, which drifted from Rocky's source-of-truth (zifim moved,
    cancellations, queue overrides, etc). With this option populated, the
    widget can read a single source — the same `_build_wp_schedule_slots()`
    that drives the weekly schedule grid — and pick the slot covering "now"
    plus the one immediately after.

    Shape (deliberately small + JSON-flat for easy PHP consumption):
        {
          "slots":      [ {day, start_min, end_min, name, broadcaster,
                           slug, rerun}, ... ],
          "updated_at": "2026-04-29T09:30:00",
          "tz":         "Asia/Jerusalem"
        }

    `day`         : 0=Sun..6=Sat (matches PHP's date('w'))
    `start_min`/`end_min` : minutes since 00:00 (PHP-friendly integer math)
    """
    slots_by_day = _build_wp_schedule_slots()
    flat = []
    for day, items in slots_by_day.items():
        for s in items:
            flat.append({
                'day':         day,
                'start_min':   int(round(s['start_h'] * 60)),
                'end_min':     int(round(s['end_h']   * 60)),
                'name':        s.get('name', ''),
                'broadcaster': s.get('broadcaster', ''),
                'slug':        s.get('slug', ''),
                'rerun':       bool(s.get('rerun', False)),
            })
    return {
        'slots':      flat,
        'updated_at': datetime.now().isoformat(timespec='seconds'),
        'tz':         'Asia/Jerusalem',
        # show name -> artwork URL, read by the `get_shows` admin-ajax override snippet
        # (the theme's own polling of that action otherwise overwrites the homepage box)
        'art':         dict(_WP_SHOW_ART_URLS),
        'art_default': _WP_SHOW_ART_DEFAULT,
    }


def _build_wp_schedule_html():
    """Generate a CSS-Grid-based schedule where every column shares the same time axis.

    Layout:
      - 7 columns (Sun–Sat), each = 1fr
      - Row 1 = day headers (45 px)
      - Rows 2–N = time slots, one row per MINS_PER_ROW minutes
      - Grid starts at GRID_START_H (07:00) — overnight Rocky is implicit
      - Each show is positioned with grid-column / grid-row so all days align

    HTML structure (flat, no .schedule-day wrapper):
      #zerock-board.schedule-grid
        .schedule-top  (grid-column:C; grid-row:1)   × 7
        .schedule-show (grid-column:C; grid-row:R1/R2) × many
    """
    JUST_ROCK_SLUG    = 'just-rock'
    JUST_ROCK_NAME    = 'רוק ברצף'
    ROCKY_BROADCASTER = 'רוקי'
    WP_BASE           = 'https://zerockradio.com/shows/'

    GRID_START_H  = 7   # grid visible range start (hours)
    GRID_END_H    = 24  # grid visible range end
    MINS_PER_ROW  = 30  # one CSS grid row = 30 minutes
    ROW_PX        = 30  # pixel height per grid row

    TOTAL_TIME_ROWS = int((GRID_END_H - GRID_START_H) * 60 / MINS_PER_ROW)  # 34

    def t_to_row(h):
        """Float hour (clamped to grid range) → CSS grid row number.
        Row 1 = header; Row 2 = GRID_START_H; Row 2+TOTAL_TIME_ROWS = GRID_END_H."""
        clamped = max(GRID_START_H, min(GRID_END_H, h))
        return 2 + int(round((clamped - GRID_START_H) * 60 / MINS_PER_ROW))

    # WP day index 0=Sun..6=Sat — names + optional English subtitle
    DAY_NAMES = [
        ('יום ראשון',  ''),
        ('יום שני',    ''),
        ('יום שלישי', ''),
        ('יום רביעי', ''),
        ('יום חמישי', ''),
        ('יום שישי',  ''),
        ('שבת',        ''),
    ]

    all_slots = _build_wp_schedule_slots()

    # Per-day Zikaron check — a known date (Oct 7 every year, or an admin-set
    # holocaust/memorial range) shows the quiet-music notice for THAT day even
    # when viewed in advance (e.g. checking Monday's board for Wednesday),
    # not only while it's actually happening right now.
    #
    # On Saturday specifically, treat the board as already showing the UPCOMING
    # week (Sun–Sat starting tomorrow) rather than the week that's ending today —
    # the nightly auto-sync flips to the new week at Sunday 00:00 anyway, so a
    # Saturday viewer should see the same thing a few hours early, not the week
    # that's about to end.
    _today = datetime.now().date()
    _days_since_sun_html = (datetime.now().weekday() + 1) % 7
    if datetime.now().weekday() == 5:   # Saturday — jump straight to next week
        _week_start_date = _today + timedelta(days=1)
    else:
        _week_start_date = _today - timedelta(days=_days_since_sun_html)
    _day_zikaron = {}   # day_idx (0=Sun..6=Sat) -> zikaron type, for days in this board week
    for _di in range(7):
        _zt = _zikaron_type_for_date(_week_start_date + timedelta(days=_di))
        if _zt:
            _day_zikaron[_di] = _zt

    # NOTE: CSS lives in _sync_wp_board path 4 (ihaf_insert_footer), NOT here.
    # Keeping CSS out of the HTML prevents it from leaking into page meta descriptions
    # via Rank Math reading post 254 content (updated by zerock/v1/schedule).
    #
    # Layout: the week is split into 4 "day-group" blocks — (Sun,Mon), (Tue,Wed),
    # (Thu,Fri), (Sat) — each its OWN complete mini-grid with its own hours column
    # and day headers. Desktop CSS lays the 4 blocks out side by side (one row);
    # mobile CSS stacks them vertically, so scrolling down reveals the next pair
    # of days instead of needing a horizontal swipe.
    DAY_GROUPS = [(0, 1), (2, 3), (4, 5), (6,)]   # day_idx tuples, Sun=0..Sat=6

    HOURS_COL = 1   # dedicated time-axis column within EACH group's own mini-grid
                    # (renders on the far RIGHT of that group in this RTL page)
    DAY_COL_OFFSET = 2

    html_parts = ['<div id="zerock-board" class="schedule-grid">']

    for group_idx, group in enumerate(DAY_GROUPS):
        # First group (Sun+Mon) renders rightmost in this RTL flex row — its hours
        # column is the ONE hours axis desktop should show. On desktop the other
        # 3 groups' hours columns are hidden via CSS (.schedule-daygroup:not(:first-child)),
        # so the 4 blocks visually merge into a single continuous week-wide grid.
        first_cls = ' schedule-daygroup-first' if group_idx == 0 else ''
        html_parts.append(f'<div class="schedule-daygroup{first_cls}" style="--group-days:{len(group)}">')

        # ── Corner cell above the hours column (grid-row: 1) ──────────────────
        html_parts.append(
            f'<div class="schedule-top schedule-hours-corner" style="grid-column:{HOURS_COL};grid-row:1"></div>'
        )

        # ── Hour-axis labels (grid-column: HOURS_COL, one cell per hour) ──────
        for hour in range(GRID_START_H, GRID_END_H):
            row = t_to_row(hour)
            html_parts.append(
                f'<div class="schedule-hour-label" style="grid-column:{HOURS_COL};grid-row:{row}/{row + int(60 / MINS_PER_ROW)}">'
                f'{hour:02d}:00</div>'
            )

        # ── Day header row (grid-row: 1) ───────────────────────────────────────
        for local_idx, day_idx in enumerate(group):
            col = local_idx + DAY_COL_OFFSET
            day_name, day_subtitle = DAY_NAMES[day_idx]
            sub_html = f'<span>{day_subtitle}</span>' if day_subtitle else ''
            html_parts.append(
                f'<div class="schedule-top" style="grid-column:{col};grid-row:1">'
                f'{day_name}{sub_html}</div>'
            )

        # ── Show cells (flat, each positioned by grid-column + grid-row) ──────
        for local_idx, day_idx in enumerate(group):
            col = local_idx + DAY_COL_OFFSET

            if day_idx in _day_zikaron:
                row_start = t_to_row(GRID_START_H)
                row_end   = t_to_row(GRID_END_H)
                msg = _ZIKARON_BOARD_MESSAGES.get(_day_zikaron[day_idx], '')
                html_parts.append(
                    f'<div class="schedule-show zikaron-day" '
                    f'style="grid-column:{col};grid-row:{row_start}/{row_end}">'
                    f'<div class="zikaron-board-message">{msg}</div>'
                    f'</div>'
                )
                continue

            day_slots = sorted(all_slots[day_idx], key=lambda s: s['start_h'])

            # Fill gaps with Rocky
            filled = []
            cursor = 0.0
            for slot in day_slots:
                if slot['start_h'] > cursor + 0.01:
                    filled.append({
                        'start_h': cursor, 'end_h': slot['start_h'],
                        'key': '__rocky__', 'name': JUST_ROCK_NAME,
                        'slug': JUST_ROCK_SLUG, 'broadcaster': ROCKY_BROADCASTER,
                        'rerun': False,
                    })
                filled.append(slot)
                cursor = slot['end_h']
            if cursor < 24.0:
                filled.append({
                    'start_h': cursor, 'end_h': 24.0,
                    'key': '__rocky__', 'name': JUST_ROCK_NAME,
                    'slug': JUST_ROCK_SLUG, 'broadcaster': ROCKY_BROADCASTER,
                    'rerun': False,
                })

            prev_vis_end = GRID_START_H   # track end of previous visible show (per column)

            for slot in filled:
                s_h = slot['start_h']
                e_h = slot['end_h']

                # Clip to grid visible range; skip if entirely outside
                vis_start = max(GRID_START_H, s_h)
                vis_end   = min(GRID_END_H,   e_h)
                if vis_end <= vis_start + 0.01:
                    continue  # e.g. overnight Rocky 00:00–08:00

                row_start = t_to_row(vis_start)
                row_end   = t_to_row(vis_end)
                if row_end <= row_start:
                    continue

                # Add top border only when this show starts after an empty gap
                # (consecutive shows share only one border — the previous show's bottom edge)
                show_cls = 'schedule-show gap-top' if vis_start > prev_vis_end + 0.01 else 'schedule-show'
                prev_vis_end = vis_end

                # Time label shows actual (unclipped) times
                sh_i = int(s_h);          sm_i = int((s_h - sh_i) * 60)
                eh_i = int(e_h) % 24;     em_i = int((e_h - int(e_h)) * 60)
                time_str  = f"{sh_i:02d}:{sm_i:02d} - {eh_i:02d}:{em_i:02d}"
                show_url  = WP_BASE + slot['slug'] + '/' if slot['slug'] else '#'
                name_html = (f'<a href="{show_url}" class="pagelink">{slot["name"]}</a>'
                             if slot['slug'] else slot['name'])

                html_parts.append(
                    f'<div class="{show_cls}" '
                    f'style="grid-column:{col};grid-row:{row_start}/{row_end}">'
                )
                html_parts.append(f'<div class="schedule-show-time">{time_str}</div>')
                html_parts.append(f'<div class="schedule-show-the-show">{name_html}</div>')
                html_parts.append('<div class="broadcaster-socials"></div>')
                html_parts.append(f'<div class="schedule-show-text">{slot["broadcaster"]}</div>')
                html_parts.append('</div>')

        html_parts.append('</div>')   # close .schedule-daygroup

    html_parts.append('</div>')
    return '\n'.join(html_parts)

_wp_sync_lock = threading.Lock()

def _sync_wp_board(force=False):
    """Push the current schedule HTML to the WordPress schedule board.

    The `force` parameter is accepted for API compatibility but does not
    gate execution — board refreshes run on every trigger so the live
    WP schedule stays in sync with every upload, delete, and change.

    Priority order (each attempt is independent, all run):
    1. POST zerock/v1/schedule  — custom mu-plugin endpoint (updates option + page content).
       Works once zerock-schedule-api.php is installed in wp-content/mu-plugins/.
    2. POST wc-admin/options    — writes zerock_board_html to WP option.
       Reads when page-schedule.php contains: echo get_option('zerock_board_html','');
       WAF does NOT block this endpoint.
    3. PUT wp/v2/pages/254      — updates page post_content (visible in meta/excerpt,
       not in the schedule grid unless template calls the_content()).
       WAF blocks PATCH but NOT PUT — use PUT.

    All three run in the background; the first two are the important ones.
    """
    def _do_sync():
        with _wp_sync_lock:
            try:
                html = _build_wp_schedule_html()
            except Exception as e:
                print(f"[WPSync] HTML build error: {e}", flush=True)
                return

            auth    = (WP_USER, WP_APP_PASS)
            headers = {'Content-Type': 'application/json'}
            results = {}

            # ── 1. Custom mu-plugin endpoint (best: updates option + page content) ──
            try:
                r = _requests.post(
                    f"{WP_REST_BASE}/zerock/v1/schedule",
                    json={'html': html},
                    auth=auth, headers=headers, timeout=15
                )
                results['zerock/v1'] = r.status_code
                if r.status_code == 200:
                    print("[WPSync] ✓ zerock/v1/schedule (plugin endpoint)", flush=True)
                else:
                    print(f"[WPSync] zerock/v1 → {r.status_code} (plugin not installed?)", flush=True)
            except Exception as e:
                results['zerock/v1'] = f'err:{e}'
                print(f"[WPSync] zerock/v1 error: {e}", flush=True)

            # ── 2. wc-admin/options — writes zerock_board_html option (WAF safe) ──
            try:
                r2 = _requests.post(
                    f"{WP_REST_BASE}/wc-admin/options",
                    json={'zerock_board_html': html},
                    auth=auth, headers=headers, timeout=15
                )
                results['wc-admin'] = r2.status_code
                if r2.status_code == 200:
                    print("[WPSync] ✓ wc-admin/options (zerock_board_html updated)", flush=True)
                else:
                    print(f"[WPSync] wc-admin/options → {r2.status_code}: {r2.text[:100]}", flush=True)
            except Exception as e2:
                results['wc-admin'] = f'err:{e2}'
                print(f"[WPSync] wc-admin/options error: {e2}", flush=True)

            # ── 2b. Push now-playing JSON for the homepage "Now Broadcasting" widget ──
            # Same source-of-truth as the weekly grid (_build_wp_schedule_slots).
            # The widget PHP reads `zerock_now_playing_json`, finds the slot
            # covering current Israel-time, and renders the .hp-live-now block.
            # Without this, the homepage widget reads a hardcoded list in the
            # theme that drifts from reality (e.g. zifim 13:00–15:00 showing
            # mid-Wednesday morning).
            try:
                np_payload = json.dumps(_build_wp_now_playing_json(), ensure_ascii=False)
                r2b = _requests.post(
                    f"{WP_REST_BASE}/wc-admin/options",
                    json={'zerock_now_playing_json': np_payload},
                    auth=auth, headers=headers, timeout=15
                )
                results['now-playing-json'] = r2b.status_code
                if r2b.status_code == 200:
                    print("[WPSync] ✓ wc-admin/options (zerock_now_playing_json updated)", flush=True)
                else:
                    print(f"[WPSync] now-playing-json → {r2b.status_code}: {r2b.text[:100]}", flush=True)
            except Exception as e2b:
                results['now-playing-json'] = f'err:{e2b}'
                print(f"[WPSync] now-playing-json error: {e2b}", flush=True)

            # ── 3. PUT page 254 content (WAF blocks PATCH, not PUT) ──
            try:
                r3 = _requests.put(
                    f"{WP_REST_BASE}/wp/v2/pages/{WP_SCHEDULE_PAGE_ID}",
                    json={'content': html},
                    auth=auth, headers=headers, timeout=15
                )
                results['put-page'] = r3.status_code
                if r3.status_code == 200:
                    print("[WPSync] ✓ PUT page/254 content updated", flush=True)
                else:
                    print(f"[WPSync] PUT page/254 → {r3.status_code}", flush=True)
            except Exception as e3:
                results['put-page'] = f'err:{e3}'
                print(f"[WPSync] PUT page error: {e3}", flush=True)

            # ── 4. CSS + replacement div via WPCode ihaf_insert_footer ──────────
            # Injects the schedule HTML as a plain <div id="zerock-board"> in the
            # WP footer, then hides the PHP-rendered .schedule-grid via CSS.
            #
            # WHY CSS+HTML instead of <script>:
            #   • upress.io F5 BIG-IP WAF blocks any POST body containing <script>
            #     tags (XSS rule), regardless of IP reputation.
            #   • Pure CSS+HTML has no such restriction — posts successfully.
            #   • CSS rule: .schedule-grid:not(#zerock-board){display:none}
            #     hides the PHP grid; our div (with the class) inherits flex layout.
            try:
                # html already contains id="zerock-board" (set in _build_wp_schedule_html).
                # Border strategy: every cell (header / hour-label / show) draws its own
                # full 1px border — a fully enclosed box — so adjacent cells' borders
                # simply sit flush against each other. Simpler than the old shared-edge
                # approach and avoids any visible gaps or doubled lines.
                # NOTE: no <script> — upress.io WAF permanently blocks <script> in POST bodies.
                _GRID_ROWS = 34  # (GRID_END_H=24 − GRID_START_H=7) × 60 / MINS_PER_ROW=30
                css = (
                    '<style>'
                    # Hide the injected board on every WP page except /schedule
                    # (page ID 254). WPCode ihaf_insert_footer injects globally,
                    # so we scope visibility here — on all other pages the wrapper
                    # is not rendered at all.
                    f'body:not(.page-id-{WP_SCHEDULE_PAGE_ID}) #zerock-board{{display:none!important}}'
                    '.schedule-grid:not(#zerock-board){display:none!important}'
                    # #zerock-board is now a simple flex row of 4 "day-group" blocks
                    # (Sun+Mon, Tue+Wed, Thu+Fri, Sat) — each block is its own complete
                    # mini-grid (hours column + header + show cells). On mobile this
                    # becomes flex-direction:column, so scrolling down moves from one
                    # day-pair to the next instead of needing a horizontal swipe.
                    # Desktop: the 4 blocks merge into one continuous week-wide grid —
                    # no gap between them, and only the first (rightmost) block shows
                    # its hours column; the other 3 hide theirs (see :not(:first-child)
                    # rule below) and lose their own 52px hours-column track too.
                    '#zerock-board{'
                    'display:flex!important;flex-direction:row;'
                    'width:1140px;max-width:100%;margin:0 auto;gap:0;'
                    '}'
                    '#zerock-board .schedule-daygroup{'
                    'display:grid!important;flex:1 1 0;'
                    'grid-template-columns:52px repeat(var(--group-days),1fr);'
                    f'grid-template-rows:45px repeat({_GRID_ROWS},40px);'
                    'gap:0;background-color:#2a2a2a;'
                    'border:1px solid rgba(255,255,255,.25);'
                    'border-inline-end:none;'   # shared edge with the next block — avoid doubling
                    '}'
                    '#zerock-board .schedule-daygroup:first-child{'
                    'border-inline-end:1px solid rgba(255,255,255,.25);'
                    '}'
                    # Desktop only: every DAY gets the same width. The groups hold 2,2,2,1 days, so they
                    # grow in proportion to their day count (the first one also carries the 52px hours
                    # column). Without this Saturday's single column was as wide as two other days.
                    '@media (min-width:701px){'
                    '#zerock-board .schedule-daygroup{flex:var(--group-days) 1 0;min-width:0;}'
                    '#zerock-board .schedule-daygroup:first-child{flex-basis:52px;}'
                    '}'
                    # Non-first groups keep the 52px hours-column TRACK (so day cells'
                    # grid-column:2/3 positions stay valid) but shrink it to 0 width and
                    # hide its content — effectively invisible without reflowing columns.
                    '#zerock-board .schedule-daygroup:not(:first-child){'
                    'grid-template-columns:0 repeat(var(--group-days),1fr);'
                    '}'
                    '#zerock-board .schedule-daygroup:not(:first-child) .schedule-hour-label,'
                    '#zerock-board .schedule-daygroup:not(:first-child) .schedule-hours-corner{'
                    'display:none;'
                    '}'
                    # Every cell (header, hour label, show) draws its own full border —
                    # a closed box — instead of relying on shared/conditional edges.
                    # Adjacent cells' 1px borders sit flush against each other.
                    '#zerock-board .schedule-top,'
                    '#zerock-board .schedule-hour-label,'
                    '#zerock-board .schedule-show{'
                    'border:1px solid rgba(255,255,255,.25);'
                    '}'
                    '#zerock-board .schedule-top{'
                    'height:100%!important;box-sizing:border-box;background-color:inherit;'
                    'display:flex;flex-direction:column;justify-content:center;align-items:center;'
                    'padding:5px;font-weight:bold;text-align:center;'
                    '}'
                    '#zerock-board .schedule-hours-corner{border:none;}'
                    '#zerock-board .schedule-hour-label{'
                    'box-sizing:border-box;background-color:inherit;'
                    'border-color:rgba(255,255,255,.12);'
                    'display:flex;align-items:flex-start;justify-content:center;'
                    'padding-top:2px;font-size:11px;color:rgba(255,255,255,.6);'
                    '}'
                    '#zerock-board .schedule-show{'
                    'height:100%!important;box-sizing:border-box;overflow:hidden;'
                    'background-color:inherit!important;'
                    'display:flex!important;flex-direction:column;align-items:center;justify-content:center;'
                    'text-align:center;padding:2px 4px;gap:2px;'
                    '}'
                    # Per-show time range is now redundant (hours live in the side axis)
                    # and was the main cause of 3-4 lines of text overflowing short
                    # (one-hour = 80px) cells. Hide it, freeing vertical space for the
                    # show title + broadcaster to actually fit without clipping.
                    '#zerock-board .schedule-show-time{display:none;}'
                    '#zerock-board .schedule-show-the-show{'
                    'font-size:13px;line-height:1.15;margin:0!important;'
                    'text-align:center;word-break:normal;overflow-wrap:anywhere;'
                    '}'
                    '#zerock-board .schedule-show-text{'
                    'font-size:11px;line-height:1.1;margin:0!important;color:rgba(255,255,255,.7);'
                    'text-align:center;word-break:normal;overflow-wrap:anywhere;'
                    '}'
                    # Theme's floating play/pause bar (.floating-live-wrapper) is pinned via a
                    # hardcoded `top` pixel value rather than `bottom`, so on narrow viewports
                    # it can sit on top of page content (incl. our board) at a fixed scroll
                    # position instead of staying docked to one screen edge. Shrinking its
                    # footprint here (not ours to fix at the source — it's theme markup)
                    # reduces how much it can cover while scrolling.
                    '.floating-live-wrapper{height:64px!important;padding:4px 0!important;}'
                    '.floating-live-wrapper .floating-live{height:40px!important;}'
                    # ── Mobile: stack the 4 day-group blocks vertically (full width each)
                    # so scrolling DOWN the page reveals the next pair of days, instead of
                    # a horizontal swipe. Each block gets its OWN visible hours column
                    # again (undoing the desktop merge-into-one-grid treatment above).
                    '@media (max-width:700px){'
                    '#zerock-board{flex-direction:column;gap:16px;}'
                    '#zerock-board .schedule-daygroup{'
                    'width:100%;border-inline-end:1px solid rgba(255,255,255,.25)!important;'
                    'grid-template-columns:52px repeat(var(--group-days),1fr)!important;'
                    '}'
                    '#zerock-board .schedule-daygroup .schedule-hour-label,'
                    '#zerock-board .schedule-daygroup .schedule-hours-corner{'
                    'display:flex!important;'
                    '}'
                    '}'
                    '</style>'
                )
                # Combined JS fix — single <script> block (WAF strips 2nd block).
                # 1. Spotify playlist link fix for /rock-chart/ page.
                # 2. Homepage now-playing fix: patches .hp-live-now / .hp-next-show
                #    from the weekly board only (/wp-json/zr/v1/np). No live-stream override.
                _sp_top20    = SPOTIFY_TOP20_PLAYLIST
                _sp_palash   = SPOTIFY_PALASH_PLAYLIST
                combined_fix = (
                    '\n<script id="zerock-fix">'
                    '(function(){'
                    # Spotify fix — rock-chart page only
                    'if(window.location.pathname.indexOf("/rock-chart/")!==-1){'
                    f'var t="{_sp_top20}",p="{_sp_palash}";'
                    'function sf(){document.querySelectorAll("a[href*=\'open.spotify.com/playlist/\']").forEach(function(a){'
                    'var h=a.href;'
                    'if(h.indexOf("1ifvWserGDqUQUH6Ows5oA")!==-1||h.indexOf(t)!==-1)a.href="https://open.spotify.com/playlist/"+t;'
                    'else if(h.indexOf("5NMCfgaWkLrFpusbgrMhU4")!==-1||h.indexOf(p)!==-1)a.href="https://open.spotify.com/playlist/"+p;'
                    '});}'
                    'if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",sf);else sf();'
                    '}'
                    # Homepage fix — (a) schedule patch, then (b) live override
                    'var _hp=window.location.pathname;'
                    'if(_hp==="/"||_hp===""||_hp==="/index.php"){'
                    # The last good zr/v1/np payload is kept in _zrd and (re)applied by ap().
                    # The theme's own webreach-hp-scripts.js polls the admin-ajax `get_shows`
                    # action every 60s and OVERWRITES this box from the theme's native (stale)
                    # WP schedule — so the box looked right for ~60s, then jumped to the wrong
                    # show. ap() is therefore also re-run right after each get_shows response
                    # (jQuery ajaxComplete fires after the theme's success handler, before paint).
                    'var _zrd=null;'
                    'function ap(){'
                    'if(!_zrd)return;var d=_zrd;'
                    # 2026-12-03: the theme's page-home.php rendered NO now/next cards at all (its own
                    # native schedule had nothing current), leaving only the title + button; p()/pi()
                    # only copy into existing elements, so nothing ever appeared. Create any missing
                    # card from the board payload, ahead of the "full schedule" button.
                    'var _bt=document.querySelector(".hp-button-schedule");'
                    'if(_bt){[".hp-live-now",".hp-next-show-title",".hp-next-show"].forEach(function(s){'
                    'if(!document.querySelector(s)){var n=d.querySelector(s);if(n){n=n.cloneNode(true);'
                    'if(s!==".hp-next-show-title"&&!n.querySelector("img")){var l=document.createElement("div");l.className="hp-left";l.appendChild(document.createElement("img"));n.insertBefore(l,n.firstChild);}'
                    '_bt.parentNode.insertBefore(n,_bt);}}});}'
                    'function p(s){var a=d.querySelector(s),b=document.querySelector(s);if(a&&b)b.textContent=a.textContent.trim();}'
                    'p(".hp-live-now .hp-show-name");p(".hp-live-now .hp-show-text");p(".hp-live-now .hp-show-time");'
                    'p(".hp-next-show .hp-show-name");p(".hp-next-show .hp-show-text");p(".hp-next-show .hp-show-time");'
                    # Swap the show artwork too — the baked .hp-live-now <img> is static (2021
                    # neged43.png), and the text-only patch left it stale on every show.
                    f'var ART={json.dumps(_WP_SHOW_ART_URLS, ensure_ascii=False)},ADEF="{_WP_SHOW_ART_DEFAULT}";'
                    'function _art(nm){nm=(nm||"").trim();if(ART[nm])return ART[nm];'
                    'var b=nm.split(/\\s[\\u2014\\u2013-]\\s/)[0].trim();return ART[b]||ADEF;}'
                    'function pi(sel){var a=d.querySelector(sel+" .hp-show-name"),img=document.querySelector(sel+" img");'
                    'if(a&&img){img.src=_art(a.textContent);}}'
                    'pi(".hp-live-now");pi(".hp-next-show");'
                    # The theme also sets the player bar's "now broadcasting" label from get_shows.
                    'var nn=d.querySelector(".hp-live-now .hp-show-name"),np=document.querySelector(".now-playing-show");'
                    'if(nn&&np)np.textContent=nn.textContent.trim();'
                    # now-playing comes ONLY from the weekly board (zr/v1/np); no live-stream override.
                    '}'
                    'function hf(){'
                    'fetch("/wp-json/zr/v1/np")'
                    '.then(function(r){return r.json();})'
                    '.then(function(html){var d=document.createElement("div");d.innerHTML=html;_zrd=d;ap();})'
                    '.catch(function(){});}'
                    'if(window.jQuery){jQuery(document).ajaxComplete(function(e,x,s){'
                    'if((String((s&&s.url)||"")+String((s&&s.data)||"")).indexOf("get_shows")!==-1)ap();});}'
                    'if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",hf);else hf();'
                    'setInterval(hf,180000);'
                    '}'
                    '})();</script>'
                )
                footer_content = css + '\n' + html + combined_fix
                r4 = _requests.post(
                    f"{WP_REST_BASE}/wc-admin/options",
                    json={'ihaf_insert_footer': footer_content},
                    auth=auth, headers=headers, timeout=15
                )
                results['js-inject'] = r4.status_code
                if r4.status_code == 200:
                    print("[WPSync] ✓ CSS+HTML injection → ihaf_insert_footer updated", flush=True)
                else:
                    print(f"[WPSync] CSS+HTML inject → {r4.status_code}: {r4.text[:100]}", flush=True)
            except Exception as e4:
                results['js-inject'] = f'err:{e4}'
                print(f"[WPSync] CSS+HTML inject error: {e4}", flush=True)

            print(f"[WPSync] done — {results}", flush=True)

    threading.Thread(target=_do_sync, daemon=True).start()

@app.route('/api/schedule', methods=['GET'])
def api_get_schedule():
    return jsonify(load_schedule())

@app.route('/api/shows')
def api_shows():
    """Return the show schedule with calculated next broadcast times."""
    result = []
    for s in SHOW_SCHEDULE:
        broadcast_dt = _next_broadcast_dt(s)
        upload_dt    = _calc_upload_dt(broadcast_dt, s) if broadcast_dt else None
        rerun_dt     = _calc_rerun_dt(broadcast_dt, s)  if broadcast_dt else None
        result.append({
            'key':          s['key'],
            'label':        _show_label(s),
            'name':         s['name'],
            'broadcaster':  s['broadcaster'],
            'slug':         _show_slug(s),
            'slug_en':      _slug_en(s),
            'manual_date':  s['day'] is None,
            'time':         s['time'],
            'upload_time':  s['upload_time'],
            'has_rerun':    s['rerun_days_offset'] is not None,
            'no_podbean':   s.get('no_podbean', False),
            'no_wp':        s.get('no_wp', False),
            'next_broadcast': broadcast_dt.isoformat() if broadcast_dt else None,
            'next_upload':    upload_dt.isoformat()    if upload_dt    else None,
            'next_rerun':     rerun_dt.isoformat()     if rerun_dt     else None,
        })
    return jsonify(result)

@app.route('/api/schedule', methods=['POST'])
def api_add_show():
    show_key              = request.form.get('show_key', '').strip()
    manual_date              = request.form.get('manual_date', '').strip()          # YYYY-MM-DD, only for על הרוקר
    al_haroker_broadcaster   = request.form.get('al_haroker_broadcaster', '').strip()   # broadcaster for על הרוקר
    erev_albumim_broadcaster = request.form.get('erev_albumim_broadcaster', '').strip() # broadcaster for ערב של אלבומים
    matzad_harok_broadcaster = request.form.get('matzad_harok_broadcaster', '').strip() # varies week to week — no fixed host
    mode                  = request.form.get('mode', 'queue_to_broadcast').strip()
    # על הרוקר always uploads to Podbean/WP — never allow queue_only for this show.
    if show_key == 'al_harocker':
        mode = 'queue_to_broadcast'
    episode_num           = request.form.get('episode_num', '').strip()
    episode_subtitle      = request.form.get('episode_subtitle', '').strip()
    season                = request.form.get('season', '').strip() if show_key in _SEASON_SHOWS else ''
    description           = request.form.get('description', '').strip()
    manual_schedule       = request.form.get('manual_schedule', '') == 'on'
    manual_broadcast_time = request.form.get('manual_broadcast_time', '').strip()
    # Support album show (album_0…album_7) or regular single-file upload (file)
    albums_raw = []
    for i in range(8):
        slot_files = [f for f in request.files.getlist(f'album_{i}') if f and f.filename]
        if slot_files:
            albums_raw.append(sorted(slot_files, key=lambda f: os.path.basename(f.filename).lower()))
    is_album  = len(albums_raw) > 0

    playlist_raw = []
    for i in range(20):
        pf = request.files.get(f'playlist_{i}')
        if pf and pf.filename:
            playlist_raw.append(pf)
    palash_raw = []
    for i in range(5):
        pf = request.files.get(f'palash_{i}')
        if pf and pf.filename:
            palash_raw.append(pf)
    is_playlist = len(playlist_raw) > 0 or len(palash_raw) > 0

    audio_file = request.files.get('file')

    if not is_album and not is_playlist and not audio_file:
        return jsonify({'error': 'Audio file is required'}), 400

    # ── Look up show config ────────────────────────────────────────────────────
    show_cfg = next((s for s in SHOW_SCHEDULE if s['key'] == show_key), None)
    # Hard block: NEVER_UPLOAD_SHOWS (e.g. ערב של אלבומים) must never go to Podbean or WP.
    if show_key in NEVER_UPLOAD_SHOWS:
        mode = 'queue_only'
        print(f"[Schedule] Hard-blocked upload for '{show_key}' — forced queue_only", flush=True)
    # Force queue_only for shows that have no Podbean/WP upload.
    # Exception: matzad_harok pre-recorded (single file) → upload to Podbean, skip WP.
    podbean_skip_wp = False
    if show_cfg and show_cfg.get('no_wp'):
        podbean_skip_wp = True   # Podbean yes, WP no
    elif show_cfg and show_cfg.get('no_podbean'):
        mode = 'queue_only'
    # מצעד is Podbean-only by design — ALWAYS upload to Podbean so the archive exists
    # and the 'מצעד שבועי' WhatsApp (broadcaster + link) reliably fires. Never queue_only.
    if show_key == 'matzad_harok' and mode != 'queue_to_broadcast':
        print(f"[Schedule] Forcing 'matzad_harok' mode {mode!r} → 'queue_to_broadcast' (Podbean-only show)", flush=True)
        mode = 'queue_to_broadcast'
    if not show_cfg:
        # Legacy: support free-form name + manual scheduled_time
        name           = request.form.get('name', '').strip()
        scheduled_time = request.form.get('scheduled_time', '').strip()
        if not name or not scheduled_time:
            return jsonify({'error': 'show_key or (name + scheduled_time) required'}), 400
        broadcast_dt = datetime.fromisoformat(scheduled_time)
        upload_dt    = None
        rerun_dt     = None
    elif manual_schedule and manual_broadcast_time:
        # Manual override: use the user-supplied datetime, no rerun, no auto upload
        broadcast_dt = datetime.fromisoformat(manual_broadcast_time)
        upload_dt    = None
        rerun_dt     = None
        name         = _show_label(show_cfg)
    else:
        broadcast_dt = _next_broadcast_dt(show_cfg, manual_date if show_cfg['day'] is None else None)
        if not broadcast_dt:
            return jsonify({'error': 'Manual date required for this show'}), 400
        upload_dt = _calc_upload_dt(broadcast_dt, show_cfg)
        rerun_dt  = _calc_rerun_dt(broadcast_dt, show_cfg)
        name      = _show_label(show_cfg)

    # ── 2-month advance-upload cap ────────────────────────────────────────────
    if broadcast_dt and (broadcast_dt - datetime.now()) > timedelta(days=61):
        return jsonify({'error': 'לא ניתן להעלות פרק ליותר מחודשיים מראש'}), 400

    # ── Duplicate guard ────────────────────────────────────────────────────────
    # If a non-rerun entry for the same show_key + broadcast time already exists,
    # remove it so the new upload takes over (new episode always wins).
    if show_cfg and broadcast_dt:
        existing = load_schedule()
        bcast_iso = broadcast_dt.isoformat()
        # NOTE: 'not e.get('triggered')' is required here — without it, this guard
        # silently drops the schedule entry for an ALREADY-AIRED episode the moment
        # anyone uploads a new file for that same slot (e.g. a correction weeks/months
        # later), with no check and no file cleanup. That was the root cause of the
        # 2026-08-29 incident (136 orphaned NAS files, 11.6GB, up to 4 months old —
        # all confirmed separately safe on Podbean, but the local/NAS copies leaked
        # silently for months). A pre-air duplicate (not yet triggered) is still
        # safe to drop — that's the intended "fix a bad upload before it airs" case.
        replaced = [e for e in existing
                    if e.get('show_key') == show_key
                    and e.get('scheduled_time') == bcast_iso
                    and not e.get('is_rerun')
                    and not e.get('triggered')]
        if replaced:
            with _schedule_lock:
                existing2 = load_schedule()
                new_existing = [e for e in existing2 if e['id'] not in {r['id'] for r in replaced}]
                save_schedule(new_existing)
            for r in replaced:
                for fk in ('file_path', 'nas_path'):
                    fp = r.get(fk)
                    if fp and os.path.exists(fp):
                        try:
                            os.remove(fp)
                        except Exception as _fe:
                            print(f"[Schedule] Could not remove replaced file {fp}: {_fe}", flush=True)
            print(f"[Schedule] Replaced existing (pre-air) entry: {show_key} @ {bcast_iso}", flush=True)

    # ── Save file(s) ───────────────────────────────────────────────────────────
    show_id = str(int(time.time() * 1000))

    if is_album:
        # Save each album's tracks; preserve order within each album
        saved_albums   = []   # list of lists of local paths
        all_tracks     = []   # flat list for cleanup
        playlist_paths = None
        for album_idx, slot_files in enumerate(albums_raw):
            album_paths = []
            for track_idx, af in enumerate(slot_files):
                safe_name = "".join(c if c.isalnum() or c in ' _-.' else '_'
                                    for c in os.path.basename(af.filename))
                fname = f"{show_id}_a{album_idx:02d}_t{track_idx:03d}_{safe_name}"
                lpath = os.path.join(LOCAL_TEMP, fname)
                af.save(lpath)
                album_paths.append(lpath)
                all_tracks.append(lpath)
            saved_albums.append(album_paths)

        local_path    = all_tracks[0]
        nas_path      = all_tracks[0]   # no NAS move needed (queue_only, no Podbean)
        original_name = f"{len(saved_albums)} album{'s' if len(saved_albums) != 1 else ''}, {len(all_tracks)} tracks total"
    elif is_playlist:
        # Save מקום tracks in order; record slot numbers and badge selections
        playlist_paths  = []
        playlist_slots  = []   # slot numbers (1-based) matching each path
        playlist_badges = []   # per slot (index 0=מקום1 … index 19=מקום20): list of badge keys
        for i in range(20):
            # Always record badges for this slot (even if no file uploaded)
            slot_badges = []
            if request.form.get(f'pl_{i}_aliya'):     slot_badges.append('aliya')
            if request.form.get(f'pl_{i}_yerida'):    slot_badges.append('yerida')
            if request.form.get(f'pl_{i}_knisa'):     slot_badges.append('knisa')
            if request.form.get(f'pl_{i}_knisa_new'): slot_badges.append('knisa_new')
            if request.form.get(f'pl_{i}_vatik'):     slot_badges.append('vatik')
            playlist_badges.append(slot_badges)

            pf = request.files.get(f'playlist_{i}')
            if not pf or not pf.filename:
                continue
            safe_name = "".join(c if c.isalnum() or c in ' _-.' else '_'
                                for c in os.path.basename(pf.filename))
            fname = f"{show_id}_pl{i:02d}_{safe_name}"
            lpath = os.path.join(LOCAL_TEMP, fname)
            pf.save(lpath)
            playlist_paths.append(lpath)
            playlist_slots.append(i + 1)   # מקום 1 = index 0, מקום 20 = index 19
        # Save פל"ש tracks in order
        palash_paths = []
        for idx, pf in enumerate(palash_raw):
            safe_name = "".join(c if c.isalnum() or c in ' _-.' else '_'
                                for c in os.path.basename(pf.filename))
            fname = f"{show_id}_pa{idx:02d}_{safe_name}"
            lpath = os.path.join(LOCAL_TEMP, fname)
            pf.save(lpath)
            palash_paths.append(lpath)

        saved_albums  = None
        all_tracks    = playlist_paths + palash_paths
        local_path    = all_tracks[0]
        nas_path      = all_tracks[0]  # queue_only, no NAS move needed
        n_pl  = len(playlist_paths)
        n_pa  = len(palash_paths)
        original_name = f"{n_pl} מקום + {n_pa} פל\"ש" if n_pa else f"{n_pl} מקום (playlist)"
    else:
        safe_name  = "".join(c if c.isalnum() or c in ' _-.' else '_' for c in audio_file.filename)
        filename   = f"{int(time.time())}_{safe_name}"
        local_path = os.path.join(LOCAL_TEMP, filename)
        nas_path   = os.path.join(NAS_TEMP, filename)
        audio_file.save(local_path)
        saved_albums   = None
        all_tracks     = None
        playlist_paths = None
        palash_paths   = None
        original_name  = audio_file.filename

    show = {
        'id':             show_id,
        'name':           name,
        'show_key':       show_key,
        'broadcaster':    (al_haroker_broadcaster   if show_key == 'al_harocker'   and al_haroker_broadcaster
                          else erev_albumim_broadcaster if show_key == 'erev_albumim' and erev_albumim_broadcaster
                          else matzad_harok_broadcaster if show_key == 'matzad_harok' and matzad_harok_broadcaster
                          else (show_cfg['broadcaster'] if show_cfg else '')),
        'mode':           mode,
        'episode_num':      episode_num,
        'episode_subtitle': episode_subtitle,
        'season':           season,
        'description':      description,
        'scheduled_time': broadcast_dt.isoformat(),
        'upload_time':    upload_dt.isoformat() if upload_dt else None,
        'rerun_time':     rerun_dt.isoformat()  if rerun_dt  else None,
        'file_path':      local_path,
        'nas_path':       nas_path,
        'nas_ready':      True if (is_album or is_playlist) else False,
        'albums':         saved_albums,    # [[track, track, ...], [track, track, ...], ...]
        'playlist_files':  playlist_paths  if is_playlist else None,  # מקום paths (in slot order)
        'playlist_slots':  playlist_slots  if is_playlist else None,  # slot numbers matching paths
        'playlist_badges': playlist_badges if is_playlist else None,  # badges per slot index
        'palash_files':   palash_paths   if is_playlist else None,  # פל"ש 1-5 (in order after מקום)
        'files':          all_tracks,      # flat list for cleanup
        'original_name':  original_name,
        'triggered':      False,
        'rerun_scheduled':False,
        'upload_done':    False,
        'is_rerun':       False,
        'added_at':       datetime.now().isoformat(),
        'skip_wp':        podbean_skip_wp,
    }
    with _schedule_lock:
        schedule = load_schedule()

        # ── Dedup: remove any existing non-triggered primary for the same show+slot ──
        # Handles re-uploads: the new episode replaces the old one in the schedule.
        broadcast_iso = show['scheduled_time']
        _removed_primary = [s for s in schedule
                            if s.get('show_key') == show_key
                            and s.get('scheduled_time') == broadcast_iso
                            and not s.get('is_rerun')
                            and not s.get('triggered')]
        if _removed_primary:
            _rids = {s['id'] for s in _removed_primary}
            schedule = [s for s in schedule if s['id'] not in _rids]
            print(f"[Schedule] Replaced {len(_removed_primary)} existing primary slot(s) for "
                  f"'{show_key}' at {broadcast_iso}", flush=True)

        schedule.append(show)

        if not is_album:
            # Immediately schedule the rerun so it appears in upcoming shows
            rerun = _make_rerun_entry(show)
            if rerun:
                rerun_iso = rerun['scheduled_time']
                # Dedup: remove any existing non-triggered reruns for this show+rerun-slot
                _removed_rerun = [s for s in schedule
                                  if s.get('show_key') == show_key
                                  and s.get('scheduled_time') == rerun_iso
                                  and s.get('is_rerun')
                                  and not s.get('triggered')]
                if _removed_rerun:
                    _rrids = {s['id'] for s in _removed_rerun}
                    schedule = [s for s in schedule if s['id'] not in _rrids]
                    print(f"[Schedule] Replaced {len(_removed_rerun)} existing rerun slot(s) for "
                          f"'{show_key}' at {rerun_iso}", flush=True)
                schedule.append(rerun)
                show['rerun_scheduled'] = True

        save_schedule(schedule)

    # Board sync ONLY for the queue-only board shows (Al Haroker / Erev Albumim).
    # Regular shows are part of the static weekly grid and do not touch the board
    # mid-week — the board is a weekly snapshot (refreshed Saturday midnight).
    if show_key in QUEUE_ONLY_BOARD_SHOWS:
        threading.Thread(target=_sync_wp_board, daemon=True).start()

    # Mitzad: the 'מצעד שבועי' WhatsApp (broadcaster + Podbean link) fires AFTER the
    # Podbean upload completes (see _upload_and_mark_done), so the message can include
    # the link. Requires the מצעד to be uploaded as queue_to_broadcast.

    if not is_album and not is_playlist:
        threading.Thread(target=_move_to_nas, args=(show_id, local_path, nas_path), daemon=True).start()

    # Immediately upload to Podbean/WP for queue_to_broadcast (non-album, non-playlist, non-manual) shows
    if mode == 'queue_to_broadcast' and not is_album and not is_playlist and not manual_schedule:
        # Respect upload_time gate — hold upload until configured time (e.g. מצעד הרוק at 15:00)
        _show_entry_for_gate = next((s for s in load_schedule() if s['id'] == show_id), {})
        if not _upload_time_reached(_show_entry_for_gate, show_cfg):
            _ut_str = show_cfg.get('upload_time', '?')
            print(f"[Schedule] '{name}' upload held — will fire at {_ut_str} (upload_time not yet reached)", flush=True)
        else:
            with _schedule_lock:
                schedule = load_schedule()
                for s in schedule:
                    if s['id'] == show_id:
                        s['upload_in_progress'] = True
                        break
                save_schedule(schedule)
            threading.Thread(target=_upload_and_mark_done, args=(show_id,), daemon=True).start()
            print(f"[Schedule] Upload thread started for '{name}'")

    print(f"[Schedule] Queued '{name}' for {broadcast_dt.isoformat()} — {original_name}")
    return jsonify({'success': True, 'show': show})

# ─── Broadcaster self-service: edit the show uploaded this week ───────────────
SHOW_EDIT_LOCK_MINUTES = 60          # no changes within an hour of the broadcast
_SHOW_EDIT_BROADCASTER_FIELD = {'erev_albumim', 'matzad_harok', 'al_harocker'}   # shows whose host is chosen per episode

def _show_edit_kind(entry):
    if entry.get('albums'):
        return 'album'
    if entry.get('playlist_paths') or entry.get('palash_paths') or entry.get('playlist_slots'):
        return 'playlist'
    return 'single'

def _find_show_edit_entry(show_key):
    """The upcoming (not yet aired) primary entry of this show, else the one that aired in the last 7 days."""
    now = datetime.now()
    upcoming, recent = None, None
    for e in load_schedule():
        if e.get('show_key') != show_key or e.get('is_rerun'):
            continue
        try:
            t = datetime.fromisoformat(e['scheduled_time'])
        except Exception:
            continue
        if t > now and not e.get('triggered'):
            if upcoming is None or t < upcoming[0]:
                upcoming = (t, e)
        elif timedelta(0) <= now - t <= timedelta(days=7):
            if recent is None or t > recent[0]:
                recent = (t, e)
    return upcoming or recent

def _show_edit_info(entry, t):
    now = datetime.now()
    deadline = t - timedelta(minutes=SHOW_EDIT_LOCK_MINUTES)
    editable = (now <= deadline) and not entry.get('triggered') and not entry.get('upload_in_progress')
    reason = ''
    if not editable:
        if entry.get('upload_in_progress'):
            reason = 'ההעלאה לספריית התוכניות מתבצעת כרגע'
        elif now > t or entry.get('triggered'):
            reason = 'התוכנית כבר שודרה'
        else:
            reason = f'לא ניתן לערוך פחות משעה לפני השידור (נעילה ב-{deadline.strftime("%d/%m %H:%M")})'
    return {
        'found': True, 'id': entry['id'], 'editable': editable, 'reason': reason,
        'scheduled_time': entry['scheduled_time'], 'deadline': deadline.isoformat(),
        'kind': _show_edit_kind(entry),
        'episode_num': entry.get('episode_num', ''), 'episode_subtitle': entry.get('episode_subtitle', ''),
        'season': entry.get('season', ''), 'description': entry.get('description', ''),
        'broadcaster': entry.get('broadcaster', ''), 'original_name': entry.get('original_name', ''),
        'published': bool(entry.get('upload_done') or entry.get('wp_post_id')),
    }

@app.route('/api/show-edit/<show_key>', methods=['GET'])
def api_show_edit_get(show_key):
    if not any(sc['key'] == show_key for sc in SHOW_SCHEDULE):
        return jsonify({'found': False}), 404
    hit = _find_show_edit_entry(show_key)
    if not hit:
        return jsonify({'found': False})
    t, entry = hit
    return jsonify(_show_edit_info(entry, t))

def _wp_refresh_post_from_entry(entry):
    """Push edited title / episode number / playlist to an already-created WP episode post."""
    wp_id = entry.get('wp_post_id')
    if not wp_id or not WP_USERNAME or not WP_APP_PASS:
        return False
    import base64 as _b64
    hdrs = {'Authorization': 'Basic ' + _b64.b64encode(f'{WP_USERNAME}:{WP_APP_PASS}'.encode()).decode(),
            'Content-Type': 'application/json'}
    body = {'title': _make_show_title(entry)}
    try:
        r = _requests.get(f"{WP_URL}/wp-json/wp/v2/episodes/{wp_id}?context=edit", headers=hdrs, timeout=20)
        if r.status_code == 200:
            raw = (r.json().get('content') or {}).get('raw', '') or ''
            marker = '<strong>Playlist:</strong>'
            if marker in raw:
                head = raw.split(marker)[0]
                head = re.sub(r'(<strong>Episode:</strong>)[^\n]*', lambda m: f"{m.group(1)} {entry.get('episode_num','')}", head)
                body['content'] = head + marker + '\n' + (entry.get('description') or '').replace('\n', '<br/>')
        pr = _requests.post(f"{WP_URL}/wp-json/wp/v2/episodes/{wp_id}", json=body, headers=hdrs, timeout=20)
        print(f"[ShowEdit] WP post {wp_id} refreshed: HTTP {pr.status_code}", flush=True)
        return pr.status_code in (200, 201)
    except Exception as e:
        print(f"[ShowEdit] WP refresh error for post {wp_id}: {e}", flush=True)
        return False

@app.route('/api/show-edit/<show_id>', methods=['POST'])
def api_show_edit_post(show_id):
    """Broadcaster edits the show he uploaded: text fields + optional replacement audio file.
    Allowed until SHOW_EDIT_LOCK_MINUTES before the broadcast. An empty file field keeps the existing audio."""
    f_new = request.files.get('file')
    with _schedule_lock:
        schedule = load_schedule()
        entry = next((e for e in schedule if e.get('id') == show_id and not e.get('is_rerun')), None)
        if not entry:
            return jsonify({'error': 'התוכנית לא נמצאה'}), 404
        t = datetime.fromisoformat(entry['scheduled_time'])
        info = _show_edit_info(entry, t)
        if not info['editable']:
            return jsonify({'error': info['reason'] or 'לא ניתן לערוך'}), 403
        kind = _show_edit_kind(entry)
        if f_new and f_new.filename:
            if kind != 'single':
                return jsonify({'error': 'לא ניתן להחליף כאן קבצי אלבומים/פלייליסט — העלו מחדש את התוכנית'}), 400
            if entry.get('upload_done') or entry.get('podbean_url'):
                return jsonify({'error': 'התוכנית כבר פורסמה — לא ניתן להחליף קובץ'}), 400
    # Save the replacement file outside the lock (can be large)
    new_local = new_nas = new_name = None
    if f_new and f_new.filename:
        safe = "".join(c if c.isalnum() or c in ' _-.' else '_' for c in f_new.filename)
        fname = f"{int(time.time())}_{safe}"
        new_local = os.path.join(LOCAL_TEMP, fname)
        new_nas = os.path.join(NAS_TEMP, fname)
        new_name = f_new.filename
        f_new.save(new_local)
    form = request.form
    old_paths = set()
    with _schedule_lock:
        schedule = load_schedule()
        entry = next((e for e in schedule if e.get('id') == show_id and not e.get('is_rerun')), None)
        if not entry:
            return jsonify({'error': 'התוכנית לא נמצאה'}), 404
        t = datetime.fromisoformat(entry['scheduled_time'])
        info = _show_edit_info(entry, t)
        if not info['editable']:   # window may have closed while the file was uploading
            if new_local and os.path.exists(new_local):
                os.remove(new_local)
            return jsonify({'error': info['reason'] or 'לא ניתן לערוך'}), 403
        key = entry.get('show_key')
        if 'episode_num' in form:      entry['episode_num'] = form.get('episode_num', '').strip()
        if 'episode_subtitle' in form: entry['episode_subtitle'] = form.get('episode_subtitle', '').strip()
        if 'description' in form:      entry['description'] = form.get('description', '').strip()
        if key in _SEASON_SHOWS and 'season' in form:
            entry['season'] = form.get('season', '').strip()
        if key in _SHOW_EDIT_BROADCASTER_FIELD and form.get('broadcaster', '').strip():
            entry['broadcaster'] = form.get('broadcaster', '').strip()
        old_file, old_nas = entry.get('file_path'), entry.get('nas_path')
        if new_local:
            old_paths = {p for p in (old_file, old_nas) if p}
            entry.update({'file_path': new_local, 'nas_path': new_nas, 'nas_ready': False, 'original_name': new_name})
        entry['edited_at'] = datetime.now().isoformat()
        # Keep this episode's rerun(s) in step: same file + same text
        for r in schedule:
            if r.get('is_rerun') and r.get('show_key') == key and not r.get('triggered') and \
               ((old_file and r.get('file_path') == old_file) or (old_nas and r.get('nas_path') == old_nas)):
                r['episode_num'] = entry.get('episode_num', '')
                r['description'] = entry.get('description', '')
                if new_local:
                    r.update({'file_path': new_local, 'nas_path': new_nas, 'nas_ready': False, 'original_name': new_name})
        save_schedule(schedule)
        entry_copy = dict(entry)
        still_used = set()
        for e in schedule:
            for fk in ('file_path', 'nas_path'):
                if e.get(fk): still_used.add(e[fk])
    if new_local:
        threading.Thread(target=_move_to_nas, args=(show_id, new_local, new_nas), daemon=True).start()
        for pth in old_paths - still_used:
            try:
                if os.path.exists(pth): os.remove(pth)
            except Exception as _e:
                print(f"[ShowEdit] could not remove old file {pth}: {_e}", flush=True)
    wp_updated = _wp_refresh_post_from_entry(entry_copy) if entry_copy.get('wp_post_id') else None
    print(f"[ShowEdit] {entry_copy.get('show_key')} {show_id} edited (file replaced: {bool(new_local)}, wp refreshed: {wp_updated})", flush=True)
    return jsonify({'success': True, 'file_replaced': bool(new_local), 'wp_updated': wp_updated,
                    'show': _show_edit_info(entry_copy, t)})

@app.route('/api/schedule/<show_id>/reschedule', methods=['POST'])
def api_reschedule_show(show_id):
    """Move an upcoming show to a new broadcast time.
    Accepts JSON: { new_time: "YYYY-MM-DDTHH:MM" }
    Also shifts the rerun entry (if any) by the same delta.
    """
    data = request.get_json(force=True) or {}
    new_time_str = (data.get('new_time') or '').strip()
    if not new_time_str:
        return jsonify({'error': 'new_time required'}), 400
    try:
        new_broadcast = datetime.fromisoformat(new_time_str)
    except ValueError:
        return jsonify({'error': 'Invalid datetime format'}), 400

    with _schedule_lock:
        schedule = load_schedule()
        entry = next((e for e in schedule if e.get('id') == show_id), None)
        if not entry:
            return jsonify({'error': 'Show not found'}), 404
        if entry.get('triggered'):
            return jsonify({'error': 'Show already triggered — cannot reschedule'}), 400
        is_rerun = entry.get('is_rerun', False)

        # Compute delta
        try:
            old_broadcast = datetime.fromisoformat(entry['scheduled_time'])
            delta = new_broadcast - old_broadcast
        except Exception:
            delta = None

        # Update this entry's scheduled_time
        entry['scheduled_time'] = new_broadcast.isoformat()

        # Shift delete_after if present (applies to reruns too)
        if entry.get('delete_after') and delta:
            try:
                old_del = datetime.fromisoformat(entry['delete_after'])
                entry['delete_after'] = (old_del + delta).isoformat()
            except Exception:
                pass

        if not is_rerun:
            # Shift upload_time for primary entries
            if entry.get('upload_time') and delta:
                try:
                    old_upload = datetime.fromisoformat(entry['upload_time'])
                    entry['upload_time'] = (old_upload + delta).isoformat()
                except Exception:
                    pass
            # Shift the paired rerun entry by the same delta
            rerun_id = entry.get('rerun_id')
            if rerun_id and delta:
                rerun = next((e for e in schedule if e.get('id') == rerun_id), None)
                if rerun and not rerun.get('triggered'):
                    try:
                        old_rerun = datetime.fromisoformat(rerun['scheduled_time'])
                        rerun['scheduled_time'] = (old_rerun + delta).isoformat()
                    except Exception:
                        pass

        save_schedule(schedule)
        print(f"[Schedule] Rescheduled '{entry.get('name')}' ({'rerun' if is_rerun else 'primary'}) → {new_broadcast.isoformat()}", flush=True)

    # Update WordPress publish time + title — only for primary (non-rerun) entries with a WP post
    wp_post_id = entry.get('wp_post_id')
    if wp_post_id and entry.get('upload_done') and not entry.get('is_rerun'):
        try:
            new_ts = int(new_broadcast.timestamp())
            _requests.post(
                f"http://192.168.1.114:3001/api/reschedule-wp",
                json={'wp_post_id': wp_post_id, 'new_timestamp': new_ts},
                timeout=10
            )
            print(f"[Schedule] WP post {wp_post_id} rescheduled to {new_broadcast.isoformat()}", flush=True)
        except Exception as e:
            print(f"[Schedule] WP reschedule failed (non-fatal): {e}", flush=True)
        # Update WP title to reflect the new broadcast date
        new_title = _make_show_title(entry, new_broadcast)
        threading.Thread(target=_update_wp_title, args=(wp_post_id, new_title), daemon=True).start()
        # Update Podbean episode title too (if episode was uploaded)
        podbean_url = entry.get('podbean_url', '')
        if podbean_url:
            threading.Thread(target=_update_podbean_title, args=(podbean_url, new_title), daemon=True).start()

    return jsonify({'success': True, 'show': entry})

@app.route('/api/schedule-url', methods=['POST'])
def api_schedule_url():
    """Queue a show via a download URL instead of a direct file upload.
    Accepts JSON: {show_key, media_url, broadcaster, manual_date, mode, episode_num, description, original_name}
    Rocky downloads the file from media_url and schedules it.
    """
    data                  = request.get_json(force=True) or {}
    show_key              = data.get('show_key', '').strip()
    media_url             = data.get('media_url', '').strip()
    broadcaster           = data.get('broadcaster', '').strip()
    manual_date           = data.get('manual_date', '').strip()
    mode                  = data.get('mode', 'queue_to_broadcast')
    episode_num           = data.get('episode_num', '').strip()
    description           = data.get('description', '').strip()
    original_name         = data.get('original_name', 'show.mp3').strip()
    manual_schedule       = data.get('manual_schedule', False)
    manual_broadcast_time = data.get('manual_broadcast_time', '').strip()
    wp_post_id            = data.get('wp_post_id') or None   # passed by uploader after WP creation

    if not show_key or not media_url:
        return jsonify({'error': 'show_key and media_url are required'}), 400

    show_cfg = next((s for s in SHOW_SCHEDULE if s['key'] == show_key), None)
    if not show_cfg:
        return jsonify({'error': f'Unknown show_key: {show_key}'}), 400

    if manual_schedule and manual_broadcast_time:
        # Manual override: use the user-supplied datetime, no rerun, no auto upload
        broadcast_dt = datetime.fromisoformat(manual_broadcast_time)
        upload_dt    = None
        rerun_dt     = None
        name         = _show_label(show_cfg)
    else:
        broadcast_dt = _next_broadcast_dt(show_cfg, manual_date if show_cfg['day'] is None else None)
        if not broadcast_dt:
            return jsonify({'error': 'Manual date required for this show (day=None)'}), 400
        upload_dt = _calc_upload_dt(broadcast_dt, show_cfg)
        rerun_dt  = _calc_rerun_dt(broadcast_dt, show_cfg)
        name      = _show_label(show_cfg)

    # ── If an entry already exists for this show+time, update it in-place (no duplicate) ──
    if mode == 'queue_only':
        bcast_iso = broadcast_dt.isoformat()
        with _schedule_lock:
            schedule = load_schedule()
            existing = next((s for s in schedule
                             if s.get('show_key') == show_key
                             and s.get('scheduled_time') == bcast_iso
                             and not s.get('is_rerun')), None)
            if existing:
                existing['upload_in_progress'] = False
                if not existing.get('upload_done'):
                    existing['upload_done']    = True
                    existing['upload_done_at'] = datetime.now().isoformat()
                if wp_post_id and not existing.get('wp_post_id'):
                    existing['wp_post_id'] = wp_post_id
                save_schedule(schedule)
                print(f"[ScheduleURL] Updated existing entry {existing['id']} for '{name}' "
                      f"(skipped duplicate) wp_post_id={wp_post_id}")
                return jsonify({'ok': True, 'id': existing['id'], 'name': name,
                                'scheduled_time': existing['scheduled_time']})

    # Download file from URL
    safe_name  = "".join(c if c.isalnum() or c in ' _-.' else '_' for c in original_name)
    filename   = f"{int(time.time())}_{safe_name}"
    local_path = os.path.join(LOCAL_TEMP, filename)
    nas_path   = os.path.join(NAS_TEMP, filename)
    try:
        r = _requests.get(media_url, timeout=300, stream=True)
        r.raise_for_status()
        with open(local_path, 'wb') as f:
            for chunk in r.iter_content(65536):
                f.write(chunk)
        print(f"[ScheduleURL] Downloaded {media_url} → {local_path} ({os.path.getsize(local_path)//1024}KB)")
    except Exception as e:
        return jsonify({'error': f'File download failed: {e}'}), 502

    show_id = str(int(time.time() * 1000))
    show = {
        'id':              show_id,
        'name':            name,
        'show_key':        show_key,
        'broadcaster':     broadcaster,
        'mode':            mode,
        'episode_num':     episode_num,
        'description':     description,
        'scheduled_time':  broadcast_dt.isoformat(),
        'upload_time':     upload_dt.isoformat() if upload_dt else None,
        'rerun_time':      rerun_dt.isoformat()  if rerun_dt  else None,
        'file_path':       local_path,
        'nas_path':        nas_path,
        'nas_ready':       False,
        'original_name':   original_name,
        'triggered':       False,
        'rerun_scheduled': False,
        'upload_done':     False,
        'is_rerun':        False,
        'added_at':        datetime.now().isoformat(),
        **({'wp_post_id': wp_post_id} if wp_post_id else {}),
    }
    with _schedule_lock:
        schedule = load_schedule()
        schedule.append(show)
        # Immediately schedule the rerun so it appears in upcoming shows
        rerun = _make_rerun_entry(show)
        if rerun:
            schedule.append(rerun)
            show['rerun_scheduled'] = True
        save_schedule(schedule)

    threading.Thread(target=_move_to_nas, args=(show_id, local_path, nas_path), daemon=True).start()

    # Immediately upload to Podbean/WP for queue_to_broadcast (non-manual) shows
    # Respect upload_time gate — hold until configured time (same logic as api_add_show)
    if mode == 'queue_to_broadcast' and not manual_schedule:
        _show_entry_for_gate = next((s for s in load_schedule() if s['id'] == show_id), {})
        if not _upload_time_reached(_show_entry_for_gate, show_cfg):
            _ut_str = show_cfg.get('upload_time', '?')
            print(f"[ScheduleURL] '{name}' upload held — will fire at {_ut_str} (upload_time not yet reached)", flush=True)
        else:
            with _schedule_lock:
                schedule = load_schedule()
                for s in schedule:
                    if s['id'] == show_id:
                        s['upload_in_progress'] = True
                        break
                save_schedule(schedule)
            threading.Thread(target=_upload_and_mark_done, args=(show_id,), daemon=True).start()
            print(f"[ScheduleURL] Upload thread started for '{name}'")

    print(f"[ScheduleURL] Queued '{name}' for {broadcast_dt.isoformat()}")
    return jsonify({'ok': True, 'id': show_id, 'name': name, 'scheduled_time': broadcast_dt.isoformat()})

@app.route('/api/schedule/<show_id>', methods=['DELETE'])
def api_delete_show(show_id):
    with _schedule_lock:
        schedule = load_schedule()
        to_delete = next((s for s in schedule if s['id'] == show_id), None)
        if to_delete and not to_delete.get('triggered'):
            try:
                os.remove(to_delete['file_path'])
            except Exception:
                pass
        schedule = [s for s in schedule if s['id'] != show_id]
        save_schedule(schedule)

    # If this was a primary (non-rerun) episode for a fixed-day show,
    # mark that show as cancelled on the board for this week (applied at the next
    # Saturday-midnight rebuild — the board is a weekly snapshot).
    _del_sk = to_delete.get('show_key', '') if to_delete else ''
    if to_delete and not to_delete.get('is_rerun') and not to_delete.get('triggered'):
        if _del_sk:
            cfg = next((s for s in SHOW_SCHEDULE if s['key'] == _del_sk), None)
            if cfg and cfg.get('day') is not None and _del_sk not in QUEUE_ONLY_BOARD_SHOWS:
                _cancel_show_on_board(_del_sk)
    # Board sync only for the queue-only board shows (Al Haroker / Erev Albumim).
    if _del_sk in QUEUE_ONLY_BOARD_SHOWS:
        threading.Thread(target=_sync_wp_board, daemon=True).start()

    return jsonify({'success': True})

@app.route('/api/schedule/<show_id>/download')
def api_download_show(show_id):
    """Download show audio. Single-file → stream the file; multi-file (matzad / album)
    → stream a ZIP. Returns 404 if no resolvable files exist on disk."""
    schedule = load_schedule()
    show = next((s for s in schedule if s.get('id') == show_id), None)
    if not show:
        return jsonify({'error': 'show not found'}), 404

    # Collect candidate files in playback order
    files = []
    # 1) matzad-style: 20 מקום (slot #20 → #1) then 5 פל״ש interleaved? Use upload order for archive.
    if show.get('playlist_files'):
        files.extend([f for f in (show.get('playlist_files') or []) if f])
        files.extend([f for f in (show.get('palash_files')   or []) if f])
    # 2) album shows: nested list of lists
    elif show.get('albums'):
        for album in (show.get('albums') or []):
            for trk in (album or []):
                if trk: files.append(trk)
    # 3) generic flat list (fallback)
    elif show.get('files'):
        files.extend([f for f in (show.get('files') or []) if f])
    # 4) single file — prefer NAS copy (post-upload location), fall back to local
    else:
        for cand in (show.get('nas_path'), show.get('file_path')):
            if cand and os.path.exists(cand):
                files.append(cand)
                break

    # Filter to existing files; for multi-file shows, swap missing local paths for
    # their NAS counterparts when only the basename moved (best-effort fallback).
    resolved = []
    for f in files:
        if not f:
            continue
        if os.path.exists(f):
            resolved.append(f); continue
        # Try NAS_TEMP with same basename
        alt = os.path.join(NAS_TEMP, os.path.basename(f))
        if os.path.exists(alt):
            resolved.append(alt); continue
    files = resolved
    if not files:
        return jsonify({'error': 'no audio files found on disk'}), 404

    # Build a sensible base name for the download
    safe_show = "".join(c if c.isalnum() or c in ' _-' else '_'
                        for c in (show.get('name') or 'show')).strip().replace(' ', '_') or 'show'
    bcast = (show.get('scheduled_time') or '')[:10]   # YYYY-MM-DD
    base  = f"{safe_show}_{bcast}".rstrip('_')

    # Single file → direct stream
    if len(files) == 1:
        path = files[0]
        download_name = f"{base}{os.path.splitext(path)[1] or '.mp3'}"
        return send_file(path, as_attachment=True, download_name=download_name)

    # Multi-file → ZIP
    import io as _io, zipfile as _zip, re as _re
    buf = _io.BytesIO()
    with _zip.ZipFile(buf, mode='w', compression=_zip.ZIP_STORED) as zf:
        used = set()
        for idx, path in enumerate(files, start=1):
            # Strip the show-id prefix for tidier names
            arc = os.path.basename(path)
            arc = _re.sub(r'^\d+_(?:pl|pa|a\d+_t)\d+_', '', arc)
            arc = f"{idx:02d}_{arc}"
            # Avoid name collisions
            if arc in used:
                root, ext = os.path.splitext(arc)
                arc = f"{root}_{idx}{ext}"
            used.add(arc)
            try:
                zf.write(path, arcname=arc)
            except Exception as ex:
                print(f"[Download] skip {path}: {ex}", flush=True)
    buf.seek(0)
    return send_file(
        buf,
        mimetype='application/zip',
        as_attachment=True,
        download_name=f"{base}.zip",
    )


@app.route('/api/trigger/<show_id>', methods=['POST'])
def api_trigger_now(show_id):
    """Manually trigger a show immediately."""
    with _schedule_lock:
        schedule = load_schedule()
        show = next((s for s in schedule if s['id'] == show_id), None)
        if not show:
            return jsonify({'error': 'Show not found'}), 404
        success = trigger_show(show)
        if success:
            show['triggered'] = True
            show['triggered_at'] = datetime.now().isoformat()
            save_schedule(schedule)
    return jsonify({'success': success})

@app.route('/api/skip', methods=['POST'])
def api_skip():
    """Skip current track — uses direct socket (no shared lock) so it's instant."""
    global _np_last_path, _np_track_start
    try:                                   # tell the crossfade this is a manual skip (old song fades out quickly)
        lq_send_direct([f"var.set tr_skip_t = {time.time():.1f}"])
    except Exception:
        pass
    resp = lq_send_direct(["rocky_out.skip"])
    # Reset track tracking so the updater picks up the new track immediately
    _np_last_path   = ""
    _np_track_start = None
    return jsonify({'response': resp.strip()[:200]})

@app.route('/api/seek', methods=['POST'])
def api_seek():
    """Seek to a position in the currently playing show/track.

    Body JSON: {"position": <float seconds>}

    Strategy: trim the current file from the requested position using ffmpeg
    (stream copy — near-instant), flush the shows queue, and push the trimmed
    file so playback resumes from the desired point.  Only works for show files
    (LOCAL_TEMP / NAS_TEMP); regular playlist tracks are skipped instead.
    """
    global _np_last_path, _np_track_start

    data     = request.get_json(silent=True) or {}
    position = float(data.get('position', 0))
    if position < 0:
        position = 0

    np = get_now_playing()
    full_path = np.get('full_path', '')
    duration  = np.get('duration', 0)

    if not full_path or not os.path.exists(full_path):
        return jsonify({'ok': False, 'error': 'No file playing'})

    is_show = full_path.startswith(LOCAL_TEMP) or NAS_TEMP in full_path
    if not is_show:
        # For regular playlist tracks we can't seek — just note the request
        return jsonify({'ok': False, 'error': 'Seek only supported for show/upload files'})

    if duration > 0:
        position = min(position, duration - 1)

    # Trim with ffmpeg (stream copy = no re-encode, runs in <1 sec)
    base, ext = os.path.splitext(os.path.basename(full_path))
    seek_path = os.path.join(NAS_TEMP, f'_seek_{int(time.time()*1000)}{ext or ".mp3"}')
    try:
        result = subprocess.run(
            ['ffmpeg', '-y', '-ss', str(position), '-i', full_path,
             '-c', 'copy', seek_path],
            capture_output=True, timeout=15
        )
        if result.returncode != 0 or not os.path.exists(seek_path):
            return jsonify({'ok': False, 'error': 'ffmpeg trim failed'})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)})

    # Flush current queue and skip current track, then push trimmed file
    lq_send_direct(['shows.flush_and_skip', f'shows.push {seek_path}'])

    # Reset NP tracking so updater immediately picks up the new track
    _np_last_path   = ''
    _np_track_start = None

    return jsonify({'ok': True, 'position': position, 'seek_path': os.path.basename(seek_path)})


@app.route('/api/play-now', methods=['POST'])
def api_play_now():
    """Immediately play an uploaded file (no jingles). Push directly to shows queue."""
    audio_file = request.files.get('file')
    if not audio_file:
        return jsonify({'error': 'No file provided'}), 400

    safe_name = "".join(c if c.isalnum() or c in ' _-.' else '_' for c in audio_file.filename)
    filename  = f"{int(time.time())}_{safe_name}"
    file_path = os.path.join(LOCAL_TEMP, filename)
    audio_file.save(file_path)

    j1 = get_random_jingle()
    j2 = get_random_jingle()
    cmds = []
    if j1 and os.path.exists(j1):
        cmds.append(f"shows.push {j1}")
    cmds.append(f"shows.push {file_path}")
    if j2 and os.path.exists(j2):
        cmds.append(f"shows.push {j2}")

    resp = lq_send(cmds)
    success = "ERROR" not in resp
    if success:
        duration = get_audio_duration(file_path)
        with _play_now_lock:
            _play_now_cleanup.append({
                'file': file_path,
                'delete_after': datetime.now() + timedelta(seconds=duration + 600)
            })
    return jsonify({'success': success, 'response': resp.strip()[:200]})

@app.route('/api/queue-file', methods=['POST'])
def api_queue_file():
    """Push a NAS file path directly to the shows queue (play immediately)."""
    file_path = request.json.get('path', '').strip() if request.is_json else request.form.get('path', '').strip()
    if not file_path:
        return jsonify({'error': 'No path provided'}), 400
    if not os.path.exists(file_path):
        return jsonify({'error': f'File not found: {file_path}'}), 404

    resp = lq_send([f"shows.push {file_path}"])
    success = "ERROR" not in resp
    return jsonify({'success': success, 'response': resp.strip()[:200]})

@app.route('/api/board-html', methods=['GET'])
def api_board_html():
    """Public endpoint: returns the current WP schedule grid HTML as JSON.
    Used by the ihaf_insert_footer JS snippet to replace the WP schedule page
    grid in real time.  No auth required — data is just schedule HTML.
    CORS: allowed from zerockradio.com so the browser fetch works.
    """
    try:
        html = _build_wp_schedule_html()
    except Exception as e:
        return jsonify({'error': str(e)}), 500
    resp = jsonify({'html': html})
    resp.headers['Access-Control-Allow-Origin'] = 'https://zerockradio.com'
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    return resp

@app.route('/api/wp-sync', methods=['POST'])
def api_wp_sync():
    """Manually trigger a WP schedule board sync."""
    _sync_wp_board(force=True)
    return jsonify({'ok': True, 'message': 'WP board sync triggered (background)'})

# ── Startup tasks ─────────────────────────────────────────────────────────────
# NOTE: startup board sync REMOVED (2026-06). The board is a weekly snapshot that
# persists in WP across restarts; it refreshes only at Saturday midnight (new
# broadcast week) and on Al Haroker / Erev Albumim upload. If SHOW_SCHEDULE
# changes in code, trigger a manual refresh via POST /api/wp-sync.

def _start_weekly_board_refresh():
    """Background thread: at Sunday midnight clears board cancellations and refreshes WP board."""
    def _run():
        last_refresh_week = None
        while True:
            time.sleep(300)   # check every 5 minutes
            now = datetime.now()
            if now.weekday() == 6 and now.hour == 0 and now.minute < 10:
                week_key = now.strftime('%Y-%U')
                if week_key != last_refresh_week:
                    last_refresh_week = week_key
                    print("[WeeklyRefresh] Sunday midnight — clearing board cancellations and syncing WP board", flush=True)
                    _clear_board_cancellations()
                    _sync_wp_board(force=True)
    threading.Thread(target=_run, daemon=True).start()

_start_weekly_board_refresh()

# ─── Al HaRoker self-service scheduling system ────────────────────────────────

_bookings_lock = threading.Lock()

_HEB_MONTHS = {
    1:'ינואר',2:'פברואר',3:'מרץ',4:'אפריל',5:'מאי',6:'יוני',
    7:'יולי',8:'אוגוסט',9:'ספטמבר',10:'אוקטובר',11:'נובמבר',12:'דצמבר'
}
_HEB_DAYS = {0:'שני',1:'שלישי',2:'רביעי',3:'חמישי',4:'שישי',5:'שבת',6:'ראשון'}


def _load_al_haroker_bookings():
    try:
        with open(AL_HAROKER_BOOKINGS_FILE) as f:
            return json.load(f)
    except Exception:
        return []

def _save_al_haroker_bookings(data):
    with open(AL_HAROKER_BOOKINGS_FILE, 'w') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _add_subscriber(name, email):
    """Add or update subscriber record (for monthly invite list)."""
    try:
        try:
            with open(AL_HAROKER_SUBSCRIBERS_FILE) as f:
                subs = json.load(f)
        except Exception:
            subs = []
        # Update if exists, else add
        existing = next((s for s in subs if s['email'].lower() == email.lower()), None)
        if existing:
            existing['last_registered'] = datetime.now().isoformat()
            existing['name'] = name   # update name in case it changed
        else:
            subs.append({
                'name':             name,
                'email':            email,
                'first_registered': datetime.now().isoformat(),
                'last_registered':  datetime.now().isoformat(),
            })
        with open(AL_HAROKER_SUBSCRIBERS_FILE, 'w') as f:
            json.dump(subs, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[AlHaRoker] Subscriber save error: {e}", flush=True)


_unsub_lock = threading.Lock()

def _load_unsubscribe_tokens():
    try:
        with open(UNSUBSCRIBE_TOKENS_FILE) as f:
            return json.load(f)   # {token: email}
    except Exception:
        return {}

def _save_unsubscribe_tokens(data):
    with open(UNSUBSCRIBE_TOKENS_FILE, 'w') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def _load_unsubscribed_emails():
    try:
        with open(UNSUBSCRIBED_EMAILS_FILE) as f:
            return set(json.load(f))
    except Exception:
        return set()

def _save_unsubscribed_emails(emails_set):
    with open(UNSUBSCRIBED_EMAILS_FILE, 'w') as f:
        json.dump(sorted(emails_set), f, ensure_ascii=False, indent=2)

def _get_unsubscribe_token(email):
    """Return a stable unsubscribe token for this email, creating one if needed."""
    email = email.strip().lower()
    with _unsub_lock:
        tokens = _load_unsubscribe_tokens()
        for tok, em in tokens.items():
            if em == email:
                return tok
        tok = secrets.token_urlsafe(24)
        tokens[tok] = email
        _save_unsubscribe_tokens(tokens)
        return tok

def _is_unsubscribed(email):
    """Return True if this email has opted out of marketing emails."""
    return email.strip().lower() in _load_unsubscribed_emails()

def _do_unsubscribe(email):
    """Mark email as unsubscribed and deactivate in subscriber lists (idempotent)."""
    email = email.strip().lower()
    with _unsub_lock:
        emails = _load_unsubscribed_emails()
        emails.add(email)
        _save_unsubscribed_emails(emails)
        # Deactivate in al_haroker_subscribers
        try:
            with open(AL_HAROKER_SUBSCRIBERS_FILE) as f:
                subs = json.load(f)
            changed = False
            for s in subs:
                if s.get('email', '').strip().lower() == email:
                    s['active'] = False
                    changed = True
            if changed:
                with open(AL_HAROKER_SUBSCRIBERS_FILE, 'w') as f:
                    json.dump(subs, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        # Deactivate in general subscribers.json (poll invites)
        _subs_path = os.path.join(RADIO_DIR, 'subscribers.json')
        try:
            with open(_subs_path) as f:
                subs2 = json.load(f)
            changed2 = False
            for s in subs2:
                if s.get('email', '').strip().lower() == email:
                    s['active'] = False
                    changed2 = True
            if changed2:
                with open(_subs_path, 'w') as f:
                    json.dump(subs2, f, ensure_ascii=False, indent=2)
        except Exception:
            pass


@app.route('/unsubscribe/<token>')
def unsubscribe_page(token):
    """One-click unsubscribe: marks the email as opted-out and shows confirmation."""
    with _unsub_lock:
        tokens = _load_unsubscribe_tokens()
    email = tokens.get(token)
    if not email:
        return ('<div dir="rtl" style="font-family:Arial,sans-serif;text-align:center;'
                'padding:60px">הקישור אינו תקין.</div>'), 404
    _do_unsubscribe(email)
    return f'''<!DOCTYPE html>
<html dir="rtl" lang="he">
<head>
  <meta charset="utf-8">
  <title>ביטול הרשמה — ZeRock Radio</title>
  <style>
    body {{ font-family: Arial, sans-serif; background: #111; color: #eee;
            text-align: center; padding: 60px 20px; }}
    h1   {{ color: #e63946; }}
    a    {{ color: #e63946; }}
    .box {{ background: #1e1e1e; border-radius: 12px; max-width: 480px;
            margin: 0 auto; padding: 40px 32px; }}
  </style>
</head>
<body>
  <div class="box">
    <h1>🤘 ZeRock Radio</h1>
    <h2>בוצע ביטול הרשמה</h2>
    <p>הכתובת <strong>{email}</strong> הוסרה מרשימת התפוצה שלנו.</p>
    <p>לא תקבל יותר הזמנות למצעד או לעל הרוקר.</p>
    <br>
    <a href="https://zerockradio.com">חזרה לאתר →</a>
  </div>
</body>
</html>''', 200


def _send_upload_email(booking):
    """Send a personal upload-link email to the registered broadcaster."""
    if not SMTP_USER or not SMTP_PASS:
        print(f"[AlHaRoker] SMTP not configured — skipping email to {booking['email']}", flush=True)
        return
    try:
        date_obj = datetime.strptime(booking['date'], '%Y-%m-%d')
        day_heb  = _HEB_DAYS[date_obj.weekday()]
        date_heb = f"יום {day_heb} {date_obj.strftime('%d/%m/%Y')}"
        upload_url = f"{ZEROCK_PUBLIC_URL}/al-haroker-upload/{booking['token']}"

        body_html = f"""<div dir="rtl" style="font-family:Arial,sans-serif;font-size:16px;color:#222;line-height:1.6">
<p>שלום <strong>{booking['broadcaster']}</strong>,</p>
<p>נרשמת לשדר ב-<strong>ZeRock Radio</strong> בתכנית <em>על הרוקר</em><br>
<strong>{date_heb} בשעה 07:00.</strong></p>
<p>כדי להשלים את ההרשמה, העלה את קובץ הפרק דרך הקישור הבא:</p>
<p style="margin:24px 0">
  <a href="{upload_url}" style="background:#e63946;color:#fff;padding:14px 28px;
     text-decoration:none;border-radius:6px;font-weight:bold;font-size:15px">
    🎙️ העלאת הפרק שלי
  </a>
</p>
<p style="color:#888;font-size:13px">
  לא עובד הכפתור? העתק לדפדפן:<br>
  <a href="{upload_url}" style="color:#e63946">{upload_url}</a>
</p>
<hr style="border:none;border-top:1px solid #ddd;margin:24px 0">
<p>שידור מוצלח! 🤘<br><strong>צוות ZeRock Radio</strong></p>
</div>"""

        body_text = (
            f"שלום {booking['broadcaster']},\n\n"
            f"נרשמת לשדר ב-ZeRock Radio ב{date_heb} בשעה 07:00.\n\n"
            f"להעלאת הפרק שלך:\n{upload_url}\n\n"
            f"שידור מוצלח!\nצוות ZeRock Radio"
        )

        msg = MIMEMultipart('alternative')
        msg['Subject'] = f"ZeRock Radio – על הרוקר {date_heb}"
        msg['From']    = SMTP_FROM_ADDR
        msg['To']      = booking['email']
        msg.attach(MIMEText(body_text, 'plain', 'utf-8'))
        msg.attach(MIMEText(body_html, 'html', 'utf-8'))

        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as s:
            s.ehlo()
            s.starttls()
            s.login(SMTP_USER, SMTP_PASS)
            s.sendmail(SMTP_FROM_ADDR, [booking['email']], msg.as_bytes())
        print(f"[AlHaRoker] Upload email sent → {booking['email']} for {booking['date']}", flush=True)
    except Exception as e:
        print(f"[AlHaRoker] Email error: {e}", flush=True)


def _send_al_haroker_reminder_email(booking):
    """Send a 24-hour reminder email to an al-haroker broadcaster who has
    registered but not yet uploaded their show file."""
    if not SMTP_USER or not SMTP_PASS:
        print(f"[AlHaRoker] SMTP not configured — skipping reminder to {booking.get('email','')}", flush=True)
        return False
    email = booking.get('email', '')
    if not email:
        return False
    try:
        date_str   = booking['date']           # YYYY-MM-DD
        upload_url = f"{ZEROCK_PUBLIC_URL}/al-haroker-upload/{booking['token']}"

        body_text = (
            f"שלום {booking['broadcaster']},\n\n"
            f"רצינו להזכיר לך שנרשמת לעל הרוקר למחר,\n"
            f"הנה הקישור להעלאת התוכנית\n"
            f"{upload_url}\n\n"
            f"תודה,\n"
            f"צוות ״רדיו זה רוק״\n"
        )

        body_html = f"""<div dir="rtl" style="font-family:Arial,sans-serif;font-size:16px;color:#222;line-height:1.6">
<p>שלום <strong>{booking['broadcaster']}</strong>,</p>
<p>רצינו להזכיר לך שנרשמת לעל הרוקר למחר,<br>
הנה הקישור להעלאת התוכנית:</p>
<p style="margin:24px 0">
  <a href="{upload_url}" style="background:#e63946;color:#fff;padding:14px 28px;
     text-decoration:none;border-radius:6px;font-weight:bold;font-size:15px">
    🎙️ העלאת הפרק שלי
  </a>
</p>
<p style="color:#888;font-size:13px">
  לא עובד הכפתור? העתק לדפדפן:<br>
  <a href="{upload_url}" style="color:#e63946">{upload_url}</a>
</p>
<hr style="border:none;border-top:1px solid #ddd;margin:24px 0">
<p>תודה,<br><strong>צוות ״רדיו זה רוק״</strong></p>
</div>"""

        msg = MIMEMultipart('alternative')
        msg['Subject'] = f"תזכורת להעלות על הרוקר לתאריך {date_str}"
        msg['From']    = SMTP_FROM_ADDR
        msg['To']      = email
        msg.attach(MIMEText(body_text, 'plain', 'utf-8'))
        msg.attach(MIMEText(body_html, 'html', 'utf-8'))

        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as s:
            s.ehlo()
            s.starttls()
            s.login(SMTP_USER, SMTP_PASS)
            s.sendmail(SMTP_FROM_ADDR, [email], msg.as_bytes())
        print(f"[AlHaRoker] Reminder email sent → {email} for {date_str}", flush=True)
        return True
    except Exception as e:
        print(f"[AlHaRoker] Reminder email error: {e}", flush=True)
        return False


def _al_haroker_reminder_loop():
    """Background thread: every 15 minutes, scan al-haroker bookings and send
    a 24-hour reminder to broadcasters who:
      - Are registered (booking exists)
      - Have NOT uploaded yet (booking['uploaded'] is False)
      - Broadcast is within the next 24 hours (0 < hours_until <= 24)
      - Have not already received a reminder (booking['reminder_sent_at'] unset)
    Only applies to al-haroker bookings; no other shows are touched."""
    # Give Flask a moment to start, then run immediately so a late-deploy
    # doesn't miss a booking that's already inside the 24h window.
    time.sleep(20)
    while True:
        try:
            now = datetime.now()
            with _bookings_lock:
                bookings = _load_al_haroker_bookings()
                changed  = False
                for b in bookings:
                    # Guards: only unreminded, un-uploaded bookings
                    if b.get('uploaded'):
                        continue
                    if b.get('reminder_sent_at'):
                        continue
                    if not b.get('email'):
                        continue
                    try:
                        broadcast_dt = datetime.strptime(b['date'], '%Y-%m-%d').replace(
                            hour=AL_HAROKER_BROADCAST_HOUR, minute=0, second=0, microsecond=0)
                    except Exception:
                        continue
                    hours_until = (broadcast_dt - now).total_seconds() / 3600.0
                    # Within the 24h window (exclude past-broadcast bookings)
                    if 0 < hours_until <= 24:
                        if _send_al_haroker_reminder_email(b):
                            b['reminder_sent_at'] = now.isoformat()
                            changed = True
                if changed:
                    _save_al_haroker_bookings(bookings)
        except Exception as e:
            print(f"[AlHaRoker] Reminder loop error: {e}", flush=True)
        time.sleep(900)   # 15 minutes

threading.Thread(target=_al_haroker_reminder_loop, daemon=True).start()


# ═══════════════════════════════════════════════════════════════════════════════
# Erev Albumim — Friday registration system
# ═══════════════════════════════════════════════════════════════════════════════

_ea_bookings_lock = threading.Lock()


def _load_erev_albumim_bookings():
    try:
        with open(EREV_ALBUMIM_BOOKINGS_FILE) as f:
            return json.load(f)
    except Exception:
        return []


def _save_erev_albumim_bookings(data):
    with open(EREV_ALBUMIM_BOOKINGS_FILE, 'w') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _send_erev_albumim_confirmation_email(booking):
    """Send a confirmation email immediately after registration."""
    if not SMTP_USER or not SMTP_PASS:
        print(f"[ErevAlbumim] SMTP not configured — skipping confirmation to {booking['email']}", flush=True)
        return
    try:
        date_obj  = datetime.strptime(booking['date'], '%Y-%m-%d')
        date_heb  = f"יום שישי {date_obj.strftime('%d/%m/%Y')}"
        thu_obj   = date_obj - timedelta(days=1)
        thu_heb   = thu_obj.strftime('%d/%m/%Y')

        body_html = f"""<div dir="rtl" style="font-family:Arial,sans-serif;font-size:16px;color:#222;line-height:1.7">
<p>שלום <strong>{booking['name']}</strong>,</p>
<p>נרשמת לתוכנית <em>ערב אלבומים</em> ב-<strong>ZeRock Radio</strong><br>
בתאריך <strong>{date_heb}</strong>.</p>
<p>ביום חמישי <strong>{thu_heb}</strong> בשעה 08:00 תישלח תזכורת עם הנחיות לבחירת האלבומים.</p>
<hr style="border:none;border-top:1px solid #ddd;margin:20px 0">
<p>שידור מוצלח! 🤘<br><strong>צוות ZeRock Radio</strong></p>
</div>"""

        body_text = (
            f"שלום {booking['name']},\n\n"
            f"נרשמת לערב אלבומים ב-ZeRock Radio בתאריך {date_heb}.\n\n"
            f"ביום חמישי {thu_heb} בשעה 08:00 תישלח תזכורת עם הנחיות לבחירת האלבומים.\n\n"
            f"שידור מוצלח!\nצוות ZeRock Radio"
        )

        msg = MIMEMultipart('alternative')
        msg['Subject'] = f"ערב אלבומים – אישור הרשמה ל-{date_obj.strftime('%d/%m/%Y')}"
        msg['From']    = SMTP_FROM_ADDR
        msg['To']      = booking['email']
        msg.attach(MIMEText(body_text, 'plain', 'utf-8'))
        msg.attach(MIMEText(body_html, 'html', 'utf-8'))

        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as s:
            s.ehlo(); s.starttls(); s.login(SMTP_USER, SMTP_PASS)
            s.sendmail(SMTP_FROM_ADDR, [booking['email']], msg.as_bytes())
        print(f"[ErevAlbumim] Confirmation sent → {booking['email']} for {booking['date']}", flush=True)
    except Exception as e:
        print(f"[ErevAlbumim] Confirmation email error: {e}", flush=True)


def _send_erev_albumim_reminder_email(booking):
    """Send Thursday 8:00 AM reminder asking the registrant to reply with 8 albums."""
    if not SMTP_USER or not SMTP_PASS:
        print(f"[ErevAlbumim] SMTP not configured — skipping reminder to {booking.get('email','')}", flush=True)
        return False
    email = booking.get('email', '')
    if not email:
        return False
    try:
        date_obj  = datetime.strptime(booking['date'], '%Y-%m-%d')
        date_disp = date_obj.strftime('%d/%m/%Y')
        choose_url = f"{ZEROCK_PUBLIC_URL}/erev-albumim/choose/{booking.get('token','')}"

        body_html = f"""<div dir="rtl" style="font-family:Arial,sans-serif;font-size:16px;color:#222;line-height:1.7">
<p>שלום <strong>{booking['name']}</strong>,</p>
<p>מחר, <strong>יום שישי {date_disp}</strong>, זה הערב שלך ב-<em>ערב אלבומים</em> ב-ZeRock Radio! 🎶</p>
<p><strong>בחר/י את 8 האלבומים שתרצה/י שנשמיע בתוכנית בקישור הבא:</strong></p>
<p style="text-align:center;margin:18px 0">
  <a href="{choose_url}" style="background:#7c3aed;color:#fff;padding:12px 28px;border-radius:8px;
     text-decoration:none;font-weight:bold;font-size:17px">לבחירת האלבומים 🎶</a>
</p>
<p style="color:#555;font-size:0.9em">פורמט: אמן – שם האלבום (לדוגמה: Pink Floyd – The Wall)</p>
<hr style="border:none;border-top:1px solid #ddd;margin:20px 0">
<p>להתראות בשידור! 🤘<br><strong>צוות ZeRock Radio</strong></p>
</div>"""

        body_text = (
            f"שלום {booking['name']},\n\n"
            f"מחר, יום שישי {date_disp}, זה הערב שלך בערב אלבומים ב-ZeRock Radio!\n\n"
            f"בחר/י את 8 האלבומים שתרצה/י שנשמיע בתוכנית בקישור:\n"
            f"{choose_url}\n"
            f"פורמט: אמן – שם האלבום (לדוגמה: Pink Floyd – The Wall)\n\n"
            f"להתראות בשידור!\nצוות ZeRock Radio"
        )

        msg = MIMEMultipart('alternative')
        msg['Subject'] = f"ערב אלבומים מחר! שלח/י 8 אלבומים ✉️"
        msg['From']    = SMTP_FROM_ADDR
        msg['To']      = email
        msg['Reply-To'] = SMTP_FROM_ADDR
        msg.attach(MIMEText(body_text, 'plain', 'utf-8'))
        msg.attach(MIMEText(body_html, 'html', 'utf-8'))

        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as s:
            s.ehlo(); s.starttls(); s.login(SMTP_USER, SMTP_PASS)
            s.sendmail(SMTP_FROM_ADDR, [email], msg.as_bytes())
        print(f"[ErevAlbumim] Reminder sent → {email} for {booking['date']}", flush=True)
        return True
    except Exception as e:
        print(f"[ErevAlbumim] Reminder email error: {e}", flush=True)
        return False


def _erev_albumim_reminder_loop():
    """Background thread: every 15 min, on Thursdays between 08:00–08:59,
    send album reminders for all Friday bookings that haven't received one yet."""
    time.sleep(25)
    while True:
        try:
            now = datetime.now()
            # Only act on Thursday (weekday=3) between 08:00 and 08:59
            if now.weekday() == 3 and now.hour == 8:
                tomorrow_str = (now + timedelta(days=1)).strftime('%Y-%m-%d')
                with _ea_bookings_lock:
                    bookings = _load_erev_albumim_bookings()
                    changed  = False
                    for b in bookings:
                        if b.get('date') != tomorrow_str:
                            continue
                        if b.get('reminder_sent_at'):
                            continue
                        if _send_erev_albumim_reminder_email(b):
                            b['reminder_sent_at'] = now.isoformat()
                            changed = True
                    if changed:
                        _save_erev_albumim_bookings(bookings)
        except Exception as e:
            print(f"[ErevAlbumim] Reminder loop error: {e}", flush=True)
        time.sleep(900)   # check every 15 minutes


threading.Thread(target=_erev_albumim_reminder_loop, daemon=True).start()


_EA_WA_GROUP = '120363195863658188@g.us'   # "רדיו טכני (רק קופרמן טועה)"


def _send_erev_albumim_albums_email(booking):
    """Email the chosen album list to the station inbox (rockzerock@gmail.com)
    whenever a broadcaster submits/updates their Erev Albumim selection."""
    if not SMTP_USER or not SMTP_PASS:
        print("[ErevAlbumim] SMTP not configured — skipping albums email", flush=True)
        return False
    try:
        name   = booking.get('name', '')
        albums = booking.get('albums') or []
        try:
            date_disp = datetime.strptime(booking['date'], '%Y-%m-%d').strftime('%d/%m/%Y')
        except Exception:
            date_disp = booking.get('date', '')
        items_html = ''.join(f'<li>{a}</li>' for a in albums) or '<li>(ריק)</li>'
        body_html = (
            '<div dir="rtl" style="font-family:Arial,sans-serif;font-size:16px;color:#222;line-height:1.7">'
            '<p>🎶 <strong>ערב של אלבומים — רשימת אלבומים</strong></p>'
            f'<p>מגיש/ה: <strong>{name}</strong><br>תאריך: <strong>{date_disp}</strong></p>'
            f'<p>האלבומים שנבחרו ({len(albums)}):</p>'
            f'<ol>{items_html}</ol></div>'
        )
        body_text = (
            f"ערב של אלבומים — רשימת אלבומים\n"
            f"מגיש/ה: {name}\nתאריך: {date_disp}\n\n"
            f"האלבומים שנבחרו ({len(albums)}):\n"
            + '\n'.join(f"{i}. {a}" for i, a in enumerate(albums, 1))
        )
        msg = MIMEMultipart('alternative')
        msg['Subject'] = f"ערב אלבומים — {name} {date_disp} — רשימת אלבומים"
        msg['From']    = SMTP_FROM_ADDR
        msg['To']      = 'rockzerock@gmail.com'
        msg.attach(MIMEText(body_text, 'plain', 'utf-8'))
        msg.attach(MIMEText(body_html, 'html', 'utf-8'))
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as s:
            s.ehlo(); s.starttls(); s.login(SMTP_USER, SMTP_PASS)
            s.sendmail(SMTP_FROM_ADDR, ['rockzerock@gmail.com'], msg.as_bytes())
        print(f"[ErevAlbumim] Albums email → rockzerock@gmail.com for {name} ({booking.get('date')}) — {len(albums)} albums", flush=True)
        return True
    except Exception as e:
        print(f"[ErevAlbumim] Albums email error: {e}", flush=True)
        return False


def _send_erev_albumim_wa(booking):
    """Send Friday 09:00 WhatsApp with broadcaster name + album list."""
    try:
        name   = booking.get('name', '')
        date_s = booking.get('date', '')
        albums = booking.get('albums') or []

        try:
            date_disp = datetime.strptime(date_s, '%Y-%m-%d').strftime('%d/%m/%Y')
        except Exception:
            date_disp = date_s

        lines = [f"🎶 ערב אלבומים — {name} — {date_disp}"]
        if albums:
            lines.append("")
            lines.append("האלבומים שנבחרו:")
            for i, alb in enumerate(albums, 1):
                lines.append(f"{i}. {alb}")
        # No albums → send just the broadcaster + date header (per requirement).

        message = '\n'.join(lines)
        _requests.post(
            'http://127.0.0.1:7733/send',
            json={'to': _EA_WA_GROUP, 'message': message},
            timeout=10,
        )
        print(f"[ErevAlbumim-WA] Sent to group for {name} ({date_s})", flush=True)
        return True
    except Exception as e:
        print(f"[ErevAlbumim-WA] Error: {e}", flush=True)
        return False


def _erev_albumim_wa_loop():
    """Background thread: on Fridays from 09:00 (moved from 12:00, owner request 2026-12-18), send WhatsApp for bookings
    that have albums but haven't had the WA sent yet."""
    time.sleep(35)
    while True:
        try:
            now = datetime.now()
            # Only act on Friday (weekday=4) from 09:00 on; wa_sent_at prevents repeats
            if now.weekday() == 4 and now.hour >= 9:
                today_str = now.strftime('%Y-%m-%d')
                with _ea_bookings_lock:
                    bookings = _load_erev_albumim_bookings()
                    changed  = False
                    for b in bookings:
                        if b.get('date') != today_str:
                            continue
                        if b.get('wa_sent_at'):
                            continue
                        # Send on Friday regardless of whether albums were provided —
                        # with albums if available, otherwise just broadcaster + date.
                        if _send_erev_albumim_wa(b):
                            b['wa_sent_at'] = now.isoformat()
                            changed = True
                    if changed:
                        _save_erev_albumim_bookings(bookings)
        except Exception as e:
            print(f"[ErevAlbumim-WA] Loop error: {e}", flush=True)
        time.sleep(900)   # check every 15 minutes


threading.Thread(target=_erev_albumim_wa_loop, daemon=True).start()


@app.route('/al-haroker-schedule')
@app.route('/al-haroker-schedule/<int:year>/<int:month>')
def al_haroker_schedule_page(year=None, month=None):
    now = datetime.now()
    if year is None or month is None:
        if now.year < AL_HAROKER_SCHEDULE_START.year or (
                now.year == AL_HAROKER_SCHEDULE_START.year
                and now.month < AL_HAROKER_SCHEDULE_START.month):
            year, month = AL_HAROKER_SCHEDULE_START.year, AL_HAROKER_SCHEDULE_START.month
        else:
            year, month = now.year, now.month

    # Clamp to minimum
    if (year, month) < (AL_HAROKER_SCHEDULE_START.year, AL_HAROKER_SCHEDULE_START.month):
        year, month = AL_HAROKER_SCHEDULE_START.year, AL_HAROKER_SCHEDULE_START.month

    # Build booked dates: date_str → broadcaster name
    bookings = _load_al_haroker_bookings()
    booked   = {b['date']: b['broadcaster'] for b in bookings}

    # Calendar weeks starting on Sunday (firstweekday=6)
    cal   = _calendar.Calendar(firstweekday=6)
    weeks = cal.monthdatescalendar(year, month)

    prev_year,  prev_month  = (year, month - 1) if month > 1 else (year - 1, 12)
    next_year,  next_month  = (year, month + 1) if month < 12 else (year + 1, 1)
    show_prev = (prev_year, prev_month) >= (
        AL_HAROKER_SCHEDULE_START.year, AL_HAROKER_SCHEDULE_START.month)

    return render_template(
        'al_haroker_schedule.html',
        year=year, month=month,
        month_name=_HEB_MONTHS[month],
        weeks=weeks,
        booked=booked,
        today=now.date(),
        start_date_limit=AL_HAROKER_SCHEDULE_START,
        prev_year=prev_year, prev_month=prev_month, show_prev=show_prev,
        next_year=next_year, next_month=next_month,
    )


@app.route('/api/al-haroker-register', methods=['POST'])
def api_al_haroker_register():
    data        = request.get_json(force=True) or {}
    date_str    = data.get('date', '').strip()
    broadcaster = data.get('broadcaster', '').strip()
    email       = data.get('email', '').strip()

    if not date_str or not broadcaster or not email:
        return jsonify({'error': 'date, broadcaster ו-email נדרשים'}), 400

    try:
        date_obj = datetime.strptime(date_str, '%Y-%m-%d').date()
    except ValueError:
        return jsonify({'error': 'תאריך לא תקין'}), 400

    if date_obj < AL_HAROKER_SCHEDULE_START:
        return jsonify({'error': 'date_before_start'}), 400
    if date_obj < datetime.now().date():
        return jsonify({'error': 'date_past'}), 400
    if date_obj.weekday() not in AL_HAROKER_AVAILABLE_WEEKDAYS:
        return jsonify({'error': 'available_sun_thu'}), 400

    with _bookings_lock:
        bookings = _load_al_haroker_bookings()
        if any(b['date'] == date_str for b in bookings):
            return jsonify({'error': 'date_taken'}), 409
        # One registration per email per month
        month_str   = date_str[:7]   # "YYYY-MM"
        email_lower = email.lower()
        if any(b['date'][:7] == month_str and b['email'].lower() == email_lower
               for b in bookings):
            return jsonify({'error': 'one_per_month'}), 409

        token   = secrets.token_urlsafe(32)
        booking = {
            'token':          token,
            'date':           date_str,
            'broadcaster':    broadcaster,
            'email':          email,
            'registered_at':  datetime.now().isoformat(),
            'uploaded':       False,
            'upload_at':      None,
            'show_id':        None,
        }
        bookings.append(booking)
        _save_al_haroker_bookings(bookings)

    # Save to subscriber list (fire-and-forget)
    threading.Thread(target=_add_subscriber, args=(broadcaster, email), daemon=True).start()
    # Send email in background
    threading.Thread(target=_send_upload_email, args=(booking,), daemon=True).start()

    return jsonify({'ok': True})


@app.route('/al-haroker-upload/<token>')
def al_haroker_upload_page(token):
    bookings = _load_al_haroker_bookings()
    booking  = next((b for b in bookings if b['token'] == token), None)
    if not booking:
        return render_template('al_haroker_upload.html',
                               invalid=True, booking=None, date_obj=None,
                               already_uploaded=False, heb_days=_HEB_DAYS, heb_months=_HEB_MONTHS)
    date_obj     = datetime.strptime(booking['date'], '%Y-%m-%d')
    broadcast_dt = date_obj.replace(hour=AL_HAROKER_BROADCAST_HOUR, minute=0, second=0)
    too_early    = (broadcast_dt - datetime.now()) > timedelta(days=61)
    days_until_open = max(0, (broadcast_dt - datetime.now()).days - 61) if too_early else 0
    return render_template('al_haroker_upload.html',
                           invalid=False,
                           booking=booking,
                           date_obj=date_obj,
                           already_uploaded=booking.get('uploaded', False),
                           too_early=too_early,
                           days_until_open=days_until_open,
                           heb_days=_HEB_DAYS,
                           heb_months=_HEB_MONTHS)


@app.route('/api/al-haroker-upload/<token>', methods=['POST'])
def api_al_haroker_upload(token):
    # Validate token + not-yet-uploaded under lock
    with _bookings_lock:
        bookings = _load_al_haroker_bookings()
        booking  = next((b for b in bookings if b['token'] == token), None)
        if not booking:
            return jsonify({'error': 'invalid_token'}), 404
        if booking.get('uploaded'):
            return jsonify({'error': 'already_uploaded'}), 409

    audio_file  = request.files.get('file')
    description = request.form.get('description', '').strip()
    if not audio_file or not audio_file.filename:
        return jsonify({'error': 'קובץ אודיו נדרש'}), 400

    # Build broadcast datetimes
    broadcast_dt = datetime.strptime(booking['date'], '%Y-%m-%d').replace(
        hour=AL_HAROKER_BROADCAST_HOUR, minute=0, second=0, microsecond=0)
    upload_dt = broadcast_dt.replace(hour=AL_HAROKER_UPLOAD_HOUR)

    # 2-month upload cap: accept files only within 61 days of broadcast
    if (broadcast_dt - datetime.now()) > timedelta(days=61):
        days_left = (broadcast_dt - datetime.now()).days - 61
        return jsonify({'error': f'ניתן להעלות את הפרק עד 61 יום לפני השידור. נסה שוב בעוד {days_left} ימים.'}), 400

    # Save file locally
    show_id   = str(int(time.time() * 1000))
    safe_name = "".join(c if c.isalnum() or c in ' _-.' else '_'
                        for c in os.path.basename(audio_file.filename))
    filename   = f"{int(time.time())}_{safe_name}"
    local_path = os.path.join(LOCAL_TEMP, filename)
    nas_path   = os.path.join(NAS_TEMP, filename)
    audio_file.save(local_path)

    show = {
        'id':              show_id,
        'name':            'על הרוקר',
        'show_key':        'al_harocker',
        'broadcaster':     booking['broadcaster'],
        'mode':            'queue_to_broadcast',
        'episode_num':     '',
        'description':     description,
        'scheduled_time':  broadcast_dt.isoformat(),
        'upload_time':     upload_dt.isoformat(),
        'rerun_time':      None,
        'file_path':       local_path,
        'nas_path':        nas_path,
        'nas_ready':       False,
        'albums':          None,
        'files':           None,
        'original_name':   audio_file.filename,
        'triggered':       False,
        'rerun_scheduled': False,
        'upload_done':     False,
        'is_rerun':        False,
        'added_at':        datetime.now().isoformat(),
    }

    # Add to schedule — first remove any existing queue_only placeholder for
    # the same broadcaster + broadcast date so we don't create duplicates.
    with _schedule_lock:
        schedule = load_schedule()
        removed = []
        schedule_clean = []
        for s in schedule:
            is_placeholder = (
                s.get('show_key') == 'al_harocker'
                and s.get('mode') == 'queue_only'
                and s.get('broadcaster') == booking['broadcaster']
                and s.get('scheduled_time', '').startswith(booking['date'])
                and not s.get('triggered')
                and not s.get('upload_done')
            )
            if is_placeholder:
                removed.append(s['id'])
            else:
                schedule_clean.append(s)
        if removed:
            print(f"[AlHaRoker] Removed {len(removed)} placeholder(s) for "
                  f"{booking['broadcaster']} on {booking['date']}: {removed}", flush=True)
        schedule_clean.append(show)
        save_schedule(schedule_clean)

    # Mark booking as uploaded
    with _bookings_lock:
        bookings = _load_al_haroker_bookings()
        for b in bookings:
            if b['token'] == token:
                b['uploaded']  = True
                b['upload_at'] = datetime.now().isoformat()
                b['show_id']   = show_id
                break
        _save_al_haroker_bookings(bookings)

    # Move to NAS
    threading.Thread(target=_move_to_nas, args=(show_id, local_path, nas_path), daemon=True).start()

    # Kick off Podbean/WP upload only if upload_time has been reached.
    # If uploaded early (e.g. a week before air), hold — the scheduler will
    # trigger the upload at the configured upload_time on the broadcast date.
    _show_entry_for_gate = next((s for s in load_schedule() if s['id'] == show_id), {})
    al_haroker_cfg = next((s for s in SHOW_SCHEDULE if s['key'] == 'al_harocker'), None)
    if not _upload_time_reached(_show_entry_for_gate, al_haroker_cfg):
        _ut_str = al_haroker_cfg.get('upload_time', '?') if al_haroker_cfg else '?'
        print(f"[AlHaRoker] '{booking['broadcaster']}' upload held — will fire at "
              f"{_ut_str} on {booking['date']} (upload_time not yet reached)", flush=True)
    else:
        with _schedule_lock:
            schedule = load_schedule()
            for s in schedule:
                if s['id'] == show_id:
                    s['upload_in_progress'] = True
                    break
            save_schedule(schedule)
        threading.Thread(target=_upload_and_mark_done, args=(show_id,), daemon=True).start()

    threading.Thread(target=_sync_wp_board, daemon=True).start()

    print(f"[AlHaRoker] File uploaded by {booking['broadcaster']} for {booking['date']}", flush=True)
    return jsonify({'ok': True})


@app.route('/api/al-haroker-booking/<token>/status')
def api_al_haroker_booking_status(token):
    """Public: check whether an al-haroker booking has been uploaded (client error fallback)."""
    bookings = _load_al_haroker_bookings()
    booking  = next((b for b in bookings if b['token'] == token), None)
    if not booking:
        return jsonify({'exists': False, 'uploaded': False})
    return jsonify({'exists': True, 'uploaded': bool(booking.get('uploaded'))})


@app.route('/api/al-haroker-booking/<token>', methods=['DELETE'])
def api_al_haroker_delete_booking(token):
    """Admin: remove an al-haroker booking. Also removes the show from schedule if already uploaded."""
    with _bookings_lock:
        bookings = _load_al_haroker_bookings()
        booking  = next((b for b in bookings if b['token'] == token), None)
        if not booking:
            return jsonify({'error': 'not found'}), 404
        show_id = booking.get('show_id')
        bookings = [b for b in bookings if b['token'] != token]
        _save_al_haroker_bookings(bookings)

    # If a file was already uploaded, also pull the show from schedule
    if show_id:
        with _schedule_lock:
            schedule = load_schedule()
            schedule = [s for s in schedule if s.get('id') != show_id]
            save_schedule(schedule)
        threading.Thread(target=_sync_wp_board, daemon=True).start()

    return jsonify({'ok': True})


@app.route('/api/al-haroker-booking/<token>/reschedule', methods=['POST'])
def api_al_haroker_reschedule_booking(token):
    """Admin: move a pending (not-yet-uploaded) booking to a different date."""
    data     = request.get_json(force=True) or {}
    new_date = data.get('date', '').strip()

    if not new_date:
        return jsonify({'error': 'date required'}), 400
    try:
        date_obj = datetime.strptime(new_date, '%Y-%m-%d').date()
    except ValueError:
        return jsonify({'error': 'invalid date format'}), 400

    if date_obj < datetime.now().date():
        return jsonify({'error': 'date_past'}), 400
    if date_obj.weekday() not in AL_HAROKER_AVAILABLE_WEEKDAYS:
        return jsonify({'error': 'available_sun_thu'}), 400

    with _bookings_lock:
        bookings = _load_al_haroker_bookings()
        booking  = next((b for b in bookings if b['token'] == token), None)
        if not booking:
            return jsonify({'error': 'not found'}), 404
        if booking.get('uploaded'):
            return jsonify({'error': 'already_uploaded'}), 409
        if any(b['date'] == new_date and b['token'] != token for b in bookings):
            return jsonify({'error': 'date_taken'}), 409

        old_date       = booking['date']
        booking['date'] = new_date
        _save_al_haroker_bookings(bookings)

    print(f"[AlHaRoker] Rescheduled {booking['broadcaster']} from {old_date} → {new_date}", flush=True)
    return jsonify({'ok': True, 'old_date': old_date, 'new_date': new_date})


@app.route('/api/al-haroker-subscribers')
def api_al_haroker_subscribers():
    """Admin: list all subscribers (for sending monthly invites)."""
    try:
        with open(AL_HAROKER_SUBSCRIBERS_FILE) as f:
            subs = json.load(f)
    except Exception:
        subs = []
    return jsonify(subs)


# ═══════════════════════════════════════════════════════════════════════════════
# Erev Albumim — routes
# ═══════════════════════════════════════════════════════════════════════════════

@app.route('/erev-albumim-schedule')
@app.route('/erev-albumim-schedule/<int:year>/<int:month>')
def erev_albumim_schedule_page(year=None, month=None):
    import calendar as _calendar_ea
    now = datetime.now()
    if year is None or month is None:
        if (now.year, now.month) < (EREV_ALBUMIM_SCHEDULE_START.year, EREV_ALBUMIM_SCHEDULE_START.month):
            year, month = EREV_ALBUMIM_SCHEDULE_START.year, EREV_ALBUMIM_SCHEDULE_START.month
        else:
            year, month = now.year, now.month

    if (year, month) < (EREV_ALBUMIM_SCHEDULE_START.year, EREV_ALBUMIM_SCHEDULE_START.month):
        year, month = EREV_ALBUMIM_SCHEDULE_START.year, EREV_ALBUMIM_SCHEDULE_START.month

    bookings = _load_erev_albumim_bookings()
    booked   = {b['date']: b['name'] for b in bookings}

    import calendar as _cal_ea2
    cal   = _cal_ea2.Calendar(firstweekday=6)   # week starts Sunday
    weeks = cal.monthdatescalendar(year, month)

    prev_year,  prev_month  = (year, month - 1) if month > 1 else (year - 1, 12)
    next_year,  next_month  = (year, month + 1) if month < 12 else (year + 1, 1)
    show_prev = (prev_year, prev_month) >= (EREV_ALBUMIM_SCHEDULE_START.year, EREV_ALBUMIM_SCHEDULE_START.month)

    return render_template(
        'erev_albumim_schedule.html',
        year=year, month=month,
        month_name=_HEB_MONTHS[month],
        weeks=weeks,
        booked=booked,
        today=now.date(),
        start_date_limit=EREV_ALBUMIM_SCHEDULE_START,
        prev_year=prev_year, prev_month=prev_month, show_prev=show_prev,
        next_year=next_year, next_month=next_month,
    )


@app.route('/api/erev-albumim/register', methods=['POST'])
def api_erev_albumim_register():
    data     = request.get_json(force=True) or {}
    date_str = data.get('date', '').strip()
    name     = data.get('name', '').strip()
    email    = data.get('email', '').strip()

    if not date_str or not name or not email:
        return jsonify({'error': 'date, name ו-email נדרשים'}), 400

    try:
        date_obj = datetime.strptime(date_str, '%Y-%m-%d').date()
    except ValueError:
        return jsonify({'error': 'תאריך לא תקין'}), 400

    if date_obj < EREV_ALBUMIM_SCHEDULE_START:
        return jsonify({'error': 'date_before_start'}), 400
    if date_obj < datetime.now().date():
        return jsonify({'error': 'date_past'}), 400
    if date_obj.weekday() != 4:   # Friday only
        return jsonify({'error': 'fridays_only'}), 400

    with _ea_bookings_lock:
        bookings = _load_erev_albumim_bookings()
        if any(b['date'] == date_str for b in bookings):
            return jsonify({'error': 'date_taken'}), 409

        # Once every 2 months per email
        email_lower = email.lower()
        for b in bookings:
            if b.get('email', '').lower() != email_lower:
                continue
            try:
                existing_dt = datetime.strptime(b['date'], '%Y-%m-%d').date()
            except Exception:
                continue
            diff_days = abs((date_obj - existing_dt).days)
            if diff_days < 60:   # 2 months ≈ 60 days
                return jsonify({'error': 'once_per_2_months'}), 409

        booking = {
            'date':           date_str,
            'name':           name,
            'email':          email,
            'registered_at':  datetime.now().isoformat(),
            'reminder_sent_at': None,
            'token':          __import__('secrets').token_urlsafe(16),
        }
        bookings.append(booking)
        _save_erev_albumim_bookings(bookings)

    # Refresh the WP weekly board so the newly-registered Friday shows immediately.
    # The board reads ערב של אלבומים slots directly from the bookings (see
    # _build_wp_schedule_slots) — no schedule entry is created here.
    threading.Thread(target=_sync_wp_board, daemon=True).start()
    threading.Thread(target=_send_erev_albumim_confirmation_email, args=(booking,), daemon=True).start()
    return jsonify({'ok': True})


@app.route('/api/erev-albumim/bookings')
def api_erev_albumim_bookings():
    """Admin: list all Erev Albumim bookings (with the album-choice link each)."""
    bookings = _load_erev_albumim_bookings()
    for b in bookings:
        if b.get('token'):
            b['choose_url'] = f"{ZEROCK_PUBLIC_URL}/erev-albumim/choose/{b['token']}"
    return jsonify(bookings)


@app.route('/erev-albumim/choose/<token>')
def erev_albumim_choose_page(token):
    """Public per-broadcaster page to choose the albums for their Erev Albumim night."""
    b = next((x for x in _load_erev_albumim_bookings() if x.get('token') == token), None)
    if not b:
        return "הזמנה לא נמצאה", 404
    try:
        date_disp = datetime.strptime(b['date'], '%Y-%m-%d').strftime('%d/%m/%Y')
    except Exception:
        date_disp = b.get('date', '')
    return render_template('erev_albumim_choose.html',
        token=token, name=b.get('name', ''), date_disp=date_disp,
        albums='\n'.join(b.get('albums') or []))


@app.route('/api/erev-albumim/choose/<token>', methods=['POST'])
def api_erev_albumim_choose(token):
    """Save the album list chosen by a broadcaster via their personal link."""
    payload = request.get_json(force=True) or {}
    raw     = payload.get('albums', [])
    if isinstance(raw, str):
        albums = [l.strip() for l in raw.splitlines() if l.strip()]
    elif isinstance(raw, list):
        albums = [str(a).strip() for a in raw if str(a).strip()]
    else:
        return jsonify({'error': 'albums must be a list or newline-separated string'}), 400
    with _ea_bookings_lock:
        bookings = _load_erev_albumim_bookings()
        b = next((x for x in bookings if x.get('token') == token), None)
        if not b:
            return jsonify({'error': 'booking not found'}), 404
        b['albums'] = albums
        b['wa_sent_at'] = None   # let the Friday WA loop (re)send with the new list
        _save_erev_albumim_bookings(bookings)
        _b_copy = dict(b)
    print(f"[ErevAlbumim] Albums chosen via link for {b.get('date')} ({b.get('name')}): {len(albums)}", flush=True)
    # Email the chosen list to the station inbox
    threading.Thread(target=_send_erev_albumim_albums_email, args=(_b_copy,), daemon=True).start()
    return jsonify({'ok': True, 'count': len(albums)})


@app.route('/api/erev-albumim/<date>/albums', methods=['POST'])
def api_erev_albumim_set_albums(date):
    """n8n / admin: store album list for a booking.
    Body JSON: {"albums": ["Artist – Album", ...]}
    Also accepts {"albums": "line1\\nline2\\n..."} (plain text split by newlines).
    """
    payload  = request.get_json(force=True) or {}
    raw      = payload.get('albums', [])

    if isinstance(raw, str):
        albums = [line.strip() for line in raw.splitlines() if line.strip()]
    elif isinstance(raw, list):
        albums = [str(a).strip() for a in raw if str(a).strip()]
    else:
        return jsonify({'error': 'albums must be a list or newline-separated string'}), 400

    with _ea_bookings_lock:
        bookings = _load_erev_albumim_bookings()
        booking  = next((b for b in bookings if b.get('date') == date), None)
        if booking is None:
            return jsonify({'error': 'booking not found'}), 404
        booking['albums'] = albums
        # Reset wa_sent_at so the WA loop will re-send if albums were updated
        booking['wa_sent_at'] = None
        _save_erev_albumim_bookings(bookings)
        _b_copy = dict(booking)

    print(f"[ErevAlbumim] Albums saved for {date}: {albums}", flush=True)
    # Email the chosen list to the station inbox
    threading.Thread(target=_send_erev_albumim_albums_email, args=(_b_copy,), daemon=True).start()

    # If today IS the show date and already past 09:00 on Friday → send immediately
    now = datetime.now()
    today_str = now.strftime('%Y-%m-%d')
    if date == today_str and now.weekday() == 4 and now.hour >= 9:
        def _send_now():
            with _ea_bookings_lock:
                bks = _load_erev_albumim_bookings()
                b   = next((x for x in bks if x.get('date') == date), None)
                if b and not b.get('wa_sent_at'):
                    if _send_erev_albumim_wa(b):
                        b['wa_sent_at'] = datetime.now().isoformat()
                        _save_erev_albumim_bookings(bks)
        threading.Thread(target=_send_now, daemon=True).start()

    return jsonify({'ok': True, 'albums': albums})


# ─── One-Time Upload Links (admin-issued, single-use) ─────────────────────────

_one_time_lock = threading.Lock()

def _load_one_time_links():
    try:
        with open(ONE_TIME_LINKS_FILE) as f:
            return json.load(f)
    except Exception:
        return []

def _save_one_time_links(data):
    with open(ONE_TIME_LINKS_FILE, 'w') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


@app.route('/api/one-time-link', methods=['POST'])
def api_one_time_link_create():
    """Admin: generate a one-time upload link for a show."""
    data = request.get_json(silent=True) or request.form
    show_key = (data.get('show_key') or '').strip()
    if not show_key:
        return jsonify({'error': 'show_key required'}), 400

    show_cfg = next((s for s in SHOW_SCHEDULE if s['key'] == show_key), None)
    if not show_cfg:
        return jsonify({'error': 'unknown show'}), 404

    import secrets as _secrets
    token = _secrets.token_urlsafe(24)

    entry = {
        'token':       token,
        'show_key':    show_key,
        'show_name':   show_cfg['name'],
        'broadcaster': show_cfg.get('broadcaster', ''),
        'created_at':  datetime.now().isoformat(),
    }
    with _one_time_lock:
        links = _load_one_time_links()
        links.append(entry)
        _save_one_time_links(links)

    url = f"{ZEROCK_PUBLIC_URL}/one-time-upload/{token}"
    print(f"[OneTimeLink] Generated for {show_cfg['name']} ({show_cfg.get('broadcaster','')}) → {token}", flush=True)
    return jsonify({'ok': True, 'token': token, 'url': url, 'entry': entry})


@app.route('/api/one-time-link', methods=['GET'])
def api_one_time_link_list():
    """Admin: list all active (unused) one-time links."""
    return jsonify(_load_one_time_links())


@app.route('/api/one-time-link/<token>/status')
def api_one_time_link_status(token):
    """Public: check whether a one-time token still exists (used by client error fallback)."""
    links = _load_one_time_links()
    return jsonify({'exists': any(l['token'] == token for l in links)})


@app.route('/api/one-time-link/<token>', methods=['DELETE'])
def api_one_time_link_delete(token):
    """Admin: revoke a one-time link."""
    with _one_time_lock:
        links = _load_one_time_links()
        new_links = [l for l in links if l['token'] != token]
        if len(new_links) == len(links):
            return jsonify({'error': 'not found'}), 404
        _save_one_time_links(new_links)
    return jsonify({'ok': True})


@app.route('/one-time-upload/<token>')
def one_time_upload_page(token):
    """Public: broadcaster's upload form."""
    links = _load_one_time_links()
    entry = next((l for l in links if l['token'] == token), None)
    if not entry:
        return render_template('one_time_upload.html', invalid=True, entry=None)
    return render_template('one_time_upload.html', invalid=False, entry=entry)


@app.route('/api/one-time-upload/<token>', methods=['POST'])
def api_one_time_upload(token):
    """Public: receive the file + chosen broadcast time, schedule it, then burn the token."""
    # Validate + claim token under lock
    with _one_time_lock:
        links = _load_one_time_links()
        entry = next((l for l in links if l['token'] == token), None)
        if not entry:
            return jsonify({'error': 'invalid_or_used_token'}), 404

    audio_file       = request.files.get('file')
    broadcast_time_s = (request.form.get('broadcast_time') or '').strip()
    episode_num      = (request.form.get('episode_num') or '').strip()
    description      = (request.form.get('description') or '').strip()

    if not audio_file or not audio_file.filename:
        return jsonify({'error': 'קובץ אודיו נדרש'}), 400
    if not broadcast_time_s:
        return jsonify({'error': 'יש לבחור זמן שידור'}), 400

    # Parse "YYYY-MM-DDTHH:MM" from <input type=datetime-local>
    try:
        broadcast_dt = datetime.fromisoformat(broadcast_time_s)
    except Exception:
        return jsonify({'error': 'זמן שידור לא תקין'}), 400

    if broadcast_dt < datetime.now() - timedelta(minutes=5):
        return jsonify({'error': 'זמן השידור חייב להיות בעתיד'}), 400

    show_cfg = next((s for s in SHOW_SCHEDULE if s['key'] == entry['show_key']), None)
    if not show_cfg:
        return jsonify({'error': 'show config missing'}), 500

    # Save file locally
    show_id   = str(int(time.time() * 1000))
    safe_name = "".join(c if c.isalnum() or c in ' _-.' else '_'
                        for c in os.path.basename(audio_file.filename))
    filename   = f"{int(time.time())}_{safe_name}"
    local_path = os.path.join(LOCAL_TEMP, filename)
    nas_path   = os.path.join(NAS_TEMP, filename)
    audio_file.save(local_path)

    # Build schedule entry — broadcaster-chosen time, NO rerun, mode queue_to_broadcast
    show = {
        'id':              show_id,
        'name':            show_cfg['name'],
        'show_key':        show_cfg['key'],
        'broadcaster':     entry.get('broadcaster') or show_cfg.get('broadcaster', ''),
        'mode':            'queue_to_broadcast',
        'episode_num':     episode_num,
        'description':     description,
        'scheduled_time':  broadcast_dt.isoformat(),
        'upload_time':     broadcast_dt.isoformat(),  # upload to Podbean/WP at broadcast time
        'rerun_time':      None,  # disregards regular schedule — no rerun
        'file_path':       local_path,
        'nas_path':        nas_path,
        'nas_ready':       False,
        'albums':          None,
        'files':           None,
        'original_name':   audio_file.filename,
        'triggered':       False,
        'rerun_scheduled': False,
        'upload_done':     False,
        'is_rerun':        False,
        'one_time_link':   True,
        'added_at':        datetime.now().isoformat(),
    }

    with _schedule_lock:
        schedule = load_schedule()
        schedule.append(show)
        save_schedule(schedule)

    # BURN THE TOKEN — single-use, removed after upload
    with _one_time_lock:
        links = _load_one_time_links()
        new_links = [l for l in links if l['token'] != token]
        _save_one_time_links(new_links)

    # Move to NAS + upload to Podbean/WP
    threading.Thread(target=_move_to_nas, args=(show_id, local_path, nas_path), daemon=True).start()
    with _schedule_lock:
        schedule = load_schedule()
        for s in schedule:
            if s['id'] == show_id:
                s['upload_in_progress'] = True
                break
        save_schedule(schedule)
    threading.Thread(target=_upload_and_mark_done, args=(show_id,), daemon=True).start()
    # Board sync only for the queue-only board shows (Al Haroker / Erev Albumim).
    if entry.get('show_key') in QUEUE_ONLY_BOARD_SHOWS:
        threading.Thread(target=_sync_wp_board, daemon=True).start()

    print(f"[OneTimeLink] Used by {entry.get('broadcaster','?')} for {show_cfg['name']} → broadcast {broadcast_dt.isoformat()}", flush=True)
    return jsonify({'ok': True, 'broadcast_time': broadcast_dt.isoformat()})


# ─── Matzad voting polls ──────────────────────────────────────────────────────

_polls_lock = threading.Lock()
_votes_lock = threading.Lock()
_poll_codes_lock = threading.Lock()

def _load_poll_codes():
    try:
        with open(POLL_CODES_FILE) as f:
            return json.load(f)
    except Exception:
        return []

def _save_poll_codes(data):
    with open(POLL_CODES_FILE, 'w') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def _send_poll_verification_email(to_email, code, poll_title):
    """Send a 6-digit email verification code to a poll voter."""
    if not SMTP_USER or not SMTP_PASS:
        print(f"[Poll] SMTP not configured — verification code for {to_email}: {code}", flush=True)
        return
    body_html = f"""<div dir="rtl" style="font-family:Arial,sans-serif;font-size:16px;color:#222;line-height:1.6">
<p>שלום,</p>
<p>קיבלנו בקשת אימות להצבעה ב-<strong>{poll_title}</strong>.</p>
<p>קוד האימות שלך:</p>
<p style="font-size:2.4em;font-weight:bold;letter-spacing:10px;color:#e63946;
          text-align:center;padding:22px 0;background:#f9f9f9;border-radius:8px;
          margin:18px 0">{code}</p>
<p style="color:#888;font-size:13px">הקוד תקף ל-10 דקות.<br>
אם לא ביקשת קוד זה, התעלם מהודעה זו.</p>
<hr style="border:none;border-top:1px solid #ddd;margin:24px 0">
<p><strong>צוות ZeRock Radio</strong> 🤘</p>
</div>"""
    body_text = f"קוד האימות שלך להצבעה ב-{poll_title}: {code}\n(תקף ל-10 דקות)\n\nZeRock Radio"
    msg = MIMEMultipart('alternative')
    msg['Subject'] = f"ZeRock Radio — קוד אימות {code}"
    msg['From']    = SMTP_FROM_ADDR
    msg['To']      = to_email
    msg.attach(MIMEText(body_text, 'plain', 'utf-8'))
    msg.attach(MIMEText(body_html, 'html', 'utf-8'))
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as s:
        s.ehlo(); s.starttls()
        s.login(SMTP_USER, SMTP_PASS)
        s.sendmail(SMTP_FROM_ADDR, [to_email], msg.as_bytes())
    print(f"[Poll] Verification code sent → {to_email}", flush=True)


def _send_vote_thankyou_email(vote_id, to_email, voter_name, poll_title):
    """Send a thank-you email after a vote is recorded.
    On synchronous SMTP rejection (bad address) flags the vote immediately.
    Returns True if sent OK, False on delivery failure."""
    if not SMTP_USER or not SMTP_PASS:
        # No SMTP — mark confirmed anyway
        _set_vote_status(vote_id, 'confirmed')
        return True

    body_html = f"""<div dir="rtl" style="font-family:Arial,sans-serif;font-size:16px;color:#222;line-height:1.6">
<p>שלום <strong>{voter_name}</strong>,</p>
<p>תודה על השתתפותך ב<strong>{poll_title}</strong>!</p>
<p>הקול שלך נרשם במערכת. 🤘</p>
<hr style="border:none;border-top:1px solid #ddd;margin:24px 0">
<p style="color:#888;font-size:13px">קיבלת הודעה זו כי השתתפת בהצבעה של ZeRock Radio.<br>
אין צורך להשיב לאימייל זה.</p>
<p><strong>צוות ZeRock Radio</strong><br>
<a href="https://zerockradio.com" style="color:#e63946">zerockradio.com</a></p>
</div>"""
    body_text = f"שלום {voter_name},\nתודה על ההצבעה ב{poll_title}!\nהקול שלך נרשם. 🤘\n\nZeRock Radio"

    msg = MIMEMultipart('alternative')
    msg['Subject'] = f"ZeRock Radio — תודה על ההצבעה!"
    msg['From']    = SMTP_FROM_ADDR
    msg['To']      = to_email
    msg['X-Vote-ID'] = vote_id          # used by async bounce checker
    msg.attach(MIMEText(body_text, 'plain', 'utf-8'))
    msg.attach(MIMEText(body_html, 'html', 'utf-8'))

    try:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as s:
            s.ehlo(); s.starttls()
            s.login(SMTP_USER, SMTP_PASS)
            refused = s.sendmail(SMTP_FROM_ADDR, [to_email], msg.as_bytes())
            # sendmail() returns dict of refused recipients (non-empty = failure)
            if refused:
                print(f"[Poll] Vote thankyou refused for {to_email}: {refused}", flush=True)
                _set_vote_status(vote_id, 'flagged', 'smtp_refused')
                return False
        _set_vote_status(vote_id, 'confirmed')
        print(f"[Poll] Vote thankyou sent → {to_email} (vote_id={vote_id})", flush=True)
        return True
    except smtplib.SMTPRecipientsRefused as e:
        print(f"[Poll] Vote thankyou SMTPRecipientsRefused for {to_email}: {e}", flush=True)
        _set_vote_status(vote_id, 'flagged', 'smtp_refused')
        return False
    except Exception as e:
        # Network/timeout errors — don't flag, keep as pending
        print(f"[Poll] Vote thankyou send error for {to_email}: {e}", flush=True)
        return False


def _domain_has_mx(email):
    """Return True if the email's domain has at least one MX record. Uses dig via subprocess."""
    try:
        domain = email.split('@')[-1].strip().lower()
        result = subprocess.run(
            ['dig', '+short', '+time=3', '+tries=1', 'MX', domain],
            capture_output=True, text=True, timeout=5
        )
        return bool(result.stdout.strip())
    except Exception:
        return True   # If dig fails, allow the vote (fail open)


def _set_vote_status(vote_id, status, reason=None):
    """Update a vote's status field in poll_votes.json."""
    with _votes_lock:
        votes = _load_poll_votes()
        for v in votes:
            if v.get('id') == vote_id:
                v['status'] = status
                if reason:
                    v['flagged_reason'] = reason
                break
        _save_poll_votes(votes)
    print(f"[Poll] Vote {vote_id} status → {status}" + (f" ({reason})" if reason else ""), flush=True)


def _bounce_checker():
    """Background thread: poll Gmail inbox + spam every 5 min for bounce emails.
    When a mailer-daemon bounce is found, flags the matching vote."""
    import imaplib, email as _email_lib, re as _re2

    BOUNCE_SUBJECTS = ('delivery status notification', 'mail delivery failure',
                       'undeliverable', 'failure notice', 'returned mail',
                       'delivery failure', 'mailer-daemon', 'mail system error')

    def _extract_failed_addr(raw_body):
        """Try to pull the failed recipient email out of a DSN body."""
        # DSN standard header
        m = _re2.search(r'Final-Recipient:\s*rfc822;\s*([\w.+\-]+@[\w.\-]+)', raw_body, _re2.I)
        if m:
            return m.group(1).strip().lower()
        # Gmail plain-text format
        m = _re2.search(r'tried to reach[^\n]*\n\s+([\w.+\-]+@[\w.\-]+)', raw_body, _re2.I)
        if m:
            return m.group(1).strip().lower()
        # Generic: first email-shaped string after "failed" / "failure"
        m = _re2.search(r'fail[^\n]*\n\s*([\w.+\-]+@[\w.\-]+)', raw_body, _re2.I)
        if m:
            return m.group(1).strip().lower()
        return None

    def _extract_vote_id(raw_body):
        """Pull X-Vote-ID from embedded original message headers."""
        m = _re2.search(r'X-Vote-ID:\s*(\S+)', raw_body, _re2.I)
        return m.group(1).strip() if m else None

    def _check_folder(imap, folder):
        try:
            imap.select(folder, readonly=False)
        except Exception:
            return
        # Only look at unseen messages from the last 2 days
        _, data = imap.search(None, 'UNSEEN')
        if not data or not data[0]:
            return
        msg_ids = data[0].split()
        for mid in msg_ids[-50:]:   # max 50 per run
            try:
                # BODY.PEEK[] reads the message WITHOUT setting \Seen — so non-bounce
                # emails (e.g. new-release song submissions) are left UNREAD. Only
                # actual bounces get marked \Seen below (so they aren't re-processed).
                _, raw = imap.fetch(mid, '(BODY.PEEK[])')
                raw_bytes = raw[0][1]
                parsed = _email_lib.message_from_bytes(raw_bytes)
                subj = (parsed.get('Subject') or '').lower()
                sender = (parsed.get('From') or '').lower()
                # Must look like a mailer-daemon bounce
                if not any(kw in subj for kw in BOUNCE_SUBJECTS) and 'mailer-daemon' not in sender:
                    continue
                # Extract plain-text body
                body = ''
                for part in parsed.walk():
                    if part.get_content_type() in ('text/plain', 'message/delivery-status'):
                        try:
                            body += part.get_payload(decode=True).decode('utf-8', errors='replace')
                        except Exception:
                            pass
                failed_addr = _extract_failed_addr(body)
                vote_id     = _extract_vote_id(body)
                if not failed_addr and not vote_id:
                    continue
                # Mark message as seen so we don't re-process
                imap.store(mid, '+FLAGS', '\\Seen')
                # Find and flag matching vote
                with _votes_lock:
                    votes = _load_poll_votes()
                    changed = False
                    for v in votes:
                        if v.get('status') in ('flagged', 'rejected', 'approved'):
                            continue
                        match = (vote_id and v.get('id') == vote_id) or \
                                (failed_addr and v.get('email', '').lower() == failed_addr)
                        if match:
                            v['status']         = 'flagged'
                            v['flagged_reason'] = 'bounce'
                            changed = True
                            print(f"[BounceCheck] Flagged vote {v.get('id')} ({v.get('email')}) — bounce", flush=True)
                    if changed:
                        _save_poll_votes(votes)
            except Exception as e:
                print(f"[BounceCheck] Error processing message {mid}: {e}", flush=True)

    while True:
        time.sleep(300)   # every 5 minutes
        if not SMTP_USER or not SMTP_PASS:
            continue
        try:
            import imaplib
            imap = imaplib.IMAP4_SSL('imap.gmail.com', 993, timeout=60)
            imap.login(SMTP_USER, SMTP_PASS)
            for folder in ('INBOX', '[Gmail]/Spam', '[Gmail]/All Mail',
                           '[Google Mail]/Spam'):
                try:
                    _check_folder(imap, folder)
                except Exception:
                    pass
            imap.logout()
        except Exception as e:
            print(f"[BounceCheck] IMAP error: {e}", flush=True)


threading.Thread(target=_bounce_checker, daemon=True).start()

def _load_polls():
    try:
        with open(POLLS_FILE) as f:
            return json.load(f)
    except Exception:
        return []

def _save_polls(data):
    with open(POLLS_FILE, 'w') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def _load_palash_candidates():
    try:
        with open(PALASH_CANDIDATES_FILE) as f:
            return json.load(f)
    except Exception:
        return []

def _save_palash_candidates(data):
    with open(PALASH_CANDIDATES_FILE, 'w') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def _split_artist_song(label):
    """Split a 'Artist - Song' label into (artist, song) for form pre-fill.
    Falls back to (empty, whole label) if no separator is found — the
    candidate can correct either field themselves."""
    label = (label or '').strip()
    for sep in (' - ', ' – ', '-', '–'):
        if sep in label:
            artist, song = label.split(sep, 1)
            if artist.strip() and song.strip():
                return artist.strip(), song.strip()
    return '', label

# ── Palash socials → Google Drive sync (added 2026-08-30) ────────────────────
# Every palash-form save (admin inline-edit or the candidate's own form — both
# funnel through api_palash_form_submit) writes/updates a per-candidate .txt
# file in this Drive folder with their Instagram/Facebook/TikTok links.
# Auth: OAuth user credentials, NOT a service account — service accounts have
# no storage quota and cannot create files in a normal (non-Shared-Drive) folder.
PALASH_LINKS_DRIVE_FOLDER_ID = '1aVo06bW-Vqs9NiXMJf3kezpg68a7mIKx'
DRIVE_OAUTH_TOKEN_PATH       = '/home/roy/palash_oauth_token.json'
DRIVE_WRITE_HELPER           = f"{RADIO_DIR}/drive_write_helper.py"
DRIVE_WRITE_PYTHON           = '/home/roy/drive_sync_venv/bin/python3'

# Communique (PDF/DOC) copies go to two folders — the dedicated communiques
# folder plus the same links folder used for the socials .txt above.
PALASH_COMMUNIQUE_DRIVE_FOLDER_IDS = [
    '1ivWEW0mt4lp5wyWIBSjxr7DTUbRGDtTU',
    PALASH_LINKS_DRIVE_FOLDER_ID,
]

# Photos additionally go to a third, lifecycle-managed folder: the image stays
# there only while the candidate's song is still "running" in the Mitsad
# (either as a current Palash candidate or promoted into the top 20) — removed
# via _cleanup_dropped_palash_chart_images once a chart confirms it didn't make
# the cut (see api_matzad_chart_create_from_poll).
PALASH_CHART_IMAGE_FOLDER_ID = '1gvpT-hMjXQvOQsB0JhJJukxJTwwNO0Cn'
PALASH_IMAGE_DRIVE_FOLDER_IDS = PALASH_COMMUNIQUE_DRIVE_FOLDER_IDS + [PALASH_CHART_IMAGE_FOLDER_ID]

def _delete_drive_file(file_id):
    """Delete one file from Drive by id. Returns True on success."""
    try:
        payload = {'credentials_path': DRIVE_OAUTH_TOKEN_PATH, 'drive_file_id': file_id, 'action': 'delete'}
        result = subprocess.run(
            [DRIVE_WRITE_PYTHON, DRIVE_WRITE_HELPER],
            input=json.dumps(payload, ensure_ascii=False),
            capture_output=True, text=True, timeout=30,
        )
        out = json.loads(result.stdout.strip().splitlines()[-1]) if result.stdout.strip() else {}
        if out.get('ok'):
            return True
        print(f"[PalashDrive] Delete failed for {file_id}: {out.get('error') or result.stderr[-300:]}", flush=True)
        return False
    except Exception as e:
        print(f"[PalashDrive] Delete error for {file_id}: {e}", flush=True)
        return False

def _cleanup_dropped_palash_chart_images(poll_id, chart):
    """After a chart is finalized, remove the chart-lifecycle Drive image for
    any Palash candidate whose song did NOT make the new top-20 (dropped out
    of the Mitsad entirely, rather than being promoted)."""
    try:
        polls = _load_polls()
        poll = next((p for p in polls if p['id'] == poll_id), None)
        if not poll:
            return
        promoted_ids = {e['song_id'] for e in chart['ranking']}
        dropped_slots = {
            s.get('slot') - 1 for s in poll.get('songs', [])
            if s.get('group') == 'palash' and s.get('id') not in promoted_ids and s.get('slot')
        }
        if not dropped_slots:
            return
        candidates = _load_palash_candidates()
        changed = False
        for cand in candidates:
            if cand.get('poll_id') == poll_id and cand.get('slot_index') in dropped_slots:
                ids = dict(cand.get('image_drive_ids') or {})
                chart_file_id = ids.get(PALASH_CHART_IMAGE_FOLDER_ID)
                if chart_file_id and _delete_drive_file(chart_file_id):
                    ids.pop(PALASH_CHART_IMAGE_FOLDER_ID, None)
                    cand['image_drive_ids'] = ids
                    changed = True
                    print(f"[PalashDrive] Removed chart image for dropped candidate "
                          f"'{cand.get('label')}' (slot {cand.get('slot_index')})", flush=True)
        if changed:
            _save_palash_candidates(candidates)
    except Exception as e:
        print(f"[PalashDrive] Chart-image cleanup error: {e}", flush=True)

def _ensure_pdf(local_path):
    """Return a path to a PDF version of local_path, converting via LibreOffice
    headless if it isn't already one. Returns (pdf_path, is_temp) — caller must
    remove the temp file if is_temp is True. Returns (None, False) on failure."""
    if local_path.lower().endswith('.pdf'):
        return local_path, False
    tmp_dir = tempfile.mkdtemp(prefix='palash_pdf_')
    try:
        result = subprocess.run(
            ['soffice', '--headless', '--convert-to', 'pdf', '--outdir', tmp_dir, local_path],
            capture_output=True, timeout=60,
        )
        base = os.path.splitext(os.path.basename(local_path))[0]
        out_path = os.path.join(tmp_dir, f'{base}.pdf')
        if result.returncode == 0 and os.path.exists(out_path):
            return out_path, True
        print(f"[PalashDrive] PDF conversion failed for {local_path}: "
              f"{result.stderr.decode(errors='replace')[:300]}", flush=True)
        return None, False
    except Exception as e:
        print(f"[PalashDrive] PDF conversion error for {local_path}: {e}", flush=True)
        return None, False

def _sync_palash_communique_drive(token):
    """Copy the candidate's communique (converted to PDF if needed) to both
    Palash communique Drive folders, named '{song} - {artist} comm.pdf'.
    Fire-and-forget — failures are logged, never surfaced to the saving user."""
    try:
        candidates = _load_palash_candidates()
        cand = next((c for c in candidates if c['token'] == token), None)
        if not cand or not cand.get('communique_path'):
            return
        local_path = os.path.join(RADIO_DIR, 'static', cand['communique_path'])
        if not os.path.exists(local_path):
            print(f"[PalashDrive] Communique file missing: {local_path}", flush=True)
            return

        pdf_path, is_temp = _ensure_pdf(local_path)
        if not pdf_path:
            return
        try:
            artist = (cand.get('artist_name') or '').strip() or 'לא ידוע'
            song   = (cand.get('song_name')   or '').strip() or 'לא ידוע'
            filename = f"{song} - {artist} comm.pdf"
            drive_ids = dict(cand.get('communique_drive_ids') or {})
            changed = False

            for folder_id in PALASH_COMMUNIQUE_DRIVE_FOLDER_IDS:
                payload = {
                    'folder_id':        folder_id,
                    'credentials_path': DRIVE_OAUTH_TOKEN_PATH,
                    'filename':         filename,
                    'file_path':        pdf_path,
                    'drive_file_id':    drive_ids.get(folder_id),
                }
                result = subprocess.run(
                    [DRIVE_WRITE_PYTHON, DRIVE_WRITE_HELPER],
                    input=json.dumps(payload, ensure_ascii=False),
                    capture_output=True, text=True, timeout=60,
                )
                out = json.loads(result.stdout.strip().splitlines()[-1]) if result.stdout.strip() else {}
                if out.get('ok'):
                    new_file_id = out.get('file_id')
                    if new_file_id and new_file_id != drive_ids.get(folder_id):
                        drive_ids[folder_id] = new_file_id
                        changed = True
                    print(f"[PalashDrive] Synced communique '{filename}' -> folder {folder_id} "
                          f"(file_id={out.get('file_id')})", flush=True)
                else:
                    print(f"[PalashDrive] Communique write failed for '{filename}' -> folder {folder_id}: "
                          f"{out.get('error') or result.stderr[-300:]}", flush=True)

            if changed:
                candidates2 = _load_palash_candidates()
                for c in candidates2:
                    if c['token'] == token:
                        c['communique_drive_ids'] = drive_ids
                _save_palash_candidates(candidates2)
        finally:
            if is_temp:
                try:
                    os.remove(pdf_path)
                    os.rmdir(os.path.dirname(pdf_path))
                except Exception:
                    pass
    except Exception as e:
        print(f"[PalashDrive] Communique sync error: {e}", flush=True)

def _sync_palash_image_drive(token):
    """Copy the candidate's photo (as-is, no conversion) to all three Palash
    Drive folders, named '{song} - {artist}{ext}'. Fire-and-forget — failures
    are logged, never surfaced to the saving user. The third folder's copy is
    lifecycle-managed — see _cleanup_dropped_palash_chart_images."""
    try:
        candidates = _load_palash_candidates()
        cand = next((c for c in candidates if c['token'] == token), None)
        if not cand or not cand.get('image_path'):
            return
        local_path = os.path.join(RADIO_DIR, 'static', cand['image_path'])
        if not os.path.exists(local_path):
            print(f"[PalashDrive] Image file missing: {local_path}", flush=True)
            return

        artist = (cand.get('artist_name') or '').strip() or 'לא ידוע'
        song   = (cand.get('song_name')   or '').strip() or 'לא ידוע'
        ext = os.path.splitext(local_path)[1]
        filename = f"{song} - {artist}{ext}"
        drive_ids = dict(cand.get('image_drive_ids') or {})
        changed = False

        for folder_id in PALASH_IMAGE_DRIVE_FOLDER_IDS:
            payload = {
                'folder_id':        folder_id,
                'credentials_path': DRIVE_OAUTH_TOKEN_PATH,
                'filename':         filename,
                'file_path':        local_path,
                'drive_file_id':    drive_ids.get(folder_id),
            }
            result = subprocess.run(
                [DRIVE_WRITE_PYTHON, DRIVE_WRITE_HELPER],
                input=json.dumps(payload, ensure_ascii=False),
                capture_output=True, text=True, timeout=60,
            )
            out = json.loads(result.stdout.strip().splitlines()[-1]) if result.stdout.strip() else {}
            if out.get('ok'):
                new_file_id = out.get('file_id')
                if new_file_id and new_file_id != drive_ids.get(folder_id):
                    drive_ids[folder_id] = new_file_id
                    changed = True
                print(f"[PalashDrive] Synced image '{filename}' -> folder {folder_id} "
                      f"(file_id={out.get('file_id')})", flush=True)
            else:
                print(f"[PalashDrive] Image write failed for '{filename}' -> folder {folder_id}: "
                      f"{out.get('error') or result.stderr[-300:]}", flush=True)

        if changed:
            candidates2 = _load_palash_candidates()
            for c in candidates2:
                if c['token'] == token:
                    c['image_drive_ids'] = drive_ids
            _save_palash_candidates(candidates2)
    except Exception as e:
        print(f"[PalashDrive] Image sync error: {e}", flush=True)

PALASH_SONG_DRIVE_FOLDER_ID = '1ivWEW0mt4lp5wyWIBSjxr7DTUbRGDtTU'

def _sync_next_palash_mp3_drive(poll_id, slot_index):
    """Copy one 'הפינה לשיפוטכם' slot's uploaded MP3 to the Palash songs Drive
    folder, named '{song} - {artist}.mp3'. Fire-and-forget."""
    try:
        polls = _load_polls()
        poll = next((p for p in polls if p['id'] == poll_id), None)
        if not poll:
            return
        mp3_paths = poll.get('next_palash_mp3') or []
        if slot_index >= len(mp3_paths) or not mp3_paths[slot_index]:
            return
        local_path = os.path.join(RADIO_DIR, 'static', mp3_paths[slot_index])
        if not os.path.exists(local_path):
            print(f"[PalashDrive] Next-palash mp3 missing: {local_path}", flush=True)
            return

        songs = poll.get('next_palash') or []
        label = songs[slot_index] if slot_index < len(songs) else ''
        artist, song = _split_artist_song(label)
        artist = artist or 'לא ידוע'
        song   = song   or 'לא ידוע'
        filename = f"{song} - {artist}.mp3"

        drive_ids = dict(poll.get('next_palash_mp3_drive_ids') or {})
        key = str(slot_index)
        payload = {
            'folder_id':        PALASH_SONG_DRIVE_FOLDER_ID,
            'credentials_path': DRIVE_OAUTH_TOKEN_PATH,
            'filename':         filename,
            'file_path':        local_path,
            'drive_file_id':    drive_ids.get(key),
        }
        result = subprocess.run(
            [DRIVE_WRITE_PYTHON, DRIVE_WRITE_HELPER],
            input=json.dumps(payload, ensure_ascii=False),
            capture_output=True, text=True, timeout=60,
        )
        out = json.loads(result.stdout.strip().splitlines()[-1]) if result.stdout.strip() else {}
        if out.get('ok'):
            new_file_id = out.get('file_id')
            if new_file_id and new_file_id != drive_ids.get(key):
                polls2 = _load_polls()
                for p in polls2:
                    if p['id'] == poll_id:
                        ids = dict(p.get('next_palash_mp3_drive_ids') or {})
                        ids[key] = new_file_id
                        p['next_palash_mp3_drive_ids'] = ids
                _save_polls(polls2)
            print(f"[PalashDrive] Synced next-palash mp3 '{filename}' (file_id={out.get('file_id')})", flush=True)
        else:
            print(f"[PalashDrive] Next-palash mp3 write failed for '{filename}': "
                  f"{out.get('error') or result.stderr[-300:]}", flush=True)
    except Exception as e:
        print(f"[PalashDrive] Next-palash mp3 sync error: {e}", flush=True)

def _sync_palash_drive_file(token):
    """Write/update the candidate's '{artist} - {song}.txt' file in the Palash
    links Drive folder with their current social links. Fire-and-forget —
    failures are logged, never surfaced to the saving user/candidate."""
    try:
        candidates = _load_palash_candidates()
        cand = next((c for c in candidates if c['token'] == token), None)
        if not cand:
            return
        artist = (cand.get('artist_name') or '').strip() or 'לא ידוע'
        song   = (cand.get('song_name')   or '').strip() or 'לא ידוע'
        filename = f"{artist} - {song}.txt"
        lines = [
            f"אינסטגרם: {cand.get('instagram') or ''}",
            f"פייסבוק: {cand.get('facebook') or ''}",
            f"טיקטוק: {cand.get('tiktok') or ''}",
        ]
        content = '\n'.join(lines) + '\n'

        payload = {
            'folder_id':        PALASH_LINKS_DRIVE_FOLDER_ID,
            'credentials_path': DRIVE_OAUTH_TOKEN_PATH,
            'filename':         filename,
            'content':          content,
            'drive_file_id':    cand.get('drive_file_id'),
        }
        result = subprocess.run(
            [DRIVE_WRITE_PYTHON, DRIVE_WRITE_HELPER],
            input=json.dumps(payload, ensure_ascii=False),
            capture_output=True, text=True, timeout=30,
        )
        out = json.loads(result.stdout.strip().splitlines()[-1]) if result.stdout.strip() else {}
        if out.get('ok'):
            new_file_id = out.get('file_id')
            if new_file_id and new_file_id != cand.get('drive_file_id'):
                candidates2 = _load_palash_candidates()
                for c in candidates2:
                    if c['token'] == token:
                        c['drive_file_id'] = new_file_id
                _save_palash_candidates(candidates2)
            print(f"[PalashDrive] Synced '{filename}' (file_id={out.get('file_id')})", flush=True)
        else:
            print(f"[PalashDrive] Write failed for '{filename}': "
                  f"{out.get('error') or result.stderr[-300:]}", flush=True)
    except Exception as e:
        print(f"[PalashDrive] Sync error: {e}", flush=True)

def _send_palash_form_email(email, token, song_label=''):
    """Send the 'fill in your details' email with the candidate's personal form link."""
    try:
        form_url = f"{ZEROCK_PUBLIC_URL}/palash-form/{token}"
        song_part = f" {song_label}" if song_label else ''
        body_text = (
            "שלום.\n\n"
            f"אנחנו שוקלים להעמיד את השיר שלכם{song_part} להצבעת הקהל במצעד. לצורך כך, אנחנו "
            "מבקשים שתיכנסו לטופס המצורף פה למטה להשלים כמה פרטים קטנים:\n\n"
            f"{form_url}\n\n"
            "תודה,\n"
            "צוות מצעד הרוק של ישראל\n"
            "רדיו זה רוק"
        )
        body_html = (
            '<div dir="rtl" style="font-family:Arial,sans-serif;font-size:16px;'
            'color:#222;line-height:1.8">'
            '<p>שלום.</p>'
            f'<p>אנחנו שוקלים להעמיד את השיר שלכם{song_part} להצבעת הקהל במצעד. לצורך כך, אנחנו '
            'מבקשים שתיכנסו לטופס המצורף פה למטה להשלים כמה פרטים קטנים:</p>'
            f'<p><a href="{form_url}">{form_url}</a></p>'
            '<p>תודה,<br>צוות מצעד הרוק של ישראל<br>רדיו זה רוק</p>'
            '</div>'
        )
        msg = MIMEMultipart('alternative')
        msg['Subject'] = 'טופס לפינה לשיפוטכם — מצעד הרוק של ישראל'
        msg['From']    = SMTP_FROM_ADDR
        msg['To']      = email
        msg.attach(MIMEText(body_text, 'plain', 'utf-8'))
        msg.attach(MIMEText(body_html, 'html',  'utf-8'))
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as s:
            s.ehlo(); s.starttls()
            s.login(SMTP_USER, SMTP_PASS)
            s.sendmail(SMTP_FROM_ADDR, [email], msg.as_bytes())
        print(f"[PalashForm] Sent form email to {email} (token={token})", flush=True)
    except Exception as e:
        print(f"[PalashForm] Failed to send form email to {email}: {e}", flush=True)

def _load_poll_votes():
    try:
        with open(POLL_VOTES_FILE) as f:
            return json.load(f)
    except Exception:
        return []

def _save_poll_votes(data):
    with open(POLL_VOTES_FILE, 'w') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _get_tiebreak_order(poll):
    """Return a stable {song_id: float} dict for tiebreaking within a poll.

    Values are generated once per poll and persisted in polls.json under
    poll['tiebreak_order'].  Any song not yet in the stored dict gets a
    freshly generated random float; the result is written to disk inside
    _polls_lock so concurrent requests stay consistent.

    Ties are therefore broken the same way on every request — the order
    only changes if new songs are added to the poll (new IDs get new floats).
    """
    import random as _tb
    stored  = poll.get('tiebreak_order') or {}
    missing = [s['id'] for s in poll.get('songs', []) if s['id'] not in stored]
    if not missing:
        return stored

    # Need to generate and persist new entries — use _polls_lock to avoid races
    with _polls_lock:
        all_polls = _load_polls()
        p = next((x for x in all_polls if x['id'] == poll['id']), None)
        if p is None:
            # Poll not on disk (race / brand-new) — generate without saving
            result = dict(stored)
            for sid in missing:
                result[sid] = _tb.random()
            return result
        stored2 = p.get('tiebreak_order') or {}
        changed = False
        for s in p.get('songs', []):
            if s['id'] not in stored2:
                stored2[s['id']] = _tb.random()
                changed = True
        if changed:
            p['tiebreak_order'] = stored2
            _save_polls(all_polls)
        # Keep the caller's in-memory poll dict in sync (important when the
        # caller will later call _save_polls on its own polls list copy)
        poll['tiebreak_order'] = stored2
        return stored2


# ── Spotify Client Credentials token cache ────────────────────────────────────
_spotify_token_cache = {'token': None, 'expires_at': 0}
_spotify_lock        = threading.Lock()

def _spotify_get_token():
    """Fetch (or return cached) Spotify Client Credentials token."""
    if not SPOTIFY_CLIENT_ID or not SPOTIFY_CLIENT_SECRET:
        return None
    now = time.time()
    with _spotify_lock:
        if _spotify_token_cache['token'] and _spotify_token_cache['expires_at'] > now + 30:
            return _spotify_token_cache['token']
        try:
            import base64, urllib.request, urllib.parse, urllib.error
            creds = base64.b64encode(f"{SPOTIFY_CLIENT_ID}:{SPOTIFY_CLIENT_SECRET}".encode()).decode()
            data  = urllib.parse.urlencode({'grant_type': 'client_credentials'}).encode()
            req   = urllib.request.Request(
                'https://accounts.spotify.com/api/token',
                data=data,
                headers={
                    'Authorization': f'Basic {creds}',
                    'Content-Type':  'application/x-www-form-urlencoded',
                },
            )
            with urllib.request.urlopen(req, timeout=10) as r:
                payload = json.loads(r.read())
            tok = payload.get('access_token')
            ttl = int(payload.get('expires_in', 3600))
            _spotify_token_cache['token']      = tok
            _spotify_token_cache['expires_at'] = now + ttl
            return tok
        except Exception as e:
            print(f"[Spotify] token error: {e}", flush=True)
            return None


def _spotify_search_track(query):
    """Search Spotify for a track. Returns the open.spotify.com URL of the top match, or None."""
    tok = _spotify_get_token()
    if not tok or not query:
        return None
    try:
        import urllib.request, urllib.parse, urllib.error
        params = urllib.parse.urlencode({'q': query, 'type': 'track', 'limit': 1, 'market': 'IL'})
        req = urllib.request.Request(
            f'https://api.spotify.com/v1/search?{params}',
            headers={'Authorization': f'Bearer {tok}'},
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            payload = json.loads(r.read())
        items = (payload.get('tracks') or {}).get('items') or []
        if not items:
            return None
        return items[0].get('external_urls', {}).get('spotify')
    except Exception as e:
        print(f"[Spotify] search error for '{query}': {e}", flush=True)
        return None


# ── Spotify OAuth (user token) ────────────────────────────────────────────────
_spotify_user_token_cache = {'token': None, 'expires_at': 0}

def _spotify_get_user_token():
    """Get a user-scoped Spotify access token using the stored refresh token.
    Returns None if SPOTIFY_REFRESH_TOKEN is not configured."""
    if not SPOTIFY_CLIENT_ID or not SPOTIFY_CLIENT_SECRET or not SPOTIFY_REFRESH_TOKEN:
        return None
    import base64, urllib.request, urllib.parse
    now = time.time()
    cached = _spotify_user_token_cache
    if cached['token'] and cached['expires_at'] > now + 30:
        return cached['token']
    try:
        creds = base64.b64encode(f"{SPOTIFY_CLIENT_ID}:{SPOTIFY_CLIENT_SECRET}".encode()).decode()
        data  = urllib.parse.urlencode({
            'grant_type':    'refresh_token',
            'refresh_token': SPOTIFY_REFRESH_TOKEN,
        }).encode()
        req = urllib.request.Request(
            'https://accounts.spotify.com/api/token',
            data=data,
            headers={
                'Authorization': f'Basic {creds}',
                'Content-Type':  'application/x-www-form-urlencoded',
            },
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            payload = json.loads(r.read())
        tok = payload.get('access_token')
        ttl = int(payload.get('expires_in', 3600))
        cached['token']      = tok
        cached['expires_at'] = now + ttl
        return tok
    except Exception as e:
        print(f"[Spotify] user-token refresh error: {e}", flush=True)
        return None


_SPOTIFY_OAUTH_STATE = secrets.token_hex(16)   # CSRF state for OAuth flow

@app.route('/admin/spotify-auth')
def admin_spotify_auth():
    """Step 1: redirect to Spotify authorization page."""
    import urllib.parse as _up
    params = _up.urlencode({
        'client_id':     SPOTIFY_CLIENT_ID,
        'response_type': 'code',
        'redirect_uri':  f'{ZEROCK_PUBLIC_URL}/admin/spotify-callback',
        'scope':         'playlist-modify-public playlist-modify-private',
        'state':         _SPOTIFY_OAUTH_STATE,
    })
    return redirect(f'https://accounts.spotify.com/authorize?{params}')

@app.route('/admin/spotify-callback')
def admin_spotify_callback():
    """Step 2: receive code from Spotify, exchange for refresh token, display it."""
    import urllib.request, urllib.parse, base64 as _b64
    error = request.args.get('error')
    if error:
        return f'<p style="color:red">Spotify auth error: {error}</p>', 400
    state = request.args.get('state', '')
    if state != _SPOTIFY_OAUTH_STATE:
        return '<p style="color:red">Invalid state — possible CSRF</p>', 400
    code = request.args.get('code', '')
    if not code:
        return '<p style="color:red">No code received</p>', 400
    try:
        creds = _b64.b64encode(f'{SPOTIFY_CLIENT_ID}:{SPOTIFY_CLIENT_SECRET}'.encode()).decode()
        data  = urllib.parse.urlencode({
            'grant_type':   'authorization_code',
            'code':         code,
            'redirect_uri': f'{ZEROCK_PUBLIC_URL}/admin/spotify-callback',
        }).encode()
        req = urllib.request.Request(
            'https://accounts.spotify.com/api/token',
            data=data,
            headers={'Authorization': f'Basic {creds}',
                     'Content-Type': 'application/x-www-form-urlencoded'},
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            payload = json.loads(r.read())
        refresh_token = payload.get('refresh_token', '')
        access_token  = payload.get('access_token', '')
        # Immediately cache the access token so playlist update works right away
        _spotify_user_token_cache['token']      = access_token
        _spotify_user_token_cache['expires_at'] = time.time() + int(payload.get('expires_in', 3600))
        return f'''<!doctype html><html><body style="font-family:monospace;background:#111;color:#eee;padding:30px">
<h2 style="color:#1db954">✅ Spotify authorized!</h2>
<p>Add this to <code>/etc/systemd/system/zerock-radio-web.service</code>:</p>
<pre style="background:#1a1a1a;padding:16px;border-radius:8px;border:1px solid #333;
            font-size:1.1em;color:#c084fc;word-break:break-all">Environment=SPOTIFY_REFRESH_TOKEN={refresh_token}</pre>
<p style="color:#aaa">Then run:<br>
<code>sudo systemctl daemon-reload &amp;&amp; sudo systemctl restart zerock-radio-web</code></p>
<p style="color:#4caf50">The access token is already cached in memory — playlist updates will work until the server restarts.</p>
</body></html>'''
    except Exception as e:
        return f'<p style="color:red">Token exchange error: {e}</p>', 500


def _spotify_replace_playlist(playlist_id, uris):
    """Replace all tracks in a Spotify playlist with the given track URIs.
    Uses PUT /playlists/{id}/items (replaces entire playlist).
    NOTE: /tracks was deprecated Feb 2026 — must use /items.
    uris: list of 'spotify:track:...' strings."""
    import urllib.request, urllib.parse
    tok = _spotify_get_user_token()
    if not tok:
        print(f"[Spotify] No user token — cannot update playlist {playlist_id}", flush=True)
        return False
    try:
        # Spotify PUT replaces up to 100 items per call
        body = json.dumps({'uris': uris[:100]}).encode()
        req  = urllib.request.Request(
            f'https://api.spotify.com/v1/playlists/{playlist_id}/items',
            data=body,
            method='PUT',
            headers={
                'Authorization': f'Bearer {tok}',
                'Content-Type':  'application/json',
            },
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            status = r.status
        print(f"[Spotify] Playlist {playlist_id} updated → {len(uris)} tracks (HTTP {status})", flush=True)
        return True
    except Exception as e:
        print(f"[Spotify] replace_playlist error for {playlist_id}: {e}", flush=True)
        return False


def _spotify_track_uri_from_url(url):
    """Convert a spotify.com track URL to a spotify:track: URI."""
    if not url:
        return None
    import re as _re
    m = _re.search(r'track/([A-Za-z0-9]+)', url)
    return f'spotify:track:{m.group(1)}' if m else None


def _spotify_update_playlist_description(playlist_id, description):
    """Update the description of a Spotify playlist."""
    import urllib.request
    tok = _spotify_get_user_token()
    if not tok:
        print(f"[Spotify] No user token — cannot update description for {playlist_id}", flush=True)
        return False
    try:
        body = json.dumps({'description': description}).encode()
        req  = urllib.request.Request(
            f'https://api.spotify.com/v1/playlists/{playlist_id}',
            data=body,
            method='PUT',
            headers={
                'Authorization': f'Bearer {tok}',
                'Content-Type':  'application/json',
            },
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            status = r.status
        print(f"[Spotify] Playlist {playlist_id} description updated (HTTP {status})", flush=True)
        return True
    except Exception as e:
        print(f"[Spotify] update_description error for {playlist_id}: {e}", flush=True)
        return False


def _spotify_update_wp_links(top20_id, palash_id):
    """Update the Spotify playlist IDs in WP options and in the ihaf_insert_footer JS block."""
    import re as _re3
    if not WP_USERNAME or not WP_APP_PASS:
        return
    try:
        auth    = (WP_USERNAME, WP_APP_PASS)
        headers = {'Content-Type': 'application/json'}
        base    = f"{WP_URL}/wp-json"

        # 1. Update the WP options for the playlist IDs
        _requests.post(f"{base}/wc-admin/options",
            json={'zerock_spotify_top20': top20_id, 'zerock_spotify_palash': palash_id},
            auth=auth, headers=headers, timeout=15)

        # 2. Update the JS block inside ihaf_insert_footer
        r = _requests.get(f"{base}/wc-admin/options?options=ihaf_insert_footer",
            auth=auth, timeout=15)
        current = (r.json().get('ihaf_insert_footer') or '')
        new_js = f"""
<!-- zerock-spotify-fix -->
<script>
(function(){{
  if (window.location.pathname.indexOf("/rock-chart/") === -1) return;
  var top20  = "{top20_id}";
  var palash = "{palash_id}";
  function fix() {{
    document.querySelectorAll("a[href*=\\"open.spotify.com/playlist/\\"]").forEach(function(a) {{
      var h = a.href;
      if (h.indexOf("1ifvWserGDqUQUH6Ows5oA") !== -1 || h.indexOf(top20) !== -1)
        a.href = "https://open.spotify.com/playlist/" + top20;
      else if (h.indexOf("5NMCfgaWkLrFpusbgrMhU4") !== -1 || h.indexOf(palash) !== -1)
        a.href = "https://open.spotify.com/playlist/" + palash;
    }});
  }}
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", fix);
  else fix();
}})();
</script>
<!-- /zerock-spotify-fix -->"""
        updated = _re3.sub(
            r'<!-- zerock-spotify-fix -->.*?<!-- /zerock-spotify-fix -->',
            new_js.strip(), current, flags=_re3.DOTALL
        )
        if '<!-- zerock-spotify-fix -->' not in updated:
            updated = current.rstrip() + '\n' + new_js
        _requests.post(f"{base}/wc-admin/options",
            json={'ihaf_insert_footer': updated},
            auth=auth, headers=headers, timeout=15)
        print(f"[Spotify] WP rock-chart links updated → top20={top20_id} palash={palash_id}", flush=True)
    except Exception as e:
        print(f"[Spotify] WP link update error: {e}", flush=True)


@app.route('/admin/spotify-sync-wp', methods=['POST'])
def admin_spotify_sync_wp():
    """Admin: manually push correct Spotify playlist IDs to WP rock-chart page."""
    _spotify_update_wp_links(SPOTIFY_TOP20_PLAYLIST, SPOTIFY_PALASH_PLAYLIST)
    return jsonify({'ok': True, 'top20': SPOTIFY_TOP20_PLAYLIST, 'palash': SPOTIFY_PALASH_PLAYLIST})


# ── Palash artist welcome emails (sent on Thursday 15:00 with each new poll) ──

def _find_release_email_for_palash(label):
    """Search new_releases.json for the sender email matching a Palash song label.
    Label format: 'Artist - Song Title'.
    Matches against id3_artist / id3_title tags first, then subject / from_name.
    Returns (email, from_name) or (None, None)."""
    try:
        releases = _nr_load()
    except Exception:
        return None, None
    parts     = label.split(' - ', 1)
    artist_q  = parts[0].strip().lower()  if parts             else ''
    title_q   = parts[1].strip().lower()  if len(parts) > 1   else ''

    for r in releases:
        email = (r.get('from_email') or '').strip()
        if not email or '@' not in email:
            continue
        # Check id3 tags on each attached file (most reliable)
        for f in r.get('files', []) or []:
            id3_art = (f.get('id3_artist') or '').lower()
            id3_ttl = (f.get('id3_title')  or '').lower()
            if artist_q and (artist_q in id3_art or id3_art in artist_q):
                if not title_q or (title_q in id3_ttl or id3_ttl in title_q):
                    return email, (r.get('from_name') or '')
        # Fallback: artist name appears in the email subject line
        subj = (r.get('subject') or '').lower()
        if artist_q and artist_q in subj:
            return email, (r.get('from_name') or '')
    return None, None


def _send_palash_welcome_emails(palash_songs):
    """Send a welcome / chart-entry notification email to each Palash artist.
    Called in a background thread immediately after the Thursday 15:00 poll renewal."""
    if not SMTP_USER or not SMTP_PASS:
        print("[PalashEmail] SMTP not configured — skipping", flush=True)
        return
    sent      = 0
    not_found = []
    seen_emails = set()   # deduplicate — one email per address regardless of how many songs match
    for song in palash_songs:
        label = song.get('label', '')
        # Use the explicitly stored email; fall back to new-releases lookup
        email = (song.get('email') or '').strip().lower()
        if not email:
            email, _ = _find_release_email_for_palash(label)
        if not email:
            print(f"[PalashEmail] No email found for: {label}", flush=True)
            not_found.append(label)
            continue
        if email.lower() in seen_emails:
            print(f"[PalashEmail] Skipping duplicate address {email} for: {label}", flush=True)
            continue
        seen_emails.add(email.lower())
        try:
            body_html = (
                '<div dir="rtl" style="font-family:Arial,sans-serif;font-size:16px;'
                'color:#222;line-height:1.8">'
                '<p>שלום</p>'
                '<p>ברוכים הבאים לפינה לשיפוטכם במצעד הרוק של ישראל!<br>'
                f'השיר שלכם: <strong>{label}</strong><br>'
                'מוזמנים לשתף לעוקבים שלכם קישור להצבעה ← '
                '<a href="https://linktr.ee/rockzerock">'
                'https://linktr.ee/rockzerock</a></p>'
                '<p>שימו לב ניתן להצביע עד יום שלישי בשעה 19:00</p>'
                '<p>ובנוסף יעלה פוסט עליכם במהלך השבוע</p>'
                '<hr style="border:none;border-top:1px solid #ddd;margin:20px 0">'
                '<p><strong>צוות ZeRock Radio</strong> 🤘</p>'
                '</div>'
            )
            body_text = (
                'שלום\n\n'
                'ברוכים הבאים לפינה לשיפוטכם במצעד הרוק של ישראל!\n'
                f'השיר שלכם: {label}\n'
                'מוזמנים לשתף לעוקבים שלכם קישור להצבעה --> '
                'https://linktr.ee/rockzerock\n'
                'שימו לב ניתן להצביע עד יום שלישי בשעה 19:00\n'
                'ובנוסף יעלה פוסט עליכם במהלך השבוע\n\n'
                'צוות ZeRock Radio 🤘'
            )
            msg = MIMEMultipart('alternative')
            msg['Subject'] = 'כניסה לפינה לשיפוטכם'
            msg['From']    = SMTP_FROM_ADDR
            msg['To']      = email
            msg.attach(MIMEText(body_text, 'plain', 'utf-8'))
            msg.attach(MIMEText(body_html, 'html',  'utf-8'))
            with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as s:
                s.ehlo(); s.starttls()
                s.login(SMTP_USER, SMTP_PASS)
                s.sendmail(SMTP_FROM_ADDR, [email], msg.as_bytes())
            print(f"[PalashEmail] ✓ Sent to {email} ({label})", flush=True)
            sent += 1
        except Exception as e:
            print(f"[PalashEmail] Error → {email} ({label}): {e}", flush=True)
    print(f"[PalashEmail] Done — sent: {sent}, not found: {not_found}", flush=True)


def _send_palash_chart_entry_emails(entered_songs):
    """Send 'your song entered the chart' email to palash artists who made the top 20.
    entered_songs: list of dicts — {label, email, new_rank (1-20)}"""
    if not SMTP_USER or not SMTP_PASS:
        print("[ChartEntry] SMTP not configured — skipping", flush=True)
        return
    vote_url = "https://linktr.ee/rockzerock"
    for song in entered_songs:
        email    = (song.get('email') or '').strip().lower()
        label    = song.get('label', '')
        new_rank = song.get('new_rank', '')
        if not email:
            print(f"[ChartEntry] No email for: {label}", flush=True)
            continue
        try:
            body_text = (
                f"היי כאן צוות מצעד הרוק של ישראל.\n"
                f"שמחים לבשר לכם שהשיר \n"
                f"{label}\n"
                f"נכנס למצעד הרוק של ישראל והוא במקום ה {new_rank}\n\n"
                f"מצרפים לכם את הלינק להצבעה כאן:\n"
                f"{vote_url}\n\n"
                f"אתם רוק!\n"
                f"צוות מצעד הרוק של ישראל"
            )
            body_html = (
                '<div dir="rtl" style="font-family:Arial,sans-serif;font-size:16px;color:#222;line-height:1.8">'
                '<p>היי כאן צוות מצעד הרוק של ישראל.<br>'
                'שמחים לבשר לכם שהשיר<br>'
                f'<strong>{label}</strong><br>'
                f'נכנס למצעד הרוק של ישראל והוא במקום ה <strong>{new_rank}</strong></p>'
                f'<p>מצרפים לכם את הלינק להצבעה כאן:<br>'
                f'<a href="{vote_url}">{vote_url}</a></p>'
                '<p>אתם רוק!<br><strong>צוות מצעד הרוק של ישראל</strong></p>'
                '</div>'
            )
            msg = MIMEMultipart('alternative')
            msg['Subject'] = 'כניסה למצעד הרוק של ישראל'
            msg['From']    = SMTP_FROM_ADDR
            msg['To']      = email
            msg.attach(MIMEText(body_text, 'plain', 'utf-8'))
            msg.attach(MIMEText(body_html, 'html',  'utf-8'))
            with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as s:
                s.ehlo(); s.starttls()
                s.login(SMTP_USER, SMTP_PASS)
                s.sendmail(SMTP_FROM_ADDR, [email], msg.as_bytes())
            print(f"[ChartEntry] ✓ Sent to {email} — {label} @ #{new_rank}", flush=True)
        except Exception as e:
            print(f"[ChartEntry] Error → {email} ({label}): {e}", flush=True)


# ── Weekly poll voter invite email ────────────────────────────────────────────

def _send_weekly_vote_invites(old_poll, new_poll_id, extra_emails=None):
    """Collect real email addresses from all past poll votes and send Hebrew invite.
    extra_emails: optional list of additional addresses (e.g. palash artists)."""
    if not SMTP_USER or not SMTP_PASS:
        print("[WeeklyRenew] SMTP not configured — skipping invite emails", flush=True)
        return
    votes     = _load_poll_votes()
    vote_url  = f"{ZEROCK_PUBLIC_URL}/poll/{new_poll_id}"
    # Collect real (non-synthetic) emails from all past polls
    fake_domains = {'forms-import.zerockradio.com', 'admin.zerockradio.com'}
    emails_seen  = set()
    recipients   = []
    for v in votes:
        email = (v.get('email') or '').strip().lower()
        if not email or '@' not in email:
            continue
        domain = email.split('@')[-1]
        if domain in fake_domains:
            continue
        if email in emails_seen:
            continue
        emails_seen.add(email)
        recipients.append(email)

    # Also include palash artists from the new poll
    for email in (extra_emails or []):
        email = (email or '').strip().lower()
        if email and '@' in email and email not in emails_seen:
            emails_seen.add(email)
            recipients.append(email)

    # Also include all active subscribers from subscribers.json
    _subs_path = os.path.join(RADIO_DIR, 'subscribers.json')
    if os.path.exists(_subs_path):
        try:
            _subs = json.load(open(_subs_path))
            for _s in _subs:
                _em = (_s.get('email') or '').strip().lower()
                if _em and '@' in _em and _s.get('active', True) and _em not in emails_seen:
                    emails_seen.add(_em)
                    recipients.append(_em)
        except Exception as _e:
            print(f"[WeeklyRenew] subscribers.json load error: {_e}", flush=True)

    # Filter out unsubscribed emails
    recipients = [e for e in recipients if not _is_unsubscribed(e)]

    if not recipients:
        print("[WeeklyRenew] No real email addresses to invite", flush=True)
        return

    body_html_base = f"""<div dir="rtl" style="font-family:Arial,sans-serif;font-size:16px;color:#222;line-height:1.8">
<p>היי 👋</p>
<p>זה אנחנו, מצוות המצעד של <strong>רדיו זה רוק</strong>.</p>
<p>מוזמנים להצביע שוב למצעד הרוק של ישראל — ההצבעה השבועית החדשה פתוחה!</p>
<p style="text-align:center;margin:24px 0">
  <a href="{vote_url}" style="background:#e63946;color:#fff;padding:14px 32px;border-radius:8px;
     text-decoration:none;font-size:18px;font-weight:bold">להצביע עכשיו 🤘</a>
</p>
<hr style="border:none;border-top:1px solid #ddd;margin:24px 0">
<p style="color:#888;font-size:13px">קיבלת מייל זה כי הצבעת בעבר במצעד הרוק של רדיו זה רוק.</p>
<p><strong>צוות ZeRock Radio</strong> 🎸</p>"""
    body_text_base = (f"היי!\nמוזמנים להצביע שוב למצעד הרוק של ישראל.\n\n"
                      f"הנה הלינק: {vote_url}\n\nZeRock Radio 🤘")

    sent = 0
    errors = 0
    for email in recipients:
        try:
            unsub_url  = f"{ZEROCK_PUBLIC_URL}/unsubscribe/{_get_unsubscribe_token(email)}"
            unsub_html = (f'<p style="text-align:center;margin-top:20px">'
                          f'<a href="{unsub_url}" style="color:#bbb;font-size:12px;text-decoration:none">'
                          f'הסר אותי מרשימת התפוצה</a></p>\n</div>')
            body_html  = body_html_base + unsub_html
            body_text  = body_text_base + f"\n\nלביטול הרשמה: {unsub_url}"
            msg = MIMEMultipart('alternative')
            msg['Subject'] = 'מוזמנים להצביע שוב — מצעד הרוק של רדיו זה רוק 🤘'
            msg['From']    = SMTP_FROM_ADDR
            msg['To']      = email
            msg.attach(MIMEText(body_text, 'plain', 'utf-8'))
            msg.attach(MIMEText(body_html, 'html', 'utf-8'))
            with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as s:
                s.ehlo(); s.starttls()
                s.login(SMTP_USER, SMTP_PASS)
                s.sendmail(SMTP_FROM_ADDR, [email], msg.as_bytes())
            sent += 1
        except Exception as e:
            print(f"[WeeklyRenew] invite email error → {email}: {e}", flush=True)
            errors += 1
    print(f"[WeeklyRenew] Invite emails sent: {sent}, errors: {errors}", flush=True)


def _calc_default_voting_window(now=None):
    """Compute the default voting window covering or following 'now'.
    Window: Thursday 15:00 → next Tuesday 19:00 (5 days 4 hours).
    If 'now' is inside an active window, return that window; otherwise the next one."""
    if now is None:
        now = datetime.now()
    # Python weekday: Mon=0 … Thu=3 … Sun=6
    days_since_thu = (now.weekday() - 3) % 7
    last_thu_1500 = (now - timedelta(days=days_since_thu)).replace(
        hour=15, minute=0, second=0, microsecond=0)
    if last_thu_1500 > now:
        last_thu_1500 -= timedelta(days=7)
    closes = last_thu_1500 + timedelta(days=5, hours=4)  # → following Tue 19:00
    if closes >= now:
        return last_thu_1500, closes
    next_thu = last_thu_1500 + timedelta(days=7)
    return next_thu, next_thu + timedelta(days=5, hours=4)


def _poll_is_open(poll, now=None):
    """Effective open state: schedule-based, with optional manual close fallback."""
    if now is None:
        now = datetime.now()
    o = poll.get('opens_at')
    c = poll.get('closes_at')
    if not o or not c:
        # Legacy polls without a schedule fall back to the manual `open` flag.
        return bool(poll.get('open', True))
    try:
        opens_dt  = datetime.fromisoformat(o)
        closes_dt = datetime.fromisoformat(c)
        # Strip timezone so comparison works against naive datetime.now()
        if opens_dt.tzinfo  is not None: opens_dt  = opens_dt.replace(tzinfo=None)
        if closes_dt.tzinfo is not None: closes_dt = closes_dt.replace(tzinfo=None)
        return opens_dt <= now <= closes_dt
    except Exception:
        return bool(poll.get('open', True))


def _label_from_filename(path, prefix_pat):
    """Derive a clean display label from an uploaded matzad/palash file path.
    Strips '<show_id>_pl##_' or '<show_id>_pa##_' prefix, then extension,
    then converts underscores to spaces."""
    import re
    base = os.path.splitext(os.path.basename(path or ''))[0]
    base = re.sub(prefix_pat, '', base)
    return base.replace('_', ' ').strip() or 'Untitled'


@app.route('/api/matzad-episodes')
def api_matzad_episodes():
    """Admin: list scheduled matzad episodes that have playlist + palash files."""
    schedule = load_schedule()
    out = []
    for s in schedule:
        if s.get('show_key') != 'matzad_harok':
            continue
        pl = s.get('playlist_files') or []
        pa = s.get('palash_files') or []
        if not pl and not pa:
            continue
        out.append({
            'id':             s['id'],
            'scheduled_time': s.get('scheduled_time'),
            'episode_num':    s.get('episode_num') or '',
            'pl_count':       len(pl),
            'pa_count':       len(pa),
        })
    out.sort(key=lambda x: x['scheduled_time'] or '', reverse=True)
    return jsonify(out)


@app.route('/api/matzad-episode/<show_id>/songs')
def api_matzad_episode_songs(show_id):
    """Admin: return the song list for a matzad episode (auto-labeled from filenames)."""
    schedule = load_schedule()
    show = next((s for s in schedule if s.get('id') == show_id and s.get('show_key') == 'matzad_harok'), None)
    if not show:
        return jsonify({'error': 'episode not found'}), 404

    pl_files = show.get('playlist_files') or []
    pl_slots = show.get('playlist_slots') or []
    pa_files = show.get('palash_files')   or []

    # Prefill each Palash slot's own submitted YouTube/Spotify links (admin can
    # still override before creating the poll) — traced back via the poll this
    # chart was generated from (see api_matzad_chart_create_from_poll).
    _src_poll_id = show.get('auto_from_poll')
    _palash_by_slot = {}
    if _src_poll_id:
        for c in _load_palash_candidates():
            if c.get('poll_id') == _src_poll_id:
                _palash_by_slot[c.get('slot_index')] = c

    songs = []
    # Pair each playlist file with its slot, sort 20→1 for display
    pairs = sorted(
        [(pl_slots[i] if i < len(pl_slots) else (i + 1), f) for i, f in enumerate(pl_files)],
        key=lambda x: x[0], reverse=True
    )
    for slot, f in pairs:
        songs.append({
            'id':    f'm{slot}',
            'group': 'matzad',
            'slot':  slot,
            'label': _label_from_filename(f, r'^\d+_pl\d+_'),
        })
    for i, f in enumerate(pa_files, start=1):
        _cand = _palash_by_slot.get(i - 1)
        songs.append({
            'id':          f'p{i}',
            'group':       'palash',
            'slot':        i,
            'label':       _label_from_filename(f, r'^\d+_pa\d+_'),
            'spotify_url': (_cand.get('spotify_url') if _cand else None) or None,
            'youtube_url': (_cand.get('youtube_url') if _cand else None) or None,
        })
    return jsonify({'show_id': show_id, 'songs': songs})


@app.route('/api/polls', methods=['POST'])
def api_poll_create():
    """Admin: create a poll from a matzad episode's songs."""
    data = request.get_json(silent=True) or {}
    show_id = (data.get('matzad_show_id') or '').strip()
    title   = (data.get('title') or '').strip()
    songs_in = data.get('songs') or []  # list of {id, group, slot, label}

    if not show_id:
        return jsonify({'error': 'matzad_show_id required'}), 400
    if not songs_in:
        return jsonify({'error': 'songs required'}), 400

    # Validate each song has needed fields and dedupe ids
    seen_ids = set()
    songs = []
    for s in songs_in:
        sid   = (s.get('id') or '').strip()
        label = (s.get('label') or '').strip()
        group = s.get('group')
        if not sid or sid in seen_ids:
            return jsonify({'error': 'invalid or duplicate song id'}), 400
        if group not in ('matzad', 'palash'):
            return jsonify({'error': f'invalid group for {sid}'}), 400
        if not label:
            return jsonify({'error': f'empty label for {sid}'}), 400
        seen_ids.add(sid)
        songs.append({
            'id':          sid,
            'group':       group,
            'slot':        s.get('slot'),
            'label':       label,
            'spotify_url': (s.get('spotify_url') or '').strip() or None,  # admin override (rare)
            'youtube_url': (s.get('youtube_url') or '').strip() or None,
        })

    # Resolve missing spotify_url via Client Credentials search (best-effort, parallel)
    if SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET:
        to_resolve = [(i, s) for i, s in enumerate(songs) if not s.get('spotify_url')]
        if to_resolve:
            from concurrent.futures import ThreadPoolExecutor
            def _resolve_one(pair):
                idx, s = pair
                return idx, _spotify_search_track(s['label'])
            try:
                with ThreadPoolExecutor(max_workers=8) as ex:
                    for idx, url in ex.map(_resolve_one, to_resolve, timeout=30):
                        if url:
                            songs[idx]['spotify_url'] = url
                resolved = sum(1 for s in songs if s.get('spotify_url'))
                print(f"[Poll] Spotify lookup: {resolved}/{len(songs)} resolved", flush=True)
            except Exception as e:
                print(f"[Poll] Spotify resolver error: {e}", flush=True)

    import secrets as _secrets
    poll_id = _secrets.token_urlsafe(12)

    if not title:
        # default title: episode date if possible
        schedule = load_schedule()
        ep = next((x for x in schedule if x.get('id') == show_id), None)
        if ep and ep.get('scheduled_time'):
            try:
                dt = datetime.fromisoformat(ep['scheduled_time'])
                title = f"מצעד הרוק של ישראל — {dt.strftime('%d/%m/%Y')}"
            except Exception:
                title = 'מצעד הרוק של ישראל'
        else:
            title = 'מצעד הרוק של ישראל'

    # Voting window: default Thu 15:00 → next Tue 19:00, admin can override.
    opens_default, closes_default = _calc_default_voting_window()
    opens_in  = (data.get('opens_at')  or '').strip()
    closes_in = (data.get('closes_at') or '').strip()
    try:
        opens_at = datetime.fromisoformat(opens_in)  if opens_in  else opens_default
    except Exception:
        opens_at = opens_default
    try:
        closes_at = datetime.fromisoformat(closes_in) if closes_in else closes_default
    except Exception:
        closes_at = closes_default
    if closes_at <= opens_at:
        return jsonify({'error': 'closes_at must be after opens_at'}), 400

    poll = {
        'id':             poll_id,
        'title':          title,
        'matzad_show_id': show_id,
        'songs':          songs,
        'max_votes':      5,
        'open':           True,                       # legacy flag, kept for compat
        'opens_at':       opens_at.isoformat(),
        'closes_at':      closes_at.isoformat(),
        'created_at':     datetime.now().isoformat(),
        'closed_at':      None,
    }
    with _polls_lock:
        polls = _load_polls()
        polls.append(poll)
        _save_polls(polls)

    url = f"{ZEROCK_PUBLIC_URL}/poll/{poll_id}"
    print(f"[Poll] Created '{title}' → {poll_id} ({len(songs)} songs)", flush=True)
    return jsonify({'ok': True, 'poll': poll, 'url': url})


@app.route('/api/polls', methods=['GET'])
def api_poll_list():
    """Admin: list all polls with vote counts and effective open state."""
    polls = _load_polls()
    votes = _load_poll_votes()
    now   = datetime.now()
    counts = {}
    for v in votes:
        counts[v['poll_id']] = counts.get(v['poll_id'], 0) + 1
    return jsonify([{
        **p,
        'open':       _poll_is_open(p, now),   # derived from schedule
        'vote_count': counts.get(p['id'], 0),
        'url':        f"{ZEROCK_PUBLIC_URL}/poll/{p['id']}",
    } for p in polls])


@app.route('/api/polls/history')
def api_polls_history():
    """Admin: all past polls with final ranked results (newest first)."""
    polls      = _load_polls()
    all_votes  = _load_poll_votes()
    now        = datetime.now()

    def _sort_key(p):
        for k in ('closes_at', 'created_at', 'opens_at'):
            v = p.get(k)
            if v:
                try: return datetime.fromisoformat(v)
                except Exception: pass
        return datetime.min

    result = []
    for poll in sorted(polls, key=_sort_key, reverse=True):
        is_current = _poll_is_open(poll, now)

        # Use existing snapshot if available, else compute from votes
        snap = poll.get('public_snapshot')
        if snap:
            ranked = snap.get('results', [])
            total  = snap.get('total_voters', 0)
            taken_at = snap.get('taken_at', '')
        else:
            votes  = [v for v in all_votes if v['poll_id'] == poll['id']]
            tally  = {s['id']: 0 for s in poll.get('songs', [])}
            for v in votes:
                for sid in (v.get('song_ids') or []):
                    if sid in tally:
                        tally[sid] += 1
            _tb_order = _get_tiebreak_order(poll)
            ranked = sorted(
                [{**s, 'votes': tally[s['id']], '_r': _tb_order.get(s['id'], 0.5)} for s in poll.get('songs', [])],
                key=lambda x: (-x['votes'], x['_r'])
            )
            # Add movement
            prev_pos   = poll.get('prev_positions') or {}
            song_weeks = poll.get('song_weeks') or {}
            for rank, song in enumerate(ranked, 1):
                sid = song['id']
                pp  = prev_pos.get(sid)
                if pp is None or pp in ('new',):
                    song['movement'] = 'new'
                elif pp == 'palash':
                    song['movement'] = 'palash'
                else:
                    delta = int(pp) - rank
                    song['movement'] = f'+{delta}' if delta > 0 else (str(delta) if delta < 0 else '0')
                song['weeks'] = song_weeks.get(sid)
            total    = len(votes)
            taken_at = poll.get('closes_at', '')

        result.append({
            'id':         poll['id'],
            'title':      poll.get('title', ''),
            'closes_at':  poll.get('closes_at', ''),
            'opens_at':   poll.get('opens_at', ''),
            'is_current': is_current,
            'total_voters': total,
            'taken_at':   taken_at,
            'results':    ranked,
        })

    return jsonify(result)


@app.route('/api/polls/<poll_id>/results')
def api_poll_results(poll_id):
    """Admin: tally per song."""
    polls = _load_polls()
    poll  = next((p for p in polls if p['id'] == poll_id), None)
    if not poll:
        return jsonify({'error': 'not found'}), 404
    votes = [v for v in _load_poll_votes() if v['poll_id'] == poll_id]
    tally = {s['id']: 0 for s in poll['songs']}
    for v in votes:
        for sid in (v.get('song_ids') or []):
            if sid in tally:
                tally[sid] += 1
    results = sorted([
        {**s, 'votes': tally[s['id']]} for s in poll['songs']
    ], key=lambda x: (-x['votes'], -((x.get('slot') or 0) if x['group']=='matzad' else 0)))
    return jsonify({
        'poll':         poll,
        'total_voters': len(votes),
        'results':      results,
    })


@app.route('/api/polls/<poll_id>/close', methods=['POST'])
def api_poll_close(poll_id):
    """Admin: close voting now (sets closes_at to now)."""
    now = datetime.now()
    with _polls_lock:
        polls = _load_polls()
        poll  = next((p for p in polls if p['id'] == poll_id), None)
        if not poll:
            return jsonify({'error': 'not found'}), 404
        poll['open']       = False
        poll['closes_at']  = now.isoformat()
        poll['closed_at']  = now.isoformat()
        _save_polls(polls)
    return jsonify({'ok': True})


@app.route('/api/polls/<poll_id>/reopen', methods=['POST'])
def api_poll_reopen(poll_id):
    """Admin: extend voting to the next Thu→Wed window (or current week if active)."""
    now = datetime.now()
    opens_default, closes_default = _calc_default_voting_window(now)
    with _polls_lock:
        polls = _load_polls()
        poll  = next((p for p in polls if p['id'] == poll_id), None)
        if not poll:
            return jsonify({'error': 'not found'}), 404
        # If we're inside a default window, extend to its end; else next window
        poll['open']       = True
        poll['opens_at']   = opens_default.isoformat()
        poll['closes_at']  = closes_default.isoformat()
        poll['closed_at']  = None
        _save_polls(polls)
    return jsonify({'ok': True, 'opens_at': poll['opens_at'], 'closes_at': poll['closes_at']})


@app.route('/api/polls/<poll_id>/schedule', methods=['POST'])
def api_poll_set_schedule(poll_id):
    """Admin: update opens_at / closes_at directly."""
    data = request.get_json(silent=True) or {}
    opens_in  = (data.get('opens_at')  or '').strip()
    closes_in = (data.get('closes_at') or '').strip()
    if not opens_in or not closes_in:
        return jsonify({'error': 'opens_at and closes_at required'}), 400
    try:
        opens_at  = datetime.fromisoformat(opens_in)
        closes_at = datetime.fromisoformat(closes_in)
    except Exception:
        return jsonify({'error': 'invalid datetime'}), 400
    if closes_at <= opens_at:
        return jsonify({'error': 'closes_at must be after opens_at'}), 400
    with _polls_lock:
        polls = _load_polls()
        poll  = next((p for p in polls if p['id'] == poll_id), None)
        if not poll:
            return jsonify({'error': 'not found'}), 404
        poll['opens_at']  = opens_at.isoformat()
        poll['closes_at'] = closes_at.isoformat()
        poll['closed_at'] = None
        _save_polls(polls)
    return jsonify({'ok': True})


@app.route('/api/voting-window-default')
def api_voting_window_default():
    """Admin helper: return the default Thu→Wed window from now."""
    o, c = _calc_default_voting_window()
    return jsonify({'opens_at': o.isoformat(), 'closes_at': c.isoformat()})


@app.route('/api/polls/<poll_id>', methods=['DELETE'])
def api_poll_delete(poll_id):
    """Admin: delete a poll and its votes."""
    with _polls_lock:
        polls = _load_polls()
        new_polls = [p for p in polls if p['id'] != poll_id]
        if len(new_polls) == len(polls):
            return jsonify({'error': 'not found'}), 404
        _save_polls(new_polls)
    with _votes_lock:
        votes = _load_poll_votes()
        _save_poll_votes([v for v in votes if v['poll_id'] != poll_id])
    return jsonify({'ok': True})


@app.route('/api/polls/<poll_id>/flagged-votes', methods=['GET'])
def api_poll_flagged_votes(poll_id):
    """Admin: list flagged votes for a poll (requires results_auth cookie)."""
    if request.cookies.get('results_auth') != _RESULTS_AUTH_TOKEN:
        return jsonify({'error': 'unauthorized'}), 401
    votes = [v for v in _load_poll_votes()
             if v.get('poll_id') == poll_id and v.get('status') == 'flagged']
    return jsonify({'ok': True, 'votes': votes})


@app.route('/api/polls/<poll_id>/votes/<vote_id>/review', methods=['POST'])
def api_poll_vote_review(poll_id, vote_id):
    """Admin: approve or reject a flagged vote (requires results_auth cookie).
    Body: {"action": "approve" | "reject"}"""
    if request.cookies.get('results_auth') != _RESULTS_AUTH_TOKEN:
        return jsonify({'error': 'unauthorized'}), 401
    data   = request.get_json(force=True, silent=True) or {}
    action = data.get('action', '').strip()
    if action not in ('approve', 'reject'):
        return jsonify({'error': 'action must be approve or reject'}), 400
    with _votes_lock:
        votes = _load_poll_votes()
        vote  = next((v for v in votes if v.get('id') == vote_id
                      and v.get('poll_id') == poll_id), None)
        if not vote:
            return jsonify({'error': 'vote not found'}), 404
        vote['status'] = 'approved' if action == 'approve' else 'rejected'
        _save_poll_votes(votes)
    print(f"[Poll] Vote {vote_id} {action}d by admin", flush=True)
    return jsonify({'ok': True, 'status': vote['status']})


@app.route('/api/polls/<poll_id>/songs/<song_id>', methods=['PATCH'])
def api_poll_song_update(poll_id, song_id):
    """Admin: update a song's label, spotify_url, and/or youtube_url in a poll."""
    body = request.get_json(force=True, silent=True) or {}
    allowed = {'label', 'spotify_url', 'youtube_url'}
    updates = {k: v for k, v in body.items() if k in allowed}
    if not updates:
        return jsonify({'error': 'no valid fields'}), 400
    with _polls_lock:
        polls = _load_polls()
        poll  = next((p for p in polls if p['id'] == poll_id), None)
        if not poll:
            return jsonify({'error': 'poll not found'}), 404
        song = next((s for s in poll.get('songs', []) if s['id'] == song_id), None)
        if not song:
            return jsonify({'error': 'song not found'}), 404
        song.update(updates)
        _save_polls(polls)
    return jsonify({'ok': True, 'song': song})


@app.route('/vote')
@app.route('/poll/current')
def poll_current_redirect():
    """Permanent vanity URL — always redirects to the current open poll.
    If no poll is open, redirects to the most recently closed one."""
    from flask import redirect
    polls = _load_polls()
    now   = datetime.now()
    # Prefer an open poll; fall back to the most recently closed
    open_poll = next((p for p in sorted(polls,
                      key=lambda p: p.get('closes_at') or '', reverse=True)
                      if _poll_is_open(p, now)), None)
    if open_poll:
        return redirect(f'/poll/{open_poll["id"]}', code=302)
    # Fall back to most recently closed poll
    closed = sorted([p for p in polls if p.get('closes_at')],
                    key=lambda p: p['closes_at'], reverse=True)
    if closed:
        return redirect(f'/poll/{closed[0]["id"]}', code=302)
    return redirect('/', code=302)


@app.route('/poll/<poll_id>/reset-cookie')
def poll_reset_cookie(poll_id):
    """Clear the 'already voted' browser cookie so the user can vote again."""
    from flask import redirect
    resp = redirect(f'/poll/{poll_id}')
    resp.delete_cookie(f'voted_{poll_id}')
    return resp


@app.route('/poll/<poll_id>')
def poll_vote_page(poll_id):
    """Public: voting form."""
    polls = _load_polls()
    poll  = next((p for p in polls if p['id'] == poll_id), None)
    if not poll:
        return render_template('poll_vote.html', invalid=True, poll=None, already_voted=False)
    # Augment with effective open state for template
    now = datetime.now()
    poll = {**poll, 'open': _poll_is_open(poll, now)}
    already = request.cookies.get(f'voted_{poll_id}') == '1'
    import random as _random
    vote_songs = list(poll.get('songs') or [])
    _random.shuffle(vote_songs)
    return render_template('poll_vote.html', invalid=False, poll=poll,
                           already_voted=already, vote_songs=vote_songs)


_RESULTS_PASSWORD   = 'YudaKaka2026!'
_RESULTS_AUTH_TOKEN = __import__('hashlib').sha256(
    ('zerock_results:' + _RESULTS_PASSWORD).encode()).hexdigest()[:32]


@app.route('/poll/<poll_id>/results', methods=['GET', 'POST'])
def poll_results_page(poll_id):
    """Public: live results page for a poll (password protected)."""
    # ── Auth gate ─────────────────────────────────────────────────────────────
    if request.method == 'POST':
        pw = (request.form.get('password') or '').strip()
        if pw == _RESULTS_PASSWORD:
            from flask import redirect as _redirect
            resp = _redirect(f'/poll/{poll_id}/results')
            resp.set_cookie('results_auth', _RESULTS_AUTH_TOKEN,
                            max_age=30 * 86400, samesite='Lax', httponly=True)
            return resp
        return render_template('poll_results.html', invalid=False, poll=None,
                               auth_required=True, auth_error=True)
    if request.cookies.get('results_auth') != _RESULTS_AUTH_TOKEN:
        return render_template('poll_results.html', invalid=False, poll=None,
                               auth_required=True, auth_error=False)
    # ── Authenticated — proceed ───────────────────────────────────────────────
    polls = _load_polls()
    poll  = next((p for p in polls if p['id'] == poll_id), None)
    if not poll:
        return render_template('poll_results.html', invalid=True, poll=None)
    now  = datetime.now()
    poll = {**poll, 'open': _poll_is_open(poll, now)}
    all_votes        = [v for v in _load_poll_votes() if v['poll_id'] == poll_id]
    votes            = [v for v in all_votes if v.get('status', 'confirmed') not in ('flagged', 'rejected')]
    flagged_votes    = [v for v in all_votes if v.get('status') == 'flagged']
    rejected_votes   = [v for v in all_votes if v.get('status') == 'rejected']
    invalidated_votes = flagged_votes + rejected_votes
    tally = {s['id']: 0 for s in poll['songs']}
    for v in votes:
        for sid in (v.get('song_ids') or []):
            if sid in tally:
                tally[sid] += 1
    # Sort ALL songs by votes descending — stable tiebreak for equal votes
    _tb_order = _get_tiebreak_order(poll)
    results = sorted([
        {**s, 'votes': tally[s['id']], '_r': _tb_order.get(s['id'], 0.5)} for s in poll['songs']
    ], key=lambda x: (-x['votes'], x['_r']))
    # Compute movement vs previous chart if prev_positions is provided
    prev_pos   = poll.get('prev_positions') or {}
    song_weeks = poll.get('song_weeks') or {}
    for curr_rank, song in enumerate(results, start=1):
        sid = song['id']
        pp  = prev_pos.get(sid)
        if pp is None or pp == 'new':
            song['movement'] = 'new'
        elif pp == 'palash':
            song['movement'] = 'palash'
        else:
            delta = int(pp) - curr_rank
            if delta > 0:
                song['movement'] = f'+{delta}'
            elif delta < 0:
                song['movement'] = str(delta)
            else:
                song['movement'] = '0'
        song['weeks'] = song_weeks.get(sid)
    # Compute special badges
    # Lists (not single ids) so tied songs all get the badge.
    badge_aliya_ids  = []  # העלייה הגבוהה — biggest rise
    badge_yerida_ids = []  # הירידה הגבוהה — biggest drop
    badge_vatik_ids  = []  # השיר הותיק   — most weeks on chart
    max_rise = 0; max_drop = 0; max_weeks = 0
    for song in results[:20]:
        mv    = song.get('movement', '')
        weeks = song.get('weeks') or 0
        if mv and mv not in ('new', 'palash', '0'):
            if mv.startswith('+'):
                rise = int(mv[1:])
                if rise > max_rise:
                    max_rise = rise; badge_aliya_ids = [song['id']]
                elif rise == max_rise and max_rise > 0:
                    badge_aliya_ids.append(song['id'])
            elif mv.startswith('-'):
                drop = int(mv[1:])
                if drop > max_drop:
                    max_drop = drop; badge_yerida_ids = [song['id']]
                elif drop == max_drop and max_drop > 0:
                    badge_yerida_ids.append(song['id'])
        if weeks > max_weeks:
            max_weeks = weeks; badge_vatik_ids = [song['id']]
        elif weeks == max_weeks and max_weeks > 0:
            badge_vatik_ids.append(song['id'])
    max_votes_any  = max((r['votes'] for r in results), default=0)
    any_votes      = max_votes_any > 0
    vote_url       = f"{ZEROCK_PUBLIC_URL}/poll/{poll_id}"
    _palash_candidates = _load_palash_candidates()
    _next_palash_mp3   = poll.get('next_palash_mp3') or []
    next_palash_info = [
        {'label': label,
         'candidate': next((c for c in _palash_candidates
                             if c.get('poll_id') == poll_id and c.get('slot_index') == i), None),
         'mp3_path': _next_palash_mp3[i] if i < len(_next_palash_mp3) else None}
        for i, label in enumerate(poll.get('next_palash') or [])
    ]
    return render_template('poll_results.html',
        invalid=False,
        poll=poll,
        results=results,
        total_voters=len(votes),
        total_songs=len(poll['songs']),
        max_votes_any=max_votes_any,
        any_votes=any_votes,
        vote_url=vote_url,
        next_palash_info=next_palash_info,
        next_palash_comments=poll.get('next_palash_comments') or [],
        badge_aliya_ids=badge_aliya_ids,
        badge_yerida_ids=badge_yerida_ids,
        badge_vatik_ids=badge_vatik_ids,
        flagged_votes=flagged_votes,
        invalidated_votes=invalidated_votes,
        song_map={s['id']: s['label'] for s in poll['songs']},
    )


@app.route('/api/polls/<poll_id>/next-palash/<int:np_index>/comment', methods=['POST'])
def api_next_palash_comment(poll_id, np_index):
    """Authenticated: save a free-text comment for a next-week palash song by position."""
    if request.cookies.get('results_auth') != _RESULTS_AUTH_TOKEN:
        return jsonify({'error': 'unauthorized'}), 401
    data    = request.get_json(force=True) or {}
    comment = data.get('comment', '').strip()
    polls   = _load_polls()
    poll    = next((p for p in polls if p['id'] == poll_id), None)
    if not poll:
        return jsonify({'error': 'poll not found'}), 404
    next_palash = poll.get('next_palash') or []
    if np_index < 0 or np_index >= len(next_palash):
        return jsonify({'error': 'index out of range'}), 400
    comments = poll.setdefault('next_palash_comments', [''] * len(next_palash))
    # Ensure list is long enough
    while len(comments) <= np_index:
        comments.append('')
    comments[np_index] = comment
    _save_polls(polls)
    print(f"[Poll] next_palash[{np_index}] comment saved in {poll_id}: {comment!r}", flush=True)
    return jsonify({'ok': True, 'comment': comment})


def _public_results_window():
    """Return True if we're currently in the Thursday 15:00 → Wednesday 19:00 window
    (Israel server time) when public chart results should be visible."""
    now = datetime.now()
    wd  = now.weekday()   # 0=Mon … 3=Thu … 6=Sun
    h   = now.hour
    if wd == 3:   return h >= 15          # Thursday 15:00+
    if wd == 2:   return h < 19           # Wednesday before 19:00
    return wd in (4, 5, 6, 0, 1)          # Fri / Sat / Sun / Mon / Tue


def _take_public_snapshot(poll_id=None):
    """Freeze the current vote tally for a poll into public_snapshot.
    If poll_id is given, snapshots that poll; otherwise snapshots the most
    recently closed poll (or most recent poll if all open).
    Called every Thursday at 15:00 when the matzad upload completes."""
    polls = _load_polls()
    if not polls:
        print('[PubSnapshot] No polls found', flush=True)
        return
    if poll_id:
        poll = next((p for p in polls if p['id'] == poll_id), None)
        if not poll:
            print(f'[PubSnapshot] Poll {poll_id} not found', flush=True)
            return
    else:
        # Find most recent CLOSED poll; fall back to newest poll overall
        def _dt(p):
            for k in ('closed_at', 'closes_at', 'created_at', 'opens_at'):
                v = p.get(k)
                if v:
                    try:
                        dt = datetime.fromisoformat(v)
                        return dt.replace(tzinfo=None)  # normalise for comparison
                    except Exception:
                        pass
            return datetime.min
        closed = [p for p in polls if not p.get('open', True)]
        pool   = closed if closed else polls
        poll   = max(pool, key=_dt)

    votes = [v for v in _load_poll_votes() if v['poll_id'] == poll['id']]
    tally = {s['id']: 0 for s in poll['songs']}
    for v in votes:
        for sid in (v.get('song_ids') or []):
            if sid in tally:
                tally[sid] += 1

    # Sort with stable tiebreak (same as team results page)
    _tb_order = _get_tiebreak_order(poll)
    results_raw = sorted(
        [{**s, 'votes': tally[s['id']], '_r': _tb_order.get(s['id'], 0.5)} for s in poll['songs']],
        key=lambda x: (-x['votes'], x['_r'])
    )

    # Annotate with movement + weeks
    prev_pos   = poll.get('prev_positions') or {}
    song_weeks = poll.get('song_weeks') or {}
    results_out = []
    # Lists (not single ids) so tied songs all get the badge.
    badge_aliya_ids  = []
    badge_yerida_ids = []
    badge_vatik_ids  = []
    max_rise = 0; max_drop = 0; max_weeks = 0

    for curr_rank, song in enumerate(results_raw, start=1):
        sid = song['id']
        pp  = prev_pos.get(sid)
        if pp is None or pp == 'new':
            movement = 'new'
        elif pp == 'palash':
            movement = 'palash'
        else:
            delta = int(pp) - curr_rank
            movement = f'+{delta}' if delta > 0 else (str(delta) if delta < 0 else '0')
        weeks = song_weeks.get(sid)
        entry = {
            'id':          sid,
            'group':       song.get('group', 'matzad'),
            'slot':        song.get('slot'),
            'label':       song.get('label', ''),
            'spotify_url': song.get('spotify_url'),
            'youtube_url': song.get('youtube_url'),
            'votes':       song['votes'],
            'movement':    movement,
            'weeks':       weeks,
        }
        # Compute badges (matzad-only songs in top 20)
        if song.get('group') != 'palash' and curr_rank <= 20:
            if movement not in ('new', 'palash', '0') and movement:
                if movement.startswith('+'):
                    rise = int(movement[1:])
                    if rise > max_rise:
                        max_rise = rise; badge_aliya_ids = [sid]
                    elif rise == max_rise and max_rise > 0:
                        badge_aliya_ids.append(sid)
                elif movement.startswith('-'):
                    drop = abs(int(movement))
                    if drop > max_drop:
                        max_drop = drop; badge_yerida_ids = [sid]
                    elif drop == max_drop and max_drop > 0:
                        badge_yerida_ids.append(sid)
            # Vatik badge only for chart songs (top-20, non-palash) — matches the
            # admin results page; below-20 courtesy entries must not steal it.
            wk = weeks or 0
            if wk > max_weeks:
                max_weeks = wk; badge_vatik_ids = [sid]
            elif wk == max_weeks and max_weeks > 0:
                badge_vatik_ids.append(sid)
        results_out.append(entry)

    snapshot = {
        'taken_at':        datetime.now().isoformat(),
        'poll_id':         poll['id'],
        'poll_title':      poll.get('title', ''),
        'total_voters':    len(votes),
        'results':         results_out,
        'badge_aliya_ids':  badge_aliya_ids,
        'badge_yerida_ids': badge_yerida_ids,
        'badge_vatik_ids':  badge_vatik_ids,
    }
    poll['public_snapshot'] = snapshot
    _save_polls(polls)
    print(f"[PubSnapshot] ✓ Snapshot taken for poll '{poll['id']}' "
          f"({len(votes)} voters, {len(results_out)} songs)", flush=True)
    return snapshot


@app.route('/poll/<poll_id>/public-results')
def poll_public_results_page(poll_id):
    """Public (no password): last chart results — visible Thursday 15:00 → Wednesday 19:00."""
    in_window = _public_results_window()

    polls    = _load_polls()
    poll     = next((p for p in polls if p['id'] == poll_id), None)
    if not poll:
        return render_template('poll_public_results.html',
                               invalid=True, in_window=in_window, snapshot=None)

    snapshot = poll.get('public_snapshot')
    return render_template('poll_public_results.html',
                           invalid=False,
                           in_window=in_window,
                           snapshot=snapshot,
                           poll=poll)


@app.route('/api/polls/<poll_id>/take-snapshot', methods=['POST'])
def api_poll_take_snapshot(poll_id):
    """Admin: manually trigger a public-results snapshot for a specific poll."""
    polls = _load_polls()
    poll  = next((p for p in polls if p['id'] == poll_id), None)
    if not poll:
        return jsonify({'error': 'poll not found'}), 404
    snap = _take_public_snapshot(poll_id=poll_id)
    return jsonify({'ok': True, 'snapshot': snap})


@app.route('/api/polls/<poll_id>/next-palash', methods=['PUT'])
def api_poll_set_next_palash(poll_id):
    """Admin: set the 5 next-week הפינה לשיפוטכם songs."""
    if _mitsad_on_hold():
        return jsonify({'error': 'Mitsad is currently on hold'}), 423
    polls = _load_polls()
    poll  = next((p for p in polls if p['id'] == poll_id), None)
    if not poll:
        return jsonify({'error': 'poll not found'}), 404
    data   = json.loads(request.form['data']) if 'data' in request.form else (request.get_json(silent=True) or {})
    songs  = data.get('songs') or []
    emails = data.get('emails') or []
    # Keep up to 5, strip whitespace, drop empty strings
    songs  = [s.strip() for s in songs  if isinstance(s, str) and s.strip()][:5]
    emails = [(e.strip().lower() if isinstance(e, str) else '') for e in emails][:5]
    # Pad emails to same length as songs
    while len(emails) < len(songs):
        emails.append('')

    old_emails = poll.get('next_palash_emails') or []

    # Diff against the previous emails per slot — only a genuinely NEW or
    # CHANGED email should create a fresh candidate form + send the invite;
    # re-saving the same list on every edit must not spam the same person.
    candidates = _load_palash_candidates()
    to_email = []  # (email, token) pairs to notify after saving
    # Iterate over the longer of the two lists — a shortened list (e.g. saving
    # fewer slots than before) must still clean up the slots that fell off the
    # end, not just the ones present in the new array.
    for i in range(max(len(old_emails), len(emails))):
        new_email = emails[i] if i < len(emails) else ''
        old_email = old_emails[i] if i < len(old_emails) else ''
        if new_email == old_email:
            continue
        # Slot's email changed (including cleared to '') — drop any existing
        # candidate record for this slot; it belonged to the previous value.
        candidates = [c for c in candidates
                      if not (c.get('poll_id') == poll_id and c.get('slot_index') == i)]
        if new_email:
            song_label = songs[i] if i < len(songs) else ''
            artist_name, song_name = _split_artist_song(song_label)
            token = secrets.token_urlsafe(16)
            candidates.append({
                'token':           token,
                'poll_id':         poll_id,
                'slot_index':      i,
                'label':           songs[i] if i < len(songs) else '',
                'email':           new_email,
                'artist_name':     artist_name,
                'song_name':       song_name,
                'image_path':      None,
                'communique_path': None,
                'instagram':       '',
                'facebook':        '',
                'tiktok':          '',
                'youtube_url':     '',
                'spotify_url':     '',
                'submitted':       False,
                'created_at':      datetime.now().isoformat(),
                'submitted_at':    None,
            })
            to_email.append((new_email, token, song_label))
    _save_palash_candidates(candidates)

    # ── Per-slot MP3 uploads (song audio for the chart, uploaded to Drive) ────
    mp3_paths = list(poll.get('next_palash_mp3') or [])
    while len(mp3_paths) < len(songs):
        mp3_paths.append(None)
    mp3_paths = mp3_paths[:len(songs)]
    uploaded_slots = []
    for i in range(len(songs)):
        f = request.files.get(f'song_mp3_{i}')
        if f and f.filename:
            ext = os.path.splitext(f.filename)[1].lower()
            if ext != '.mp3':
                print(f"[NextPalash] Ignored non-mp3 upload for slot {i}: {f.filename}", flush=True)
                continue
            os.makedirs(os.path.join(PALASH_SONGS_DIR, poll_id), exist_ok=True)
            local_rel = f'palash_songs/{poll_id}/{i}.mp3'
            f.save(os.path.join(RADIO_DIR, 'static', local_rel))
            mp3_paths[i] = local_rel
            uploaded_slots.append(i)

    poll['next_palash']        = songs
    poll['next_palash_emails'] = emails
    poll['next_palash_mp3']    = mp3_paths
    _save_polls(polls)

    for email, token, song_label in to_email:
        threading.Thread(target=_send_palash_form_email, args=(email, token, song_label), daemon=True).start()

    for i in uploaded_slots:
        threading.Thread(target=_sync_next_palash_mp3_drive, args=(poll_id, i), daemon=True).start()

    return jsonify({'ok': True, 'next_palash': songs, 'next_palash_emails': emails,
                    'forms_sent': len(to_email), 'mp3_uploaded': uploaded_slots})


ALLOWED_PALASH_IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.webp'}
ALLOWED_PALASH_DOC_EXTS   = {'.pdf', '.doc', '.docx'}


@app.route('/palash-form/<token>')
def palash_form_page(token):
    """Public: personal form for a הפינה לשיפוטכם candidate — artist/song name,
    photo, press release (קומוניקט), and optional social links. Editable any
    time the token is valid (re-submission just updates the same record)."""
    if _mitsad_on_hold():
        return render_template('palash_form.html', invalid=False, on_hold=True, cand=None)
    candidates = _load_palash_candidates()
    cand = next((c for c in candidates if c['token'] == token), None)
    return render_template('palash_form.html', invalid=(cand is None), on_hold=False, cand=cand)


@app.route('/api/palash-form/<token>', methods=['POST'])
def api_palash_form_submit(token):
    """Save a candidate's form submission. Shared by the public form page AND
    the inline editor on the admin results page (same token-scoped record)."""
    if _mitsad_on_hold():
        return jsonify({'ok': False, 'error': 'Mitsad is currently on hold'}), 423
    candidates = _load_palash_candidates()
    cand = next((c for c in candidates if c['token'] == token), None)
    if not cand:
        return jsonify({'ok': False, 'error': 'טופס לא נמצא או שפג תוקפו'}), 404

    artist_name = (request.form.get('artist_name') or '').strip()
    song_name   = (request.form.get('song_name')   or '').strip()
    instagram   = (request.form.get('instagram')   or '').strip()
    facebook    = (request.form.get('facebook')    or '').strip()
    tiktok      = (request.form.get('tiktok')      or '').strip()
    youtube_url = (request.form.get('youtube_url') or '').strip()
    spotify_url = (request.form.get('spotify_url') or '').strip()
    if not artist_name or not song_name:
        return jsonify({'ok': False, 'error': 'שם האמן ושם השיר הם שדות חובה'}), 400

    image_file      = request.files.get('image')
    communique_file = request.files.get('communique')

    if image_file and image_file.filename:
        ext = os.path.splitext(image_file.filename)[1].lower()
        if ext not in ALLOWED_PALASH_IMAGE_EXTS:
            return jsonify({'ok': False, 'error': 'תמונה חייבת להיות JPG/PNG/WEBP'}), 400
        os.makedirs(os.path.join(PALASH_UPLOAD_DIR, token), exist_ok=True)
        image_file.save(os.path.join(PALASH_UPLOAD_DIR, token, f'image{ext}'))
        cand['image_path'] = f'palash_candidates/{token}/image{ext}'

    if communique_file and communique_file.filename:
        ext = os.path.splitext(communique_file.filename)[1].lower()
        if ext not in ALLOWED_PALASH_DOC_EXTS:
            return jsonify({'ok': False, 'error': 'קומוניקט חייב להיות PDF/DOC/DOCX'}), 400
        os.makedirs(os.path.join(PALASH_UPLOAD_DIR, token), exist_ok=True)
        communique_file.save(os.path.join(PALASH_UPLOAD_DIR, token, f'communique{ext}'))
        cand['communique_path'] = f'palash_candidates/{token}/communique{ext}'

    cand['artist_name'] = artist_name
    cand['song_name']   = song_name
    cand['instagram']   = instagram
    cand['facebook']    = facebook
    cand['tiktok']      = tiktok
    cand['youtube_url'] = youtube_url
    cand['spotify_url'] = spotify_url

    missing = []
    if not cand.get('image_path'):      missing.append('תמונה')
    if not cand.get('communique_path'): missing.append('קומוניקט')
    if missing:
        _save_palash_candidates(candidates)   # keep whatever progress was made
        threading.Thread(target=_sync_palash_drive_file, args=(token,), daemon=True).start()
        threading.Thread(target=_sync_palash_communique_drive, args=(token,), daemon=True).start()
        threading.Thread(target=_sync_palash_image_drive, args=(token,), daemon=True).start()
        return jsonify({'ok': False, 'error': f'חסר: {", ".join(missing)}'}), 400

    cand['submitted']    = True
    cand['submitted_at'] = datetime.now().isoformat()
    _save_palash_candidates(candidates)
    threading.Thread(target=_sync_palash_drive_file, args=(token,), daemon=True).start()
    threading.Thread(target=_sync_palash_communique_drive, args=(token,), daemon=True).start()
    threading.Thread(target=_sync_palash_image_drive, args=(token,), daemon=True).start()
    return jsonify({'ok': True})


def _fetch_youtube_url(label):
    """Use yt-dlp to find the first YouTube video ID for a song label. Returns full URL or None."""
    try:
        r = subprocess.run(
            ['yt-dlp', '--flat-playlist', '--print', 'id', f'ytsearch1:{label}'],
            capture_output=True, text=True, timeout=15,
        )
        vid_id = r.stdout.strip().split('\n')[0]
        if vid_id and 5 <= len(vid_id) <= 12:
            return f'https://www.youtube.com/watch?v={vid_id}'
    except Exception as e:
        print(f'[YT-Fetch] Error for "{label}": {e}', flush=True)
    return None


def _fill_missing_youtube_urls(poll_id):
    """Background task: fetch YouTube URLs for any songs in the poll that are missing one."""
    import time as _time
    polls = _load_polls()
    poll  = next((p for p in polls if p['id'] == poll_id), None)
    if not poll:
        return
    updated = 0
    for s in poll.get('songs', []):
        if s.get('youtube_url'):
            continue
        url = _fetch_youtube_url(s['label'])
        if url:
            s['youtube_url'] = url
            print(f'[YT-Fetch] {s["label"][:40]} -> {url}', flush=True)
            updated += 1
        _time.sleep(0.5)
    if updated:
        polls_all = _load_polls()
        for p in polls_all:
            if p['id'] == poll_id:
                p['songs'] = poll['songs']
                break
        _save_polls(polls_all)
        print(f'[YT-Fetch] Updated {updated} YouTube URLs for poll {poll_id}', flush=True)


@app.route('/api/polls/weekly-renew', methods=['POST'])
def api_polls_weekly_renew():
    """Admin: close current poll and open next week's poll (top-20 + next_palash)."""
    if _mitsad_on_hold():
        return jsonify({'error': 'Mitsad is currently on hold'}), 423
    import secrets as _sec2
    from datetime import timezone, timedelta as _td2

    polls = _load_polls()
    if not polls:
        return jsonify({'error': 'no polls found'}), 404

    # Find most recent poll by closes_at
    def _parse_dt2(s):
        try:
            return datetime.fromisoformat(s)
        except Exception:
            return datetime.min.replace(tzinfo=timezone.utc)

    old_poll = max(polls, key=lambda p: _parse_dt2(p.get('closes_at', '')))

    # Compute vote tally for old poll
    votes = _load_poll_votes()
    tally = {s['id']: 0 for s in old_poll['songs']}
    for v in votes:
        if v.get('poll_id') == old_poll['id']:
            for sid in (v.get('song_ids') or v.get('choices') or []):
                if sid in tally:
                    tally[sid] += 1

    # Sort songs by votes descending with stable tiebreak (persisted per-poll)
    _tb_order = _get_tiebreak_order(old_poll)
    ranked = sorted(old_poll['songs'],
                    key=lambda s: (-tally[s['id']], _tb_order.get(s['id'], 0.5)))

    # Top 20 become new matzad
    new_matzad = ranked[:20]

    # Palash songs for next week
    next_palash_labels = [
        s.strip() for s in (old_poll.get('next_palash') or [])
        if isinstance(s, str) and s.strip()
    ][:5]
    next_palash_emails = (old_poll.get('next_palash_emails') or [])[:5]
    while len(next_palash_emails) < len(next_palash_labels):
        next_palash_emails.append('')

    # Old song_weeks and prev_positions references
    old_song_weeks = old_poll.get('song_weeks') or {}
    # Track which old song IDs were palash — they get week=1 when entering matzad
    old_palash_ids = {s['id'] for s in old_poll.get('songs', []) if s.get('group') == 'palash'}
    # Songs that were matzad but didn't make the new top-20 are "leaving the chart".
    # They cannot return as palash; if mistakenly placed there, reset their weeks to 0.
    new_matzad_old_ids = {s['id'] for s in new_matzad}
    old_leaving_ids = {
        s['id'] for s in old_poll.get('songs', [])
        if s.get('group') == 'matzad' and s['id'] not in new_matzad_old_ids
    }

    # Build rank map: old_id -> rank_in_current_week (1-based int for all songs)
    old_rank_map = {}
    for i, s in enumerate(ranked[:20]):
        old_rank_map[s['id']] = i + 1

    # Build new songs, prev_positions, song_weeks
    new_songs = []
    new_prev_positions = {}
    new_song_weeks = {}

    for i, s in enumerate(new_matzad):
        new_id = f's{i + 1:02d}'
        new_songs.append({
            'id':          new_id,
            'group':       'matzad',
            'slot':        i + 1,
            'label':       s['label'],
            'spotify_url': s.get('spotify_url'),
            'youtube_url': s.get('youtube_url'),
        })
        prev_pos = old_rank_map.get(s['id'])
        if prev_pos is not None:
            new_prev_positions[new_id] = prev_pos
        # If not in map: brand-new song (prev absent = 'new' on results page)
        if s['id'] in old_palash_ids:
            # Palash graduate. The OLD poll is its *graduation chart* — the chart on
            # which it won the palash vote — and that counts as WEEK 1 (even if that
            # week was skipped/never aired). So this, its first chart as a member, is
            # WEEK 2. Subsequent weeks increment normally (2→3→4…).
            new_song_weeks[new_id] = 2
        elif s['id'] not in old_song_weeks:
            new_song_weeks[new_id] = 0          # brand-new song: 0 weeks
        else:
            new_song_weeks[new_id] = old_song_weeks[s['id']] + 1

    _next_palash_candidates = {
        c.get('slot_index'): c for c in _load_palash_candidates()
        if c.get('poll_id') == old_poll['id']
    }
    for i, label in enumerate(next_palash_labels):
        new_id = f's{21 + i:02d}'
        _cand = _next_palash_candidates.get(i)
        new_songs.append({
            'id':          new_id,
            'group':       'palash',
            'slot':        i + 1,
            'label':       label,
            'email':       next_palash_emails[i] if i < len(next_palash_emails) else '',
            'spotify_url': (_cand.get('spotify_url') if _cand else None) or None,
            'youtube_url': (_cand.get('youtube_url') if _cand else None) or None,
        })
        # Palash: carry over old week count if song was previously on the chart,
        # otherwise 0. Never increment — palash weeks don't count toward the total.
        # Exception: if the song is found in old_leaving_ids (dropped out of the matzad
        # this week), it cannot re-enter as palash — reset weeks to 0.
        _old_palash_song = next((s for s in old_poll.get('songs', []) if s.get('label') == label), None)
        if _old_palash_song and _old_palash_song['id'] not in old_leaving_ids:
            new_song_weeks[new_id] = old_song_weeks.get(_old_palash_song['id']) or 0
        else:
            new_song_weeks[new_id] = 0

    # Next Tuesday 19:00 Israel time (UTC+3)
    israel_tz = timezone(_td2(hours=3))
    now_israel = datetime.now(israel_tz)
    days_until_tue = (1 - now_israel.weekday()) % 7
    if days_until_tue == 0:
        days_until_tue = 7  # Already Tuesday → next Tuesday
    next_tue = (now_israel + _td2(days=days_until_tue)).replace(
        hour=19, minute=0, second=0, microsecond=0)
    closes_at_str = next_tue.strftime('%Y-%m-%dT%H:%M:%S+03:00')
    opens_at_str  = now_israel.strftime('%Y-%m-%dT%H:%M:%S+03:00')

    # Close old poll
    old_poll['open']      = False
    old_poll['closed_at'] = opens_at_str

    # Create new poll — chart number = highest NON-SKIPPED chart number + 1.
    # Using max() over all real (non-skipped) polls instead of old_num+1 makes the
    # numbering skip-safe: a skipped week (poll flagged 'skipped') never consumes a
    # chart number, so the sequence stays continuous with what actually aired.
    import re as _re
    old_title   = old_poll.get('title', 'מצעד הרוק הישראלי השבועי של רדיו זה רוק 306')
    _chart_nums = []
    for _p in polls:
        if _p.get('skipped'):
            continue
        _m = _re.search(r'(\d{3,})', _p.get('title', ''))
        if _m:
            _chart_nums.append(int(_m.group(1)))
    if _chart_nums:
        new_num = max(_chart_nums) + 1
    else:
        old_num_m = _re.search(r'(\d{3,})', old_title)
        new_num   = (int(old_num_m.group(1)) + 1) if old_num_m else ''
    # Date = next Thursday (the broadcast date for this new poll)
    next_thursday = now_israel + _td2(days=7)
    new_date    = next_thursday.strftime('%d/%m/%Y')
    # Replace old number and date in title
    new_title   = _re.sub(r'\d{3,}', str(new_num), old_title, count=1)
    new_title   = _re.sub(r'\d{2}/\d{2}/\d{4}', new_date, new_title)
    if not _re.search(r'\d{2}/\d{2}/\d{4}', old_title):
        new_title = new_title.rstrip() + f' — {new_date}'

    new_poll_id = _sec2.token_urlsafe(12)
    new_poll = {
        'id':             new_poll_id,
        'title':          new_title,
        'matzad_show_id': None,
        'songs':          new_songs,
        'max_votes':      old_poll.get('max_votes', 5),
        'open':           True,
        'opens_at':       opens_at_str,
        'closes_at':      closes_at_str,
        'created_at':     opens_at_str,
        'closed_at':      None,
        'prev_positions': new_prev_positions,
        'song_weeks':     new_song_weeks,
        'staff':          old_poll.get('staff', ''),
        'next_palash':    [],
    }

    polls.append(new_poll)
    _save_polls(polls)

    # ── Snapshot: freeze old poll results for public results page ────────────
    threading.Thread(target=_take_public_snapshot, daemon=True).start()

    # ── Update WP vote button to new poll URL ────────────────────────────────
    def _update_wp_vote_snippet(pid):
        try:
            vote_url  = f"{ZEROCK_PUBLIC_URL}/poll/{pid}"
            php_code  = (
                "add_action('wp_footer', function() {\n"
                "    if (!is_page('rock-chart')) return;\n"
                "    echo '<script>\n"
                "(function(){\n"
                '    var btn = document.querySelector("a.chart-top-button");\n'
                f'    if (btn) {{ btn.href = "{vote_url}"; }}\n'
                "})();\n"
                "</script>';\n"
                "});"
            )
            auth_wp  = (WP_USERNAME, WP_APP_PASS)
            hdrs     = {'Content-Type': 'application/json'}
            r1 = _requests.patch(
                f"{WP_REST_BASE}/code-snippets/v1/snippets/55",
                json={'code': php_code, 'scope': 'front-end'},
                auth=auth_wp, headers=hdrs, timeout=15
            )
            _requests.post(
                f"{WP_REST_BASE}/code-snippets/v1/snippets/55/activate",
                auth=auth_wp, headers=hdrs, timeout=15
            )
            print(f"[WeeklyRenew] WP vote snippet updated → {vote_url} ({r1.status_code})", flush=True)
        except Exception as e:
            print(f"[WeeklyRenew] WP snippet update failed: {e}", flush=True)
    threading.Thread(target=_update_wp_vote_snippet, args=(new_poll_id,), daemon=True).start()

    # ── Palash songs that entered the top-20 this week ───────────────────────
    palash_entered_top20 = []
    for rank_idx, s in enumerate(ranked[:20]):
        if s.get('group') == 'palash' and s.get('email'):
            palash_entered_top20.append({
                'label':    s['label'],
                'email':    s['email'],
                'new_rank': rank_idx + 1,
            })
    # (chart-entry emails are sent by the Thursday 15:00 scheduler, not here)

    # ── Send invite emails to previous voters + palash artists ───────────────
    _old_poll_snapshot = dict(old_poll)  # capture before anything mutates it
    _palash_invite_emails = [s['email'] for s in new_songs[20:] if s.get('email')]
    threading.Thread(
        target=_send_weekly_vote_invites,
        args=(_old_poll_snapshot, new_poll_id),
        kwargs={'extra_emails': _palash_invite_emails},
        daemon=True,
    ).start()

    # ── Spotify playlist auto-update DISABLED (2026-06) ───────────────────────
    # Spotify gated the add/remove/replace-playlist-items endpoint behind
    # Extended Quota Mode (org-only, 250k+ MAU), so the API returns 403 for
    # this app. Playlists are now maintained MANUALLY. Do not re-enable without
    # a working write path (e.g. sp_dc web-player token).
    print("[WeeklyRenew] Spotify playlist auto-update is disabled — update playlists manually", flush=True)

    # Send welcome emails to Palash artists (new entrants to the voting section)
    threading.Thread(
        target=_send_palash_welcome_emails,
        args=(new_songs[20:],),
        daemon=True,
    ).start()

    threading.Thread(
        target=_fill_missing_youtube_urls,
        args=(new_poll_id,),
        daemon=True,
    ).start()

    return jsonify({
        'ok':                  True,
        'old_poll_id':         old_poll['id'],
        'new_poll_id':         new_poll_id,
        'new_closes_at':       closes_at_str,
        'matzad_songs':        [s['label'] for s in new_songs[:20]],
        'palash_songs':        [s['label'] for s in new_songs[20:]],
        'palash_entered_top20': palash_entered_top20,
    })


# ── Spotify OAuth one-time setup ──────────────────────────────────────────────

@app.route('/api/spotify/auth')
def api_spotify_auth():
    """Redirect to Spotify authorization page (one-time admin setup)."""
    if not SPOTIFY_CLIENT_ID:
        return 'SPOTIFY_CLIENT_ID not configured', 500
    import urllib.parse
    params = urllib.parse.urlencode({
        'client_id':     SPOTIFY_CLIENT_ID,
        'response_type': 'code',
        'redirect_uri':  f"{ZEROCK_PUBLIC_URL}/api/spotify/callback",
        'scope':         'playlist-modify-public playlist-modify-private',
        'show_dialog':   'true',
    })
    return redirect(f'https://accounts.spotify.com/authorize?{params}')


@app.route('/api/spotify/callback')
def api_spotify_callback():
    """Receive Spotify OAuth callback and display the refresh token."""
    import base64, urllib.request, urllib.parse
    code  = request.args.get('code')
    error = request.args.get('error')
    if error or not code:
        return f'Spotify auth error: {error}', 400
    if not SPOTIFY_CLIENT_ID or not SPOTIFY_CLIENT_SECRET:
        return 'Spotify credentials not configured', 500
    try:
        creds = base64.b64encode(f"{SPOTIFY_CLIENT_ID}:{SPOTIFY_CLIENT_SECRET}".encode()).decode()
        data  = urllib.parse.urlencode({
            'grant_type':   'authorization_code',
            'code':          code,
            'redirect_uri':  f"{ZEROCK_PUBLIC_URL}/api/spotify/callback",
        }).encode()
        req = urllib.request.Request(
            'https://accounts.spotify.com/api/token',
            data=data,
            headers={
                'Authorization': f'Basic {creds}',
                'Content-Type':  'application/x-www-form-urlencoded',
            },
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            payload = json.loads(r.read())
        refresh_token = payload.get('refresh_token', '(none returned)')
        return (
            f"<pre style='font-size:18px;padding:24px'>"
            f"✅ Spotify OAuth success!\n\n"
            f"Add this to your start script:\n\n"
            f"export SPOTIFY_REFRESH_TOKEN={refresh_token}\n\n"
            f"Then restart the radio service.\n</pre>"
        )
    except Exception as e:
        return f'Spotify token exchange failed: {e}', 500


@app.route('/api/poll/<poll_id>/send-code', methods=['POST'])
def api_poll_send_code(poll_id):
    """Public: send 6-digit email verification code."""
    polls = _load_polls()
    poll  = next((p for p in polls if p['id'] == poll_id), None)
    if not poll:
        return jsonify({'error': 'invalid poll'}), 404
    if not _poll_is_open(poll, datetime.now()):
        return jsonify({'error': 'ההצבעה סגורה'}), 403

    data  = request.get_json(silent=True) or {}
    email = (data.get('email') or '').strip().lower()
    if not email or '@' not in email or '.' not in email.split('@')[-1]:
        return jsonify({'error': 'כתובת מייל לא תקינה'}), 400
    if _is_unsubscribed(email):
        return jsonify({'error': 'כתובת מייל זו אינה רשאית להצביע'}), 403
    if not _domain_has_mx(email):
        return jsonify({'error': 'כתובת המייל אינה קיימת. נא להזין כתובת מייל תקינה.'}), 400

    # Reject if already voted with this email
    votes = _load_poll_votes()
    if any(v['poll_id'] == poll_id and v.get('email', '').lower() == email for v in votes):
        return jsonify({'error': 'כבר הצבעת בסקר זה עם כתובת מייל זו'}), 409

    now = datetime.now()
    import random as _rand, secrets as _sec
    with _poll_codes_lock:
        codes = _load_poll_codes()
        # Rate-limit: max 3 send-code requests per email per poll per hour
        recent = [c for c in codes
                  if c['poll_id'] == poll_id and c['email'] == email
                  and datetime.fromisoformat(c['created_at']) > now - timedelta(hours=1)]
        if len(recent) >= 3:
            return jsonify({'error': 'יותר מדי בקשות. נסה שוב בעוד שעה'}), 429
        # Invalidate previous unverified codes for this email+poll
        codes = [c for c in codes
                 if not (c['poll_id'] == poll_id and c['email'] == email and not c.get('verified'))]
        code = f"{_rand.randint(0, 999999):06d}"
        codes.append({
            'poll_id':    poll_id,
            'email':      email,
            'code':       code,
            'created_at': now.isoformat(),
            'expires_at': (now + timedelta(minutes=10)).isoformat(),
            'verified':   False,
            'token':      None,
        })
        _save_poll_codes(codes)

    try:
        threading.Thread(target=_send_poll_verification_email,
                         args=(email, code, poll['title']), daemon=True).start()
    except Exception as e:
        print(f"[Poll] Email thread error: {e}", flush=True)
        return jsonify({'error': 'שגיאה בשליחת המייל. נסה שוב'}), 500
    return jsonify({'ok': True})


@app.route('/api/poll/<poll_id>/verify-code', methods=['POST'])
def api_poll_verify_code(poll_id):
    """Public: verify 6-digit code; return a short-lived verify_token."""
    polls = _load_polls()
    poll  = next((p for p in polls if p['id'] == poll_id), None)
    if not poll:
        return jsonify({'error': 'invalid poll'}), 404

    data  = request.get_json(silent=True) or {}
    email = (data.get('email') or '').strip().lower()
    code  = str(data.get('code') or '').strip()
    if not email or not code:
        return jsonify({'error': 'מייל וקוד נדרשים'}), 400

    now = datetime.now()
    import secrets as _sec
    with _poll_codes_lock:
        codes = _load_poll_codes()
        entry = next((c for c in codes
                      if c['poll_id'] == poll_id and c['email'] == email
                      and not c.get('verified') and not c.get('vote_submitted')), None)
        if not entry:
            return jsonify({'error': 'לא נמצא קוד. שלח קוד חדש'}), 400
        if datetime.fromisoformat(entry['expires_at']) < now:
            return jsonify({'error': 'הקוד פג תוקף. שלח קוד חדש'}), 400
        if entry['code'] != code:
            return jsonify({'error': 'קוד שגוי'}), 400
        token = _sec.token_urlsafe(24)
        entry['verified']    = True
        entry['token']       = token
        entry['verified_at'] = now.isoformat()
        _save_poll_codes(codes)

    return jsonify({'ok': True, 'verify_token': token})


@app.route('/api/poll/<poll_id>/vote', methods=['POST'])
def api_poll_vote(poll_id):
    """Public: submit a ballot of exactly 5 song_ids.
    Requires a verify_token obtained via send-code → verify-code (6-digit email
    2FA). Thank-you email still sent in background; bounces auto-flag the vote."""
    polls = _load_polls()
    poll  = next((p for p in polls if p['id'] == poll_id), None)
    if not poll:
        return jsonify({'error': 'invalid poll'}), 404
    now = datetime.now()
    if not _poll_is_open(poll, now):
        try:
            opens = datetime.fromisoformat(poll.get('opens_at') or '')
            if now < opens:
                return jsonify({'error': 'ההצבעה עדיין לא נפתחה'}), 403
        except Exception:
            pass
        return jsonify({'error': 'ההצבעה סגורה'}), 403

    data       = request.get_json(silent=True) or {}
    song_ids   = data.get('song_ids') or []
    email      = (data.get('email') or '').strip().lower()
    voter_name = (data.get('name') or '').strip()[:120]

    if not email or '@' not in email or '.' not in email.split('@')[-1]:
        return jsonify({'error': 'כתובת מייל לא תקינה'}), 400
    if _is_unsubscribed(email):
        return jsonify({'error': 'כתובת מייל זו אינה רשאית להצביע'}), 403
    if not _domain_has_mx(email):
        return jsonify({'error': 'כתובת המייל אינה קיימת. נא להזין כתובת מייל תקינה.'}), 400
    if not voter_name:
        return jsonify({'error': 'שם נדרש'}), 400

    # ── Email verification (6-digit code 2FA) ─────────────────────────────────
    verify_token = (data.get('verify_token') or '').strip()
    if not verify_token:
        return jsonify({'error': 'נדרש אימות מייל — שלח קוד ואמת אותו לפני שליחת ההצבעה'}), 403
    with _poll_codes_lock:
        _codes = _load_poll_codes()
        _code_entry = next((c for c in _codes
                            if c['poll_id'] == poll_id and c['email'] == email
                            and c.get('verified') and c.get('token') == verify_token
                            and not c.get('vote_submitted')), None)
        if not _code_entry:
            return jsonify({'error': 'אימות המייל נכשל או שפג תוקפו. שלח קוד חדש'}), 403
        try:
            if datetime.fromisoformat(_code_entry.get('verified_at', '')) < now - timedelta(minutes=30):
                return jsonify({'error': 'פג תוקף האימות. שלח קוד חדש'}), 403
        except (ValueError, TypeError):
            return jsonify({'error': 'אימות המייל נכשל. שלח קוד חדש'}), 403

    # ── Validate song selection ───────────────────────────────────────────────
    if not isinstance(song_ids, list):
        return jsonify({'error': 'song_ids must be a list'}), 400
    n_required = poll.get('max_votes', 5)
    if len(song_ids) != n_required:
        return jsonify({'error': f'יש לבחור בדיוק {n_required} שירים'}), 400
    if len(set(song_ids)) != len(song_ids):
        return jsonify({'error': 'בחירות כפולות'}), 400
    valid_ids = {s['id'] for s in poll['songs']}
    if any(sid not in valid_ids for sid in song_ids):
        return jsonify({'error': 'מזהה שיר לא תקין'}), 400

    # ── Dedup: one vote per email per poll ────────────────────────────────────
    ip = (request.headers.get('X-Forwarded-For', '').split(',')[0].strip()
          or request.remote_addr or '')
    import secrets as _sec_vote
    vote_id = _sec_vote.token_urlsafe(12)
    with _votes_lock:
        votes = _load_poll_votes()
        if any(v['poll_id'] == poll_id and v.get('email', '').lower() == email for v in votes):
            return jsonify({'error': 'התקבלה כבר הצבעה מכתובת מייל זו. ניתן להצביע רק פעם אחת מכל מייל. תודה.'}), 409
        votes.append({
            'id':       vote_id,
            'poll_id':  poll_id,
            'email':    email,
            'name':     voter_name,
            'song_ids': song_ids,
            'ip':       ip,
            'ua':       (request.headers.get('User-Agent') or '')[:200],
            'voted_at': datetime.now().isoformat(),
            'status':   'pending',
        })
        _save_poll_votes(votes)

    # Consume the verification token (single-use)
    with _poll_codes_lock:
        _codes = _load_poll_codes()
        for c in _codes:
            if (c['poll_id'] == poll_id and c['email'] == email
                    and c.get('token') == verify_token):
                c['vote_submitted'] = True
        _save_poll_codes(_codes)

    # Send thank-you email in background (flags vote on sync bounce)
    threading.Thread(
        target=_send_vote_thankyou_email,
        args=(vote_id, email, voter_name, poll.get('title', 'מצעד הרוק')),
        daemon=True,
    ).start()

    resp = jsonify({'ok': True})
    resp.set_cookie(f'voted_{poll_id}', '1', max_age=90*86400, samesite='Lax')
    print(f"[Poll] Vote {vote_id} received for {poll_id} from {email} / {ip}", flush=True)
    return resp


# ─── Auto-generate next chart from poll votes ────────────────────────────────

def _compute_next_chart(poll_id):
    """From poll votes, build the next matzad chart (top-20 ranking + badge highlights).

    Rules (per user spec):
      • New entry (was in last week's פל״ש, now in 1–20)         → 'knisa_new'
      • Highest-placed new entry                                  → 'knisa'
      • Biggest decline (delta < 0) among matzad-origin songs     → 'yerida'
      • Biggest improvement (delta > 0) among matzad-origin songs → 'aliya'
        (delta = old_slot − new_slot; positive = moved up toward #1)

    Returns (result_dict, error_str_or_None).
    """
    polls = _load_polls()
    poll  = next((p for p in polls if p['id'] == poll_id), None)
    if not poll:
        return None, 'poll not found'

    schedule = load_schedule()
    src_id   = poll.get('matzad_show_id')
    src_show = next((s for s in schedule if s.get('id') == src_id), None)
    if not src_show:
        return None, 'source matzad episode no longer exists'

    # Tally votes
    all_votes = [v for v in _load_poll_votes() if v['poll_id'] == poll_id]
    tally = {s['id']: 0 for s in poll['songs']}
    for v in all_votes:
        for sid in (v.get('song_ids') or []):
            if sid in tally:
                tally[sid] += 1

    # Map song id → file path from the source episode (so we can reuse audio)
    file_map = {}
    src_pl_files = src_show.get('playlist_files') or []
    src_pl_slots = src_show.get('playlist_slots') or []
    for i, f in enumerate(src_pl_files):
        slot = src_pl_slots[i] if i < len(src_pl_slots) else (i + 1)
        file_map[f'm{slot}'] = f
    src_pa_files = src_show.get('palash_files') or []
    for i, f in enumerate(src_pa_files):
        file_map[f'p{i+1}'] = f

    # Sort by votes desc, with deterministic tiebreaker:
    #   1. more votes wins
    #   2. matzad-origin ranks above palash-origin (established song wins tie)
    #   3. lower original slot wins (slot #1 above slot #20; palash 1 above palash 5)
    def sort_key(s):
        return (
            -tally[s['id']],
            0 if s.get('group') == 'matzad' else 1,
            s.get('slot') or 99,
        )
    sorted_songs = sorted(poll['songs'], key=sort_key)
    top_20 = sorted_songs[:20]

    # Build per-position entries
    ranking = []
    for new_pos, s in enumerate(top_20, start=1):
        entry = {
            'new_slot':    new_pos,                              # 1 = top
            'song_id':     s['id'],
            'label':       s['label'],
            'votes':       tally[s['id']],
            'old_group':   s.get('group'),
            'old_slot':    s.get('slot') if s.get('group') == 'matzad' else None,
            'palash_idx':  s.get('slot') if s.get('group') == 'palash' else None,
            'delta':       None,
            'badges':      [],
            'source_file': file_map.get(s['id']),
            'spotify_url': s.get('spotify_url'),
        }
        if s.get('group') == 'matzad' and s.get('slot'):
            entry['delta'] = s['slot'] - new_pos
        ranking.append(entry)

    # Highlight computations
    new_entries = [e for e in ranking if e['old_group'] == 'palash']
    knisa_new_ids = [e['song_id'] for e in new_entries]
    knisa_id  = min(new_entries, key=lambda e: e['new_slot'])['song_id'] if new_entries else None

    matzad_origin = [e for e in ranking if e['old_group'] == 'matzad' and e['delta'] is not None]
    aliya_id  = None
    yerida_id = None
    if matzad_origin:
        best_up   = max(matzad_origin, key=lambda e: e['delta'])
        worst_dn  = min(matzad_origin, key=lambda e: e['delta'])
        if best_up['delta']  > 0: aliya_id  = best_up['song_id']
        if worst_dn['delta'] < 0: yerida_id = worst_dn['song_id']

    # Apply badges to ranking (knisa & knisa_new can both apply to same song)
    for e in ranking:
        if e['song_id'] in knisa_new_ids: e['badges'].append('knisa_new')
        if e['song_id'] == knisa_id:      e['badges'].append('knisa')
        if e['song_id'] == aliya_id:      e['badges'].append('aliya')
        if e['song_id'] == yerida_id:     e['badges'].append('yerida')

    return {
        'poll_id':         poll_id,
        'poll_title':      poll.get('title'),
        'source_show_id':  src_id,
        'total_voters':    len(all_votes),
        'ranking':         ranking,
        'highlights': {
            'knisa_new': knisa_new_ids,
            'knisa':     knisa_id,
            'aliya':     aliya_id,
            'yerida':    yerida_id,
        },
    }, None


@app.route('/api/poll/<poll_id>/next-chart')
def api_poll_next_chart(poll_id):
    """Admin: preview the auto-computed next chart from a poll's votes."""
    result, err = _compute_next_chart(poll_id)
    if err:
        return jsonify({'error': err}), 404
    return jsonify(result)


@app.route('/api/matzad-chart/create-from-poll', methods=['POST'])
def api_matzad_chart_create_from_poll():
    """Admin: create a new matzad schedule entry from a poll's results.

    Multipart form:
      poll_id      — required
      manual_date  — optional YYYY-MM-DD; otherwise next Thursday
      palash_0..palash_4 — 5 NEW פל״ש song uploads (required)
    """
    if _mitsad_on_hold():
        return jsonify({'error': 'Mitsad is currently on hold'}), 423
    poll_id     = (request.form.get('poll_id')     or '').strip()
    manual_date = (request.form.get('manual_date') or '').strip()
    if not poll_id:
        return jsonify({'error': 'poll_id required'}), 400

    chart, err = _compute_next_chart(poll_id)
    if err:
        return jsonify({'error': err}), 404
    if len(chart['ranking']) < 20:
        return jsonify({'error': f"chart has only {len(chart['ranking'])} songs (need 20)"}), 400

    # Verify all top-20 entries have a resolvable source file (sanity check)
    missing = [e['song_id'] for e in chart['ranking'] if not e['source_file']]
    if missing:
        return jsonify({'error': f'source files missing for: {", ".join(missing)}'}), 400

    # Collect 5 new פל״ש uploads
    palash_raw = []
    for i in range(5):
        pf = request.files.get(f'palash_{i}')
        if not pf or not pf.filename:
            return jsonify({'error': f'palash_{i} file is required'}), 400
        palash_raw.append(pf)

    # Resolve broadcast date — matzad_harok config says Thursday 13:00
    show_cfg = next((s for s in SHOW_SCHEDULE if s['key'] == 'matzad_harok'), None)
    if not show_cfg:
        return jsonify({'error': 'matzad show config not found'}), 500
    if manual_date:
        try:
            broadcast_dt = datetime.strptime(manual_date, '%Y-%m-%d')
            h, m = map(int, show_cfg['time'].split(':'))
            broadcast_dt = broadcast_dt.replace(hour=h, minute=m)
        except Exception:
            return jsonify({'error': 'invalid manual_date (YYYY-MM-DD)'}), 400
    else:
        broadcast_dt = _next_broadcast_dt(show_cfg)
        if not broadcast_dt:
            return jsonify({'error': 'could not determine next broadcast date'}), 500

    # Duplicate guard (same as api_add_show)
    bcast_iso = broadcast_dt.isoformat()
    existing = load_schedule()
    dup = next((e for e in existing
                if e.get('show_key') == 'matzad_harok'
                and e.get('scheduled_time') == bcast_iso
                and not e.get('is_rerun')), None)
    if dup:
        return jsonify({'error': f'a matzad episode is already scheduled for {bcast_iso}'}), 409

    upload_dt = _calc_upload_dt(broadcast_dt, show_cfg)
    rerun_dt  = _calc_rerun_dt(broadcast_dt, show_cfg)
    name      = _show_label(show_cfg)
    show_id   = str(int(time.time() * 1000))

    # Copy each top-20 source file to a new path with the new show_id prefix.
    # This decouples the new chart from the source episode's lifecycle.
    import shutil as _shutil
    playlist_paths  = []
    playlist_slots  = []   # 1-based slot numbers in the new chart
    playlist_badges = []   # per-index list of badge keys (index 0 = slot #1)
    for e in chart['ranking']:
        slot_idx = e['new_slot'] - 1                      # 0-based: slot #1 → idx 0
        src_path = e['source_file']
        safe_name = "".join(c if c.isalnum() or c in ' _-.' else '_'
                            for c in os.path.basename(src_path))
        # Strip any old show_id prefix to keep names tidy
        import re as _re
        safe_name = _re.sub(r'^\d+_p[la]\d+_', '', safe_name)
        fname = f"{show_id}_pl{slot_idx:02d}_{safe_name}"
        new_path = os.path.join(LOCAL_TEMP, fname)
        try:
            _shutil.copy2(src_path, new_path)
        except Exception as ex:
            return jsonify({'error': f'failed to copy source file for slot #{e["new_slot"]}: {ex}'}), 500
        playlist_paths.append(new_path)
        playlist_slots.append(e['new_slot'])
        playlist_badges.append(list(e['badges']))   # copy

    # playlist_badges is currently in new_slot order (slot #1 first).
    # Existing format expects index 0 = slot #1, which matches — good.

    # Save the 5 new פל״ש files
    palash_paths = []
    for idx, pf in enumerate(palash_raw):
        safe_name = "".join(c if c.isalnum() or c in ' _-.' else '_'
                            for c in os.path.basename(pf.filename))
        fname = f"{show_id}_pa{idx:02d}_{safe_name}"
        lpath = os.path.join(LOCAL_TEMP, fname)
        pf.save(lpath)
        palash_paths.append(lpath)

    all_tracks = playlist_paths + palash_paths
    show = {
        'id':              show_id,
        'name':            name,
        'show_key':        'matzad_harok',
        'broadcaster':     show_cfg.get('broadcaster', ''),
        'mode':            'queue_only',
        'episode_num':     '',
        'description':     f'Auto-generated from poll: {chart.get("poll_title") or poll_id}',
        'scheduled_time':  broadcast_dt.isoformat(),
        'upload_time':     upload_dt.isoformat() if upload_dt else None,
        'rerun_time':      rerun_dt.isoformat()  if rerun_dt  else None,
        'file_path':       all_tracks[0],
        'nas_path':        all_tracks[0],
        'nas_ready':       True,
        'albums':          None,
        'playlist_files':  playlist_paths,
        'playlist_slots':  playlist_slots,
        'playlist_badges': playlist_badges,
        'palash_files':    palash_paths,
        'files':           all_tracks,
        'original_name':   f'20 מקום + 5 פל״ש (auto from poll {poll_id})',
        'triggered':       False,
        'rerun_scheduled': False,
        'upload_done':     False,
        'is_rerun':        False,
        'added_at':        datetime.now().isoformat(),
        'auto_from_poll':  poll_id,
    }
    with _schedule_lock:
        sched = load_schedule()
        sched.append(show)
        rerun = _make_rerun_entry(show)
        if rerun:
            sched.append(rerun)
            show['rerun_scheduled'] = True
        save_schedule(sched)

    # No board sync: matzad is a fixed-day show already on the static weekly grid;
    # the board is a weekly snapshot (refreshed Saturday midnight).
    print(f"[NextChart] Auto-created matzad episode {show_id} from poll {poll_id} for {bcast_iso}", flush=True)
    threading.Thread(target=_cleanup_dropped_palash_chart_images, args=(poll_id, chart), daemon=True).start()
    return jsonify({'ok': True, 'show': show, 'chart': chart})


# ─── Al HaRoker — monthly invite emails ───────────────────────────────────────

def _send_monthly_invite_email(subscriber, next_year, next_month):
    """Send a single monthly invite email to one subscriber."""
    if not SMTP_USER or not SMTP_PASS:
        print(f"[AlHaRoker] SMTP not configured — skipping invite to {subscriber['email']}", flush=True)
        return
    try:
        month_name = _HEB_MONTHS[next_month]
        link       = f"{ZEROCK_PUBLIC_URL}/al-haroker-schedule/{next_year}/{next_month}"
        unsub_url  = f"{ZEROCK_PUBLIC_URL}/unsubscribe/{_get_unsubscribe_token(subscriber['email'])}"

        body_plain = (
            f"היי רוקרים ורוקריות,\n\n"
            f"מוזמנים להרשם לעריכת על הרוקר ב\u05f4רדיו זה רוק\u05f4!!!\n"
            f"הנה הלינק:\n{link}\n\n"
            f"בגלל עומס הבקשות, המערכת מאפשרת רישום אחד כל חודש.\n\n"
            f"Keep on Rockin' !!!\n"
            f"צוות רדיו זה רוק\n\n"
            f"לביטול הרשמה: {unsub_url}"
        )
        body_html = (
            '<div dir="rtl" style="font-family:Arial,sans-serif;font-size:16px;'
            'color:#222;line-height:1.8">'
            '<p>היי רוקרים ורוקריות,</p>'
            f'<p>מוזמנים להרשם לעריכת על הרוקר ב<strong>״רדיו זה רוק״</strong>!!!</p>'
            '<p>הנה הלינק:</p>'
            f'<p style="margin:22px 0">'
            f'<a href="{link}" style="background:#e63946;color:#fff;padding:13px 26px;'
            f'text-decoration:none;border-radius:6px;font-weight:bold;font-size:15px">'
            f'🎙️ הרשמה לחודש {month_name}'
            '</a></p>'
            f'<p style="color:#888;font-size:13px">'
            f'לא עובד הכפתור? העתק לדפדפן:<br>'
            f'<a href="{link}" style="color:#e63946">{link}</a></p>'
            '<hr style="border:none;border-top:1px solid #ddd;margin:20px 0">'
            '<p>בגלל עומס הבקשות, המערכת מאפשרת רישום אחד כל חודש.</p>'
            '<p>Keep on Rockin\' !!!<br><strong>צוות רדיו זה רוק</strong></p>'
            f'<p style="text-align:center;margin-top:20px">'
            f'<a href="{unsub_url}" style="color:#bbb;font-size:12px;text-decoration:none">'
            'הסר אותי מרשימת התפוצה</a></p>'
            '</div>'
        )

        msg = MIMEMultipart('alternative')
        msg['Subject'] = f"עריכת על הרוקר לחודש {month_name}"
        msg['From']    = SMTP_FROM_ADDR
        msg['To']      = subscriber['email']
        msg.attach(MIMEText(body_plain, 'plain', 'utf-8'))
        msg.attach(MIMEText(body_html,  'html',  'utf-8'))

        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as s:
            s.ehlo()
            s.starttls()
            s.login(SMTP_USER, SMTP_PASS)
            s.sendmail(SMTP_FROM_ADDR, [subscriber['email']], msg.as_bytes())
        print(f"[AlHaRoker] Monthly invite → {subscriber['email']}", flush=True)
    except Exception as e:
        print(f"[AlHaRoker] Monthly invite error for {subscriber['email']}: {e}", flush=True)


def _do_send_monthly_invites(next_year, next_month):
    """Load subscriber list and send monthly invites to everyone."""
    try:
        with open(AL_HAROKER_SUBSCRIBERS_FILE) as f:
            subs = json.load(f)
    except Exception:
        subs = []
    # Filter out inactive and unsubscribed
    subs = [s for s in subs if s.get('active', True) and not _is_unsubscribed(s.get('email', ''))]
    if not subs:
        print("[AlHaRoker] No subscribers to notify", flush=True)
        return
    print(f"[AlHaRoker] Sending monthly invites for {_HEB_MONTHS[next_month]} "
          f"{next_year} to {len(subs)} subscribers", flush=True)
    for sub in subs:
        _send_monthly_invite_email(sub, next_year, next_month)
        time.sleep(1)   # avoid SMTP rate limits


def _start_monthly_invite_sender():
    """Background daemon: 3 days before month end, email all subscribers for next month."""
    def _run():
        while True:
            try:
                now = datetime.now()
                # Calculate last day of current month
                if now.month == 12:
                    last_day = (datetime(now.year + 1, 1, 1) - timedelta(days=1)).date()
                else:
                    last_day = (datetime(now.year, now.month + 1, 1) - timedelta(days=1)).date()

                days_remaining = (last_day - now.date()).days  # 0 = last day of month

                if days_remaining == 2:   # trigger on 3rd-to-last day of month
                    if now.month == 12:
                        next_year, next_month = now.year + 1, 1
                    else:
                        next_year, next_month = now.year, now.month + 1

                    # Guard: only send once per calendar month
                    sent_key = f"{now.year}-{now.month:02d}"
                    try:
                        with open(AL_HAROKER_MONTHLY_SENT_FILE) as f:
                            sent_data = json.load(f)
                    except Exception:
                        sent_data = {}

                    if sent_data.get('last_sent_key') != sent_key:
                        print(f"[AlHaRoker] Monthly invite triggered (3 days to month end) "
                              f"for {next_year}/{next_month}", flush=True)
                        _do_send_monthly_invites(next_year, next_month)
                        try:
                            with open(AL_HAROKER_MONTHLY_SENT_FILE, 'w') as f:
                                json.dump({'last_sent_key': sent_key,
                                           'sent_at': now.isoformat(),
                                           'sent_for': f"{next_year}-{next_month:02d}"}, f)
                        except Exception:
                            pass
            except Exception as e:
                print(f"[AlHaRoker] Monthly invite thread error: {e}", flush=True)

            # Sleep until ~10:00 AM tomorrow to re-check
            now2 = datetime.now()
            tomorrow_10 = (now2 + timedelta(days=1)).replace(
                hour=10, minute=0, second=0, microsecond=0)
            time.sleep(max((tomorrow_10 - now2).total_seconds(), 3600))

    threading.Thread(target=_run, daemon=True).start()


_start_monthly_invite_sender()


# ── Monthly Al Haroker registration link → WhatsApp groups (1st of month) ─────
def _send_al_haroker_wa_monthly(year, month):
    """Send this month's Al Haroker registration link to the listener/DJ and
    Mifgashim WhatsApp groups via the local bridge. Fire-and-forget per group."""
    url = f"{ZEROCK_PUBLIC_URL}/al-haroker-schedule/{year}/{month}"
    message = f"מוזמנות ומוזמנים להירשם לעריכת על הרוקר בתחנה\n{url}"
    for jid, gname in ((_WA_GROUP_LISTENERS_DJS, 'מאזיני ושדרני רדיו זה רוק'),
                       (_WA_GROUP_MIFGASHIM,     'מפגשים')):
        try:
            _requests.post('http://127.0.0.1:7733/send',
                           json={'to': jid, 'message': message}, timeout=10)
            print(f"[AlHaRoker-WA] Sent {year}/{month} link to {gname}", flush=True)
        except Exception as e:
            print(f"[AlHaRoker-WA] Failed to send to {gname}: {e}", flush=True)
        time.sleep(1)


def _start_al_haroker_wa_monthly_sender():
    """Background daemon: on the 1st of each month, post this month's Al Haroker
    registration link to the WhatsApp groups. Idempotent (once per calendar month
    via AL_HAROKER_WA_SENT_FILE), re-checks daily at ~10:00."""
    def _run():
        while True:
            try:
                now = datetime.now()
                if now.day == 1:
                    sent_key = f"{now.year}-{now.month:02d}"
                    try:
                        with open(AL_HAROKER_WA_SENT_FILE) as f:
                            sent_data = json.load(f)
                    except Exception:
                        sent_data = {}
                    if sent_data.get('last_sent_key') != sent_key:
                        print(f"[AlHaRoker-WA] Monthly link send triggered for "
                              f"{now.year}/{now.month}", flush=True)
                        _send_al_haroker_wa_monthly(now.year, now.month)
                        try:
                            with open(AL_HAROKER_WA_SENT_FILE, 'w') as f:
                                json.dump({'last_sent_key': sent_key,
                                           'sent_at':       now.isoformat(),
                                           'sent_for':      sent_key}, f)
                        except Exception:
                            pass
            except Exception as e:
                print(f"[AlHaRoker-WA] Monthly WA thread error: {e}", flush=True)

            now2 = datetime.now()
            tomorrow_10 = (now2 + timedelta(days=1)).replace(
                hour=10, minute=0, second=0, microsecond=0)
            time.sleep(max((tomorrow_10 - now2).total_seconds(), 3600))

    threading.Thread(target=_run, daemon=True).start()


# Disabled 2026-08-13: the Al Haroker monthly WhatsApp invite is now owned by the
# n8n workflow "Al Harocker — Monthly Registration Invite (24th)" (fires the 24th
# with NEXT month's link to 3 groups). Leaving this in-process 1st-of-month sender
# on would double-message the listener/DJ + Mifgashim groups. Manual endpoint
# /api/al-haroker-wa-send below still works if ever needed.
# _start_al_haroker_wa_monthly_sender()


@app.route('/api/al-haroker-wa-send', methods=['POST'])
def api_al_haroker_wa_send():
    """Admin: manually post this month's (or a given) Al Haroker registration link
    to the WhatsApp groups. Body (JSON, optional): {"year": 2026, "month": 7}.
    Does not touch the once-per-month guard file (safe for testing)."""
    data  = request.get_json(force=True) or {}
    now   = datetime.now()
    year  = int(data.get('year')  or now.year)
    month = int(data.get('month') or now.month)
    threading.Thread(target=_send_al_haroker_wa_monthly,
                     args=(year, month), daemon=True).start()
    return jsonify({'ok': True,
                    'message': f'Al Haroker WA link send triggered for {year}/{month}'})


@app.route('/api/al-haroker-send-invites', methods=['POST'])
def api_al_haroker_send_invites():
    """Admin: manually trigger the monthly invite send for a given next month.
    Body (JSON, optional): {"year": 2026, "month": 6}"""
    data = request.get_json(force=True) or {}
    now  = datetime.now()
    if now.month == 12:
        def_year, def_month = now.year + 1, 1
    else:
        def_year, def_month = now.year, now.month + 1
    next_year  = int(data.get('year',  def_year))
    next_month = int(data.get('month', def_month))
    threading.Thread(target=_do_send_monthly_invites,
                     args=(next_year, next_month), daemon=True).start()
    return jsonify({'ok': True, 'sending_for': f"{next_year}/{next_month}",
                    'month_name': _HEB_MONTHS[next_month]})


# =============================================================================
# NEW HEBREW RELEASES — broadcasters' inbox of incoming song demos
# -----------------------------------------------------------------------------
# Artists send their new tracks to rockzerock@gmail.com. This module:
#   1. Polls the inbox via IMAP every 5 minutes (no Seen-flag mutation, so it
#      doesn't disturb the team's actual inbox state).
#   2. Pulls audio attachments from any email seen in the last 100 days.
#   3. Saves them to NAS at /mnt/nas/Music/NewReleases/ — converts non-MP3
#      sources to MP3 via ffmpeg so broadcasters always download a uniform
#      format.
#   4. Indexes everything in new_releases.json with sender / subject / ID3
#      metadata, deduped by IMAP UID across restarts.
#   5. Renders /new-heb-releases — RTL Hebrew page with HTML5 audio player +
#      download buttons.
#   6. Cleans up entries (and their files) older than 90 days, hourly.
# =============================================================================
import imaplib
import email as _email_mod
from email.header import decode_header as _email_decode_header
from email.utils import parsedate_to_datetime as _email_parsedate

NEW_RELEASES_DIR  = "/mnt/nas/Music/NewReleases"
NEW_RELEASES_JSON = f"{RADIO_DIR}/new_releases.json"
NEW_RELEASES_TTL_DAYS = 90
NEW_RELEASES_LOOKBACK_DAYS = 100  # SINCE search window (TTL + small buffer)
NEW_RELEASES_POLL_SEC = 300       # 5 min
NEW_RELEASES_MAX_FILE_BYTES = 60 * 1024 * 1024   # 60 MB per attachment
_NR_MAX_PER_POLL = 250            # messages fetched per poll cycle (bounds the one-time re-check backlog)

_IMAP_HOST = "imap.gmail.com"
_IMAP_USER = os.environ.get('ZEROCK_SMTP_USER', '')
_IMAP_PASS = os.environ.get('ZEROCK_SMTP_PASS', '')

_AUDIO_MIMETYPES = {
    'audio/mpeg', 'audio/mp3', 'audio/wav', 'audio/x-wav', 'audio/wave',
    'audio/flac', 'audio/x-flac', 'audio/aac', 'audio/m4a', 'audio/x-m4a',
    'audio/mp4', 'audio/ogg', 'audio/x-aiff', 'audio/aiff',
}
_AUDIO_EXTENSIONS = {
    '.mp3', '.wav', '.flac', '.m4a', '.aac', '.ogg', '.aiff',
    '.aif', '.wma', '.opus',
}
# Non-audio attachment types we want to keep as downloadable "about the song" docs
_DOC_EXTENSIONS = {
    '.pdf', '.doc', '.docx', '.rtf', '.txt',
    '.jpg', '.jpeg', '.png', '.gif', '.webp',
}
NEW_RELEASES_DOCS_DIR = "/mnt/nas/Music/NewReleases/docs"
NEW_RELEASES_MAX_DOC_BYTES = 20 * 1024 * 1024   # 20 MB per doc attachment

_releases_lock = threading.Lock()
# Separate lock guarding the whole poll cycle. Without this, the background
# poller and an admin-triggered /poll-now can both load_releases() at once,
# both see the same UID as missing, and both download+save it — duplicate
# files and duplicate entries.
_nr_poll_lock  = threading.Lock()


def _nr_load():
    """Load new_releases.json — list of release dicts. Empty list on missing/corrupt."""
    try:
        with open(NEW_RELEASES_JSON, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def _nr_save(data):
    """Atomic write to new_releases.json."""
    tmp = NEW_RELEASES_JSON + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, NEW_RELEASES_JSON)


def _nr_decode_header(raw):
    """Decode an RFC 2047 MIME-encoded header (handles Hebrew Subject/From)."""
    if not raw:
        return ''
    parts = _email_decode_header(raw)
    out = []
    for txt, enc in parts:
        if isinstance(txt, bytes):
            try:
                out.append(txt.decode(enc or 'utf-8', errors='replace'))
            except (LookupError, UnicodeDecodeError):
                out.append(txt.decode('utf-8', errors='replace'))
        else:
            out.append(txt)
    return ''.join(out).strip()


def _nr_safe_filename(name):
    """Filesystem-safe filename — keep ASCII alnum, Hebrew, basic punctuation."""
    out = []
    for c in (name or ''):
        if c.isalnum() or c in ' -_.()[]':
            out.append(c)
        elif '֐' <= c <= '׿':  # Hebrew block
            out.append(c)
        else:
            out.append('_')
    cleaned = ''.join(out).strip().strip('.')
    return (cleaned[:120] or 'untitled')


def _nr_ffprobe(path):
    """Best-effort ID3 + duration extraction. Returns dict — empty on failure."""
    try:
        result = subprocess.run(
            ['ffprobe', '-v', 'quiet', '-print_format', 'json',
             '-show_format', '-show_streams', path],
            capture_output=True, text=True, timeout=30
        )
        data = json.loads(result.stdout or '{}')
        fmt = data.get('format', {}) or {}
        # ffprobe lowercases tag keys for some containers, preserves for others.
        tags = {k.lower(): v for k, v in (fmt.get('tags') or {}).items()}
        return {
            'duration_sec': float(fmt.get('duration', 0) or 0),
            'artist':       tags.get('artist', '') or tags.get('album_artist', '') or '',
            'title':        tags.get('title', '') or '',
            'album':        tags.get('album', '') or '',
        }
    except Exception:
        return {'duration_sec': 0, 'artist': '', 'title': '', 'album': ''}


def _nr_convert_to_mp3(src_path, dst_path):
    """Convert any audio file to 192k stereo MP3. Returns True on success."""
    try:
        result = subprocess.run(
            ['ffmpeg', '-y', '-i', src_path,
             '-vn', '-c:a', 'libmp3lame', '-b:a', '192k', '-ac', '2',
             dst_path],
            capture_output=True, timeout=600
        )
        return (result.returncode == 0
                and os.path.exists(dst_path)
                and os.path.getsize(dst_path) > 1024)
    except Exception:
        return False


def _nr_is_audio_part(part):
    """Heuristic — MIME type or filename extension looks like audio."""
    ct = (part.get_content_type() or '').lower()
    if ct in _AUDIO_MIMETYPES:
        return True
    fn = part.get_filename() or ''
    if fn:
        return os.path.splitext(fn)[1].lower() in _AUDIO_EXTENSIONS
    return False


# ── Song links (emails that carry a LINK to the song instead of an attachment) ──
# host (suffix match) -> label shown on the button
_NR_LINK_HOSTS = {
    'drive.google.com': 'Google Drive', 'docs.google.com': 'Google Drive',
    'dropbox.com': 'Dropbox', 'wetransfer.com': 'WeTransfer', 'we.tl': 'WeTransfer',
    'mega.nz': 'MEGA', 'mega.io': 'MEGA', '1drv.ms': 'OneDrive', 'onedrive.live.com': 'OneDrive',
    'mediafire.com': 'MediaFire', 'sendspace.com': 'SendSpace', 'box.com': 'Box',
    'filemail.com': 'Filemail', 'swisstransfer.com': 'SwissTransfer',
    'transfernow.net': 'TransferNow', 'pcloud.com': 'pCloud', 'hightail.com': 'Hightail',
    'spotify.com': 'Spotify', 'youtube.com': 'YouTube', 'youtu.be': 'YouTube',
    'soundcloud.com': 'SoundCloud', 'music.apple.com': 'Apple Music',
    'itunes.apple.com': 'Apple Music', 'bandcamp.com': 'Bandcamp', 'deezer.com': 'Deezer',
    'tidal.com': 'Tidal', 'anghami.com': 'Anghami', 'songwhip.com': 'Songwhip',
    'linktr.ee': 'Linktree', 'ffm.to': 'קישור', 'lnk.to': 'קישור', 'smarturl.it': 'קישור',
    'hypeddit.com': 'Hypeddit', 'ditto.fm': 'Ditto', 'orcd.co': 'קישור',
    'distrokid.com': 'DistroKid', 'onerpm.link': 'קישור', 'fanlink.to': 'קישור',
}
# Hosts that are *file transfers*: a notification from these is a real submission
# even when it comes from a noreply/bulk-looking sender (e.g. WeTransfer, Drive shares).
_NR_FILE_SHARE_HOSTS = {
    'drive.google.com', 'docs.google.com', 'dropbox.com', 'wetransfer.com', 'we.tl',
    'mega.nz', 'mega.io', '1drv.ms', 'onedrive.live.com', 'mediafire.com', 'sendspace.com',
    'box.com', 'filemail.com', 'swisstransfer.com', 'transfernow.net', 'pcloud.com',
    'hightail.com',
}
_NR_NOREPLY_LOCALS = {
    'noreply', 'no-reply', 'donotreply', 'do-not-reply', 'mailer-daemon', 'postmaster',
    'notifications', 'notification', 'newsletter', 'news', 'bounce', 'bounces',
}
_NR_URL_RE  = re.compile(r'https?://[^\s<>"\'\)\]]+', re.I)
_NR_HREF_RE = re.compile(r'href\s*=\s*["\']([^"\']+)["\']', re.I)


def _nr_host_match(host, table):
    host = (host or '').lower()
    if host.startswith('www.'):
        host = host[4:]
    for k in table:
        if host == k or host.endswith('.' + k):
            return k
    return None


def _nr_extract_links(msg, limit=10):
    """Song/share links found in the message body → [{'url', 'label', 'share'}].
    Looks at plain-text URLs and HTML hrefs; unwraps google.com/url?q= redirects;
    keeps only known music / file-sharing hosts so signatures and tracking pixels
    don't show up as 'songs'."""
    from urllib.parse import urlparse, parse_qs, unquote
    import html as _html
    raw = []
    for part in msg.walk():
        ct = part.get_content_type()
        if ct not in ('text/plain', 'text/html'):
            continue
        if 'attachment' in (part.get('Content-Disposition', '') or '').lower():
            continue
        try:
            text = (part.get_payload(decode=True) or b'').decode(
                part.get_content_charset() or 'utf-8', errors='replace')
        except Exception:
            continue
        if ct == 'text/html':
            raw += [_html.unescape(u) for u in _NR_HREF_RE.findall(text)]
        raw += _NR_URL_RE.findall(_html.unescape(text))
    out, seen = [], set()
    for u in raw:
        u = u.strip().rstrip('.,;:!?)')
        try:
            p = urlparse(u)
            if p.scheme not in ('http', 'https'):
                continue
            if _nr_host_match(p.netloc, {'google.com': 1}) and p.path == '/url':
                q = parse_qs(p.query)
                inner = (q.get('q') or q.get('url') or [''])[0]
                if inner:
                    u = unquote(inner)
                    p = urlparse(u)
                    if p.scheme not in ('http', 'https'):
                        continue
            key = _nr_host_match(p.netloc, _NR_LINK_HOSTS)
            if not key:
                continue
            # skip bare site roots / non-content pages (e.g. https://www.youtube.com/)
            if (p.path or '/') == '/' and not p.query and key not in ('we.tl',):
                continue
            if u in seen:
                continue
            seen.add(u)
            out.append({'url': u, 'label': _NR_LINK_HOSTS[key],
                        'share': bool(_nr_host_match(p.netloc, _NR_FILE_SHARE_HOSTS))})
        except Exception:
            continue
        if len(out) >= limit:
            break
    return out


def _nr_is_bulk(msg, from_email):
    """Newsletter / notification-looking message (List-Unsubscribe, Precedence: bulk,
    noreply sender, auto-generated)."""
    if msg.get('List-Unsubscribe') or msg.get('List-Id'):
        return True
    if (msg.get('Precedence', '') or '').strip().lower() in ('bulk', 'list', 'junk'):
        return True
    auto = (msg.get('Auto-Submitted', '') or '').strip().lower()
    if auto and auto != 'no':
        return True
    local = (from_email or '').split('@')[0].lower()
    return local in _NR_NOREPLY_LOCALS


def _nr_is_doc_part(part):
    """True if this part is a non-audio attachment worth keeping (PDF, image, doc…)."""
    disp = part.get('Content-Disposition', '').lower()
    # Must look like an attachment (explicit or has a name= parameter)
    fn = _nr_decode_header(part.get_filename() or '')
    if not fn:
        return False
    ext = os.path.splitext(fn)[1].lower()
    if ext in _AUDIO_EXTENSIONS:
        return False  # already handled as audio
    if ext not in _DOC_EXTENSIONS:
        return False
    # Skip inline images that are likely signature logos (small, cid: referenced)
    if part.get_content_maintype() == 'image' and 'attachment' not in disp:
        return False
    return True


def _nr_extract_body(msg):
    """Extract plain-text body from an email message (best-effort, ≤2000 chars).

    Prefers text/plain parts. Falls back to a tag-stripped text/html part.
    Skips parts that are attachments (Content-Disposition: attachment).
    Returns '' if nothing useful is found.
    """
    import re as _re
    candidates = []
    for part in msg.walk():
        ct = part.get_content_type()
        disp = part.get('Content-Disposition', '')
        if 'attachment' in disp.lower():
            continue
        if ct == 'text/plain':
            try:
                raw = part.get_payload(decode=True) or b''
                charset = part.get_content_charset() or 'utf-8'
                text = raw.decode(charset, errors='replace')
                candidates.insert(0, ('plain', text))  # prefer plain
            except Exception:
                pass
        elif ct == 'text/html' and not any(c[0] == 'plain' for c in candidates):
            try:
                raw = part.get_payload(decode=True) or b''
                charset = part.get_content_charset() or 'utf-8'
                html = raw.decode(charset, errors='replace')
                # Strip tags, collapse whitespace
                text = _re.sub(r'<[^>]+>', ' ', html)
                text = _re.sub(r'[ \t]+', ' ', text)
                candidates.append(('html', text))
            except Exception:
                pass

    for _, text in candidates:
        # Collapse blank lines (≥2 consecutive newlines → single blank line)
        text = _re.sub(r'\n{3,}', '\n\n', text).strip()
        # Remove quoted-reply boilerplate (lines starting with >)
        lines = [l for l in text.splitlines() if not l.strip().startswith('>')]
        text = '\n'.join(lines).strip()
        text = _re.sub(r'\n{3,}', '\n\n', text)
        if text:
            return text[:2000]  # cap at 2000 chars
    return ''


def _nr_process_message(M, msg_uid):
    """Pull one IMAP message. Save audio attachments. Return release dict or None."""
    typ, msg_data = M.uid('FETCH', msg_uid, '(BODY.PEEK[])')
    if typ != 'OK' or not msg_data or not msg_data[0]:
        return None
    raw = msg_data[0][1]
    # ── Leave the email UNREAD ────────────────────────────────────────────────
    # We fetch with BODY.PEEK[] (which does not set \Seen), but we ALSO explicitly
    # clear \Seen on every message we touch so reading a submission here never
    # changes its unread state in the team inbox. Requires the mailbox to be
    # selected read-write (it is). Runs once per new UID, so it's bounded.
    try:
        M.uid('STORE', msg_uid, '-FLAGS', '(\\Seen)')
    except Exception as _seen_e:
        print(f"[NewReleases] could not restore UNREAD for uid={msg_uid}: {_seen_e}", flush=True)
    msg = _email_mod.message_from_bytes(raw)

    subject   = _nr_decode_header(msg.get('Subject', ''))
    from_raw  = msg.get('From', '')
    name, addr = _email_mod.utils.parseaddr(from_raw)
    from_name  = _nr_decode_header(name)
    from_email = (addr or '').strip()
    try:
        rcv_dt = _email_parsedate(msg.get('Date', ''))
        # Strip tzinfo so we compare consistently with our naive datetimes.
        if rcv_dt and rcv_dt.tzinfo is not None:
            rcv_dt = rcv_dt.replace(tzinfo=None)
        received_at = (rcv_dt or datetime.now()).isoformat()
    except Exception:
        received_at = datetime.now().isoformat()

    body_text = _nr_extract_body(msg)

    # Song links: a bulk/noreply sender only counts when the link is a real file
    # transfer (WeTransfer / Drive-share notifications ARE genuine submissions).
    _bulk = _nr_is_bulk(msg, from_email)
    links = [l for l in _nr_extract_links(msg) if (not _bulk) or l['share']]

    def _entry(files, docs, too_big=None):
        return {
            'id':          f"{msg_uid.decode()}_{int(time.time() * 1000)}",
            'imap_uid':    msg_uid.decode(),
            'from_name':   from_name,
            'from_email':  from_email,
            'subject':     subject,
            'body_text':   body_text,
            'received_at': received_at,
            'fetched_at':  datetime.now().isoformat(),
            'files':       files,
            'docs':        docs,
            'links':       links,
            'too_big':     too_big or [],
            'nr_v':        2,
        }

    audio_parts = [p for p in msg.walk()
                   if p.get_content_maintype() != 'multipart' and _nr_is_audio_part(p)]
    if not audio_parts:
        # Link-only submission: show it (with its links) instead of dropping it.
        if not links:
            return None
        return _entry([], _nr_save_docs(msg))

    os.makedirs(NEW_RELEASES_DIR, exist_ok=True)
    too_big = []
    saved = []
    for i, part in enumerate(audio_parts):
        orig_name = _nr_decode_header(part.get_filename() or f'song_{i+1}.mp3')
        safe_orig = _nr_safe_filename(orig_name)
        ext = (os.path.splitext(safe_orig)[1] or '.bin').lower()
        ts = int(time.time() * 1000) + i

        try:
            payload = part.get_payload(decode=True)
        except Exception as e:
            print(f"[NewReleases] payload decode error for {orig_name}: {e}", flush=True)
            continue
        if not payload:
            continue
        if len(payload) > NEW_RELEASES_MAX_FILE_BYTES:
            print(f"[NewReleases] skip {orig_name} ({len(payload)} bytes > cap)", flush=True)
            too_big.append(orig_name)
            continue

        # Always save the original first
        raw_path = os.path.join(NEW_RELEASES_DIR, f'{ts}_{safe_orig}')
        try:
            with open(raw_path, 'wb') as f:
                f.write(payload)
        except Exception as e:
            print(f"[NewReleases] write error for {orig_name}: {e}", flush=True)
            continue

        # If non-MP3, transcode. Keep mp3_path pointing at whichever is the MP3.
        if ext == '.mp3':
            mp3_path = raw_path
        else:
            stem = os.path.splitext(safe_orig)[0]
            mp3_path = os.path.join(NEW_RELEASES_DIR, f'{ts}_{stem}.mp3')
            if not _nr_convert_to_mp3(raw_path, mp3_path):
                # Conversion failed — fall back to serving the original.
                mp3_path = raw_path

        meta = _nr_ffprobe(mp3_path)
        try:
            size = os.path.getsize(mp3_path)
        except OSError:
            size = 0

        saved.append({
            'filename':     orig_name,
            'safe_name':    safe_orig,
            'path':         mp3_path,
            'orig_path':    raw_path if raw_path != mp3_path else '',
            'size':         size,
            'duration_sec': meta['duration_sec'],
            'id3_artist':   meta['artist'],
            'id3_title':    meta['title'],
            'id3_album':    meta['album'],
        })

    if not saved:
        # Every attachment was too big / unreadable. Still show the email when it
        # has links or we know a (too large) song was attached, so it isn't lost.
        if links or too_big:
            return _entry([], _nr_save_docs(msg), too_big)
        return None

    return _entry(saved, _nr_save_docs(msg), too_big)


def _nr_save_docs(msg):
    """Save non-audio attachments (PDFs, images, docs describing the song)."""
    doc_parts = [p for p in msg.walk()
                 if p.get_content_maintype() != 'multipart' and _nr_is_doc_part(p)]
    saved_docs = []
    if doc_parts:
        os.makedirs(NEW_RELEASES_DOCS_DIR, exist_ok=True)
    for part in doc_parts:
        orig_name = _nr_decode_header(part.get_filename() or 'attachment')
        safe_name = _nr_safe_filename(orig_name)
        ts = int(time.time() * 1000)
        try:
            payload = part.get_payload(decode=True)
        except Exception:
            continue
        if not payload or len(payload) > NEW_RELEASES_MAX_DOC_BYTES:
            continue
        doc_path = os.path.join(NEW_RELEASES_DOCS_DIR, f'{ts}_{safe_name}')
        try:
            with open(doc_path, 'wb') as fh:
                fh.write(payload)
        except Exception as e:
            print(f"[NewReleases] doc write error {orig_name}: {e}", flush=True)
            continue
        saved_docs.append({
            'filename':     orig_name,
            'safe_name':    safe_name,
            'path':         doc_path,
            'size':         len(payload),
            'content_type': part.get_content_type() or 'application/octet-stream',
        })
    return saved_docs


def _nr_poll_once():
    """One IMAP poll cycle. Returns (new_release_count, error_str_or_None).

    Idempotent across restarts: dedupes by IMAP UID using new_releases.json.
    Doesn't mutate Seen flags so the human inbox state is preserved.

    Wrapped in _nr_poll_lock so concurrent calls (background loop +
    /api/new-releases/poll-now) don't double-process the same UIDs.
    """
    if not _nr_poll_lock.acquire(blocking=False):
        return 0, 'poll already in progress'
    try:
        return _nr_poll_once_locked()
    finally:
        _nr_poll_lock.release()


def _nr_poll_once_locked():
    if not _IMAP_USER or not _IMAP_PASS:
        return 0, 'IMAP creds (ZEROCK_SMTP_USER/PASS) not set'
    try:
        # timeout: without it a silently dropped Gmail connection blocks the poll thread (and _nr_poll_lock) forever
        # (2026-11-02..13: /new-heb-releases stopped updating for 11 days)
        M = imaplib.IMAP4_SSL(_IMAP_HOST, timeout=60)
        M.login(_IMAP_USER, _IMAP_PASS)
        M.select('INBOX', readonly=False)
    except Exception as e:
        return 0, f'IMAP login error: {e}'

    try:
        since_str = (datetime.now() - timedelta(days=NEW_RELEASES_LOOKBACK_DAYS))\
                        .strftime('%d-%b-%Y')
        typ, data = M.uid('SEARCH', None, f'(SINCE "{since_str}")')
        if typ != 'OK':
            return 0, 'IMAP search failed'
        uids = (data[0] or b'').split()
        if not uids:
            return 0, None

        with _releases_lock:
            rels = _nr_load()
            # Placeholders written by the OLD logic (no nr_v marker) were skipped only
            # because the mail had no audio ATTACHMENT — link-only submissions were
            # lost that way. Treat them as unseen so they get re-evaluated once.
            seen_uids = {r.get('imap_uid') for r in rels
                         if not (r.get('no_audio') and r.get('nr_v') != 2)}

        _expiry_cutoff = datetime.now() - timedelta(days=NEW_RELEASES_TTL_DAYS)
        new_count = 0
        processed = 0
        for uid in uids:
            if uid.decode() in seen_uids:
                continue
            if processed >= _NR_MAX_PER_POLL:
                break           # the rest is picked up on the next poll cycle
            processed += 1
            try:
                entry = _nr_process_message(M, uid)
            except Exception as e:
                print(f"[NewReleases] process error uid={uid}: {e}", flush=True)
                continue
            # Already older than the retention window → don't (re)add it, or the
            # hourly cleanup would delete it and the next poll would add it again.
            if entry:
                try:
                    _rcv = datetime.fromisoformat((entry.get('received_at') or '').replace('Z', ''))
                    if _rcv.tzinfo is not None:
                        _rcv = _rcv.replace(tzinfo=None)
                    if _rcv < _expiry_cutoff:
                        for f in entry.get('files', []):
                            for path_key in ('path', 'orig_path'):
                                p = f.get(path_key, '')
                                if p and os.path.exists(p):
                                    try: os.remove(p)
                                    except Exception: pass
                        for d in entry.get('docs', []):
                            p = d.get('path', '')
                            if p and os.path.exists(p):
                                try: os.remove(p)
                                except Exception: pass
                        entry = None
                except Exception:
                    pass
            if not entry:
                # Mark this UID as processed too (so we don't keep parsing the
                # same headerless or audio-less message every poll), with a
                # placeholder so it dedupes — but no files, so cleanup ignores.
                with _releases_lock:
                    rels = _nr_load()
                    # replace an old-logic placeholder with a current (nr_v=2) one
                    rels = [r for r in rels if not (r.get('imap_uid') == uid.decode()
                                                    and r.get('no_audio') and r.get('nr_v') != 2)]
                    if not any(r.get('imap_uid') == uid.decode() for r in rels):
                        rels.append({
                            'id':          f"{uid.decode()}_skip",
                            'imap_uid':    uid.decode(),
                            'from_name':   '',
                            'from_email':  '',
                            'subject':     '',
                            'received_at': datetime.now().isoformat(),
                            'fetched_at':  datetime.now().isoformat(),
                            'files':       [],
                            'no_audio':    True,
                            'nr_v':        2,
                        })
                    _nr_save(rels)
                continue
            with _releases_lock:
                rels = _nr_load()
                # drop the old-logic placeholder for this UID so the real entry can replace it
                rels = [r for r in rels if not (r.get('imap_uid') == entry['imap_uid']
                                                and r.get('no_audio') and r.get('nr_v') != 2)]
                # Defensive re-check: if another path slipped this UID in
                # while we were downloading/transcoding, drop the files we
                # just saved and skip — the existing entry wins.
                if any(r.get('imap_uid') == entry['imap_uid'] for r in rels):
                    for f in entry.get('files', []):
                        for path_key in ('path', 'orig_path'):
                            p = f.get(path_key, '')
                            if p and os.path.exists(p):
                                try: os.remove(p)
                                except Exception: pass
                    for d in entry.get('docs', []):
                        p = d.get('path', '')
                        if p and os.path.exists(p):
                            try: os.remove(p)
                            except Exception: pass
                    continue
                # Content-based dedup: skip if same sender already has a file
                # with the same name and size (sender clicked send twice).
                new_keys = {
                    (entry.get('from_email','').lower(), f.get('filename','').lower(), f.get('size',0))
                    for f in entry.get('files', [])
                }
                existing_keys = {
                    (r.get('from_email','').lower(), f.get('filename','').lower(), f.get('size',0))
                    for r in rels if r.get('files')
                    for f in r['files']
                }
                # Same sender re-sending the same song LINK(s) (and no files) counts as a duplicate too.
                if not entry.get('files') and entry.get('links'):
                    new_keys |= {(entry.get('from_email','').lower(), l['url']) for l in entry['links']}
                    existing_keys |= {(r.get('from_email','').lower(), l['url'])
                                      for r in rels for l in (r.get('links') or [])}
                if new_keys & existing_keys:
                    print(f"[NewReleases] skip content-dup uid={entry['imap_uid']} "
                          f"from={entry['from_email']!r}", flush=True)
                    for f in entry.get('files', []):
                        for path_key in ('path', 'orig_path'):
                            p = f.get(path_key, '')
                            if p and os.path.exists(p):
                                try: os.remove(p)
                                except Exception: pass
                    for d in entry.get('docs', []):
                        p = d.get('path', '')
                        if p and os.path.exists(p):
                            try: os.remove(p)
                            except Exception: pass
                    # Still mark the UID as seen so we don't re-check it
                    rels.append({
                        'id': f"{entry['imap_uid']}_skip",
                        'imap_uid': entry['imap_uid'],
                        'from_name': '', 'from_email': '', 'subject': '',
                        'received_at': datetime.now().isoformat(),
                        'fetched_at':  datetime.now().isoformat(),
                        'files': [], 'no_audio': True, 'nr_v': 2,
                    })
                    _nr_save(rels)
                    continue
                rels.append(entry)
                _nr_save(rels)
            new_count += 1
            print(f"[NewReleases] +{len(entry['files'])} file(s) from "
                  f"{entry['from_email']!r}: {entry['subject'][:80]!r}", flush=True)
    finally:
        try:
            M.logout()
        except Exception:
            pass

    return new_count, None


def _nr_loop():
    """Background poller thread."""
    print("[NewReleases] poller started", flush=True)
    # Stagger startup so we don't all hit Gmail in the first second after restart
    time.sleep(20)
    while True:
        try:
            n, err = _nr_poll_once()
            if err:
                print(f"[NewReleases] poll: {err}", flush=True)
            elif n:
                print(f"[NewReleases] poll: +{n} new release(s)", flush=True)
        except Exception as e:
            print(f"[NewReleases] loop error: {e}", flush=True)
        time.sleep(NEW_RELEASES_POLL_SEC)


def _nr_cleanup_loop():
    """Hourly cleanup: drop entries (and their files) older than TTL days."""
    while True:
        time.sleep(3600)
        cutoff = datetime.now() - timedelta(days=NEW_RELEASES_TTL_DAYS)
        with _releases_lock:
            rels = _nr_load()
        kept, removed = [], 0
        for r in rels:
            try:
                rcv = datetime.fromisoformat((r.get('received_at') or '').replace('Z', ''))
                if rcv.tzinfo is not None:
                    rcv = rcv.replace(tzinfo=None)
            except Exception:
                rcv = datetime.now()
            if rcv < cutoff:
                # Delete audio files (both mp3 and original)
                for f in r.get('files', []) or []:
                    for path_key in ('path', 'orig_path'):
                        p = f.get(path_key, '')
                        if p and os.path.exists(p):
                            try:
                                os.remove(p)
                            except Exception:
                                pass
                # Delete non-audio doc attachments
                for d in r.get('docs', []) or []:
                    p = d.get('path', '')
                    if p and os.path.exists(p):
                        try:
                            os.remove(p)
                        except Exception:
                            pass
                removed += 1
            else:
                kept.append(r)
        if removed:
            with _releases_lock:
                _nr_save(kept)
            print(f"[NewReleases] cleanup: removed {removed} entries (>{NEW_RELEASES_TTL_DAYS}d old)",
                  flush=True)


threading.Thread(target=_nr_loop,         daemon=True).start()
threading.Thread(target=_nr_cleanup_loop, daemon=True).start()


@app.route('/new-heb-releases')
def new_heb_releases_page():
    """Hebrew RTL page listing new releases sent to rockzerock@gmail.com."""
    return render_template('new_releases.html')


@app.route('/api/new-releases')
def api_new_releases():
    """JSON list of releases (newest first), absolute paths stripped from output."""
    rels = _nr_load()
    # Show emails with audio files OR song links (link-only submissions used to be hidden)
    rels = [r for r in rels if (r.get('files') or r.get('links')) and not r.get('no_audio')]
    rels.sort(key=lambda r: r.get('received_at', ''), reverse=True)
    out = []
    for r in rels:
        files = []
        for i, f in enumerate(r.get('files', []) or []):
            files.append({
                'idx':          i,
                'filename':     f.get('filename', ''),
                'size':         f.get('size', 0),
                'duration':     f.get('duration_sec', 0),
                'artist':       f.get('id3_artist', ''),
                'title':        f.get('id3_title', ''),
                'album':        f.get('id3_album', ''),
                'play_url':     f"/api/new-releases/{r['id']}/play/{i}",
                'download_url': f"/api/new-releases/{r['id']}/download/{i}",
            })
        docs = []
        for j, d in enumerate(r.get('docs', []) or []):
            docs.append({
                'idx':          j,
                'filename':     d.get('filename', ''),
                'size':         d.get('size', 0),
                'content_type': d.get('content_type', ''),
                'doc_url':      f"/api/new-releases/{r['id']}/doc/{j}",
            })
        out.append({
            'id':          r['id'],
            'from_name':   r.get('from_name', ''),
            'from_email':  r.get('from_email', ''),
            'subject':     r.get('subject', ''),
            'body_text':   r.get('body_text', ''),
            'received_at': r.get('received_at', ''),
            'files':       files,
            'docs':        docs,
            'links':       [{'url': l.get('url', ''), 'label': l.get('label', '')}
                            for l in (r.get('links') or []) if l.get('url')],
            'too_big':     r.get('too_big') or [],
        })
    return jsonify(out)


def _nr_get_file(rel_id, idx):
    rels = _nr_load()
    r = next((x for x in rels if x.get('id') == rel_id), None)
    if not r:
        return None, None
    files = r.get('files', []) or []
    if idx < 0 or idx >= len(files):
        return r, None
    return r, files[idx]


@app.route('/api/new-releases/<rel_id>/play/<int:idx>')
def api_new_releases_play(rel_id, idx):
    """Stream an audio file inline for browser <audio> playback."""
    _, f = _nr_get_file(rel_id, idx)
    if not f or not os.path.exists(f.get('path', '')):
        return ('Not found', 404)
    return send_file(f['path'], mimetype='audio/mpeg', conditional=True)


@app.route('/api/new-releases/<rel_id>/download/<int:idx>')
def api_new_releases_download(rel_id, idx):
    """Force-download as MP3 with a friendly artist-title.mp3 name."""
    _, f = _nr_get_file(rel_id, idx)
    if not f or not os.path.exists(f.get('path', '')):
        return ('Not found', 404)
    artist = (f.get('id3_artist') or '').strip()
    title  = (f.get('id3_title')  or '').strip()
    if artist and title:
        download_name = f"{artist} - {title}.mp3"
    else:
        base = os.path.splitext(f.get('filename', 'song'))[0]
        download_name = f"{base or 'song'}.mp3"
    download_name = _nr_safe_filename(download_name)
    return send_file(f['path'], as_attachment=True,
                     download_name=download_name, mimetype='audio/mpeg')


@app.route('/api/new-releases/<rel_id>/doc/<int:idx>')
def api_new_releases_doc(rel_id, idx):
    """Force-download a non-audio attachment (PDF, image, doc…)."""
    rels = _nr_load()
    r = next((x for x in rels if x.get('id') == rel_id), None)
    if not r:
        return ('Not found', 404)
    docs = r.get('docs', []) or []
    if idx < 0 or idx >= len(docs):
        return ('Not found', 404)
    d = docs[idx]
    path = d.get('path', '')
    if not path or not os.path.exists(path):
        return ('Not found', 404)
    return send_file(path, as_attachment=True,
                     download_name=d.get('filename', 'attachment'),
                     mimetype=d.get('content_type', 'application/octet-stream'))


@app.route('/api/new-releases/poll-now', methods=['POST'])
def api_new_releases_poll_now():
    """Admin trigger — force an immediate IMAP poll instead of waiting 5 min."""
    n, err = _nr_poll_once()
    return jsonify({'ok': err is None, 'new': n, 'error': err})


# ─── ערב של אלבומים — Cover Grid Generator ───────────────────────────────────

EREV_ALBUMIM_CENTER_LOGO = f"{RADIO_DIR}/static/erev_albumim_center.png"
EREV_ALBUMIM_GRID_CACHE  = f"{RADIO_DIR}/static/erev_albumim_grid.png"

@app.route('/api/erev-albumim/upload-center-logo', methods=['POST'])
def api_erev_albumim_upload_center_logo():
    """Save the center vinyl logo image used in the album cover grid."""
    f = request.files.get('logo')
    if not f:
        return jsonify({'ok': False, 'error': 'No file uploaded'}), 400
    allowed = {'image/png', 'image/jpeg', 'image/jpg', 'image/webp'}
    if f.content_type not in allowed:
        return jsonify({'ok': False, 'error': 'Must be PNG/JPG/WEBP'}), 400
    try:
        from PIL import Image
        import io
        img = Image.open(io.BytesIO(f.read())).convert('RGBA')
        img.save(EREV_ALBUMIM_CENTER_LOGO, format='PNG')
        return jsonify({'ok': True, 'message': 'Logo saved'})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


def _fetch_album_cover(query: str, size: int = 600) -> 'Image or None':
    """
    Fetch an album cover image. Tries Deezer first (more accurate for rock),
    falls back to iTunes. Parses "Artist - Album" format for better matching.
    """
    from PIL import Image
    import io

    # Parse "Artist - Album" format
    if ' - ' in query:
        parts = query.split(' - ', 1)
        artist = parts[0].strip()
        album  = parts[1].strip()
    else:
        artist = ''
        album  = query.strip()

    artwork_url = None

    # ── Try 1: Deezer (better metadata for rock) ──────────────────────────────
    try:
        deezer_q = f'artist:"{artist}" album:"{album}"' if artist else f'album:"{album}"'
        dr = _requests.get('https://api.deezer.com/search/album',
                           params={'q': deezer_q, 'limit': 10}, timeout=8)
        ddata = dr.json().get('data', [])
        if ddata:
            al_lower = album.lower()
            # Prefer exact album title match
            best = next((d for d in ddata
                         if al_lower in d.get('title', '').lower()), ddata[0])
            artwork_url = (best.get('cover_xl') or best.get('cover_big')
                           or best.get('cover_medium') or best.get('cover'))
        print(f'[CoverGrid] Deezer {"found" if artwork_url else "no result"} for "{query}"', flush=True)
    except Exception as e:
        print(f'[CoverGrid] Deezer failed for "{query}": {e}', flush=True)

    # ── Try 2: iTunes fallback ─────────────────────────────────────────────────
    if not artwork_url:
        try:
            term = f'{artist} {album}'.strip() if artist else album
            ir = _requests.get('https://itunes.apple.com/search', params={
                'term': term, 'entity': 'album', 'limit': '25', 'media': 'music'
            }, timeout=8)
            results = ir.json().get('results', [])
            if results:
                al_lower = album.lower()
                # Find first result whose collectionName contains our album title
                best = next((r for r in results
                             if al_lower in r.get('collectionName', '').lower()), results[0])
                raw = best.get('artworkUrl100', '')
                if raw:
                    artwork_url = raw.replace('100x100bb', f'{size}x{size}bb')
            print(f'[CoverGrid] iTunes {"found" if artwork_url else "no result"} for "{query}"', flush=True)
        except Exception as e:
            print(f'[CoverGrid] iTunes failed for "{query}": {e}', flush=True)

    if not artwork_url:
        print(f'[CoverGrid] No cover found for "{query}"', flush=True)
        return None

    # ── Download and return image ──────────────────────────────────────────────
    try:
        img_r = _requests.get(artwork_url, timeout=12)
        img = Image.open(io.BytesIO(img_r.content)).convert('RGB')
        if img.size != (size, size):
            img = img.resize((size, size), Image.LANCZOS)
        return img
    except Exception as e:
        print(f'[CoverGrid] Image download failed for "{query}": {e}', flush=True)
        return None


@app.route('/api/erev-albumim/generate-grid', methods=['POST'])
def api_erev_albumim_generate_grid():
    """
    Accept up to 8 album slots via multipart form data.
    Per slot: album_N (text query) and/or cover_N (uploaded image file).
    Uploaded cover takes priority over API lookup.
    Composes a 3×3 grid (center = vinyl logo) and returns PNG.
    """
    try:
        from PIL import Image, ImageDraw
        import io, concurrent.futures

        CELL       = 600
        GAP        = 6
        COLS       = 3
        SLOT_ORDER = [0, 1, 2, 3, 5, 6, 7, 8]   # linear indices, skip center (4)

        # Collect up to 8 slots — a slot is active if it has a name OR an uploaded file
        slots = []   # list of (query_str_or_empty, uploaded_file_or_None)
        for i in range(8):
            name = (request.form.get(f'album_{i}') or '').strip()
            uploaded = request.files.get(f'cover_{i}')
            if name or (uploaded and uploaded.filename):
                slots.append((name, uploaded))

        if not slots:
            return jsonify({'ok': False, 'error': 'No albums provided'}), 400
        slots = slots[:8]

        # Build canvas
        w = COLS * CELL + (COLS - 1) * GAP
        h = COLS * CELL + (COLS - 1) * GAP
        canvas = Image.new('RGB', (w, h), (20, 20, 20))

        # Resolve covers: uploaded file beats API lookup
        def resolve_cover(args):
            slot_pos, (query, uploaded_file) = args
            # Uploaded file takes priority
            if uploaded_file and uploaded_file.filename:
                try:
                    data = uploaded_file.read()
                    img = Image.open(io.BytesIO(data)).convert('RGB')
                    img = img.resize((CELL, CELL), Image.LANCZOS)
                    print(f'[CoverGrid] Slot {slot_pos}: using uploaded file', flush=True)
                    return slot_pos, img
                except Exception as e:
                    print(f'[CoverGrid] Slot {slot_pos}: uploaded file error: {e}', flush=True)
            # Fall back to API search
            if query:
                return slot_pos, _fetch_album_cover(query, CELL)
            return slot_pos, None

        covers = [None] * len(slots)
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            for slot_pos, img in ex.map(resolve_cover, enumerate(slots)):
                covers[slot_pos] = img

        # Place covers into grid
        for slot_pos, cover in enumerate(covers):
            linear_idx = SLOT_ORDER[slot_pos]
            row = linear_idx // COLS
            col = linear_idx  % COLS
            x = col * (CELL + GAP)
            y = row * (CELL + GAP)

            if cover:
                canvas.paste(cover.resize((CELL, CELL), Image.LANCZOS), (x, y))
            else:
                draw = ImageDraw.Draw(canvas)
                draw.rectangle([x, y, x + CELL - 1, y + CELL - 1], fill=(40, 40, 40))
                q = slots[slot_pos][0] if slot_pos < len(slots) else ''
                draw.text((x + CELL // 2, y + CELL // 2), q or '?',
                          fill=(180, 180, 180), anchor='mm')

        # Place center logo (index 4 → row=1, col=1)
        cx = 1 * (CELL + GAP)
        cy = 1 * (CELL + GAP)
        if os.path.exists(EREV_ALBUMIM_CENTER_LOGO):
            try:
                logo = Image.open(EREV_ALBUMIM_CENTER_LOGO).convert('RGBA')
                logo = logo.resize((CELL, CELL), Image.LANCZOS)
                # Paste with alpha mask so transparency works
                canvas.paste(logo, (cx, cy), mask=logo.split()[3])
            except Exception as le:
                print(f'[CoverGrid] Center logo paste failed: {le}', flush=True)
                draw = ImageDraw.Draw(canvas)
                draw.rectangle([cx, cy, cx + CELL - 1, cy + CELL - 1], fill=(30, 10, 40))
                draw.text((cx + CELL // 2, cy + CELL // 2), 'ערב של\nאלבומים',
                          fill=(200, 160, 255), anchor='mm')
        else:
            draw = ImageDraw.Draw(canvas)
            draw.rectangle([cx, cy, cx + CELL - 1, cy + CELL - 1], fill=(30, 10, 40))
            draw.text((cx + CELL // 2, cy + CELL // 2), 'ערב של\nאלבומים',
                      fill=(200, 160, 255), anchor='mm')

        # Save to disk and return
        canvas.save(EREV_ALBUMIM_GRID_CACHE, format='PNG', optimize=True)

        buf = io.BytesIO()
        canvas.save(buf, format='PNG', optimize=True)
        buf.seek(0)
        return Response(buf.read(), mimetype='image/png',
                        headers={'Content-Disposition': 'attachment; filename="erev_albumim_grid.png"'})

    except ImportError:
        return jsonify({'ok': False, 'error': 'Pillow not installed on server'}), 500
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@app.route('/api/erev-albumim/center-logo-exists', methods=['GET'])
def api_erev_albumim_center_logo_exists():
    return jsonify({'exists': os.path.exists(EREV_ALBUMIM_CENTER_LOGO)})


if __name__ == '__main__':
    print("ZeRock Radio web interface starting on port 5000...")
    app.run(host='0.0.0.0', port=5000, debug=False, threaded=True)
