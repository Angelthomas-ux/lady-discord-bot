import os
import json
import random
import asyncio
import re
import unicodedata
import traceback
from datetime import datetime, timedelta, time, date
from pathlib import Path
from zoneinfo import ZoneInfo

import discord
from discord.ext import commands, tasks

# ============================================================
# LADY — BASE ORIGINALE + NOUVELLES AFFICHES & ROTATION 10 MIN
# ============================================================

TIMEZONE = ZoneInfo("Europe/Paris")

# Trois règles distinctes : ne pas confondre la validation et les bonus.
WEEKLY_PP_REQUIRED = 4
GIFT_PP_STEP = 6
DIAMOND_PP_STEP = 20
GROUP_ACCESS_PP_STEP = 6  # Accès au sans-session : règle actuelle conservée.
TROC_GIFTS_PER_BOW = 6  # 6 cadeaux contre 1 nœud.
NO_DEPARTURE_CLOSURES = {date(2027, 1, 3)}  # Trêve des fêtes : reprise le 10/01.
RETURN_REACTIONS = ("✅", "❌")  # Fait / déjà en favori.

SALON_SESSIONS_ID = 1521853338918977558
SALON_VENTES_ID = 1528658847806390382
SALON_JEU_ID = 1541713193762820106
SALON_DISCUSSION_ID = 1528130797029167134
SALON_ANNIVERSAIRES_ID = 1541680943583068200
SALON_GROUPE_SESSION_ID = 1549453941367111690
SALON_TROC_ID = 1549331152601489448
SALON_ADMIN_ID = 1541683049320681523
SALON_INSCRIPTION_ID = 1552667396274389023

ROLE_ROSE = "🌸 SEMAINE À FAIRE"
ROLE_VERT = "✅ À JOUR"
ROLE_ORANGE = "Semaine non validée"
ROLE_ROUGE = "Supprimer"
ROLE_SANS_SESSION = "🔓 BOOST SANS SESSION"

DATA_DIR = Path(os.environ.get("RAILWAY_VOLUME_MOUNT_PATH", "/app/data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DATA_FILE = DATA_DIR / "lady_data.json"

BASE_DIR = Path(__file__).resolve().parent

TOKEN = os.environ.get("DISCORD_TOKEN")
if not TOKEN:
    raise RuntimeError("La variable DISCORD_TOKEN est absente.")

intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.reactions = True
intents.invites = True

def lady_command_prefix(_bot, message):
    # Le préfixe de discord.py est sensible à la casse ; renvoyer celui
    # effectivement tapé permet Lady_, lady_ et LADY_.
    prefix = (message.content or "")[:5]
    return prefix if prefix.casefold() == "lady_" else "lady_"

bot = commands.Bot(command_prefix=lady_command_prefix, case_insensitive=True, intents=intents, help_command=None)

VINTED = re.compile(r"(?:https?://)?(?:www\.)?vinted\.[^\s/]+/[^\s]+", re.I)

def extract_vinted_url(text):
    match = VINTED.search(text or "")
    if not match:
        return None
    url = match.group(0).rstrip(".,);]>")
    if not url.lower().startswith(("http://", "https://")):
        url = "https://" + url
    return url

data_lock = asyncio.Lock()
session_lock = asyncio.Lock()
weekly_lock = asyncio.Lock()
quiz_lock = asyncio.Lock()

# ============================================================
# DONNEES
# ============================================================

def fresh_data():
    return {
        "members": {},
        "sales_messages": [],
        "absences": {},
        "session_claims": [],
        "weekly_closures": [],
        "sponsor_joins": [],
        "sponsor_reminders": [],
        "quiz_claims": [],
        "sales_daily": {},
        "sales_monthly": {},
        "monthly_sales_announced": [],
        "group_session_chain": [],
        "group_session_access": {},
        "sunday_reminders": [],
        "registrations": {},
        "quiz_question_history": [],
        "red_kick_notices": [],
        "red_kick_runs": [],
    }

def load_data():
    if not DATA_FILE.exists():
        return fresh_data()
    try:
        with DATA_FILE.open("r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return fresh_data()
        raw.setdefault("members", {})
        raw.setdefault("sales_messages", [])
        raw.setdefault("absences", {})
        raw.setdefault("session_claims", [])
        raw.setdefault("weekly_closures", [])
        raw.setdefault("sponsor_joins", [])
        raw.setdefault("sponsor_reminders", [])
        raw.setdefault("quiz_claims", [])
        raw.setdefault("sales_daily", {})
        raw.setdefault("sales_monthly", {})
        raw.setdefault("monthly_sales_announced", [])
        raw.setdefault("group_session_chain", [])
        raw.setdefault("group_session_access", {})
        raw.setdefault("registrations", {})
        return raw
    except Exception as exc:
        print("Erreur lecture lady_data.json:", exc)
        return fresh_data()

DATA = load_data()
DATA.setdefault("sunday_reminders", [])
DATA.setdefault("group_session_chain", [])
DATA.setdefault("group_session_access", {})
DATA.setdefault("birthdays", {})
DATA.setdefault("registrations", {})
DATA.setdefault("quiz_question_history", [])
DATA.setdefault("red_kick_notices", [])
DATA.setdefault("red_kick_runs", [])

def save():
    tmp = DATA_FILE.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(DATA, f, ensure_ascii=False, indent=2)
    tmp.replace(DATA_FILE)

def md(uid):
    uid = str(uid)
    m = DATA["members"].setdefault(uid, {})
    defaults = {
        "pp_week": 0,
        "pp_record": 0,
        "warnings": 0,
        "gifts": 0,
        "bows": 0,
        "sales_week": 0,
        "crown_until": None,
        "diamond_until": None,
        "birthday_until": None,
    }
    for k, v in defaults.items():
        m.setdefault(k, v)
    return m

def now():
    return datetime.now(TIMEZONE)

def parse_dt(value):
    if not value:
        return None
    try:
        d = datetime.fromisoformat(value)
        if d.tzinfo is None:
            d = d.replace(tzinfo=TIMEZONE)
        return d.astimezone(TIMEZONE)
    except Exception:
        return None

def active_until(value):
    d = parse_dt(value)
    return bool(d and d > now())

def remaining(value):
    d = parse_dt(value)
    if not d or d <= now():
        return "inactif"
    delta = d - now()
    total = max(0, int(delta.total_seconds()))
    h, rem = divmod(total, 3600)
    minutes = rem // 60
    return f"{h}h {minutes:02d}min"

def sunday_maintenance(n=None):
    n = n or now()
    return n.weekday() == 6 and n.time() >= time(23, 50)

# ============================================================
# SESSIONS & NOUVELLES AFFICHES PNG
# ============================================================

FIXED = [
    ("🌙 Nocturne", time(0, 30), time(8, 0), "normal"),
    ("☕ Petit déjeuner", time(9, 0), time(9, 30), "normal"),
    ("🍹 Apéro", time(11, 30), time(12, 0), "normal"),
    ("🍽️ Repas du midi", time(12, 0), time(12, 30), "normal"),
    ("🚀 Méga Boost", time(14, 0), time(14, 30), "mega"),
    ("🍹 Apéro", time(18, 30), time(19, 0), "normal"),
    ("🌙 Repas du soir", time(19, 0), time(19, 30), "normal"),
    ("🚀 Méga Boost", time(21, 0), time(21, 30), "mega"),
]

# Événement saisonnier 2027 : dernière journée incluse.
VALENTINE_SESSION = "💝 Cadeau de Saint-Valentin"
MULTIPLIER_SESSION = "✖️ Multiplicateur Mystère"
VALENTINE_START = date(2027, 1, 1)
VALENTINE_END = date(2027, 2, 14)
DAILY_SESSION_LIMITS = {
    MULTIPLIER_SESSION: 1,
    VALENTINE_SESSION: 2,
    "💔 Retrait de favoris": 3,
}

FREE_SESSIONS = [
    "🛍️ Offre sur article",
    "🛍️ Article",
    "👗 Dressing",
    "🛍️ Lot et offre",
    "☀️ Printemps/Été",
    "🍂 Automne/Hiver",
    "👗 Femme",
    "👔 Homme",
    "🧸 Enfants",
    "⚠️ Retrait d'un avertissement",
    "💔 Retrait de favoris",
    MULTIPLIER_SESSION,
    VALENTINE_SESSION,
    "🏷️ Petits Prix",
    "👑 Coup de Cœur",
    "⚡ Speed Session",
    "👀 SOS Visibilité",
    "🕰️ Les oubliés du dressing",
    "🆕 Nouvelle pépite",
    "🌈 Couleur mystère",
    "🔤 Lettre mystère",
    "💰 Prix mystère",
    "🎯 Objectif vente",
]

# Noms GitHub confirmés dans la conversation, avec variantes connues
# si une ancienne version de l'affiche est encore présente.
SESSION_IMAGES = {
    "🌙 Nocturne": ("Nocture.png", "stop nocturne.png"),
    "☕ Petit déjeuner": ("Session Petit Déjeuner aux Douceurs Dorées.png", "Fin de la session Petit Déjeuner.png"),
    "🍹 Apéro": ("Session Apéro _ Lady’s Boost.png", "stop apéro.png"),
    "🍽️ Repas du midi": ("repas.png", "stop repas midi.png"),
    "🌙 Repas du soir": ("repas soir.png", "stop repas soir.png"),
    "🚀 Méga Boost": ("méga boost.png", "stop méga boost.png"),
    "🛍️ Offre sur article": ("1 lien offre.png", "stop offre.png"),
    "🛍️ Article": ("1 article 0.png", "stop article 0.png"),
    "👗 Dressing": ("session dressing 0.png", "stop dressing.png"),
    "🛍️ Lot et offre": ("lot offre.png", "stop lot offre.png"),
    "☀️ Printemps/Été": ("été.png", "stop ete.png"),
    "🍂 Automne/Hiver": ("hiver.png", "stop hiver.png"),
    "👗 Femme": ("femme.png", "stop femme.png"),
    "👔 Homme": ("homme.png", "stop homme.png"),
    "🧸 Enfants": ("session enfant.png", "Fin de session enfants сия.png"),
    "⚠️ Retrait d'un avertissement": ("retrait avertissement.png", "stop avertissement.png"),
    "💔 Retrait de favoris": ("retrait fav.png", "stop retrait fav.png"),
    MULTIPLIER_SESSION: ("multiplicateur mystère.png", "stop multiplicateur.png"),
    VALENTINE_SESSION: ("st valentin.png", "stop st valentin.png"),
    "🏷️ Petits Prix": ("petit prix.png", "stop petit prix.png"),
    "👑 Coup de Cœur": ("session coup de coeur.png", "stop coeur.png"),
    "⚡ Speed Session": ("session speed.png", "stop speed.png"),
    "👀 SOS Visibilité": ("sos visibilite.png", "stop sos visibilite.png"),
    "🕰️ Les oubliés du dressing": ("oublié du dressing.png", "stop oublié du dressing.png"),
    "🆕 Nouvelle pépite": ("nouvelle pépite.png", "stop nouvelle pépite.png"),
    "🌈 Couleur mystère": ("couleur mystère.png", "stop couleur mystère.png"),
    "🔤 Lettre mystère": ("lettre mystère.png", "stop lettre mysère.png"),
    "💰 Prix mystère": ("prix mystère.png", "stop prix mystère.png"),
    "🎯 Objectif vente": ("objectif vente.png", "stop objectif vente.png"),
}

IMAGE_ALIASES = {
    "Nocture.png": ("Nocturne.png",),
    "Session Petit Déjeuner aux Douceurs Dorées.png": ("Session Petit Déjeuner aux Douceurs Dorées(1).png",),
    "Fin de la session Petit Déjeuner.png": ("Fin de la session Petit Déjeuner(1).png",),
    "repas.png": ("repas midi.png",),
    "1 article 0.png": ("1 article.png", "article.png", "session article.png"),
    "stop article 0.png": ("stop article.png",),
    "session dressing 0.png": ("session dressing.png", "dressing.png"),
    "session coup de coeur.png": ("coeur.png", "coup de coeur.png"),
    "Fin de session enfants сия.png": ("stop enfant.png", "stop enfants.png"),
    "st valentin.png": ("saint valentin.png", "cadeau st valentin.png", "cadeau saint valentin.png"),
    "stop st valentin.png": ("stop saint valentin.png", "stop cadeau st valentin.png"),
    "sos visibilite.png": ("session sos visibilite.png",),
    "stop sos visibilite.png": ("stop session sos visibilite.png",),
    "oublié du dressing.png": ("oubliés du dressing.png", "les oubliés du dressing.png"),
    "stop oublié du dressing.png": ("stop oubliés du dressing.png", "stop les oubliés du dressing.png"),
    "stop lettre mysère.png": ("stop lettre mystère.png",),
}
IMAGE_EXTENSIONS = {".png", ".webp", ".jpg", ".jpeg", ".gif"}

# Anciens enregistrements issus du bot précédent : une seule session repas.
def session_image_name(name, end=None):
    if name == "🍽️ Repas":
        if end and end.hour >= 18:
            return "🌙 Repas du soir"
        return "🍽️ Repas du midi"
    return name

def image_stem_key(name):
    value = unicodedata.normalize("NFKD", Path(name).stem.casefold())
    value = "".join(c for c in value if not unicodedata.combining(c))
    value = value.replace("’", "'").replace("œ", "oe")
    return " ".join(value.split())

def resolve_image(filename):
    """Préfère le nom exact, puis les variantes explicites et les extensions réelles."""
    if not filename:
        return None
    candidates = (filename,) + IMAGE_ALIASES.get(filename, ())
    files = sorted(
        (p for p in BASE_DIR.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS),
        key=lambda p: p.name,
    )
    for candidate in candidates:
        exact = BASE_DIR / candidate
        if exact.is_file():
            return exact
        key = image_stem_key(candidate)
        matches = [p for p in files if image_stem_key(p.name) == key]
        if matches:
            matches.sort(key=lambda p: (p.suffix.lower() != Path(candidate).suffix.lower(), p.name))
            if len(matches) > 1:
                print(f"Plusieurs versions de {candidate}: {[p.name for p in matches]}; utilisation de {matches[0].name}", flush=True)
            return matches[0]
    return None

def audit_session_images():
    for name, pair in SESSION_IMAGES.items():
        if not seasonal_session_enabled(name, now().date()):
            continue
        for label, filename in zip(("DÉBUT", "STOP"), pair):
            path = resolve_image(filename)
            if path:
                print(f"[AFFICHE OK] {name} {label}: {path.name}", flush=True)
            else:
                print(f"[AFFICHE MANQUANTE] {name} {label}: {filename}", flush=True)
    if not resolve_image("stop.png"):
        print("[AFFICHE MANQUANTE] STOP de secours: stop.png", flush=True)


session = None
last_free_session = None
pending_return_checks = set()

def current_fixed(n=None):
    n = n or now()
    for name, start_t, end_t, kind in FIXED:
        start = datetime.combine(n.date(), start_t, tzinfo=TIMEZONE)
        end = datetime.combine(n.date(), end_t, tzinfo=TIMEZONE)
        if start <= n < end:
            return name, start, end, kind
    return None

def next_fixed_start(n=None):
    n = n or now()
    candidates = []
    for _, start_t, _, _ in FIXED:
        d = datetime.combine(n.date(), start_t, tzinfo=TIMEZONE)
        if d > n:
            candidates.append(d)
    if candidates:
        return min(candidates)
    tomorrow = n.date() + timedelta(days=1)
    return datetime.combine(tomorrow, FIXED[0][1], tzinfo=TIMEZONE)

def claim_key(name, start):
    return f"{name}|{start.strftime('%Y-%m-%dT%H:%M')}"

def seasonal_session_enabled(name, day):
    return name != VALENTINE_SESSION or VALENTINE_START <= day <= VALENTINE_END

def daily_session_count(name, day):
    day_key = day.isoformat()
    # Récupère aussi les sessions du jour de l'ancienne version, avant la migration.
    prefix = f"{name}|{day_key}T"
    historical = sum(str(key).startswith(prefix) for key in DATA.get("session_claims", []))
    saved = int(DATA.get("daily_session_counts", {}).get(day_key, {}).get(name, 0))
    return max(historical, saved)

def session_daily_available(name, day):
    if not seasonal_session_enabled(name, day):
        return False
    limit = DAILY_SESSION_LIMITS.get(name)
    return limit is None or daily_session_count(name, day) < limit

async def claim_session(name, start):
    key = claim_key(name, start)
    async with data_lock:
        claims = DATA.setdefault("session_claims", [])
        old_name = "🍽️ Repas" if name in ("🍽️ Repas du midi", "🌙 Repas du soir") else name
        if key in claims or claim_key(old_name, start) in claims:
            return False
        # Le plafond est vérifié sous verrou, puis sauvegardé durablement.
        day = start.date()
        if not session_daily_available(name, day):
            return False
        if name in DAILY_SESSION_LIMITS:
            counts = DATA.setdefault("daily_session_counts", {})
            day_key = day.isoformat()
            counts.setdefault(day_key, {})[name] = daily_session_count(name, day) + 1
            oldest = (day - timedelta(days=14)).isoformat()
            for saved_day in list(counts):
                if saved_day < oldest:
                    counts.pop(saved_day, None)
        claims.append(key)
        DATA["session_claims"] = claims[-100:]
        save()
    return True

async def send_image(channel, filename, fallback=None):
    for candidate in dict.fromkeys((filename, fallback)):
        if not candidate:
            continue
        path = resolve_image(candidate)
        if path is None:
            print(f"Image absente: {candidate} (dossier {BASE_DIR})", flush=True)
            continue
        try:
            await channel.send(file=discord.File(path))
            return True
        except Exception as exc:
            print(f"Image impossible {path.name}: {exc}", flush=True)
    return False

def session_participation_summary(active):
    """Nombre de membres distincts et nombre de retours à faire par lien."""
    participants = set(active.get("participants", ()))
    links = active.get("links", {})
    exempt = {links[mid] for mid in active.get("no_return_links", ()) if mid in links} & participants
    returning = participants - exempt
    expected = max(0, len(returning) - 1)
    summary = (
        f"👥 **{len(participants)} participante(s)**"
        f"\n✅/❌ **{expected} réaction(s) attendue(s) sous chaque lien** "
        "(une par personne, hors réactions de Lady)."
    )
    if exempt:
        summary += (
            f"\n🎀 Nœud : **{len(returning)} réaction(s)** sous le lien sans rendre. "
            "La personne qui a utilisé le nœud est dispensée de faire les retours."
        )
    if set(links.values()) - participants:
        summary += (
            f"\nLien bonus d'une personne non comptée parmi les participantes : "
            f"**{len(returning)} réaction(s)**."
        )
    return summary

async def refresh_session_announcement(active, channel):
    base = active.get("announcement_text")
    if not base:
        return
    content = base + "\n\n" + session_participation_summary(active)
    if active.get("announcement_rendered") == content:
        return
    try:
        message = active.get("announcement")
        if message is None and active.get("announcement_id"):
            message = await channel.fetch_message(int(active["announcement_id"]))
            active["announcement"] = message
        if message is None:
            return
        await message.edit(content=content)
        active["announcement_rendered"] = content
    except discord.HTTPException as exc:
        print(f"[Compteur session] {exc}", flush=True)

async def begin_session(name, start, end, kind, is_free=False):
    global session

    channel = bot.get_channel(SALON_SESSIONS_ID)
    if channel is None:
        try:
            channel = await bot.fetch_channel(SALON_SESSIONS_ID)
        except Exception as exc:
            print("Salon sessions introuvable:", exc)
            return

    dressing_count = random.randint(3, 10) if name == "👗 Dressing" else None
    lot_count = random.randint(2, 10) if name == "🛍️ Lot et offre" else None
    is_multiplier = name == MULTIPLIER_SESSION
    is_valentine = name == VALENTINE_SESSION

    session = {
        "name": name,
        "start": start,
        "end": end,
        "kind": kind,
        "free": is_free,
        "normal": set(),
        "participants": set(),
        "dressing_count": dressing_count,
        "lot_count": lot_count,
        "is_multiplier": is_multiplier,
        "links": {},
        "no_return_links": set(),
        "bow_claimed": False,
        "mega_10_unlocked": False,
        "mega_10_rewarded": set(),
    }

    async with data_lock:
        DATA["active_session"] = {
            "name": name,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "kind": kind,
            "bow_claimed": False,
            "bow_links": {},
        }
        if is_multiplier:
            DATA["active_session"]["multiplier_participants"] = []
        elif is_valentine:
            DATA["active_session"]["valentine_participants"] = []
            DATA["active_session"]["valentine_links"] = {}
        save()

    start_img = SESSION_IMAGES.get(name, (None, None))[0]
    if start_img:
        await send_image(channel, start_img)

    if name == "🌙 Nocturne":
        text = f"🌙 **NOCTURNE** — 1 lien article = 1 favori.\n⏰ Fin à *{end:%H:%M}*."
    elif name == "☕ Petit déjeuner":
        text = f"☕ **PETIT DÉJEUNER** — 1 lien dressing = faire un lot de 3 articles et une offre sur ce lot.\n⏰ Fin à *{end:%H:%M}*."
    elif name == "🍹 Apéro":
        text = f"🍹 **APÉRO** — 1 lien article = 1 favori.\n⏰ Fin à *{end:%H:%M}*."
    elif name == "🚀 Méga Boost":
        text = f"🚀 **MÉGA BOOST** — 1 lien article = 1 favori. Lots à gagner en fin de session ! Aucun bonus utilisable pendant la session.\n⏰ Fin à *{end:%H:%M}*."
    elif name == "🛍️ Offre sur article":
        text = f"🛍️ **OFFRE SUR 1 ARTICLE** — 1 lien dressing = faire une offre sur 1 article du dressing.\n⏰ Fin à *{end:%H:%M}*."
    elif name == "☀️ Printemps/Été":
        text = f"☀️ **PRINTEMPS / ÉTÉ** — 1 lien article de printemps ou d'été = 1 favori.\n⏰ Fin à *{end:%H:%M}*."
    elif name == "🍂 Automne/Hiver":
        text = f"🍂 **AUTOMNE / HIVER** — 1 lien article d'automne ou d'hiver = 1 favori.\n⏰ Fin à *{end:%H:%M}*."
    elif name == "👗 Femme":
        text = f"👗 **FEMME** — 1 lien article femme = 1 favori.\n⏰ Fin à *{end:%H:%M}*."
    elif name == "👔 Homme":
        text = f"👔 **HOMME** — 1 lien article homme = 1 favori.\n⏰ Fin à *{end:%H:%M}*."
    elif name == "🧸 Enfants":
        text = f"🧸 **ENFANTS** — 1 lien article enfant = 1 favori.\n⏰ Fin à *{end:%H:%M}*."
    elif name == "🏷️ Petits Prix":
        text = f"🏷️ **PETITS PRIX** — 1 lien article à moins de 10 € = 1 favori.\n⏰ Fin à *{end:%H:%M}*."
    elif name == "⚠️ Retrait d'un avertissement":
        text = f"⚠️ **RETRAIT D'UN AVERTISSEMENT** — 1 lien article = 1 favori. Participation : retrait d'un avertissement en fin de session si tu en as un.\n⏰ Fin à *{end:%H:%M}*."
    elif name == "👗 Dressing":
        text = f"👗 **SESSION DRESSING** — 1 lien dressing = mettre **{dressing_count} articles** en favoris dans ce dressing.\n⏰ Fin à *{end:%H:%M}*."
    elif name == "🛍️ Lot et offre":
        text = f"🛍️ **SESSION LOT ET OFFRE** : Créez un lot de **{lot_count} articles** et faites une offre !\n⏰ Fin à *{end.strftime('%H:%M')}*."
    elif name == MULTIPLIER_SESSION:
        text = f"✖️ **MULTIPLICATEUR MYSTÈRE** 🎲 : 1 lien, 1 PP + un bonus surprise de 2 à 6 PP révélé à la fin !\n⏰ Fin à *{end.strftime('%H:%M')}*."
    elif name == VALENTINE_SESSION:
        text = (
            "💝 **CADEAU DE SAINT-VALENTIN**\n"
            "1 lien article (une idée de cadeau) = 1 favori et +1 PP.\n"
            "🎁 À la fin, une participante ayant posé son lien normal sera tirée au sort et gagnera 1 cadeau !\n"
            f"⏰ Fin à *{end.strftime('%H:%M')}*."
        )
    elif name == "🍽️ Repas du midi":
        text = f"🍽️ **REPAS DU MIDI** — 1 lien dressing = 3 favoris.\n⏰ Fin à *{end.strftime('%H:%M')}*."
    elif name == "🌙 Repas du soir":
        text = f"🌙 **REPAS DU SOIR** — 1 article = 1 offre.\n⏰ Fin à *{end.strftime('%H:%M')}*."
    elif name == "🛍️ Article":
        text = f"🛍️ **SESSION ARTICLE** — 1 lien article = 1 favori.\n⏰ Fin à *{end.strftime('%H:%M')}*."
    elif name == "👑 Coup de Cœur":
        text = f"👑 **COUP DE CŒUR** — 1 lien article = 1 favori.\n⏰ Fin à *{end.strftime('%H:%M')}*."
    elif name == "⚡ Speed Session":
        text = f"⚡ **SPEED SESSION EXPRESS** (5 min chrono) — 1 lien article = 1 favori.\n⏰ Fin à *{end:%H:%M}*."
    elif name == "👀 SOS Visibilité":
        text = f"👀 **SOS VISIBILITÉ** — 1 lien d'un article ayant moins de 5 vues = 1 favori.\n⏰ Fin à *{end:%H:%M}*."
    elif name == "🕰️ Les oubliés du dressing":
        text = f"🕰️ **LES OUBLIÉS DU DRESSING** — 1 lien d'un article publié depuis plus d'un mois = 1 favori.\n⏰ Fin à *{end:%H:%M}*."
    elif name == "🆕 Nouvelle pépite":
        text = f"🆕 **NOUVELLE PÉPITE** — 1 lien d'un article publié depuis moins de 24 h = 1 favori.\n⏰ Fin à *{end:%H:%M}*."
    elif name == "🌈 Couleur mystère":
        color = random.choice(("noir", "blanc", "rouge", "rose", "bleu", "vert", "jaune", "orange", "violet", "beige", "gris", "marron"))
        text = f"🌈 **COULEUR MYSTÈRE** — Lady a choisi : **{color.upper()}** !\n1 lien d'un article de cette couleur = 1 favori.\n⏰ Fin à *{end:%H:%M}*."
    elif name == "🔤 Lettre mystère":
        letter = random.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
        text = f"🔤 **LETTRE MYSTÈRE** — Lady a choisi la lettre **{letter}** !\n1 lien d'un article dont la marque commence par **{letter}** = 1 favori.\n⏰ Fin à *{end:%H:%M}*."
    elif name == "💰 Prix mystère":
        max_price = random.randint(2, 15)
        text = f"💰 **PRIX MYSTÈRE** — Lady a choisi un prix maximum de **{max_price} €** !\n1 lien d'un article à ce prix ou moins = 1 favori.\n⏰ Fin à *{end:%H:%M}*."
    elif name == "🎯 Objectif vente":
        text = f"🎯 **OBJECTIF VENTE** — 1 lien d'un article que tu souhaites absolument vendre = 1 offre.\n⏰ Fin à *{end:%H:%M}*."
    elif name == "💔 Retrait de favoris":
        text = (
            f"💔 **SESSION RETRAIT DE FAVORIS**\n"
            f"Posez le lien de votre dressing et retirez les favoris des autres dressings.\n"
            f"💗 Cette session compte bien **+1 PP**.\n"
            f"⏰ Fin à *{end.strftime('%H:%M')}*."
        )
    else:
        text = f"✨ **{name}**\n⏰ Fin à *{end.strftime('%H:%M')}*."

    text += (
        "\n✅ **Fait** (favori, offre ou règle de la session effectuée)."
        "\n❌ **Article déjà en favori**."
        "\nSeules ces deux réactions sont prises en compte : choisissez une seule par lien."
    )
    content = text + "\n\n" + session_participation_summary(session)
    announcement = await channel.send(content)
    session["announcement"] = announcement
    session["announcement_text"] = text
    session["announcement_rendered"] = content
    announcement_id = getattr(announcement, "id", None)
    if announcement_id is not None:
        session["announcement_id"] = announcement_id
        async with data_lock:
            info = DATA.get("active_session") or {}
            info["announcement_id"] = announcement_id
            info["announcement_text"] = text
            save()

    if kind == "mega":
        discussion = bot.get_channel(SALON_DISCUSSION_ID)
        if discussion:
            try:
                await discussion.send("@everyone 🚀 *Le Méga Boost vient de commencer !*")
            except Exception:
                pass
    elif is_multiplier:
        try:
            discussion = bot.get_channel(SALON_DISCUSSION_ID)
            if discussion is None:
                discussion = await bot.fetch_channel(SALON_DISCUSSION_ID)
            await discussion.send(
                f"@everyone ✖️ **C'est l'heure du Multiplicateur Mystère !** 🎲\n"
                f"Rendez-vous maintenant dans <#{SALON_SESSIONS_ID}> ! "
                f"1 lien = 1 PP + 2 à 6 PP supplémentaires révélés à la fin. "
                f"⏰ Fin à **{end:%H:%M}**.",
                allowed_mentions=discord.AllowedMentions(everyone=True, roles=False, users=False),
            )
        except Exception as exc:
            print(f"[Multiplicateur] Annonce discussion impossible: {exc}", flush=True)

    print(f"Session lancée: {name} jusqu'à {end:%H:%M}")

def is_return_reaction(emoji):
    return str(emoji).replace("\ufe0f", "") in RETURN_REACTIONS

async def add_return_reactions(message):
    # Poser uniquement les deux choix officiels sur les liens acceptés.
    for emoji in RETURN_REACTIONS:
        try:
            await message.add_reaction(emoji)
        except discord.HTTPException as exc:
            print(f"[Réactions] {message.id} : {exc}", flush=True)

async def missing_return_messages(member, old_session, channel):
    no_return_links = old_session.get("no_return_links", set())
    links = old_session.get("links", {})
    if any(links.get(message_id) == member.id for message_id in no_return_links):
        return []

    missing = []
    for message_id, owner_id in links.items():
        if owner_id == member.id:
            continue
        try:
            message = await channel.fetch_message(message_id)
        except Exception:
            continue

        reacted = False
        for reaction in message.reactions:
            if not is_return_reaction(reaction.emoji):
                continue
            try:
                async for user in reaction.users():
                    if user.id == member.id:
                        reacted = True
                        break
            except Exception:
                pass
            if reacted:
                break
        if not reacted:
            missing.append(message)
    return missing

async def member_has_returned(member, old_session, channel):
    return not await missing_return_messages(member, old_session, channel)

async def return_check_after_10_minutes(old_session, channel):
    key = f"{old_session['name']}|{old_session['start'].isoformat()}"
    if key in pending_return_checks:
        return
    pending_return_checks.add(key)
    try:
        participants = list(old_session.get("participants", set()))
        if not participants or not old_session.get("links"):
            return

        waiting = {}
        for uid in participants:
            member = channel.guild.get_member(uid)
            if not member:
                continue
            missing = await missing_return_messages(member, old_session, channel)
            if not missing:
                continue

            waiting[uid] = member
            jump_links = "\n".join(f"🔗 {message.jump_url}" for message in missing)
            try:
                if is_lady_admin(member):
                    await member.send(
                        f"⚠️ **{old_session['name']} terminée**\n\n"
                        f"Tu n'es pas encore à jour ! Il te manque **{len(missing)} lien(s)**.\n"
                        "Tu as **10 minutes** pour terminer tes retours. **Aucun avertissement ne sera ajouté.**\n\n"
                        f"**Liste des liens manquants :**\n{jump_links}"
                    )
                else:
                    await member.send(
                        f"⚠️ **{old_session['name']} terminée**\n\n"
                        f"Tu n'es pas encore à jour ! Il te manque **{len(missing)} lien(s)**.\n"
                        "Tu as **10 minutes** pour te mettre à jour, sinon tu recevras un avertissement.\n\n"
                        f"**Liste des liens manquants :**\n{jump_links}"
                    )
            except Exception:
                pass

        if not waiting:
            return

        deadline = now() + timedelta(minutes=10)
        while waiting and now() < deadline:
            await asyncio.sleep(15)
            for uid, member in list(waiting.items()):
                if await member_has_returned(member, old_session, channel):
                    try:
                        await member.send(
                            "✅ **Tu es à jour !**\n"
                            "Tous les liens de la session ont bien été rendus.\n"
                            "**Aucun avertissement.** 🌸"
                        )
                    except Exception:
                        pass
                    waiting.pop(uid, None)

        for uid, member in list(waiting.items()):
            if await member_has_returned(member, old_session, channel):
                try:
                    await member.send(
                        "✅ **Tu es à jour !**\n"
                        "Tous les liens de la session ont bien été rendus.\n"
                        "**Aucun avertissement.** 🌸"
                    )
                except Exception:
                    pass
                continue

            if is_lady_admin(member):
                continue

            async with data_lock:
                m = md(member.id)
                m["warnings"] = int(m.get("warnings", 0)) + 1
                warnings = m["warnings"]
                save()

            try:
                await member.send(
                    f"⚠️ Tu n'étais toujours pas à jour après les 10 minutes : "
                    f"**+1 avertissement ({warnings}/3)**."
                )
            except Exception:
                pass

            if warnings >= 3:
                try:
                    await member.timeout(
                        timedelta(hours=24),
                        reason="Lady : 3 avertissements — blocage 24 h"
                    )
                    try:
                        await member.send("⛔ Tu as atteint **3 avertissements** : blocage pendant **24 h**.")
                    except Exception:
                        pass
                except Exception as exc:
                    print(f"Impossible de timeout {member}: {exc}")
    finally:
        pending_return_checks.discard(key)

def is_lady_admin(member):
    if getattr(member.guild_permissions, "administrator", False):
        return True
    try:
        admin_channel = member.guild.get_channel(SALON_ADMIN_ID)
        return bool(admin_channel and admin_channel.permissions_for(member).view_channel)
    except Exception:
        return False

async def finish_session():
    global session
    if not session:
        return

    old = session
    session = None

    channel = bot.get_channel(SALON_SESSIONS_ID)
    if channel is None:
        return

    stop_img = SESSION_IMAGES.get(old["name"], (None, None))[1]
    await send_image(channel, stop_img, fallback="stop.png")

    # Paiement du multiplicateur avant suppression de l'état persistant.
    await settle_active_session(channel)

    participants = list(old["participants"])
    await channel.send(
        f"⛔ **Fin de {old['name']}**\n"
        + session_participation_summary(old)
    )

    if old["name"] == "⚠️ Retrait d'un avertissement" and participants:
        removed_lines = []
        async with data_lock:
            for uid in participants:
                m = md(uid)
                before = int(m.get("warnings", 0))
                if before > 0:
                    m["warnings"] = before - 1
                    member = channel.guild.get_member(uid)
                    mention = member.mention if member else f"<@{uid}>"
                    removed_lines.append(f"{mention} → **-1 avertissement** ({m['warnings']}/3)")
            save()
        if removed_lines:
            await channel.send("⚠️ **Retrait d'avertissement :**\n" + "\n".join(removed_lines))

    if old["kind"] != "mega" and old["name"] != "💔 Retrait de favoris":
        asyncio.create_task(return_check_after_10_minutes(old, channel))

    if old["kind"] == "mega" and participants:
        if len(participants) >= 3:
            winners = random.sample(participants, 3)
            rewards = ["gift", "bow", "crown"]
            random.shuffle(rewards)
            lines = []

            async with data_lock:
                for uid, reward in zip(winners, rewards):
                    member = channel.guild.get_member(uid)
                    m = md(uid)

                    if reward == "gift":
                        m["gifts"] += 1
                        label = "🎁 1 cadeau"
                    elif reward == "bow":
                        m["bows"] += 1
                        label = "🎀 1 nœud"
                    else:
                        m["crown_until"] = (now() + timedelta(hours=24)).isoformat()
                        label = "👑 Couronne pendant 24 h"

                    mention = member.mention if member else f"<@{uid}>"
                    lines.append(f"{mention} → *{label}*")
                save()

            await channel.send("🎉 **Gagnantes du Méga Boost :**\n" + "\n".join(lines))
        else:
            await channel.send("💗 Il faut au moins *3 participantes différentes* pour le tirage du Méga Boost.")

def eligible_free_sessions(n, cutoff):
    midnight = datetime.combine(n.date() + timedelta(days=1), time.min, tzinfo=TIMEZONE)
    choices = []
    for name in FREE_SESSIONS:
        if not session_daily_available(name, n.date()):
            continue
        # Les événements spéciaux durent bien 10 minutes, sans chevaucher
        # une session fixe, la maintenance ou la journée suivante.
        if name in (MULTIPLIER_SESSION, VALENTINE_SESSION):
            if min(cutoff, midnight) - n < timedelta(minutes=10):
                continue
        choices.append(name)
    different = [name for name in choices if name != last_free_session]
    return different or choices

async def launch_free(n=None):
    global last_free_session
    n = n or now()

    if sunday_maintenance(n):
        return

    cutoff = next_fixed_start(n)
    if n.weekday() == 6:
        maintenance_start = datetime.combine(n.date(), time(23, 50), tzinfo=TIMEZONE)
        if n < maintenance_start:
            cutoff = min(cutoff, maintenance_start)
    choices = eligible_free_sessions(n, cutoff)
    if not choices:
        return

    name = random.choice(choices)
    duration = 5 if name == "⚡ Speed Session" else 10
    end = min(n + timedelta(minutes=duration), cutoff)

    if (end - n).total_seconds() < 30:
        return

    if not await claim_session(name, n.replace(second=0, microsecond=0)):
        return

    last_free_session = name
    await begin_session(name, n, end, "normal", is_free=True)

@tasks.loop(seconds=15)
async def scheduler():
    global session
    n = now()

    async with session_lock:
        if sunday_maintenance(n):
            if session:
                await finish_session()
            return

        if session and n >= session["end"]:
            await finish_session()

        fixed = current_fixed(n)
        if fixed:
            name, start, end, kind = fixed

            if session and session["name"] == name and session["start"] == start:
                return

            if session:
                await finish_session()

            if await claim_session(name, start):
                await begin_session(name, start, end, kind, is_free=False)
            return

        if session is None:
            await launch_free(n)

@scheduler.before_loop
async def before_scheduler():
    await bot.wait_until_ready()

# ============================================================
# MESSAGES TEMPORAIRES
# ============================================================

async def temp_message(channel, text, seconds=3):
    try:
        await channel.send(text, delete_after=seconds)
    except Exception:
        pass

# ============================================================
# ROLES
# ============================================================

async def set_week_roles(member, rose=False, green=False, orange=False, red=False):
    wanted = {
        ROLE_ROSE: rose,
        ROLE_VERT: green,
        ROLE_ORANGE: orange,
        ROLE_ROUGE: red,
    }

    for role_name, should_have in wanted.items():
        role = discord.utils.get(member.guild.roles, name=role_name)
        if not role:
            continue
        try:
            if should_have and role not in member.roles:
                await member.add_roles(role, reason="Mise à jour Lady")
            elif not should_have and role in member.roles:
                await member.remove_roles(role, reason="Mise à jour Lady")
        except Exception as exc:
            print(f"Erreur rôle {role_name} pour {member}: {exc}")

def registered_first_week(member, at=None):
    at = at or now()
    if not member.joined_at or str(member.id) not in DATA.get("registrations", {}):
        return False
    joined = member.joined_at.astimezone(TIMEZONE)
    monday = datetime.combine(at.date() - timedelta(days=at.weekday()), time.min, tzinfo=TIMEZONE)
    return monday <= joined < monday + timedelta(days=7)

def group_access_state(user_id):
    uid = str(user_id)
    state = DATA.setdefault("group_session_access", {}).setdefault(
        uid, {"links_used": 0, "group_pp_earned": 0}
    )
    total_pp = int(md(user_id).get("pp_week", 0))
    group_pp = max(0, int(state.get("group_pp_earned", 0)))
    classic_pp = max(0, total_pp - group_pp)
    used = max(0, int(state.get("links_used", 0)))
    allowed_links = 3 * (classic_pp // GROUP_ACCESS_PP_STEP)
    remaining = max(0, allowed_links - used)
    next_unlock = GROUP_ACCESS_PP_STEP * ((classic_pp // GROUP_ACCESS_PP_STEP) + 1)
    return state, classic_pp, used, allowed_links, remaining, next_unlock

async def sync_group_access(member):
    if member.bot:
        return
    role = discord.utils.get(member.guild.roles, name=ROLE_SANS_SESSION)
    if not role:
        return
    _, classic_pp, _, _, remaining, next_unlock = group_access_state(member.id)
    eligible = remaining > 0
    try:
        if eligible and role not in member.roles:
            await member.add_roles(role, reason="Lady : liens sans session débloqués")
            try:
                await member.send(
                    f"🔓 **Boost sans session débloqué !** Tu as atteint **{classic_pp} PP de sessions**. "
                    f"Tu peux faire **{remaining} passage(s)** dans le sans-session. 💗"
                )
            except (discord.Forbidden, discord.HTTPException):
                pass
        elif not eligible and role in member.roles:
            await member.remove_roles(role, reason="Lady : quota sans session utilisé")
            try:
                if classic_pp >= GROUP_ACCESS_PP_STEP:
                    await member.send(
                        f"🔒 **Tes 3 passages dans le Boost sans session sont utilisés.** "
                        f"Il faut maintenant refaire **{GROUP_ACCESS_PP_STEP} PP de sessions** et atteindre **{next_unlock} PP de sessions** "
                        "pour débloquer 3 nouveaux passages. 💗"
                    )
            except (discord.Forbidden, discord.HTTPException):
                pass
    except (discord.Forbidden, discord.HTTPException) as exc:
        print(f"Accès sans session impossible pour {member}: {exc}")

async def configure_group_access(guild):
    channel = guild.get_channel(SALON_GROUPE_SESSION_ID)
    if channel is None:
        return
    try:
        role = discord.utils.get(guild.roles, name=ROLE_SANS_SESSION)
        if role is None:
            role = await guild.create_role(name=ROLE_SANS_SESSION, reason="Lady : accès sans session")

        everyone = channel.overwrites_for(guild.default_role)
        everyone.view_channel = True
        everyone.send_messages = True
        everyone.read_message_history = True
        everyone.add_reactions = True
        await channel.set_permissions(guild.default_role, overwrite=everyone, reason="Lady : contrôle sans session")

        for member in guild.members:
            await sync_group_access(member)
    except (discord.Forbidden, discord.HTTPException) as exc:
        print("Configuration du salon sans session impossible:", exc)

async def update_week_role(member):
    if not isinstance(member, discord.Member):
        return
    m = md(member.id)
    if m["pp_week"] >= WEEKLY_PP_REQUIRED or registered_first_week(member):
        await set_week_roles(member, green=True)
    else:
        orange = discord.utils.get(member.guild.roles, name=ROLE_ORANGE)
        red = discord.utils.get(member.guild.roles, name=ROLE_ROUGE)
        if (orange and orange in member.roles) or (red and red in member.roles):
            return
        await set_week_roles(member, rose=True)

# ============================================================
# PP ET BONUS
# ============================================================

def credit_pp_locked(user_id, count=1):
    """Appeler uniquement avec data_lock acquis."""
    m = md(user_id)
    before = int(m["pp_week"])
    m["pp_week"] = before + count
    m["pp_record"] = max(int(m.get("pp_record", 0)), m["pp_week"])
    m["gifts"] += (m["pp_week"] // GIFT_PP_STEP) - (before // GIFT_PP_STEP)
    if m["pp_week"] // DIAMOND_PP_STEP > before // DIAMOND_PP_STEP:
        m["diamond_until"] = (now() + timedelta(hours=24)).isoformat()
    return m["pp_week"]

async def award_pp(member, count=1):
    async with data_lock:
        current = credit_pp_locked(member.id, count)
        save()
    await update_week_role(member)
    await sync_group_access(member)
    return current

async def settle_active_session(channel):
    """Verse les bonus de fin et retire l'état actif dans la même sauvegarde."""
    async with data_lock:
        info = DATA.get("active_session") or {}
        uids = set(info.get("multiplier_participants", []))
        extra = random.randint(2, 6) if uids else 0
        for uid in uids:
            credit_pp_locked(uid, extra)
        valentine_uids = sorted(set(info.get("valentine_participants", [])))
        winner = random.choice(valentine_uids) if valentine_uids else None
        if winner is not None:
            m = md(winner)
            m["gifts"] = int(m.get("gifts", 0)) + 1
        DATA.pop("active_session", None)
        save()
    if winner is not None:
        await channel.send(
            f"💝 **Tirage Saint-Valentin : bravo <@{winner}> !** "
            f"Tu remportes **1 cadeau 🎁** parmi les {len(valentine_uids)} participante(s)."
        )
    if extra:
        for uid in uids:
            member = channel.guild.get_member(int(uid))
            if member:
                await update_week_role(member)
                await sync_group_access(member)
        await channel.send(
            f"🎲 **Multiplicateur Mystère : +{extra} PP supplémentaires** "
            f"pour chacune des {len(uids)} participante(s) ! 💗"
        )

def has_bonus_marker(content, marker):
    clean = (content or "").replace("\ufe0f", "")
    wanted = marker.replace("\ufe0f", "")
    return wanted in clean

async def reject_extra_bow(msg):
    feedback = (
        "🎀 Le nœud de cette session a déjà été utilisé par une autre participante, "
        "ou par toi. **Un seul lien sans rendre est autorisé pour toute la session.** "
        "Ton nœud n'a pas été retiré : tu pourras l'utiliser lors d'une autre session. "
        "Tu peux aussi reposer un lien normal sans le 🎀."
    )
    try:
        await msg.author.send(feedback)
    except discord.HTTPException:
        await temp_message(msg.channel, f"{msg.author.mention} un seul nœud 🎀 est autorisé pour toute la session ; ton lien n'est pas validé.")
    try:
        await msg.delete()
    except discord.HTTPException:
        pass

async def participation(msg):
    global session
    if not session:
        return

    uid = msg.author.id
    content = msg.content or ""
    kind = session["kind"]

    if session.get("name") == "👗 Dressing":
        dressing_url = extract_vinted_url(content)
        if dressing_url:
            async with data_lock:
                reg = DATA.setdefault("registrations", {}).setdefault(str(uid), {})
                reg["vinted_dressing_url"] = dressing_url
                save()

    if kind == "mega":
        if any(x in content for x in ("🎁", "🎀", "👑", "💎", "🎂")):
            await temp_message(
                msg.channel,
                f"🚀 {msg.author.mention} aucun bonus 🎁 🎀 👑 💎 🎂 n'est utilisable pendant le Méga Boost."
            )
            return

        # Les liens valides du Méga reçoivent aussi les deux réactions.
        session["links"][msg.id] = uid
        if uid not in session["normal"]:
            session["normal"].add(uid)
            session["participants"].add(uid)
            current = await award_pp(msg.author)
            await temp_message(
                msg.channel,
                f"💗 {msg.author.mention} *+1 PP* — tu es maintenant à *{current}/{WEEKLY_PP_REQUIRED} PP* cette semaine."
            )

            if len(session["participants"]) >= 10:
                to_reward = [
                    p_id for p_id in session["participants"]
                    if p_id not in session["mega_10_rewarded"]
                ]
                if to_reward:
                    async with data_lock:
                        for p_id in to_reward:
                            md(p_id)["bows"] += 1
                            session["mega_10_rewarded"].add(p_id)
                        save()

                    first_unlock = not session["mega_10_unlocked"]
                    session["mega_10_unlocked"] = True
                    if first_unlock:
                        await msg.channel.send(
                            "🎉 **10 participantes au Méga Boost !**\n"
                            "Toutes les participantes de ce Méga gagnent **+1 🎀 lien sans rendre** !"
                        )
                    elif uid in to_reward:
                        await temp_message(
                            msg.channel,
                            f"🎀 {msg.author.mention} le Méga a déjà atteint 10 participantes : "
                            "tu gagnes **+1 🎀 lien sans rendre**."
                        )
        return

    # Le PP normal est compté maintenant, le bonus est tiré à la fin.
    if session.get("is_multiplier"):
        if has_bonus_marker(content, "🎀"):
            await temp_message(msg.channel, f"🎀 {msg.author.mention} le nœud n'est pas utilisable pendant le Multiplicateur Mystère.")
            return
        if uid not in session["normal"]:
            async with data_lock:
                info = DATA.get("active_session") or {}
                pending = info.get("multiplier_participants")
                if pending is None:
                    print("État du multiplicateur indisponible.", flush=True)
                    return
                if str(uid) in pending:
                    return
                pending.append(str(uid))
                current = credit_pp_locked(uid)
                session["normal"].add(uid)
                session["participants"].add(uid)
                session["links"][msg.id] = uid
                save()
            await update_week_role(msg.author)
            await sync_group_access(msg.author)
            await temp_message(
                msg.channel,
                f"✖️ {msg.author.mention} **+1 PP** — {current}/{WEEKLY_PP_REQUIRED} PP cette semaine. "
                "Ton bonus mystère sera révélé à la fin."
            )
        return

    async with data_lock:
        m = md(uid)

        if has_bonus_marker(content, "🎀"):
            info = DATA.get("active_session") or {}
            if session.get("bow_claimed") or session.get("no_return_links") or info.get("bow_claimed"):
                asyncio.create_task(reject_extra_bow(msg))
                return
            if int(m["bows"]) <= 0:
                asyncio.create_task(temp_message(msg.channel, f"🎀 {msg.author.mention} tu n'as pas de nœud disponible."))
                return
            before_bows = m["bows"]
            m["bows"] = int(before_bows) - 1
            info["bow_claimed"] = True
            info.setdefault("bow_links", {})[str(msg.id)] = uid
            try:
                save()
            except Exception:
                m["bows"] = before_bows
                info["bow_claimed"] = False
                info["bow_links"].pop(str(msg.id), None)
                raise
            session["bow_claimed"] = True
            session["participants"].add(uid)
            session["links"][msg.id] = uid
            session["no_return_links"].add(msg.id)
            asyncio.create_task(temp_message(
                msg.channel,
                f"🎀 {msg.author.mention} ton lien sans rendre est validé. Il te reste *{m['bows']} nœud(s)*."
            ))
            return

        if has_bonus_marker(content, "🎁"):
            if m["gifts"] <= 0:
                asyncio.create_task(temp_message(msg.channel, f"🎁 {msg.author.mention} tu n'as pas de cadeau disponible."))
                return
            m["gifts"] -= 1
            save()
            session["links"][msg.id] = uid
            asyncio.create_task(temp_message(
                msg.channel,
                f"🎁 {msg.author.mention} ton lien supplémentaire est validé. Il te reste *{m['gifts']} cadeau(x)*."
            ))
            return

        if has_bonus_marker(content, "👑"):
            if not active_until(m.get("crown_until")):
                asyncio.create_task(temp_message(msg.channel, f"👑 {msg.author.mention} ta couronne n'est pas active."))
                return
            session["links"][msg.id] = uid
            asyncio.create_task(temp_message(msg.channel, f"👑 {msg.author.mention} lien bonus Couronne validé."))
            return

        if has_bonus_marker(content, "🎂"):
            if not active_until(m.get("birthday_until")):
                asyncio.create_task(temp_message(msg.channel, f"🎂 {msg.author.mention} ton bonus anniversaire n'est pas actif."))
                return
            session["links"][msg.id] = uid
            asyncio.create_task(temp_message(msg.channel, f"🎂 {msg.author.mention} lien bonus Anniversaire validé."))
            return

        if has_bonus_marker(content, "💎"):
            if not active_until(m.get("diamond_until")):
                asyncio.create_task(temp_message(msg.channel, f"💎 {msg.author.mention} ton diamant n'est pas actif."))
                return
            session["links"][msg.id] = uid
            asyncio.create_task(temp_message(msg.channel, f"💎 {msg.author.mention} lien bonus Diamant validé."))
            return

    session["links"][msg.id] = uid

    if uid not in session["normal"]:
        if session["name"] == VALENTINE_SESSION:
            async with data_lock:
                info = DATA.get("active_session") or {}
                pending = info.get("valentine_participants")
                if pending is None:
                    print("État Saint-Valentin indisponible.", flush=True)
                    return
                if str(uid) in pending:
                    return
                pending.append(str(uid))
                info.setdefault("valentine_links", {})[str(msg.id)] = uid
                current = credit_pp_locked(uid)
                session["normal"].add(uid)
                session["participants"].add(uid)
                save()
            await update_week_role(msg.author)
            await sync_group_access(msg.author)
        else:
            session["normal"].add(uid)
            session["participants"].add(uid)
            current = await award_pp(msg.author)
        await temp_message(
            msg.channel,
            f"💗 {msg.author.mention} *+1 PP* — tu es maintenant à *{current}/{WEEKLY_PP_REQUIRED} PP* cette semaine."
        )

# ============================================================
# SALON SANS SESSION — CHAÎNE DES 3 LIENS
# ============================================================

def group_chain_entries():
    chain = DATA.setdefault("group_session_chain", [])
    if not isinstance(chain, list):
        chain = []
        DATA["group_session_chain"] = chain
    return chain

async def validate_group_session_entry(entry, channel):
    if entry.get("validated"):
        return False

    member = channel.guild.get_member(int(entry["user_id"])) if channel.guild else None
    if member is None:
        return False

    required_ids = [int(x) for x in entry.get("required_message_ids", [])]
    for message_id in required_ids:
        try:
            previous = await channel.fetch_message(message_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            continue

        reacted = False
        for reaction in previous.reactions:
            # Ne pas modifier rétroactivement les contrôles déjà engagés avant
            # la mise à jour. Toutes les nouvelles participations sont strictes.
            if entry.get("strict_return_reactions") and not is_return_reaction(reaction.emoji):
                continue
            try:
                async for user in reaction.users():
                    if user.id == member.id:
                        reacted = True
                        break
            except (discord.Forbidden, discord.HTTPException):
                pass
            if reacted:
                break
        if not reacted:
            return False

    async with data_lock:
        persistent = next(
            (e for e in group_chain_entries() if str(e.get("message_id")) == str(entry.get("message_id"))),
            None,
        )
        if not persistent or persistent.get("validated"):
            return False
        persistent["validated"] = True
        save()

    current = await award_pp(member)
    async with data_lock:
        access = DATA.setdefault("group_session_access", {}).setdefault(
            str(member.id), {"links_used": 0, "group_pp_earned": 0}
        )
        access["group_pp_earned"] = int(access.get("group_pp_earned", 0)) + 1
        save()

    await sync_group_access(member)
    await temp_message(
        channel,
        f"💗 {member.mention} **participation validée ! +1 PP** — tu es maintenant à **{current}/{WEEKLY_PP_REQUIRED} PP** cette semaine."
    )
    return True

async def group_session_post(msg):
    state, classic_pp, used, allowed_links, remaining, next_unlock = group_access_state(msg.author.id)
    if remaining <= 0:
        try:
            await msg.delete()
        except (discord.Forbidden, discord.HTTPException):
            pass
        try:
            if classic_pp < GROUP_ACCESS_PP_STEP:
                info = f"tu es à **{classic_pp}/{GROUP_ACCESS_PP_STEP} PP de sessions classiques**"
            else:
                info = (f"tes **{allowed_links} lien(s)** disponibles ont été utilisés. "
                        f"Il te faut **{next_unlock} PP de sessions classiques** pour débloquer 3 nouveaux liens")
            await msg.author.send(f"🔒 Boost sans session bloqué : {info}. 💗")
        except (discord.Forbidden, discord.HTTPException):
            pass
        await sync_group_access(msg.author)
        return

    uid = msg.author.id
    content = msg.content or ""

    if any(has_bonus_marker(content, x) for x in ("🎁", "🎀", "👑", "💎", "🎂")):
        try:
            await msg.author.send(
                "❌ Aucun bonus Lady (🎁 🎀 👑 💎 🎂) n'est utilisable dans le salon sans session. "
                "Poste uniquement ton lien Vinted normal."
            )
        except (discord.Forbidden, discord.HTTPException):
            pass
        try:
            await msg.delete()
        except (discord.Forbidden, discord.HTTPException):
            pass
        return

    async with data_lock:
        chain = group_chain_entries()
        last_three = chain[-3:]
        allowed = not any(int(e.get("user_id", 0)) == uid for e in last_three)

        if allowed:
            required_ids = [str(e["message_id"]) for e in last_three]
            created = now()
            entry = {
                "message_id": str(msg.id),
                "user_id": str(uid),
                "required_message_ids": required_ids,
                "validated": False,
                "strict_return_reactions": True,
                "created_at": created.isoformat(),
                "warning_given": False,
                "warning_deadline": (created + timedelta(minutes=5)).isoformat(),
            }
            chain.append(entry)
            DATA["group_session_chain"] = chain[-1000:]
            access = DATA.setdefault("group_session_access", {}).setdefault(
                str(uid), {"links_used": 0, "group_pp_earned": 0}
            )
            access["links_used"] = int(access.get("links_used", 0)) + 1
            save()
        else:
            required_ids = []
            entry = None

    if not allowed:
        try:
            await msg.delete()
        except (discord.Forbidden, discord.HTTPException):
            pass
        await temp_message(
            msg.channel,
            f"⏳ {msg.author.mention} tu dois attendre que **3 autres personnes** "
            "aient posté après ton dernier lien avant de pouvoir reposter."
        )
        return

    await add_return_reactions(msg)
    await sync_group_access(msg.author)
    validated_now = await validate_group_session_entry(entry, msg.channel)

    if required_ids and not validated_now:
        await temp_message(
            msg.channel,
            f"⏱️ {msg.author.mention} ton lien est enregistré. Tu as **5 minutes** "
            f"pour faire les **{len(required_ids)} lien(s) juste au-dessus**. "
            "Réagis avec ✅ (fait) ou ❌ (déjà en favori). Aucun autre emoji ne compte. "
            "S'il en manque au contrôle de Lady : **+1 avertissement** ⚠️"
        )

async def check_group_session_pending_for(user_id, channel):
    async with data_lock:
        pending = [
            dict(e) for e in group_chain_entries()
            if int(e.get("user_id", 0)) == int(user_id) and not e.get("validated")
        ]
    for entry in pending:
        await validate_group_session_entry(entry, channel)

async def apply_group_session_warning(entry, channel):
    if entry.get("validated") or entry.get("warning_given"):
        return

    deadline = parse_dt(entry.get("warning_deadline"))
    if deadline is None or now() < deadline:
        return

    if await validate_group_session_entry(entry, channel):
        return

    member = channel.guild.get_member(int(entry.get("user_id", 0))) if channel.guild else None
    if member is None:
        return

    async with data_lock:
        persistent = next(
            (e for e in group_chain_entries() if str(e.get("message_id")) == str(entry.get("message_id"))),
            None,
        )
        if not persistent or persistent.get("validated") or persistent.get("warning_given"):
            return
        persistent["warning_given"] = True

        if is_lady_admin(member):
            save()
            return

        m = md(member.id)
        m["warnings"] = int(m.get("warnings", 0)) + 1
        warnings = m["warnings"]
        save()

    try:
        await member.send(
            "⚠️ **Sans session : participation incomplète.**\n"
            "Tu avais 5 minutes pour faire les **3 liens juste au-dessus du tien**. "
            f"Il en manque au moins un : **+1 avertissement ({warnings}/3)**."
        )
    except (discord.Forbidden, discord.HTTPException):
        pass

    try:
        await temp_message(
            channel,
            f"⚠️ {member.mention} les 3 liens au-dessus n'ont pas tous été faits dans les 5 minutes : **+1 avertissement ({warnings}/3)**.",
            seconds=20,
        )
    except Exception:
        pass

    if warnings >= 3:
        try:
            await member.timeout(timedelta(hours=24), reason="Lady : 3 avertissements — blocage 24 h")
            try:
                await member.send("⛔ Tu as atteint **3 avertissements** : blocage pendant **24 h**.")
            except Exception:
                pass
        except Exception as exc:
            print(f"Impossible de timeout {member}: {exc}")

@tasks.loop(minutes=1)
async def group_session_warning_scheduler():
    for guild in bot.guilds:
        channel = guild.get_channel(SALON_GROUPE_SESSION_ID)
        if channel is None:
            continue
        async with data_lock:
            pending = [
                dict(e) for e in group_chain_entries()
                if e.get("warning_deadline") and not e.get("validated") and not e.get("warning_given")
            ]
        for entry in pending:
            try:
                await apply_group_session_warning(entry, channel)
            except Exception as exc:
                print("Contrôle 5 minutes sans session impossible:", exc)

@group_session_warning_scheduler.before_loop
async def before_group_session_warning_scheduler():
    await bot.wait_until_ready()

@bot.event
async def on_raw_reaction_add(payload):
    if bot.user and payload.user_id == bot.user.id:
        return
    if payload.channel_id != SALON_GROUPE_SESSION_ID:
        return

    channel = bot.get_channel(payload.channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(payload.channel_id)
        except Exception:
            return

    await check_group_session_pending_for(payload.user_id, channel)

# ============================================================
# VENTES
# ============================================================

async def sale(msg):
    mid = str(msg.id)
    n = now()
    day_key = n.date().isoformat()
    month_key = n.strftime("%Y-%m")
    uid = str(msg.author.id)

    async with data_lock:
        sales_messages = DATA.setdefault("sales_messages", [])
        if mid in sales_messages:
            return

        sales_messages.append(mid)
        DATA["sales_messages"] = sales_messages[-5000:]

        m = md(msg.author.id)
        m["sales_week"] += 1
        m["bows"] += 1
        bows = m["bows"]

        daily = DATA.setdefault("sales_daily", {}).setdefault(day_key, {})
        daily[uid] = int(daily.get(uid, 0)) + 1

        monthly = DATA.setdefault("sales_monthly", {}).setdefault(month_key, {})
        monthly[uid] = int(monthly.get(uid, 0)) + 1

        member_today = daily[uid]
        total_today = sum(int(v) for v in daily.values())
        ranking = sorted(daily.items(), key=lambda item: (-int(item[1]), item[0]))[:5]
        save()

    lines = [
        f"🎀 {msg.author.mention} **vente enregistrée ✅**",
        f"💶 Tes ventes aujourd’hui : **{member_today}**",
        f"🎀 Nœuds : **{bows}**",
        "",
        f"🤑 Total ventes aujourd’hui : **{total_today}**",
        "",
        "🏆 **Top ventes du jour**",
    ]
    for pos, (member_id, count) in enumerate(ranking, start=1):
        member = msg.guild.get_member(int(member_id)) if msg.guild else None
        name = member.display_name if member else f"<@{member_id}>"
        lines.append(f"**{pos}.** {name} — **{count} vente(s)**")

    await msg.channel.send("\n".join(lines))

# ============================================================
# CLÔTURE HEBDOMADAIRE — DIMANCHE 23H50
# ============================================================

def parse_absence_date(value, reference, *, end=False):
    """Dates mixtes autorisées : JJ/MM/AAAA, AAAA-MM-JJ ou JJ/MM."""
    value = (value or "").strip()
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            pass
    match = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})", value)
    if not match:
        raise ValueError("Format de date invalide")
    day, month = map(int, match.groups())
    if end:
        # Date de fin courte : même année que le début, sauf passage décembre/janvier.
        year = reference.year + (reference.month == 12 and month == 1)
        return date(year, month, day)
    # Date courte de début : année la plus proche de la date de référence.
    candidates = []
    for year in (reference.year - 1, reference.year, reference.year + 1):
        try:
            candidates.append(date(year, month, day))
        except ValueError:
            pass
    if not candidates:
        raise ValueError("Date invalide")
    return min(candidates, key=lambda d: (abs((d-reference).days), d < reference))

def parse_absence_period(debut, fin, reference):
    start = parse_absence_date(debut, reference)
    end = parse_absence_date(fin, start, end=True)
    if end < start:
        raise ValueError("La fin précède le début")
    return start, end

def is_absent_for_week(uid, sunday_date):
    info = DATA.setdefault("absences", {}).get(str(uid))
    if not info:
        return False

    try:
        # Les nouvelles dates sont enregistrées au format ISO avec l'année.
        # Les anciennes dates courtes restent lisibles.
        start, end = parse_absence_period(info.get("debut"), info.get("fin"), sunday_date)
    except (ValueError, TypeError, AttributeError):
        # Comme dans l'ancien bot : ne pas sanctionner quelqu'un si son
        # absence ancienne est mal enregistrée. Une admin peut la corriger.
        print("[absence] Une ancienne absence a des dates non valides ; exemption conservée.", flush=True)
        return True

    monday = sunday_date - timedelta(days=6)
    return start <= sunday_date and end >= monday

def is_absent_this_week(uid):
    today = now().date()
    sunday = today + timedelta(days=(6 - today.weekday()))
    return is_absent_for_week(uid, sunday)

@tasks.loop(minutes=1)
async def sunday_reminder_scheduler():
    n = now()
    if n.weekday() != 6 or n.hour != 10:
        return
    day_key = n.date().isoformat()
    if day_key in DATA.setdefault("sunday_reminders", []):
        return

    for guild in bot.guilds:
        channel = guild.get_channel(SALON_DISCUSSION_ID)
        if channel is None:
            continue
        mentions = [
            member.mention for member in guild.members
            if not member.bot
            and not is_absent_this_week(member.id)
            and int(md(member.id).get("pp_week", 0)) < WEEKLY_PP_REQUIRED
            and not registered_first_week(member, n)
        ]
        if mentions:
            chunks, current = [], ""
            for mention in mentions:
                if len(current) + len(mention) + 1 > 1500:
                    chunks.append(current.strip()); current = ""
                current += mention + " "
            if current.strip():
                chunks.append(current.strip())
            await channel.send(
                "⚠️ **DERNIER JOUR POUR VALIDER VOTRE SEMAINE !**\n"
                + chunks[0]
                + f"\nIl ne vous reste plus qu’aujourd’hui pour atteindre vos **{WEEKLY_PP_REQUIRED} PP** "
                  "et valider votre semaine 🌸 Pensez à participer aux sessions de la journée 💗"
            )
            for chunk in chunks[1:]:
                await channel.send(chunk)

    async with data_lock:
        DATA.setdefault("sunday_reminders", []).append(day_key)
        DATA["sunday_reminders"] = DATA["sunday_reminders"][-12:]
        save()

@sunday_reminder_scheduler.before_loop
async def before_sunday_reminder_scheduler():
    await bot.wait_until_ready()

async def weekly_close(guild, closure_date):
    key = closure_date.isoformat()

    async with weekly_lock:
        async with data_lock:
            closures = DATA.setdefault("weekly_closures", [])
            if key in closures:
                return

        members_with_data = []
        for member in guild.members:
            if member.bot:
                continue
            m = md(member.id)
            members_with_data.append((member, int(m.get("pp_week", 0)), int(m.get("sales_week", 0))))

        max_pp = max((pp for _, pp, _ in members_with_data), default=0)
        max_sales = max((sales for _, _, sales in members_with_data), default=0)

        pp_winners = [member for member, pp, _ in members_with_data if max_pp > 0 and pp == max_pp]
        sales_winners = [member for member, _, sales in members_with_data if max_sales > 0 and sales == max_sales]

        grace_night = closure_date == date(2026, 9, 13)

        for member, pp, _ in members_with_data:
            if grace_night:
                await set_week_roles(member, rose=True)
                continue

            if pp >= WEEKLY_PP_REQUIRED:
                await set_week_roles(member, rose=True)
                continue

            joined = member.joined_at.astimezone(TIMEZONE) if member.joined_at else None
            monday = datetime.combine(closure_date - timedelta(days=6), time(0, 0), tzinfo=TIMEZONE)
            new_this_week = bool(joined and joined >= monday)

            if is_absent_for_week(member.id, closure_date) or new_this_week:
                await set_week_roles(member, rose=True)
                continue

            orange_role = discord.utils.get(guild.roles, name=ROLE_ORANGE)
            already_orange = bool(orange_role and orange_role in member.roles)

            if already_orange and closure_date not in NO_DEPARTURE_CLOSURES:
                await set_week_roles(member, red=True)
            else:
                await set_week_roles(member, orange=True)

        red_role = discord.utils.get(guild.roles, name=ROLE_ROUGE)
        red_members = [m for m in guild.members if not m.bot and not is_lady_admin(m) and red_role and red_role in m.roles]
        discussion = guild.get_channel(SALON_DISCUSSION_ID)
        notice_key = f"{guild.id}|{key}"
        if (closure_date not in NO_DEPARTURE_CLOSURES and discussion and red_members
                and notice_key not in DATA.setdefault("red_kick_notices", [])):
            header = ("🔴 **AVIS DE SUPPRESSION — LUNDI MATIN**\n"
                      "Les membres ci-dessous sont en rouge après deux semaines non validées. "
                      "Ils seront retirés du serveur **lundi matin** si leur rôle rouge n'est pas retiré :\n")
            mentions = [m.mention for m in red_members]
            try:
                await discussion.send(header + " ".join(mentions[:35]))
                for index in range(35, len(mentions), 35):
                    await discussion.send(" ".join(mentions[index:index + 35]))
                async with data_lock:
                    DATA.setdefault("red_kick_notices", []).append(notice_key)
                    DATA["red_kick_notices"] = DATA["red_kick_notices"][-90:]
                    save()
            except Exception as exc:
                print("Annonce rouges impossible:", exc)

        async with data_lock:
            for member, _, _ in members_with_data:
                m = md(member.id)
                m["pp_week"] = 0
                m["sales_week"] = 0
                m["warnings"] = 0
                m["gifts"] = 0
                m["bows"] = 0
                m["crown_until"] = None
                m["diamond_until"] = None

            DATA["group_session_access"] = {}

            for member in pp_winners:
                md(member.id)["bows"] += 1
            for member in sales_winners:
                md(member.id)["bows"] += 1

            closures = DATA.setdefault("weekly_closures", [])
            if key not in closures:
                closures.append(key)
            DATA["weekly_closures"] = closures[-60:]
            save()

        for member, _, _ in members_with_data:
            await sync_group_access(member)

        discussion = bot.get_channel(SALON_DISCUSSION_ID)
        if discussion:
            lines = ["🌙 **Mise à jour hebdomadaire Lady terminée.**"]
            if pp_winners:
                lines.append("🎀 Meilleure(s) participation(s) : " + ", ".join(m.mention for m in pp_winners))
            if sales_winners:
                lines.append("🎀 Meilleure(s) vendeuse(s) : " + ", ".join(m.mention for m in sales_winners))
            lines.append("🌸 Les compteurs de la nouvelle semaine sont prêts.")
            try:
                await discussion.send("\n".join(lines))
            except Exception:
                pass

@tasks.loop(seconds=20)
async def weekly_scheduler():
    n = now()
    if n.weekday() != 6 or not (time(23, 50) <= n.time() < time(23, 59, 59)):
        return

    print(f"Clôture hebdomadaire déclenchée à {n.isoformat()}", flush=True)
    for guild in bot.guilds:
        await weekly_close(guild, n.date())

@weekly_scheduler.before_loop
async def before_weekly_scheduler():
    await bot.wait_until_ready()

@tasks.loop(minutes=1)
async def monday_red_kick_scheduler():
    n = now()
    if n.weekday() != 0 or n.time() < time(8, 0):
        return
    previous_sunday = n.date() - timedelta(days=1)
    if previous_sunday in NO_DEPARTURE_CLOSURES:
        return
    sunday_key = previous_sunday.isoformat()
    for guild in bot.guilds:
        key = f"{guild.id}|{sunday_key}"
        if key not in DATA.setdefault("red_kick_notices", []):
            continue
        if key in DATA.setdefault("red_kick_runs", []):
            continue
        red_role = discord.utils.get(guild.roles, name=ROLE_ROUGE)
        if not red_role:
            continue
        failed = False
        for member in list(guild.members):
            if member.bot or is_lady_admin(member) or red_role not in member.roles:
                continue
            if is_absent_for_week(member.id, n.date() - timedelta(days=1)):
                await set_week_roles(member, rose=True)
                continue
            if member.id == guild.owner_id or member.guild_permissions.administrator:
                continue
            if guild.me and member.top_role >= guild.me.top_role:
                failed = True
                continue
            try:
                await member.kick(reason="Lady : 2 semaines non validées, préavis dimanche")
                await asyncio.sleep(1)
            except (discord.Forbidden, discord.HTTPException) as exc:
                print(f"Expulsion impossible {member}: {exc}")
                failed = True
        if not failed:
            async with data_lock:
                DATA.setdefault("red_kick_runs", []).append(key)
                DATA["red_kick_runs"] = DATA["red_kick_runs"][-90:]
                save()

@monday_red_kick_scheduler.before_loop
async def before_monday_red_kick_scheduler():
    await bot.wait_until_ready()

# ============================================================
# BILAN MENSUEL DES VENTES
# ============================================================

def previous_month_key(n):
    first = n.replace(day=1)
    previous = first - timedelta(days=1)
    return previous.strftime("%Y-%m"), previous.strftime("%m/%Y")

@tasks.loop(minutes=1)
async def monthly_sales_scheduler():
    n = now()
    if n.day != 1 or n.hour != 0 or n.minute > 2:
        return

    month_key, label = previous_month_key(n)
    claim = f"monthly-sales|{month_key}"

    async with data_lock:
        announced = DATA.setdefault("monthly_sales_announced", [])
        if claim in announced:
            return

        month_data = dict(DATA.setdefault("sales_monthly", {}).get(month_key, {}))
        total = sum(int(v) for v in month_data.values())
        ranking = sorted(month_data.items(), key=lambda item: (-int(item[1]), item[0]))[:5]

        announced.append(claim)
        DATA["monthly_sales_announced"] = announced[-120:]
        save()

    channel = bot.get_channel(SALON_VENTES_ID)
    if channel is None:
        try:
            channel = await bot.fetch_channel(SALON_VENTES_ID)
        except Exception as exc:
            print("Salon ventes inaccessible pour bilan mensuel :", exc)
            return

    lines = [
        f"📅 **Bilan des ventes — {label}**",
        f"🛍️ Le groupe a réalisé **{total} vente(s)** pendant le mois.",
    ]
    if ranking:
        lines += ["", "🏆 **Top ventes du mois**"]
        guild = channel.guild
        for pos, (member_id, count) in enumerate(ranking, start=1):
            member = guild.get_member(int(member_id)) if guild else None
            name = member.display_name if member else f"<@{member_id}>"
            lines.append(f"**{pos}.** {name} — **{count} vente(s)**")

    await channel.send("\n".join(lines))

@monthly_sales_scheduler.before_loop
async def before_monthly_sales_scheduler():
    await bot.wait_until_ready()

# ============================================================
# INSCRIPTION — FICHE AUTOMATIQUE DES NOUVEAUX MEMBRES
# ============================================================

def parse_registration_birthday(value):
    value = (value or "").strip()
    match = re.fullmatch(r"([0-3]?\d)/([01]?\d)", value)
    if not match:
        return None
    try:
        day, month = int(match.group(1)), int(match.group(2))
        datetime(2024, month, day)
        return day, month
    except ValueError:
        return None

class RegistrationModal(discord.ui.Modal, title="Ma fiche d'inscription"):
    first_name = discord.ui.TextInput(label="Prénom", placeholder="Ex. Morgane", max_length=50)
    vinted_name = discord.ui.TextInput(label="Pseudo Vinted", placeholder="Ex. morgane59", max_length=100)
    birthday = discord.ui.TextInput(label="Date d'anniversaire", placeholder="JJ/MM — ex. 17/12", max_length=10)

    async def on_submit(self, interaction: discord.Interaction):
        parsed = parse_registration_birthday(str(self.birthday))
        if not parsed:
            await interaction.response.send_message("🎂 Date invalide. Écris-la au format **JJ/MM** (ex. 17/12).", ephemeral=True)
            return

        day, month = parsed
        uid = str(interaction.user.id)

        async with data_lock:
            registrations = DATA.setdefault("registrations", {})
            if uid in registrations:
                await interaction.response.send_message("🌸 Ta fiche est déjà enregistrée. Pour la corriger, demande à un admin.", ephemeral=True)
                return

            registrations[uid] = {
                "first_name": str(self.first_name).strip(),
                "vinted_name": str(self.vinted_name).strip(),
                "birthday": f"{day:02d}/{month:02d}",
                "registered_at": now().isoformat(),
            }
            DATA.setdefault("birthdays", {})[uid] = {"day": day, "month": month}
            save()

        if isinstance(interaction.user, discord.Member) and registered_first_week(interaction.user):
            await set_week_roles(interaction.user, green=True)

        await interaction.response.send_message(
            f"✅ **Fiche enregistrée !**\n"
            f"🌸 Prénom : **{str(self.first_name).strip()}**\n"
            f"👗 Vinted : **{str(self.vinted_name).strip()}**\n"
            f"🎂 Anniversaire : **{day:02d}/{month:02d}**",
            ephemeral=True,
        )

class RegistrationView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Remplir ma fiche", style=discord.ButtonStyle.primary, custom_id="lady_registration_fill")
    async def fill_registration(self, interaction: discord.Interaction, button: discord.ui.Button):
        if str(interaction.user.id) in DATA.setdefault("registrations", {}):
            await interaction.response.send_message("🌸 Ta fiche est déjà enregistrée. Pour la corriger, demande à un admin.", ephemeral=True)
            return
        await interaction.response.send_modal(RegistrationModal())

async def send_registration_card(member):
    channel = member.guild.get_channel(SALON_INSCRIPTION_ID)
    if channel is None:
        try:
            channel = await bot.fetch_channel(SALON_INSCRIPTION_ID)
        except Exception as exc:
            print(f"Salon inscription inaccessible : {exc}", flush=True)
            return

    embed = discord.Embed(
        title="Fiche d'inscription",
        description=(
            f"Bienvenue {member.mention} !\n\n"
            "Pour entrer dans le groupe, appuie sur le bouton ci-dessous et complète ta fiche.\n\n"
            "Lady enregistrera ton **prénom**, ton **pseudo Vinted** et ta **date d'anniversaire**. "
            "Le jour J, ton bonus anniversaire 🎂 sera activé automatiquement."
        ),
    )
    try:
        await channel.send(embed=embed, view=RegistrationView())
    except Exception as exc:
        print(f"Fiche inscription impossible pour {member}: {exc}", flush=True)

# ============================================================
# DÉPART D'UN MEMBRE — RAPPEL RETRAIT DES FAVORIS
# ============================================================

@bot.event
async def on_member_remove(member):
    if member.bot:
        return

    registration = DATA.setdefault("registrations", {}).get(str(member.id), {})
    first_name = (registration.get("first_name") or member.display_name or member.name).strip()
    vinted_name = (registration.get("vinted_name") or "").strip()
    dressing_url = (registration.get("vinted_dressing_url") or "").strip()

    discussion = member.guild.get_channel(SALON_DISCUSSION_ID)
    if discussion is None:
        try:
            discussion = await bot.fetch_channel(SALON_DISCUSSION_ID)
        except Exception as exc:
            print(f"Annonce départ impossible pour {member}: {exc}", flush=True)
            return

    lines = [
        "👋 **Départ du groupe**",
        f"**{first_name}** (`{member.name}`) a quitté le groupe.",
    ]
    if dressing_url:
        lines.append(f"🛍️ **Dressing Vinted :** {dressing_url}")
    elif vinted_name:
        lines.append(f"👗 **Pseudo Vinted :** `{vinted_name}`")
        lines.append("⚠️ Lady n'a pas encore enregistré le lien direct de son dressing.")
    else:
        lines.append("⚠️ Aucun dressing Vinted n'était enregistré pour cette membre.")
    lines.append("❤️ Pensez à retirer ses articles de vos favoris.")

    try:
        await discussion.send("\n".join(lines))
    except Exception as exc:
        print(f"Annonce départ impossible pour {member}: {exc}", flush=True)

# ============================================================
# PARRAINAGE — +1 🎀 PAR NOUVELLE ARRIVÉE
# ============================================================

invite_cache = {}

async def refresh_invites(guild):
    try:
        invites = await guild.invites()
        invite_cache[guild.id] = {invite.code: invite.uses or 0 for invite in invites}
    except Exception as exc:
        print(f"Invitations non accessibles sur {guild.name}: {exc}")

@bot.event
async def on_member_join(member):
    guild = member.guild
    await send_registration_card(member)

    discussion = guild.get_channel(SALON_DISCUSSION_ID)
    if discussion:
        try:
            await discussion.send(
                f"🌸 **Bienvenue parmi nous {member.mention} !** 🌸\n"
                "Nous sommes heureux de t’accueillir dans le groupe 💕\n"
                "Pense à prendre connaissance des règles et n’hésite pas à venir discuter avec nous.\n"
                "✨ Bonne aventure parmi nous !"
            )
        except Exception as exc:
            print(f"Bienvenue impossible pour {member}: {exc}", flush=True)

    join_key = f"{guild.id}:{member.id}"
    async with data_lock:
        if join_key in DATA.setdefault("sponsor_joins", []):
            return

    try:
        invites = await guild.invites()
    except Exception as exc:
        print(f"Impossible de lire les invitations: {exc}")
        return

    previous = invite_cache.get(guild.id, {})
    used_invite = None
    for invite in invites:
        old_uses = previous.get(invite.code, 0)
        if (invite.uses or 0) > old_uses:
            used_invite = invite
            break

    invite_cache[guild.id] = {invite.code: invite.uses or 0 for invite in invites}

    if not used_invite or not used_invite.inviter:
        return

    inviter = guild.get_member(used_invite.inviter.id)
    if not inviter:
        return

    async with data_lock:
        joins = DATA.setdefault("sponsor_joins", [])
        if join_key in joins:
            return
        joins.append(join_key)
        DATA["sponsor_joins"] = joins[-5000:]
        md(inviter.id)["bows"] += 1
        bows = md(inviter.id)["bows"]
        save()

    try:
        await inviter.send(
            f"🎀 **Parrainage !** {member.display_name} vient de rejoindre le serveur grâce à ton invitation.\n"
            f"Tu gagnes **+1 🎀 = 1 lien sans rendre** — tu as maintenant **{bows} 🎀**."
        )
    except Exception:
        pass

# ============================================================
# RAPPEL PARRAINAGE — LUNDI ET JEUDI, 17H00 (PARIS)
# ============================================================

SPONSOR_REMINDER_DAYS = (0, 3)
SPONSOR_REMINDER_TIME = time(17, 0)
SPONSOR_REMINDER_WINDOW_MINUTES = 5

@tasks.loop(minutes=1)
async def sponsor_reminder_scheduler():
    n = now()
    if n.weekday() not in SPONSOR_REMINDER_DAYS:
        return
    scheduled = datetime.combine(n.date(), SPONSOR_REMINDER_TIME, tzinfo=TIMEZONE)
    if not scheduled <= n < scheduled + timedelta(minutes=SPONSOR_REMINDER_WINDOW_MINUTES):
        return
    day_key = n.date().isoformat()
    try:
        channel = bot.get_channel(SALON_DISCUSSION_ID)
        if channel is None:
            channel = await bot.fetch_channel(SALON_DISCUSSION_ID)
    except Exception as exc:
        print(f"[Parrainage] Salon discussion inaccessible : {exc}", flush=True)
        return
    async with data_lock:
        claims = DATA.setdefault("sponsor_reminders", [])
        if day_key in claims:
            return
        claims.append(day_key)
        DATA["sponsor_reminders"] = claims[-90:]
        save()
    try:
        await channel.send(
            "@everyone 🎀 **Petit rappel parrainage Lady’s Boost !**\n"
            "Invitez vos amies à rejoindre notre groupe. Pour chaque parrainage validé, "
            "Lady vous offre **1 nœud 🎀 (lien sans rendre)**. 💗",
            allowed_mentions=discord.AllowedMentions(everyone=True, roles=False, users=False),
        )
    except Exception as exc:
        print(f"[Parrainage] Rappel impossible : {exc}", flush=True)

@sponsor_reminder_scheduler.before_loop
async def before_sponsor_reminder_scheduler():
    await bot.wait_until_ready()

# ============================================================
# JEUX / QUIZ — 6 PAR JOUR
# ============================================================

QUIZ_TIMES = [time(9, 45), time(11, 0), time(15, 0), time(18, 0), time(20, 0), time(22, 0)]

# Rotation confirmée : questions de niveau intermédiaire et avancé.
# Chaque ligne contient la question et ses réponses acceptées, séparées par |.
QUIZ_EXPERT_RAW = """## 🌍 Géographie — niveau expert
Quel détroit sépare l'Europe de l'Afrique au niveau de l'Espagne ?|Gibraltar|détroit de Gibraltar
Quel fleuve traverse Budapest ?|Danube|le Danube
Quel pays possède les villes d’Almaty et d’Astana ?|Kazakhstan|le Kazakhstan
Dans quel pays se trouve la ville de Petra ?|Jordanie|la Jordanie
Quel pays entoure entièrement le Lesotho ?|Afrique du Sud|l'Afrique du Sud
Quelle chaîne de montagnes sépare traditionnellement l'Europe de l'Asie en Russie ?|Oural|l'Oural
Quel est le nom du lac situé entre la Suisse et la France, au bord de Genève ?|lac Léman|Léman|lac de Genève
Quel est le nom de la capitale de la Nouvelle-Zélande ?|Wellington
Dans quel pays se situe le salar d'Uyuni ?|Bolivie|la Bolivie
Quelle mer borde la ville d'Odessa ?|mer Noire|la mer Noire
Quel fleuve traverse Bagdad ?|Tigre|le Tigre
Quelle ville est la capitale de la Mongolie ?|Oulan-Bator|Ulaanbaatar|Oulan Bator
Quel pays possède les régions du Tyrol du Sud et de la Sicile ?|Italie|l'Italie
Dans quel océan se trouve l'archipel des Seychelles ?|océan Indien|Indien
Quel est le nom de la capitale de l'Islande ?|Reykjavik|Reykjavík
Quel pays est séparé du Danemark par le détroit d'Øresund ?|Suède|la Suède
Quel pays d'Amérique du Sud a pour capitale Quito ?|Équateur|l'Équateur
Quelle mer sépare l'Arabie saoudite de l'Égypte ?|mer Rouge|la mer Rouge
Quel volcan domine la ville de Naples ?|Vésuve|le Vésuve
Quelle capitale européenne est située au bord du Tage ?|Lisbonne
Quelle est la capitale de la Slovénie ?|Ljubljana
Quel est le nom de la chaîne de montagnes qui traverse le Pérou et le Chili ?|Andes|les Andes|cordillère des Andes
Quel pays a pour capitale Tbilissi ?|Géorgie|la Géorgie
Quel canal relie la mer Méditerranée à la mer Rouge ?|canal de Suez|Suez
Quel est le plus grand lac d'Afrique en superficie ?|lac Victoria|Victoria
Quelle île grecque est connue pour le palais minoen de Cnossos ?|Crète|la Crète
Quelle capitale européenne est traversée par la Vltava ?|Prague
Quel pays comprend l'île de Java ?|Indonésie|l'Indonésie
Quelle est la capitale du Kirghizistan ?|Bichkek|Bishkek
Quel fleuve se jette dans la mer du Nord à travers les Pays-Bas, après avoir traversé notamment l’Allemagne ?|Rhin|le Rhin
## 🏰 Histoire et civilisations
En quelle année le mur de Berlin est-il tombé ?|1989
Quelle cité romaine a été ensevelie par le Vésuve en 79, avec Herculanum ?|Pompéi|Pompeii
Quel roi de France était surnommé le Roi-Soleil ?|Louis XIV|Louis 14
Quel était le nom de l'écriture de l'Égypte antique composée notamment de signes figuratifs ?|hiéroglyphes|les hiéroglyphes|écriture hiéroglyphique
Qui fut la première femme à recevoir un prix Nobel ?|Marie Curie|Maria Sklodowska Curie
Quel peuple a construit le Machu Picchu ?|Incas|les Incas
En quelle année Christophe Colomb atteint-il les Caraïbes pour la première fois ?|1492
Quel empereur français a signé son abdication à Fontainebleau en 1814 ?|Napoléon Ier|Napoléon|Napoléon Bonaparte|Napoléon 1er
Quel événement français est commémoré le 14 juillet 1789 ?|prise de la Bastille|la prise de la Bastille
Quel traité de 1919 a fixé les conditions de paix avec l'Allemagne après la Première Guerre mondiale ?|traité de Versailles|Versailles
Qui a peint le plafond de la chapelle Sixtine ?|Michel-Ange|Michel Ange|Michelangelo
Quelle civilisation a développé la démocratie athénienne ?|Grèce antique|Grecs|les Grecs|civilisation grecque|Athènes|Athéniens|Grèce
Quel souverain anglais a eu six épouses ?|Henri VIII|Henri 8|Henry VIII
Quel homme a prononcé le discours historique I Have a Dream ?|Martin Luther King|Martin Luther King Jr
Quel navigateur a donné son nom au détroit situé à l'extrémité sud de l'Amérique du Sud ?|Fernand de Magellan|Magellan
En quelle année les femmes ont-elles obtenu le droit de vote en France ?|1944
Quelle dynastie chinoise est associée à la construction de la grande armée de terre cuite de Xi'an ?|Qin|dynastie Qin
Quel explorateur norvégien a atteint le pôle Sud en premier en 1911 ?|Roald Amundsen|Amundsen
Quel philosophe grec a été le maître d'Alexandre le Grand ?|Aristote
Quel nom porte l'ancienne capitale de l'Empire byzantin, aujourd'hui Istanbul ?|Constantinople
Quel roi de France a promulgué l'édit de Nantes en 1598 ?|Henri IV|Henri 4
Quelle ville française Jeanne d'Arc a-t-elle contribué à libérer en 1429 ?|Orléans
Quel est le nom du premier satellite artificiel lancé en 1957 ?|Spoutnik 1|Sputnik 1|Spoutnik|Sputnik
En quelle année l'euro est-il entré en circulation sous forme de billets et pièces ?|2002
Quel premier ministre britannique a dirigé le pays pendant une grande partie de la Seconde Guerre mondiale ?|Winston Churchill|Churchill
Quel empire avait pour capitale Tenochtitlan ?|empire aztèque|Aztèques|aztèque
Quel roi de France a été guillotiné en janvier 1793 ?|Louis XVI|Louis 16
Quel pays a offert la statue de la Liberté aux États-Unis ?|France|la France
Quelle est l'année de la proclamation de la Première République française ?|1792
Quel nom porte la période européenne des XVe et XVIe siècles associée à Léonard de Vinci ?|Renaissance|la Renaissance
## 🔬 Sciences et espace
Quel est le symbole chimique du tungstène ?|W
Quel est le nom de la plus grande lune de Saturne ?|Titan
Comment appelle-t-on le passage direct de l'état solide à l'état gazeux ?|sublimation|la sublimation
Quel scientifique a formulé les trois lois du mouvement planétaire qui portent son nom ?|Johannes Kepler|Kepler
Quelle est l'unité SI de la force ?|newton|N
Quel élément chimique a pour numéro atomique 6 ?|carbone|C
Quel organe fabrique l'insuline ?|pancréas|le pancréas
Quelle planète possède la Grande Tache rouge ?|Jupiter
Comment appelle-t-on la division d'une cellule produisant deux cellules filles génétiquement identiques ?|mitose|la mitose
Quel est le nom de l'os le plus long du corps humain ?|fémur|le fémur
Quel gaz constitue la plus grande partie de l'atmosphère terrestre ?|azote|diazote|N2
Quelle est l'unité SI de la fréquence ?|hertz|Hz
Quel est le nom du pigment vert des végétaux associé à la photosynthèse ?|chlorophylle|la chlorophylle
Quel est le nom de la galaxie dans laquelle se trouve le Système solaire ?|Voie lactée|la Voie lactée
Quel scientifique est associé à la loi de la gravitation universelle ?|Isaac Newton|Newton
Quelle particule subatomique possède une charge électrique négative ?|électron|l'électron
Quel type de roche se forme par refroidissement du magma ?|roche magmatique|roche ignée|magmatique|ignée
Quel est le nom du processus par lequel un organisme maintient son milieu intérieur relativement stable ?|homéostasie|l'homéostasie
Quel appareil enregistre les vibrations du sol lors d'un séisme ?|sismographe|sismomètre
Quelle est la formule chimique du méthane ?|CH4
Quel acide est contenu principalement dans le vinaigre ?|acide acétique|acétique|acide éthanoïque
Quel est le nom de la couche de gaz qui protège la Terre d'une partie des ultraviolets ?|couche d'ozone|ozone
Quel est le symbole chimique de l'argent ?|Ag
Quel phénomène explique le décalage de fréquence perçu lorsqu'une source sonore se rapproche ou s'éloigne ?|effet Doppler|Doppler
Quel continent accueille le pôle Sud géographique ?|Antarctique|l'Antarctique
Combien de chromosomes contient normalement une cellule somatique humaine ?|46
Dans quel type de vaisseaux sanguins se font les échanges avec les tissus ?|capillaires|capillaires sanguins
Quel est le nom de la force qui s'oppose au mouvement relatif de deux surfaces en contact ?|frottement|force de frottement|friction
Quel satellite naturel de Neptune est connu pour son orbite rétrograde autour de cette planète ?|Triton
Quelle science étudie les fossiles ?|paléontologie|la paléontologie
## 🎬 Cinéma et séries — connaisseurs
Quel réalisateur a signé Le Fabuleux Destin d'Amélie Poulain ?|Jean-Pierre Jeunet|Jeunet
Dans Harry Potter, quel est le nom de famille de Drago ?|Malefoy|Malfoy
Quel film de Christopher Nolan met en scène Dom Cobb et des rêves imbriqués ?|Inception
Dans Friends, quel est le prénom de la première épouse de Ross ?|Carol|Carol Willick
Dans Le Seigneur des anneaux, quel est le nom de l'épée reforgée d'Aragorn ?|Andúril|Anduril
Dans Breaking Bad, quel pseudonyme Walter White utilise-t-il ?|Heisenberg
Quel acteur joue le rôle de Tyler Durden dans Fight Club ?|Brad Pitt
Quel réalisateur est à l'origine de Pulp Fiction ?|Quentin Tarantino|Tarantino
Dans La Casa de Papel, quel est le nom de ville choisi comme surnom par le père de Denver ?|Moscou|Moscow|Moscú
Dans Stranger Things, quel nom les enfants donnent-ils à la dimension parallèle ?|monde à l'envers|le monde à l'envers|upside down|the upside down
Quel film d'animation raconte l'histoire de Chihiro ?|Le Voyage de Chihiro|Voyage de Chihiro|Spirited Away
Dans Les Simpson, comment s’appelle le propriétaire du bar fréquenté par Homer ?|Moe|Moe Szyslak
Quel acteur interprète Jules Winnfield dans Pulp Fiction ?|Samuel L. Jackson|Samuel L Jackson|Samuel Jackson
Quel film de science-fiction met en scène un ordinateur nommé HAL 9000 ?|2001 l'Odyssée de l'espace|2001|2001 a space odyssey
Dans Kaamelott, quel chevalier est interprété par Franck Pitiot ?|Perceval
Quel acteur joue Aragorn dans la trilogie de Peter Jackson ?|Viggo Mortensen
Dans The Big Bang Theory, quel est le prénom de la mère de Sheldon ?|Mary|Mary Cooper
Quel réalisateur français a réalisé Les Choristes ?|Christophe Barratier|Barratier
Quel film de James Cameron met en scène Sarah Connor en 1984 ?|Terminator|The Terminator
Dans Titanic, quel est le nom de famille de Jack ?|Dawson
Quel est le prénom du père des frères Winchester dans Supernatural ?|John|John Winchester
Dans Game of Thrones, quel continent regroupe les Sept Couronnes ?|Westeros
Dans Retour vers le futur, quel est le nom de famille du docteur Emmett ?|Brown
Dans Le Monde de Nemo, quel est le nom de la chirurgienne bleue à la mémoire défaillante ?|Dory|Dorie
Dans The Office (version américaine), quel est le nom de l'entreprise de papier ?|Dunder Mifflin
Quel acteur joue Philippe dans le film Intouchables ?|François Cluzet|Cluzet
Dans le film Le Cinquième Élément, quel est le prénom du chauffeur de taxi joué par Bruce Willis ?|Korben|Korben Dallas
Dans Desperate Housewives, quel est le prénom de la femme qui narre la série après sa mort ?|Mary Alice|Mary Alice Young
Quel acteur incarne le Joker dans The Dark Knight de Christopher Nolan ?|Heath Ledger
Quel réalisateur a adapté Le Seigneur des anneaux en trilogie au début des années 2000 ?|Peter Jackson|Jackson
## 🎵 Musique — niveau confirmé
Quel est le vrai prénom de Freddie Mercury à sa naissance ?|Farrokh|Farrokh Bulsara
Quel artiste français a créé l'album Oxygène sorti en 1976 ?|Jean-Michel Jarre|Jean Michel Jarre|Jarre
Quel groupe britannique a publié l'album The Dark Side of the Moon ?|Pink Floyd
Quel groupe a sorti l'album Nevermind en 1991 ?|Nirvana
Quel est le nom du chanteur du groupe Depeche Mode ?|Dave Gahan|David Gahan
Quel compositeur a écrit Les Quatre Saisons ?|Antonio Vivaldi|Vivaldi
Quel genre musical est associé à Django Reinhardt ?|jazz manouche|swing manouche|jazz
Quel chanteur est surnommé The Boss ?|Bruce Springsteen|Springsteen
Quel est le nom de naissance de Lady Gaga ?|Stefani Germanotta|Stefani Joanne Angelina Germanotta
Quel groupe français a pour chanteur Nicola Sirkis ?|Indochine
Quel compositeur a écrit le ballet Le Lac des cygnes ?|Piotr Ilitch Tchaïkovski|Tchaïkovski|Tchaikovsky
Quel est le nom du groupe formé par John Lennon, Paul McCartney, George Harrison et Ringo Starr ?|The Beatles|Beatles|les Beatles
Quel duo de rap français a sorti les albums Dans la légende et Deux frères ?|PNL|P N L
Quel est le nom du duo de musique électronique constitué de Thomas Bangalter et Guy-Manuel de Homem-Christo ?|Daft Punk
Quel instrument est associé à Louis Armstrong ?|trompette|la trompette
Quel artiste interprète Purple Rain ?|Prince
Quel groupe britannique a sorti l'album OK Computer ?|Radiohead
Quel chanteur français était de son vrai nom Lucien Ginsburg ?|Serge Gainsbourg|Gainsbourg
Quel groupe américain a pour leader Billie Joe Armstrong ?|Green Day
Quel instrument jouait principalement Frédéric Chopin ?|piano|le piano
Quel chanteur a interprété Space Oddity ?|David Bowie|Bowie
Quel est le nom du festival musical historique organisé à Bethel en 1969 ?|Woodstock
Quel groupe de rock australien est associé aux frères Angus et Malcolm Young ?|AC/DC|ACDC
Quel artiste a sorti l'album Mistral gagnant ?|Renaud
Quel groupe britannique a pour leader Robert Smith ?|The Cure|Cure
Quel artiste est connu sous le surnom de Queen of Soul ?|Aretha Franklin
Quel compositeur a écrit l'opéra La Flûte enchantée ?|Wolfgang Amadeus Mozart|Mozart
Quel est le terme musical désignant une augmentation progressive de l'intensité sonore ?|crescendo
Quel chanteur français a fondé le groupe Téléphone avec Louis Bertignac, Corine Marienneau et Richard Kolinka ?|Jean-Louis Aubert|Jean Louis Aubert|Aubert
Quel groupe interprète le morceau Hotel California ?|Eagles|The Eagles|les Eagles
## 📚 Français, mots et littérature
Quel auteur a écrit Les Misérables ?|Victor Hugo|Hugo
Comment appelle-t-on une phrase qui contient toutes les lettres de l'alphabet ?|pangramme|un pangramme
Quel est le pluriel du mot bail au sens de contrat de location ?|baux|les baux
Quel est le féminin du mot favori ?|favorite
Quel roman d'Albert Camus commence avec le personnage de Meursault ?|L'Étranger|Étranger
Quel est le nom de la figure de style qui rapproche deux termes contradictoires, comme une obscure clarté ?|oxymore|oxymoron|un oxymore
Quel auteur a écrit Le Comte de Monte-Cristo ?|Alexandre Dumas|Dumas
Comment appelle-t-on un mot qui se lit dans les deux sens, comme radar ?|palindrome|un palindrome
Quel terme désigne un mot de sens contraire à un autre ?|antonyme|un antonyme
Quelle est la forme du verbe acquérir à la première personne du singulier du présent ?|j'acquiers|acquiers|je acquiers
Quel est le titre de la première partie de la saga de Marcel Proust À la recherche du temps perdu ?|Du côté de chez Swann
Comment appelle-t-on une strophe de quatre vers ?|quatrain|un quatrain
Quelle est la conjugaison correcte de résoudre au passé composé avec je ?|j'ai résolu|ai résolu|résolu
Quel est le nom de la figure de style qui consiste à atténuer une réalité désagréable ?|euphémisme|un euphémisme
Quel écrivain français a créé le personnage d'Arsène Lupin ?|Maurice Leblanc|Leblanc
Quel est le pluriel du mot vitrail ?|vitraux|les vitraux
Quel auteur a écrit Le Cid ?|Pierre Corneille|Corneille
Comment nomme-t-on deux mots qui se prononcent pareil mais ont des sens différents ?|homophones|homophone
Quel est le nom de la figure de style qui consiste en une exagération ?|hyperbole|une hyperbole
Quel auteur a écrit Le Petit Prince ?|Antoine de Saint-Exupéry|Saint-Exupéry|Antoine de Saint Exupéry
Quel est le nom d'un vers français de douze syllabes ?|alexandrin|un alexandrin
Quel signe de ponctuation encadre généralement une citation directe ?|guillemets|les guillemets
Quel auteur a écrit le roman Germinal ?|Émile Zola|Zola
Quel est le pluriel du mot soupirail ?|soupiraux|les soupiraux
Quel terme désigne un mot composé des premières lettres d'une expression et prononcé comme un mot ?|acronyme|un acronyme
Qui a écrit la pièce de théâtre L'Avare ?|Molière|Jean-Baptiste Poquelin
Quel est le féminin du mot vengeur ?|vengeresse|vengeuse
Quel est le nom d'un récit qui raconte la vie de son auteur ?|autobiographie|une autobiographie
Quel écrivain a créé le personnage de Sherlock Holmes ?|Arthur Conan Doyle|Conan Doyle
Complète l'expression : avoir voix au ...|chapitre
## 🍽️ Cuisine du monde
Quel fromage italien entre traditionnellement dans la composition du tiramisu ?|mascarpone|le mascarpone
Quelle épice donne sa couleur jaune à de nombreux currys et provient d'un rhizome ?|curcuma|le curcuma
Quel est le nom de la soupe froide andalouse à base de tomate ?|gaspacho|gazpacho
Quel fruit sec est l'ingrédient principal du massepain ?|amande|amandes|l'amande|les amandes
Quel fromage grec traditionnel est conservé en saumure et fabriqué principalement avec du lait de brebis ?|feta|féta
Quel pays est à l'origine du plat bibimbap ?|Corée|Corée du Sud|la Corée du Sud
Quel type de pâte japonaise fermentée compose la soupe miso ?|miso|pâte de miso
Quel est le nom de la sauce italienne faite de basilic, pignons, ail, huile et fromage ?|pesto|pesto genovese
Dans quel pays le plat national appelé goulasch a-t-il son origine ?|Hongrie|la Hongrie
Quelle légumineuse constitue la base du houmous ?|pois chiche|pois chiches|les pois chiches
Quel est le nom de la préparation culinaire française composée de beurre et de farine utilisée pour épaissir une béchamel ?|roux|un roux
Quel dessert italien est littéralement appelé crème cuite ?|panna cotta
Quel dessert composé d’une crème prise aux jaunes d’œufs est recouvert d’une fine couche de sucre caramélisé au chalumeau ?|crème brûlée|creme brulee
Quel est le nom du four traditionnel indien en argile utilisé notamment pour cuire le naan ?|tandoor|four tandoor
Quel plat de la cuisine provençale mêle traditionnellement plusieurs poissons dans un bouillon parfumé ?|bouillabaisse|la bouillabaisse
Quel aliment est désigné par le mot japonais nori dans la préparation des makis ?|algue|algues|algue séchée|feuille d’algue
Quelle sauce est composée traditionnellement d'une émulsion de jaunes d'œufs, de beurre clarifié et de citron ?|hollandaise|sauce hollandaise
Quel est le nom du dessert français composé de couches de pâte feuilletée et de crème pâtissière ?|mille-feuille|mille feuille
Quel fromage à pâte persillée est produit traditionnellement avec du lait de brebis dans l’Aveyron ?|roquefort|le roquefort
Quel nom porte le mélange d'épices originaire du Maghreb souvent utilisé dans le couscous ?|ras el hanout|ras el-hanout
Quel est le nom de la spécialité japonaise constituée de tranches de poisson cru sans riz ?|sashimi|sashimis
Quel est le nom du riz rond italien couramment utilisé pour le risotto, commençant par A ?|Arborio|riz Arborio
Quel chocolat contient du beurre de cacao mais pas de pâte de cacao ?|chocolat blanc|le chocolat blanc
Quel est le nom de la spécialité alsacienne aussi appelée Flammekueche ?|tarte flambée|la tarte flambée
Quel est le nom du fromage traditionnel savoyard central dans la tartiflette ?|reblochon|le reblochon
Quel est le nom de la pâte en feuilles très fines utilisée notamment pour réaliser les baklavas ?|filo|phyllo|pâte filo|pâte phyllo
Quel terme désigne la cuisson d'un aliment dans un liquide frémissant sans forte ébullition, comme un œuf sans coquille ?|pochage|pocher
Quel pays est associé au plat traditionnel feijoada au haricot noir et à la viande ?|Brésil|le Brésil
Quel est le nom du gâteau français composé de pâte à choux en couronne et de crème pralinée ?|Paris-Brest|Paris Brest
Quelle épice est obtenue à partir des stigmates d'une fleur de crocus ?|safran|le safran
## 👗 Mode, textiles & shopping
Quel créateur a lancé le New Look en 1947 ?|Christian Dior|Dior
Quel tissu est fabriqué à partir des fibres du ver à soie ?|soie|la soie
Quel est le nom de la maille tricotée utilisée notamment pour de nombreux t-shirts ?|jersey|le jersey
Quel duo de créateurs italiens est à l’origine de la maison Dolce & Gabbana ?|Domenico Dolce et Stefano Gabbana|Dolce et Gabbana|Dolce Gabbana|Dolce & Gabbana
Quelle matière naturelle est issue du poil de la chèvre cachemire ?|cachemire|le cachemire
Quel mot désigne un vêtement de seconde main dont le style ou la période renvoie aux décennies passées ?|vintage
Comment appelle-t-on la pièce de tissu ajoutée pour renforcer certaines parties d'un vêtement ?|empiècement|un empiècement|renfort
Quel type de pantalon s'élargit fortement à partir du genou ?|pattes d'éléphant|patte d'éléphant|pantalon flare|flare
Quel est le nom du motif alternant des carreaux de couleur sur fond blanc, associé à Brigitte Bardot ?|vichy|carreaux vichy
Quelle matière textile naturelle provient des fibres de la plante Linum usitatissimum ?|lin|le lin
Quel nom porte un tissu à motifs de lignes régulièrement croisées évoquant un tartan écossais ?|tartan|écossais
Quel est le nom français du tissu denim ?|jean|toile de jean
Quel nom désigne une technique de décoration où des motifs de fil sont cousus sur un support textile ?|broderie|la broderie
Quel modèle de sac Hermès porte le prénom de l’actrice Grace Kelly ?|Kelly|sac Kelly
Quel terme anglais désigne une pièce unisexe très ample, coupée volontairement plus grande ?|oversize|oversized
Quelle technique japonaise de teinture par réserve implique notamment de nouer ou plier le tissu avant de le teindre ?|shibori
Quel nom désigne une veste de costume à coupe décontractée, souvent portée séparément du pantalon ?|blazer|un blazer
Quelle créatrice a créé la maison Chanel ?|Coco Chanel|Gabrielle Chanel|Chanel
Quel type de fibre est obtenu à partir de la cellulose et est aussi appelé rayonne ?|viscose|rayonne
Quel type de cuir désigne une matière à surface veloutée obtenue par ponçage ou utilisation de l'envers de la peau ?|daim|suède|cuir suédé|nubuck
Quel terme désigne les bords non coupés d’un tissu tissé, parallèles au fil de chaîne ?|lisières|lisière|les lisières
Quel type de jupe s'élargit progressivement depuis la taille et rappelle la lettre A ?|jupe trapèze|trapèze|jupe en A
Quelle maison de luxe française est connue pour le sac Birkin ?|Hermès|Hermes
Quel créateur français a donné son nom aux chaussures à semelles rouges ?|Christian Louboutin|Louboutin
Quel est le nom du tissu de laine dont les petits motifs bicolores ressemblent à des empreintes d'oiseau ?|pied-de-poule|pied de poule
Quel terme désigne la face extérieure visible d'un tissu ?|endroit|l'endroit|endroit du tissu
Quel terme désigne une couture destinée à raccourcir et finir le bas d'un vêtement ?|ourlet|un ourlet
Quelle fibre synthétique est connue pour sa grande élasticité et porte notamment le nom commercial Lycra ?|élasthanne|elastane|spandex|Lycra
Quel type de vêtement imperméable à ceinture popularisé comme manteau militaire porte un nom anglais ?|trench-coat|trench coat|trench
Quel mot désigne une collection limitée composée de quelques pièces coordonnées ?|capsule|collection capsule
## 🐾 Animaux — niveau avancé
Quel mammifère porte le nom de son bec et pond des œufs, en Australie ?|ornithorynque|l'ornithorynque
Quel groupe d'animaux comprend les poulpes, les calmars et les seiches ?|céphalopodes|les céphalopodes
Comment appelle-t-on le phénomène de perte de la queue chez certains lézards pour échapper à un prédateur ?|autotomie
Quel est le nom du plus grand poisson vivant ?|requin-baleine|requin baleine
Quel oiseau ne peut pas voler et vit à l'état sauvage en Nouvelle-Zélande, où son nom est aussi celui d'un fruit ?|kiwi|le kiwi
Quelle famille d'animaux comprend les gorilles, les chimpanzés et les humains ?|hominidés|Hominidae
Quel échinoderme marin a généralement un corps globulaire couvert de piquants mobiles ?|oursin|l'oursin
Quel est le nom du petit du sanglier ?|marcassin|le marcassin
Quel animal est surnommé licorne des mers en raison de sa longue défense ?|narval|le narval
Quel est l’ordre de mammifères qui regroupe les chauves-souris ?|chiroptères|chiroptera|chiroptère
Quel est le nom du petit du renard ?|renardeau|le renardeau
Quel est le nom du plus grand oiseau vivant, incapable de voler ?|autruche|l’autruche
Quel est le nom du plus grand félin sauvage actuel ?|tigre|le tigre
Quel animal africain est apparenté à la girafe et possède des pattes rayées ?|okapi|l'okapi
Quel est le nom de la larve aquatique de la grenouille ?|têtard|le têtard
Quel mammifère marin porte aussi le nom de vache marine et appartient aux siréniens, comme le dugong ?|lamantin|le lamantin
Quel nom porte le changement de peau chez un reptile ?|mue|la mue
Quel insecte est capable de produire de la lumière par bioluminescence et est souvent observé la nuit ?|luciole|ver luisant
Quel est le nom de la science qui étudie les oiseaux ?|ornithologie|l'ornithologie
Quel mammifère australien est célèbre pour ses empreintes digitales ressemblant aux nôtres ?|koala|le koala
Quel est le nom du passage hivernal d’un animal à un état de torpeur prolongée, associé à un fort ralentissement de son métabolisme ?|hibernation|l’hibernation
Quel groupe de mammifères se caractérise notamment par un développement prolongé des petits dans une poche chez de nombreuses espèces ?|marsupiaux|les marsupiaux|marsupial
Quel est le nom de la transformation biologique d'une chenille en papillon ?|métamorphose|la métamorphose
Quel grand singe d'Asie est reconnaissable à son pelage roux ?|orang-outan|orang outan|orangutan
Quel animal, un mammifère marin, utilise fréquemment un caillou pour ouvrir des coquillages ?|loutre de mer|loutre marine|loutre de mer du Pacifique
Quel est le nom scientifique du groupe auquel appartiennent les araignées et les scorpions ?|arachnides|Arachnida
Quel animal est connu pour sa langue très longue et collante et son alimentation en fourmis, en Amérique du Sud ?|fourmilier|tamanoir|grand fourmilier
Quel oiseau migrateur effectue chaque année des trajets entre l'Arctique et l'Antarctique ?|sterne arctique
Quel est le nom de la science qui étudie les insectes ?|entomologie|l'entomologie
Quel est le nom du petit de l'ours ?|ourson|l'ourson
## 🏅 Sports et jeux
Dans quel sport utilise-t-on les termes ippon et waza-ari ?|judo|le judo
Combien de joueurs une équipe de handball aligne-t-elle sur le terrain, gardien compris ?|7|sept
Quel joueur de tennis espagnol est surnommé le roi de la terre battue ?|Rafael Nadal|Nadal
Dans quel sport est disputée la coupe Davis ?|tennis|le tennis
Quel pays a accueilli les Jeux olympiques d'été de 2004 ?|Grèce|la Grèce
Quelle pièce d'échecs se déplace exclusivement en L ?|cavalier|le cavalier
Au rugby à XV, combien de points vaut un essai avant transformation ?|5|cinq
Quel sport est pratiqué sur un vélodrome ?|cyclisme sur piste|cyclisme|vélo sur piste
Dans quel sport les termes eagle et birdie sont-ils employés ?|golf|le golf
Quelle ville a accueilli les Jeux olympiques d'été de 1992 ?|Barcelone
Combien de cartes contient un jeu standard sans jokers ?|52|cinquante-deux|cinquante deux
Quelle est la couleur du maillot du meilleur grimpeur du Tour de France ?|blanc à pois rouges|maillot à pois|pois rouges
Quel sport combine ski de fond et tir à la carabine ?|biathlon|le biathlon
Quel pays a remporté la Coupe du monde masculine de football en 2010 ?|Espagne|l'Espagne
Combien de points sont nécessaires au minimum pour remporter un tie-break ordinaire au tennis ?|7|sept|7 points
Quel est le nom du tournoi de tennis du Grand Chelem joué sur gazon à Londres ?|Wimbledon
Dans quel sport peut-on marquer un strike ?|bowling|le bowling
Quelle nage est généralement utilisée dans les épreuves de nage libre ?|crawl|le crawl
Combien de joueurs par équipe sont simultanément sur le parquet dans un match de basketball classique ?|5|cinq
Quel est le nom du sport de combat brésilien mêlant danse, musique et acrobaties ?|capoeira|la capoeira
Combien de mètres fait un tour de piste d'athlétisme standard en couloir 1 ?|400|400 mètres|400 m
Quel terme désigne un résultat de 40-40 au tennis ?|égalité|deuce
Dans quel jeu de cartes appelle-t-on une main composée de cinq cartes consécutives une quinte ?|poker|le poker
Quel sport est associé au trophée Webb Ellis ?|rugby à XV|rugby
Dans quel sport une compétition comporte-t-elle un programme court puis un programme libre, en individuel ?|patinage artistique
Quel sport se joue avec une crosse et une balle sur un terrain, sans glace ?|hockey sur gazon|hockey sur terrain
Quel pays est le berceau du sumo ?|Japon|le Japon
Quel mot désigne la position d'échecs dans laquelle un joueur n'a aucun coup légal et son roi n'est pas en échec ?|pat|le pat
Quel est le nom de la compétition automobile d'endurance organisée traditionnellement pendant une journée au Mans ?|24 heures du Mans|les 24 heures du Mans
Quel est le nom du drapeau qui signale la fin d'une course automobile ?|drapeau à damier|drapeau à damiers|damier
## 🎨 Art, monuments et culture
Quel peintre a créé le tableau La Persistance de la mémoire, célèbre pour ses montres molles ?|Salvador Dalí|Dali|Dalí
Quel artiste a peint Guernica ?|Pablo Picasso|Picasso
Quel musée parisien est installé dans une ancienne gare ferroviaire ?|musée d'Orsay|Orsay|le musée d'Orsay
Quel architecte est associé à la Sagrada Familia de Barcelone ?|Antoni Gaudí|Gaudí|Gaudi
Dans quel musée de Florence se trouve la célèbre statue originale du David de Michel-Ange ?|galerie de l'Académie|Galleria dell'Accademia|Accademia|musée de l'Académie
Quel artiste a peint La Nuit étoilée en 1889 ?|Vincent van Gogh|Van Gogh
Quel courant artistique est associé à Claude Monet ?|impressionnisme|l'impressionnisme
Quel artiste a sculpté Le Penseur ?|Auguste Rodin|Rodin
Quel peintre néerlandais a réalisé La Jeune Fille à la perle ?|Johannes Vermeer|Vermeer
Quel musée abrite la Joconde ?|Louvre|le Louvre|musée du Louvre
Quel peintre norvégien a créé Le Cri ?|Edvard Munch|Munch
Quel art japonais consiste à plier du papier ?|origami|l'origami
Quel mouvement artistique est notamment associé à André Breton ?|surréalisme|le surréalisme
Quel pays a donné naissance au fado ?|Portugal|le Portugal
Quel est le nom de la célèbre fontaine baroque de Rome où l'on jette des pièces ?|fontaine de Trevi|Trevi
Quel est le nom de la technique picturale consistant à appliquer des pigments sur un enduit de chaux encore humide ?|fresque|a fresco|peinture à fresque
Quel peintre a créé Le Déjeuner sur l'herbe en 1863 ?|Édouard Manet|Manet
Quel artiste italien a peint La Naissance de Vénus ?|Sandro Botticelli|Botticelli
Quel est le nom du célèbre bâtiment du Parlement britannique associé à Big Ben ?|Palais de Westminster|Westminster|Houses of Parliament
Quel style architectural médiéval est caractérisé notamment par les arcs brisés et les arcs-boutants ?|gothique|style gothique
Quelle artiste mexicaine a peint de nombreux autoportraits et était mariée à Diego Rivera ?|Frida Kahlo|Kahlo
Quel compositeur russe a créé le ballet Casse-Noisette ?|Tchaïkovski|Piotr Ilitch Tchaïkovski|Tchaikovsky
Quel terme désigne l'art de réaliser des images à l'aide de petits fragments de matière colorée ?|mosaïque|la mosaïque
Quel artiste hollandais a peint La Ronde de nuit ?|Rembrandt|Rembrandt van Rijn
Quel pays est associé au flamenco ?|Espagne|l'Espagne
Quel sculpteur et peintre est connu pour ses figures allongées, comme L'Homme qui marche ?|Alberto Giacometti|Giacometti
Quel mouvement artistique est associé à Andy Warhol et Roy Lichtenstein ?|pop art|pop-art
Quel est le nom du palais mauresque célèbre situé à Grenade, en Espagne ?|Alhambra|l'Alhambra
Quel peintre français est associé à une série de tableaux intitulée Les Nymphéas ?|Claude Monet|Monet
Quel est le nom du théâtre antique d'Athènes situé au pied de l'Acropole et consacré à un dieu du vin ?|théâtre de Dionysos|Dionysos
## 🧩 Énigmes et logique
Je suis un nombre à deux chiffres : la somme de mes chiffres vaut 10 et les dizaines valent quatre fois les unités. Qui suis-je ?|82
Quel nombre manque dans la suite 2, 6, 12, 20, 30, ... ?|42
Dans une course, tu dépasses la personne classée deuxième. À quelle position te retrouves-tu ?|2|2e|deuxième|seconde|second
Combien de mois d'une année ont au moins 28 jours ?|12|douze|tous
Un père a 36 ans et son fils 6 ans. Dans combien d'années le père aura-t-il trois fois l'âge du fils ?|9|neuf|9 ans
Trois machines fabriquent trois objets en trois minutes. Combien de minutes faut-il à six machines pour fabriquer six objets, au même rythme ?|3|trois|3 minutes
Quel nombre complète 1, 4, 9, 16, 25, ... ?|36
Un livre et un marque-page coûtent 11 euros ensemble. Le livre coûte 10 euros de plus. Combien coûte le marque-page en centimes ?|50|50 centimes
Un escargot gravit 3 mètres le jour et redescend 2 mètres la nuit. En combien de jours atteint-il le sommet d'un mur de 5 mètres ?|3|trois|3 jours
Quel nombre symétrique complète 121, 232, 343, 454, ... ?|565
Un rectangle de 12 cm de périmètre a une longueur de 4 cm. Quelle est sa largeur en centimètres ?|2|deux|2 cm
En ajoutant 7 à trois fois mon nombre, on obtient 31. Quel est mon nombre ?|8|huit
Combien de poignées de main au total si 6 personnes se serrent chacune la main exactement une fois ?|15|quinze
Tu as une pièce de 2 euros, une de 1 euro et deux de 50 centimes. Tu les doubles toutes. Quel montant as-tu en euros ?|8|8 euros
Une horloge retarde de 5 minutes par heure. De combien de minutes retarde-t-elle après 6 heures réelles ?|30|trente|30 minutes
Quelle lettre suit A, C, F, J, O, ... si les écarts augmentent de 1 à chaque étape ?|U
Un sac contient 4 chaussettes rouges et 5 bleues. Combien faut-il en prendre au minimum à l'aveugle pour être certaine d'avoir deux de même couleur ?|3|trois
Un train électrique se déplace vers le nord. Dans quelle direction va sa fumée ?|aucune|pas de fumée|il n'y a pas de fumée|il ne fume pas
Quel nombre suit 81, 27, 9, 3, ... ?|1|un
Deux mères et deux filles mangent chacune un gâteau. Trois gâteaux suffisent. Combien y a-t-il de personnes ?|3|trois
Quatre personnes peignent quatre murs en quatre heures. Combien d'heures faut-il à huit personnes pour peindre huit murs au même rythme ?|4|quatre|4 heures
Un cube peint sur toutes ses faces est découpé en 27 petits cubes identiques. Combien de petits cubes ont exactement trois faces peintes ?|8|huit
Dans une famille, chaque fille a autant de frères que de sœurs et chaque garçon a deux fois plus de sœurs que de frères. Combien y a-t-il de filles ?|4|quatre
À midi pile, quel angle en degrés forment les deux aiguilles d'une horloge ?|0|zéro|0 degré
Un article augmente de 50 % puis baisse de 50 %. Quel pourcentage du prix initial représente son prix final ?|75|75 %|75 pour cent
Quel nombre complète la suite 3, 5, 9, 17, 33, ... ?|65
Combien de diagonales possède un pentagone ?|5|cinq
Si hier était dimanche, quel jour sera après-demain ?|mercredi
Quel nombre à deux chiffres a une somme des chiffres égale à 14 et deux chiffres identiques ?|77
Je suis divisible par 4 et 6, supérieur à 20 et inférieur à 30. Qui suis-je ?|24"""

QUIZ_DISTRACTORS_RAW = """## Géographie
Bosphore|Pas-de-Calais|Béring
Rhin|Vltava|Elbe
Ouzbékistan|Kirghizistan|Turkménistan
Liban|Oman|Syrie
Botswana|Namibie|Eswatini
Caucase|Alpes|Carpates
lac de Constance|lac d'Annecy|lac du Bourget
Auckland|Christchurch|Canberra
Pérou|Chili|Argentine
mer Caspienne|mer Adriatique|mer Égée
Euphrate|Jourdain|Nil
Astana|Tachkent|Bichkek
Autriche|Espagne|Croatie
océan Pacifique|océan Atlantique|océan Austral
Oslo|Helsinki|Tórshavn
Norvège|Finlande|Allemagne
Colombie|Pérou|Uruguay
mer d'Arabie|mer Morte|mer Noire
Etna|Stromboli|Santorin
Madrid|Rome|Athènes
Zagreb|Bratislava|Sarajevo
Rocheuses|Alpes|Atlas
Arménie|Azerbaïdjan|Moldavie
canal de Panama|canal de Corinthe|canal de Kiel
lac Tanganyika|lac Malawi|lac Tchad
Rhodes|Corfou|Lesbos
Vienne|Bratislava|Varsovie
Malaisie|Philippines|Thaïlande
Douchanbé|Tachkent|Achgabat
Danube|Elbe|Loire
## Histoire
1987|1991|1993
Ostie|Capoue|Ravenne
Louis XIII|Louis XV|Louis XVI
cunéiforme|alphabet phénicien|écriture linéaire B
Bertha von Suttner|Irène Joliot-Curie|Jane Addams
Mayas|Aztèques|Olmèques
1482|1502|1512
Napoléon III|Louis XVIII|Charles X
prise des Tuileries|serment du Jeu de paume|proclamation de la République
traité de Trianon|traité de Paris|traité de Saint-Germain
Raphaël|Léonard de Vinci|Botticelli
Rome antique|Empire perse|Égypte antique
Henri VII|Édouard VI|Jacques Ier
Malcolm X|Nelson Mandela|Rosa Parks
Vasco de Gama|James Cook|Amerigo Vespucci
1936|1945|1958
Han|Ming|Qing
Robert Falcon Scott|Ernest Shackleton|Fridtjof Nansen
Socrate|Platon|Pythagore
Athènes|Alexandrie|Smyrne
Henri III|Louis XIII|François Ier
Reims|Rouen|Troyes
Explorer 1|Vostok 1|Luna 2
1999|2000|2004
Neville Chamberlain|Clement Attlee|Anthony Eden
Empire inca|Empire maya|Empire romain
Louis XV|Louis XVIII|Charles X
Royaume-Uni|Espagne|Italie
1789|1804|1848
Moyen Âge|Baroque|Romantisme
## Sciences
Tu|Ti|Ta
Encelade|Rhée|Japet
fusion|condensation|solidification
Galilée|Copernic|Descartes
pascal|joule|watt
azote|oxygène|bore
foie|rate|rein
Saturne|Neptune|Vénus
méiose|fécondation|osmose
tibia|humérus|radius
oxygène|argon|dioxyde de carbone
volt|pascal|joule
mélanine|carotène|hémoglobine
Andromède|Grand Nuage de Magellan|galaxie du Sombrero
Albert Einstein|James Maxwell|Michael Faraday
proton|neutron|positron
roche sédimentaire|roche métamorphique|calcaire
photosynthèse|thermogenèse|digestion
baromètre|hygromètre|anémomètre
CO2|C2H6|NH3
acide citrique|acide lactique|acide sulfurique
ionosphère|troposphère|magnétosphère
Au|Al|Ar
effet Joule|effet Venturi|effet photoélectrique
Arctique|Océanie|Amérique du Sud
44|48|50
artères|veines|aorte
poussée|tension|élasticité
Néréide|Protée|Naiade
géologie|archéologie|botanique
## Cinéma
Luc Besson|Claude Lelouch|Cédric Klapisch
Black|Lestrange|Weasley
Interstellar|Tenet|Memento
Susan|Emily|Rachel
Dard|Glamdring|Orcrist
Oppenheimer|Einstein|Rutherford
Edward Norton|Jared Leto|Christian Bale
Martin Scorsese|David Fincher|Robert Rodriguez
Berlin|Helsinki|Oslo
La zone d'ombre|Le monde perdu|Le néant
Princesse Mononoké|Mon voisin Totoro|Le Château ambulant
Barney|Apu|Lenny
John Travolta|Tim Roth|Bruce Willis
Alien|Blade Runner|Solaris
Karadoc|Gauvain|Lancelot
Orlando Bloom|Sean Bean|Elijah Wood
Beverly|Linda|Penny
Dany Boon|Jean-Pierre Jeunet|Olivier Nakache
Aliens|Abyss|True Lies
Calvert|Hockley|Dawes
Bobby|Samuel|Henry
Essos|Sothoryos|Valyria
Hill|McFly|Baines
Nemo|Deb|Peach
Sabre|Vance Refrigeration|Wernham Hogg
Omar Sy|Gérard Depardieu|Jean Dujardin
Dallas|Ruby|David
Susan|Bree|Lynette
Joaquin Phoenix|Jack Nicholson|Jared Leto
James Cameron|Ridley Scott|Guillermo del Toro
## Musique
Frederick|Fahim|Faris
Vangelis|Klaus Schulze|Giorgio Moroder
Genesis|The Moody Blues|King Crimson
Pearl Jam|Soundgarden|Alice in Chains
Martin Gore|Alan Wilder|Andrew Fletcher
Bach|Haendel|Corelli
bebop|blues du Delta|swing big band
Bob Dylan|Billy Joel|Elton John
Katheryn Hudson|Robyn Fenty|Alecia Moore
Téléphone|Noir Désir|Gold
Moussorgski|Stravinsky|Prokofiev
The Rolling Stones|The Who|The Kinks
Bigflo et Oli|Casseurs Flowters|Tandem
Justice|Air|Cassius
saxophone|trombone|clarinette
Michael Jackson|Lenny Kravitz|Stevie Wonder
Oasis|Blur|Coldplay
Charles Aznavour|Jacques Brel|Alain Bashung
The Offspring|Blink-182|Sum 41
violon|orgue|violoncelle
Elton John|Lou Reed|Iggy Pop
Monterey|Glastonbury|Isle of Wight
INXS|Midnight Oil|Bee Gees
Francis Cabrel|Michel Berger|Maxime Le Forestier
Depeche Mode|The Smiths|Joy Division
Diana Ross|Tina Turner|Whitney Houston
Ludwig van Beethoven|Joseph Haydn|Franz Schubert
decrescendo|staccato|legato
Patrick Bruel|Daniel Balavoine|Louis Bertignac
Fleetwood Mac|The Doobie Brothers|Dire Straits
## Français
Émile Zola|Honoré de Balzac|Gustave Flaubert
anagramme|palindrome|lipogramme
bails|bals|bailes
favorise|favorie|favorienne
La Peste|La Chute|L'Exil et le Royaume
métaphore|litote|anaphore
Victor Hugo|Jules Verne|Stendhal
acronyme|pangramme|homonyme
synonyme|paronyme|homonyme
j'acquérais|j'acquère|j'acquérit
À l'ombre des jeunes filles en fleurs|Le Côté de Guermantes|Le Temps retrouvé
tercet|distique|sizain
j'ai résous|j'ai résout|j'ai résoudre
hyperbole|antithèse|anaphore
Gaston Leroux|Georges Simenon|Jules Verne
vitrails|vitrailles|vitraus
Jean Racine|Molière|Voltaire
synonymes|antonymes|anagrammes
euphémisme|métonymie|allitération
Jules Verne|Marcel Pagnol|Albert Camus
octosyllabe|décasyllabe|hendécasyllabe
crochets|parenthèses|apostrophes
Guy de Maupassant|Honoré de Balzac|Stendhal
soupirails|soupirailles|soupiraus
anagramme|onomatopée|palindrome
Pierre Corneille|Jean Racine|Marivaux
vengeante|vengeurienne|vengeure
biographie|nouvelle|fable
Agatha Christie|J. R. R. Tolkien|Edgar Allan Poe
discours|pupitre|conseil
## Cuisine
ricotta|mozzarella|pecorino
cumin|cardamome|paprika
salmorejo|ajo blanco|vichyssoise
noisette|noix|pistache
halloumi|manouri|graviera
Japon|Thaïlande|Vietnam
gochujang|wasabi|tahini
arrabbiata|carbonara|puttanesca
Pologne|Autriche|Roumanie
lentilles|haricots rouges|petits pois
liaison|beurre noisette|fond brun
zabaglione|tiramisu|cassata
île flottante|flan parisien|mousse au chocolat
tajine|wok|samovar
brandade|aïoli|ratatouille
champignon|tofu|germes de soja
béarnaise|mayonnaise|sauce gribiche
éclair|religieuse|Saint-Honoré
bleu d'Auvergne|fourme d'Ambert|gorgonzola
garam masala|zaatar|cinq-épices
nigiri|maki|onigiri
Carnaroli|Vialone Nano|Basmati
chocolat noir|chocolat au lait|chocolat en poudre
quiche lorraine|flammiche|pissaladière
beaufort|comté|abondance
pâte brisée|pâte sablée|pâte à choux
rôtissage|braisage|friture
Mexique|Argentine|Colombie
Saint-Honoré|religieuse|gâteau basque
curcuma|cannelle|cardamome
## Mode
Pierre Balmain|Hubert de Givenchy|Cristóbal Balenciaga
laine|lin|chanvre
popeline|gabardine|satin
Giorgio Armani et Sergio Galeotti|Viktor Horsting et Rolf Snoeren|Dean et Dan Caten
mohair|angora|alpaga
athleisure|streetwear|upcycling
boutonnière|revers|parementure
skinny|cigarette|carotte
pied-de-poule|tartan|pois
chanvre|jute|ramie
prince-de-galles|rayures tennis|chevrons
sergé de laine|flanelle|coton piqué
plissage|macramé|tissage
Constance|Birkin|Bolide
slim|cropped|tailored
sashiko|origami|kintsugi
bomber|kimono|cardigan
Jeanne Lanvin|Madeleine Vionnet|Elsa Schiaparelli
polyester|nylon|acrylique
cuir verni|cuir lisse|cuir grainé
pinces|coutures|ourlets
jupe crayon|jupe tulipe|jupe boule
Louis Vuitton|Dior|Chanel
Roger Vivier|Pierre Hardy|Christian Lacroix
vichy|tartan|chevrons
envers|lisière|doublure
pince|fronce|surpiqûre
acrylique|polyester|polyamide
duffle-coat|caban|parka
défilé|lookbook|patron
## Animaux
échidné|koala|wombat
gastéropodes|bivalves|crustacés
métamorphose|mimétisme|diapause
requin blanc|requin pèlerin|raie manta
casoar|émeu|kakapo
cercopithécidés|cétacés|félidés
étoile de mer|holothurie|ophiure
faon|levraut|chevreau
béluga|morse|dauphin
rongeurs|carnivores|monotrèmes
louveteau|blaireautin|chacal
émeu|casoar|nandou
lion|jaguar|léopard
zèbre|gnou|oryx
alevin|nymphe|chenille
phoque|morse|béluga
migration|hibernation|nymphose
libellule|mante religieuse|coccinelle
entomologie|herpétologie|ichtyologie
kangourou|wombat|échidné
estivation|migration|mue
monotrèmes|carnivores|placentaires
gestation|germination|pollinisation
gibbon|gorille|chimpanzé
phoque|otarie|morse
insectes|crustacés|myriapodes
paresseux|tatou|tapir
albatros|goéland marin|manchot empereur
ornithologie|mycologie|herpétologie
louveteau|lionceau|marcassin
## Sports
karaté|taekwondo|aïkido
5|6|8
Carlos Alcaraz|David Ferrer|Feliciano López
badminton|tennis de table|squash
Italie|Australie|Chine
fou|tour|dame
3|4|6
BMX|vélo de montagne|cyclo-cross
baseball|cricket|tennis
Séoul|Atlanta|Sydney
48|54|56
vert|jaune|blanc uni
combiné nordique|ski alpin|pentathlon moderne
Pays-Bas|Allemagne|Brésil
5|6|10
Roland-Garros|US Open|Open d'Australie
curling|pétanque|billard
brasse|dos crawlé|papillon
4|6|7
savate|muay-thaï|taekwondo
200|300|800
avantage|balle de set|tie-break
bridge|belote|tarot
football|cricket|hockey
gymnastique artistique|natation artistique|danse sportive
polo|lacrosse|baseball
Chine|Corée du Sud|Mongolie
échec et mat|roque|prise en passant
Bol d'Or|24 Heures de Daytona|12 Heures de Sebring
drapeau jaune|drapeau vert|drapeau rouge
## Art
René Magritte|Joan Miró|Max Ernst
Georges Braque|Henri Matisse|Fernand Léger
Louvre|Centre Pompidou|musée de l'Orangerie
Gustave Eiffel|Le Corbusier|Frank Lloyd Wright
galerie des Offices|palais Pitti|musée du Bargello
Claude Monet|Paul Cézanne|Paul Gauguin
cubisme|fauvisme|réalisme
Camille Claudel|Auguste Bartholdi|Antoine Bourdelle
Rembrandt|Frans Hals|Pieter de Hooch
musée d'Orsay|musée du Prado|Galerie nationale de Londres
Egon Schiele|Gustav Klimt|Henri de Toulouse-Lautrec
ikebana|kirigami|kintsugi
dadaïsme|futurisme|cubisme
Espagne|Italie|Grèce
fontaine des Quatre-Fleuves|fontaine du Triton|fontaine de la Barcaccia
tempera|encaustique|aquarelle
Claude Monet|Gustave Courbet|Edgar Degas
Raphaël|Titien|Léonard de Vinci
palais de Buckingham|palais de Kensington|palais de Hampton Court
roman|baroque|néoclassique
Georgia O'Keeffe|Leonora Carrington|Remedios Varo
Igor Stravinsky|Sergueï Prokofiev|Nikolaï Rimski-Korsakov
vitrail|gravure|collage
Johannes Vermeer|Frans Hals|Jacob van Ruisdael
Portugal|Italie|Grèce
Henry Moore|Constantin Brancusi|Jean Arp
expressionnisme abstrait|art nouveau|fauvisme
Alcazar de Séville|palais de la Magdalena|palais de l'Escurial
Auguste Renoir|Camille Pissarro|Edgar Degas
théâtre d'Épidaure|odéon d'Hérode Atticus|théâtre de Delphes
## Énigmes
28|64|46
36|40|44
1|3|4
1|6|11
6|12|15
1|6|9
30|42|49
100|150|200
2|4|5
555|575|676
3|4|6
6|9|10
12|18|30
6|7|9
25|35|40
T|V|W
2|4|5
nord|sud|est
0|2|3
2|4|5
2|8|16
6|12|27
3|5|6
90|180|360
50|100|125
49|64|66
4|6|10
mardi|jeudi|vendredi
66|88|99
20|26|28"""

QUIZ_THEMES = {}
QUIZ_DISTRACTORS = {}
def add_quiz_question(theme, question, answers):
    QUIZ_THEMES.setdefault(theme, []).append((question, [str(a) for a in answers]))

curated_rows = [row for row in QUIZ_DISTRACTORS_RAW.splitlines()
                if row.strip() and not row.startswith("## ")]
curated_index = 0
for row in QUIZ_EXPERT_RAW.splitlines():
    if row.startswith("## "):
        theme = row[3:]
    elif row.strip():
        question, *answers = row.split("|")
        add_quiz_question(theme, question, answers)
        QUIZ_DISTRACTORS[question] = curated_rows[curated_index].split("|")
        curated_index += 1
assert curated_index == len(curated_rows)

def numeric_answers(number, unit=""):
    # Accepte les réponses numériques avec ou sans unité, ainsi que les décimales
    # écrites avec virgule ou point, sans confondre 1,5 et 15.
    value = str(number)
    forms = {value, value.replace(".", ",")}
    if unit:
        forms.update(f"{v} {unit}" for v in list(forms))
    return sorted(forms, key=lambda a: (len(a), a))

# Jeux de calcul variés, tous déterministes : données et réponses stables
# même si Railway redémarre, pour que l'historique reste efficace.
for i in range(60):
    k, j = divmod(i, 10)
    a = 17 + 3*j
    b = 6 + j
    if k == 0:
        q, answer = f"Calcule : ({a} + {b}) × 4 − {j+7}.", (a+b)*4-(j+7)
    elif k == 1:
        q, answer = f"Calcule : {a} × {b} − {a} × 2.", a*(b-2)
    elif k == 2:
        q, answer = f"Calcule : {j+11}² − {j+4}².", (j+11)**2-(j+4)**2
    elif k == 3:
        q, answer = f"Calcule : {j+9}² + {j+3} × 7.", (j+9)**2+(j+3)*7
    elif k == 4:
        q, answer = f"Calcule : {a*12} ÷ 12 + {b*3} ÷ 3.", a+b
    else:
        q, answer = f"Quel nombre x vérifie 3x + {b} = {3*a+b} ?", a
    add_quiz_question("🧮 Calcul mental corsé", q, numeric_answers(answer))

for i in range(60):
    k,j=divmod(i,10)
    total=40+20*j
    if k==0:
        q, answer = f"Prix de départ : {total} €. Après −15 %, quel est le prix final en euros ?", total*85//100
    elif k==1:
        q, answer = f"Une robe coûte {total} € après une remise de 20 %. Quel était son prix de départ en euros ?", total*5//4
    elif k==2:
        q, answer = f"Un article coûte {total} €. Il augmente de 25 %, puis baisse de 20 %. Quel est son prix final en euros ?", total
    elif k==3:
        q, answer = f"Un lot de {j+4} articles à {j+7} € chacun bénéficie d'une remise totale de {j+3} €. Combien paie-t-on en euros ?", (j+4)*(j+7)-(j+3)
    elif k==4:
        q, answer = f"Tu revends {j+5} articles achetés {j+12} € chacun pour {j+19} € pièce. Quel bénéfice total fais-tu, en euros ?", (j+5)*7
    else:
        q, answer = f"Un article coûte {total} €. Réduction de 10 %, puis bon de {j+3} €. Quel est le montant à payer en euros ?", total*9//10-(j+3)
    add_quiz_question("🛒 Défis prix et pourcentages", q, numeric_answers(answer, "euros") + [f"{answer} €",f"{answer} euro"])

for i in range(60):
    k,j=divmod(i,10)
    a=j+3; b=j+5
    if k==0:
        seq=[a + n*(n+1)//2 for n in range(6)]
    elif k==1:
        seq=[a*2**n+b for n in range(6)]
    elif k==2:
        seq=[a*(n+1)**2 for n in range(6)]
    elif k==3:
        seq=[a,b]
        for _ in range(4): seq.append(seq[-1]+seq[-2])
    elif k==4:
        seq=[a]
        for n in range(5): seq.append(seq[-1]+(b if n%2==0 else -2))
    else:
        seq=[a]
        for _ in range(5): seq.append(2*seq[-1]-1)
    q="Quel nombre complète cette suite : "+", ".join(map(str,seq[:-1]))+", ... ?"
    add_quiz_question("🔢 Suites et codes logiques",q,numeric_answers(seq[-1]))

for i in range(60):
    k,j=divmod(i,10)
    if k==0:
        n=j+7
        q,answer=f"Un groupe de {n} personnes se serre la main une fois par paire. Combien de poignées de main au total ?",n*(n-1)//2
        unit=""
    elif k==1:
        q,answer=f"Un rectangle mesure {j+8} m sur {j+4} m. On agrandit chaque côté de 2 m. De combien de m² son aire augmente-t-elle ?",2*(j+8+j+4)+4
        unit="m²"
    elif k==2:
        a=j+7
        q,answer=f"Une recette pour 4 personnes nécessite {a*20} g de farine. Combien de grammes faut-il pour 6 personnes ?",a*30
        unit="g"
    elif k==3:
        q,answer=f"Une voiture parcourt {45+15*j} km en 45 minutes à vitesse constante. Quelle est sa vitesse moyenne en km/h ?",(45+15*j)*4//3
        unit="km/h"
    elif k==4:
        q,answer=f"Un cube de {j+4} cm d'arête est peint sur toutes ses faces puis coupé en cubes de 1 cm. Combien de petits cubes n'ont aucune face peinte ?",(j+2)**3
        unit=""
    else:
        a=j+4
        q,answer=f"Une horloge avance de {a} minutes par heure. De combien de minutes avance-t-elle au bout de 7 heures ?",a*7
        unit="minutes"
    add_quiz_question("🕵️ Problèmes et raisonnements",q,numeric_answers(answer,unit))

QUIZ_SIZE = 15
QUIZ_ANSWER_SECONDS = 30

QUIZ_A_CONTRE_SENS = [
    ("Comment s'appelle l'héroïne principale d'À contre-sens ?", ["noah"]),
    ("Comment s'appelle le personnage masculin principal ?", ["nick","nick leister","nicholas leister"]),
    ("Quel est le titre original espagnol d'À contre-sens ?", ["culpa mia","culpa mía"]),
    ("Quel acteur joue Nick ?", ["gabriel guevara"]),
    ("Quelle actrice joue Noah ?", ["nicole wallace"]),
    ("Dans quel pays se déroule principalement l'histoire ?", ["espagne","en espagne"]),
    ("Sur quelle plateforme est sorti À contre-sens ?", ["prime video","amazon prime video","amazon prime","prime"]),
    ("Comment s'appelle la mère de Noah ?", ["raffaella","rafaella"]),
    ("Comment s'appelle le père de Nick ?", ["william","william leister"]),
    ("Nick et Noah deviennent-ils demi-frère et demi-sœur par le mariage de leurs parents ?", ["oui"]),
    ("Nick participe à quel type de courses clandestines ?", ["courses de voitures","course de voitures","courses automobiles","course automobile"]),
    ("Quel personnage est passionné par les voitures et la vitesse ?", ["nick","nick leister"]),
    ("Noah sait-elle conduire de façon sportive ?", ["oui"]),
    ("Comment s'appelle l'ex-petit ami violent de Noah ?", ["ronnie"]),
    ("Qui met Noah en danger à la fin du premier film ?", ["ronnie"]),
    ("Nick appartient-il à une famille aisée ?", ["oui"]),
    ("Noah accepte-t-elle facilement sa nouvelle vie au début ?", ["non"]),
    ("Nick et Noah commencent-ils par bien s'entendre ?", ["non"]),
    ("Leur relation commence plutôt par des disputes ou une amitié immédiate ?", ["disputes","des disputes"]),
    ("Comment s'appelle la nouvelle amie proche de Noah ?", ["jenna"]),
    ("Comment s'appelle l'ami de Nick proche de Noah ?", ["lion","lionel"]),
    ("Quelle autrice a écrit les romans dont le film est adapté ?", ["mercedes ron","mercedes rón"]),
    ("Quel est le nom de famille de Nick ?", ["leister"]),
    ("Quel est le nom de famille de Noah ?", ["morgan"]),
    ("En quelle année le premier film est-il sorti ?", ["2023"]),
    ("Comment s'intitule la suite en français ?", ["à contre-sens 2","a contre-sens 2","à contre sens 2","a contre sens 2"]),
    ("Quel est le titre espagnol du deuxième volet ?", ["culpa tuya"]),
    ("Nick et Noah doivent-ils cacher leur relation à leurs parents ?", ["oui"]),
    ("Quel couple est au centre de la saga ?", ["nick et noah","noah et nick"]),
    ("À contre-sens est-il adapté d'une saga littéraire ?", ["oui"]),
]

def normalize_answer(text):
    text = (text or "").strip().casefold().replace("œ", "oe").replace("æ", "ae")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    # Keep numerical decimal punctuation semantically distinct, but normalize comma.
    text = re.sub(r"(?<=\d)[,.](?=\d)", ".", text)
    text = re.sub(r"(?<=\d)[ \u00a0\u202f](?=\d{3}(?:\D|$))", "", text)
    text = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", text)
    text = text.replace("&", " et ")
    text = re.sub(r"-(?!\d)", " ", text)
    text = re.sub(r"[^a-z0-9.\-]+", " ", text).strip()
    return re.sub(r"\s+", " ", text)

def answer_keys(text):
    value = normalize_answer(text)
    keys = {value}
    # Articles de début facultatifs (mais pas de comparaison floue).
    stripped = re.sub(r"^(?:le|la|les|l|un|une|des|du|de la|de l) ", "", value)
    if stripped:
        keys.add(stripped)
    return keys - {""}

def quiz_choices(question, answers):
    correct = answers[0]
    accepted = set().union(*(answer_keys(a) for a in answers))
    wrong = QUIZ_DISTRACTORS.get(question)
    if wrong is None:
        # Les 240 défis générés ont une réponse entière. Choix proches,
        # différents et positifs lorsque la réponse l'est.
        n = int(correct)
        step = max(1, abs(n) // 15)
        pool = {n + delta * step for delta in (-4, -3, -2, -1, 1, 2, 3, 4)}
        pool.update((n - 1, n + 1, n - 2, n + 2))
        if n >= 0:
            pool = {x for x in pool if x >= 0}
        pool.discard(n)
        wrong = [str(x) for x in random.sample(sorted(pool), 3)]
    result = [correct]
    for option in wrong:
        if not answer_keys(option) & accepted and normalize_answer(option) not in {normalize_answer(x) for x in result}:
            result.append(option)
    if len(result) != 4:
        raise ValueError(f"Question QCM sans quatre réponses distinctes : {question}")
    random.shuffle(result)
    return result, result.index(correct)

class QuizChoiceView(discord.ui.View):
    """Quatre boutons, une seule tentative par membre, un seul gagnant."""
    def __init__(self, correct_index):
        super().__init__(timeout=QUIZ_ANSWER_SECONDS + 5)
        self.correct_index = correct_index
        self.attempted_users = set()
        self.winner = None
        self.closed = False
        self.winner_event = asyncio.Event()
        self.deadline = asyncio.get_running_loop().time() + QUIZ_ANSWER_SECONDS
        for index, letter in enumerate("ABCD"):
            button = discord.ui.Button(label=letter, style=discord.ButtonStyle.primary)
            button.callback = self.make_callback(index)
            self.add_item(button)

    def make_callback(self, index):
        async def callback(interaction):
            await self.handle_choice(interaction, index)
        return callback

    async def handle_choice(self, interaction, index):
        uid = interaction.user.id
        if getattr(interaction.user, "bot", False):
            return
        if self.closed or asyncio.get_running_loop().time() >= self.deadline:
            feedback = "⏱️ Cette question est terminée."
        elif uid in self.attempted_users:
            feedback = "⚠️ Tu as déjà répondu. Une seule tentative par question !"
        else:
            # Aucun await avant l'enregistrement : deux clics simultanés
            # ne peuvent pas donner deux tentatives ni deux gagnantes.
            self.attempted_users.add(uid)
            if index == self.correct_index:
                self.winner = interaction.user
                self.closed = True
                self.winner_event.set()
                feedback = "✅ Tu as trouvé la bonne réponse en premier !"
            else:
                feedback = "❌ Mauvaise réponse. Tu pourras retenter à la prochaine question."
        try:
            await interaction.response.send_message(feedback, ephemeral=True)
        except discord.HTTPException:
            pass

    def close_question(self):
        self.closed = True
        for i, button in enumerate(self.children):
            button.disabled = True
            button.style = discord.ButtonStyle.success if i == self.correct_index else discord.ButtonStyle.secondary
        self.stop()

def choose_quiz_questions(history, previous_theme=None):
    """Parcours toutes les questions nouvelles avant de recycler la banque."""
    used = set(history)
    unused = {
        theme: [(q, a) for q, a in bank if f"{theme}|{q}" not in used]
        for theme, bank in QUIZ_THEMES.items()
    }
    eligible = [theme for theme, bank in unused.items() if len(bank) >= QUIZ_SIZE]
    if eligible:
        different = [theme for theme in eligible if theme != previous_theme]
        theme = random.choice(different or eligible)
        return theme, [(theme, q, a) for q, a in random.sample(unused[theme], QUIZ_SIZE)], False

    leftovers = [(theme, q, a) for theme, bank in unused.items() for q, a in bank]
    if len(leftovers) >= QUIZ_SIZE:
        return "🎲 Mix expert", random.sample(leftovers, QUIZ_SIZE), False
    # Nouvelle rotation uniquement quand toutes les restantes peuvent être
    # jouées. Pas de doublon à l'intérieur d'une même partie.
    all_entries = [(theme, q, a) for theme, bank in QUIZ_THEMES.items() for q, a in bank]
    remaining_keys = {(theme, q) for theme, q, _ in leftovers}
    eligible_fresh = [entry for entry in all_entries if (entry[0], entry[1]) not in remaining_keys]
    # Si le cycle s'est terminé juste avant la partie, repartir sur un thème.
    if not leftovers:
        themes = [theme for theme in QUIZ_THEMES if theme != previous_theme]
        theme = random.choice(themes or list(QUIZ_THEMES))
        return theme, [(theme, q, a) for q, a in random.sample(QUIZ_THEMES[theme], QUIZ_SIZE)], True
    questions = leftovers + random.sample(eligible_fresh, QUIZ_SIZE - len(leftovers))
    random.shuffle(questions)
    return "🎲 Mix expert", questions, True

def quiz_overlaps_mega(start_dt):
    end_dt = start_dt + timedelta(minutes=15)
    for name, start_t, end_t, kind in FIXED:
        if kind != "mega":
            continue
        mega_start = datetime.combine(start_dt.date(), start_t, tzinfo=TIMEZONE)
        mega_end = datetime.combine(start_dt.date(), end_t, tzinfo=TIMEZONE)
        if start_dt < mega_end and end_dt > mega_start:
            return True
    return False

async def run_quiz(start_dt):
    channel = bot.get_channel(SALON_JEU_ID)
    if not channel:
        return

    if quiz_overlaps_mega(start_dt):
        return

    async with quiz_lock:
        async with data_lock:
            history = DATA.setdefault("quiz_question_history", [])
            theme, selected, new_cycle = choose_quiz_questions(history, DATA.get("quiz_last_theme"))
            if new_cycle:
                history = []
                DATA["quiz_question_history"] = history
            history.extend(f"{question_theme}|{question}" for question_theme, question, _ in selected)
            DATA["quiz_last_theme"] = theme
            save()
        questions = [(question, answers) for _, question, answers in selected]
        scores = {}

        await channel.send(
            f"🎮 **Le jeu Lady commence !**\n"
            f"Thème : **{theme}**\n"
            f"**{len(questions)} questions** — {QUIZ_ANSWER_SECONDS} secondes par question.\n"
            "🟦 Clique sur un des quatre boutons A, B, C ou D.\n"
            "⚠️ **Une seule réponse par personne et par question**, même si elle est fausse.\n"
            "Première bonne réponse = 🎁."
        )

        for index, (question, answers) in enumerate(questions, start=1):
            options, correct_index = quiz_choices(question, answers)
            view = QuizChoiceView(correct_index)
            option_text = "\n".join(f"**{letter}.** {option}" for letter, option in zip("ABCD", options))
            question_message = await channel.send(
                f"❓ **Question {index}/{len(questions)}** — {theme}\n{question}\n\n{option_text}",
                view=view,
            )
            # 30 secondes réelles, même si d'autres membres continuent de cliquer.
            view.deadline = asyncio.get_running_loop().time() + QUIZ_ANSWER_SECONDS
            try:
                await asyncio.wait_for(view.winner_event.wait(), timeout=QUIZ_ANSWER_SECONDS)
            except asyncio.TimeoutError:
                pass
            finally:
                view.close_question()
                try:
                    await question_message.edit(view=view)
                except discord.HTTPException:
                    pass

            winner = view.winner
            correct_label = f"{'ABCD'[correct_index]}. {options[correct_index]}"
            if winner is None:
                await channel.send(f"⏱️ Temps écoulé ! Personne n’a trouvé.\n✅ **Bonne réponse : {correct_label}**")
                continue

            scores[winner.id] = scores.get(winner.id, 0) + 1
            async with data_lock:
                m = md(winner.id)
                m["gifts"] += 1
                gifts = m["gifts"]
                save()

            await channel.send(
                f"🎁 Bravo {winner.mention} ! La réponse était **{correct_label}**. **+1 cadeau** — "
                f"bonne réponse n°**{scores[winner.id]}** dans cette partie — "
                f"tu as maintenant **{gifts} 🎁**."
            )

        if scores:
            ranking = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
            medals = ["🥇", "🥈", "🥉"]
            lines = []
            for place, (uid, points) in enumerate(ranking, start=1):
                prefix = medals[place - 1] if place <= 3 else f"**{place}.**"
                lines.append(f"{prefix} <@{uid}> — **{points} bonne(s) réponse(s)**")
            await channel.send(
                "🏁 **Le jeu Lady est terminé !**\n\n"
                f"🏆 **Classement — {theme}**\n" + "\n".join(lines)
            )
        else:
            await channel.send("🏁 **Le jeu Lady est terminé !** Aucune bonne réponse cette fois-ci.")

@tasks.loop(seconds=20)
async def quiz_scheduler():
    n = now()

    if sunday_maintenance(n):
        return

    for quiz_time in QUIZ_TIMES:
        start_dt = datetime.combine(n.date(), quiz_time, tzinfo=TIMEZONE)
        announce_dt = start_dt - timedelta(minutes=5)

        announce_key = f"announce|{start_dt.isoformat()}"
        start_key = f"start|{start_dt.isoformat()}"

        if 0 <= (n - announce_dt).total_seconds() < 40:
            async with data_lock:
                claims = DATA.setdefault("quiz_claims", [])
                if announce_key not in claims:
                    claims.append(announce_key)
                    DATA["quiz_claims"] = claims[-200:]
                    save()
                    channel = bot.get_channel(SALON_JEU_ID)
                    if channel:
                        try:
                            await channel.send("@everyone 🎮 **Jeu Lady dans 5 minutes !**")
                        except Exception:
                            pass

        if 0 <= (n - start_dt).total_seconds() < 40:
            should_start = False
            async with data_lock:
                claims = DATA.setdefault("quiz_claims", [])
                if start_key not in claims:
                    claims.append(start_key)
                    DATA["quiz_claims"] = claims[-200:]
                    save()
                    should_start = True
            if should_start:
                asyncio.create_task(run_quiz(start_dt))

@quiz_scheduler.before_loop
async def before_quiz_scheduler():
    await bot.wait_until_ready()

# ============================================================
# ANNIVERSAIRES
# ============================================================

@tasks.loop(minutes=1)
async def birthday_scheduler():
    n = now()
    if n.hour != 0 or n.minute > 2:
        return

    channel = bot.get_channel(SALON_ANNIVERSAIRES_ID)
    if channel is None:
        try:
            channel = await bot.fetch_channel(SALON_ANNIVERSAIRES_ID)
        except Exception as exc:
            print("Salon anniversaires inaccessible :", exc)
            return

    birthdays = dict(DATA.setdefault("birthdays", {}))
    for uid, info in birthdays.items():
        try:
            day = int(info.get("day"))
            month = int(info.get("month"))
        except Exception:
            continue
        if day != n.day or month != n.month:
            continue

        key = f"{n.date().isoformat()}|{uid}"
        async with data_lock:
            claims = DATA.setdefault("birthday_claims", [])
            if key in claims:
                continue
            claims.append(key)
            DATA["birthday_claims"] = claims[-500:]
            m = md(uid)
            m["birthday_until"] = (n + timedelta(hours=24)).isoformat()
            save()

        try:
            await channel.send(
                f"@everyone 🎂 **Joyeux anniversaire <@{uid}> !** 🥳\n"
                "Ton bonus 🎂 est actif pendant **24 heures** : "
                "**1 lien supplémentaire par session normale**.\n"
                "🚀 Le bonus anniversaire n'est pas utilisable pendant les Méga Boost."
            )
        except Exception as exc:
            print("Message anniversaire impossible :", exc)

@birthday_scheduler.before_loop
async def before_birthday_scheduler():
    await bot.wait_until_ready()

# ============================================================
# STATS
# ============================================================

async def send_stats(member):
    """Envoie les statistiques uniquement au membre concerné, en privé."""
    try:
        # Lecture cohérente, sans remise à zéro ni écriture du fichier de données.
        async with data_lock:
            m = dict(md(member.id))
        pp = int(m["pp_week"])
        week_status = "VALIDÉE ✅" if pp >= WEEKLY_PP_REQUIRED else (
            "ABSENCE ENREGISTRÉE 💌" if is_absent_this_week(member.id) else "À FAIRE 🌸"
        )

        text = (
            "🌸 **TES STATS LADY** 🌸\n\n"
            f"💗 Participations : **{pp}/{WEEKLY_PP_REQUIRED} PP** cette semaine\n"
            f"🏆 Record : **{m['pp_record']} PP**\n"
            f"⚠️ Avertissements : **{m['warnings']}/3**\n"
            f"🎁 Cadeaux : **{m['gifts']}**\n"
            f"🎀 Nœuds : **{m['bows']}**\n"
            f"👑 Couronne : **{remaining(m.get('crown_until'))}**\n"
            f"💎 Diamant : **{remaining(m.get('diamond_until'))}**\n"
            f"🎂 Anniversaire : **{remaining(m.get('birthday_until'))}**\n"
            f"🛍️ Ventes semaine : **{m['sales_week']}**\n\n"
            f"🌷 Semaine : *{week_status}*"
        )
    except Exception as exc:
        # Ne jamais écraser des données pour réparer une erreur d'affichage.
        print(f"[lady_stat] Lecture des statistiques impossible : {type(exc).__name__}", flush=True)
        return "data_error"

    try:
        await member.send(text)
        print("[lady_stat] Message privé envoyé.", flush=True)
        return "ok"
    except discord.Forbidden as exc:
        print(f"[lady_stat] Message privé refusé par Discord (code {getattr(exc, 'code', '?')}).", flush=True)
        return "dm_blocked"
    except discord.HTTPException as exc:
        print(f"[lady_stat] Échec Discord (statut {getattr(exc, 'status', '?')}, code {getattr(exc, 'code', '?')}).", flush=True)
        return "discord_error"
    except Exception as exc:
        print(f"[lady_stat] Envoi impossible : {type(exc).__name__}", flush=True)
        return "discord_error"

async def handle_stats_request(msg):
    print("[lady_stat] Demande reçue.", flush=True)
    result = await send_stats(msg.author)
    if result == "ok":
        # Une confirmation discrète, même si les notifications MP sont coupées.
        try:
            await msg.add_reaction("✅")
        except discord.HTTPException:
            pass
        return

    if result == "dm_blocked":
        feedback = (
            "Je ne peux pas t'envoyer de message privé 💌. "
            "Vérifie que tes MP sont autorisés pour ce serveur et que tu ne m'as pas bloquée, "
            "puis retape **lady_stat**. Tes statistiques restent privées."
        )
    elif result == "data_error":
        feedback = "Je n'arrive pas à lire tes statistiques pour le moment. Préviens une admin, tes données ne sont pas réinitialisées."
    else:
        feedback = "Discord n'a pas permis l'envoi de tes statistiques. Réessaie dans un instant ou préviens une admin."

    try:
        # Ne jamais publier les valeurs des statistiques dans un salon public.
        await msg.channel.send(f"{msg.author.mention} {feedback}", delete_after=45)
    except discord.HTTPException as exc:
        print(f"[lady_stat] Confirmation impossible (code {getattr(exc, 'code', '?')}).", flush=True)

# ============================================================
# COMMANDES ADMIN
# ============================================================

def admin(ctx):
    return bool(ctx.guild and is_lady_admin(ctx.author))

@bot.command(name="pp_ajouter")
async def pp_ajouter(ctx, member: discord.Member, nombre: int = 1):
    if not admin(ctx):
        return
    if nombre < 1:
        await ctx.send("❌ Le nombre de PP doit être au moins 1.")
        return

    current = None
    for _ in range(nombre):
        current = await award_pp(member)

    await ctx.send(
        f"💗 {member.mention} : **+{nombre} PP** ajouté{'s' if nombre > 1 else ''} manuellement. "
        f"Total cette semaine : **{current} PP**."
    )

@bot.command(name="lien_ajouter")
async def lien_ajouter(ctx, member: discord.Member, nombre: int = 1):
    if not admin(ctx):
        return
    if nombre < 1:
        await ctx.send("❌ Le nombre de liens sans rendre doit être au moins 1.")
        return

    async with data_lock:
        m = md(member.id)
        m["bows"] += nombre
        bows = m["bows"]
        save()

    await ctx.send(
        f"🎀 {member.mention} : **+{nombre} lien{'s' if nombre > 1 else ''} sans rendre**. "
        f"Total : **{bows} 🎀**."
    )

@bot.command(name="troc")
async def troc(ctx, member: discord.Member, nombre: int):
    if not admin(ctx):
        await ctx.send("❌ Cette commande est réservée aux administratrices.")
        return
    if ctx.channel.id != SALON_TROC_ID:
        await ctx.send(f"🎀 Fais le troc dans <#{SALON_TROC_ID}> : `Lady_troc @membre 6`.")
        return
    if member.bot:
        await ctx.send("❌ Le troc est réservé aux membres du groupe.")
        return
    if nombre <= 0 or nombre % TROC_GIFTS_PER_BOW != 0:
        await ctx.send(f"❌ Le nombre de 🎁 doit être un multiple de **{TROC_GIFTS_PER_BOW}** (6, 12, 18, 24...).")
        return

    bows_to_add = nombre // TROC_GIFTS_PER_BOW

    async with data_lock:
        m = md(member.id)
        gifts_before_raw = m.get("gifts", 0)
        bows_before_raw = m.get("bows", 0)
        gifts = int(gifts_before_raw)
        bows_before = int(bows_before_raw)
        if gifts < nombre:
            insufficient = True
        else:
            insufficient = False
            m["gifts"] = gifts - nombre
            m["bows"] = bows_before + bows_to_add
            gifts_left = m["gifts"]
            bows = m["bows"]
            try:
                save()
            except Exception:
                # Ne pas conserver une transaction en mémoire si l'écriture échoue.
                m["gifts"] = gifts_before_raw
                m["bows"] = bows_before_raw
                raise

    if insufficient:
        await ctx.send(
            f"🎁 {member.mention} n'a pas assez de cadeaux : "
            f"**{gifts} 🎁 disponibles**, il en faut **{nombre}**."
        )
        return

    await ctx.send(
        f"🎀 {member.mention} : **{nombre} 🎁 → {bows_to_add} 🎀**. "
        f"Il reste **{gifts_left} 🎁** et **{bows} 🎀**."
    )

@troc.error
async def troc_error(ctx, error):
    if isinstance(error, commands.UserInputError):
        await ctx.send("🎀 Utilise `Lady_troc @membre 6` dans le salon troc. 6 cadeaux = 1 nœud.")
    else:
        print(f"[Lady_troc] {type(error).__name__}: {error}", flush=True)
        await ctx.send("⚠️ Le troc a rencontré une erreur. Vérifie les statistiques avant de recommencer.")

@bot.command(name="avertissement_enlever")
async def avertissement_enlever(ctx, member: discord.Member):
    if not admin(ctx):
        return

    async with data_lock:
        m = md(member.id)
        before = int(m.get("warnings", 0))
        m["warnings"] = max(0, before - 1)
        warnings = m["warnings"]
        save()

    await ctx.send(
        f"⚠️ {member.mention} : **-1 avertissement**. "
        f"Il/elle est maintenant à **{warnings}/3**."
    )

def parse_birthday_date(value):
    value = (value or "").strip()
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%d/%m", "%d-%m"):
        try:
            d = datetime.strptime(value, fmt)
            return d.day, d.month
        except ValueError:
            pass
    return None

@bot.command(name="anniversaire")
async def anniversaire(ctx, member: discord.Member, date_anniversaire: str):
    if not admin(ctx):
        return
    parsed = parse_birthday_date(date_anniversaire)
    if not parsed:
        await ctx.send("🎂 Format attendu : `lady_anniversaire @membre JJ/MM`.")
        return
    day, month = parsed
    async with data_lock:
        DATA.setdefault("birthdays", {})[str(member.id)] = {"day": day, "month": month}
        save()
    await ctx.send(f"🎂 Anniversaire de {member.mention} enregistré au **{day:02d}/{month:02d}**.")

@bot.command(name="anniversaire_enlever")
async def anniversaire_enlever(ctx, member: discord.Member):
    if not admin(ctx):
        return
    async with data_lock:
        existed = DATA.setdefault("birthdays", {}).pop(str(member.id), None)
        md(member.id)["birthday_until"] = None
        save()
    if existed:
        await ctx.send(f"🎂 Anniversaire de {member.mention} supprimé.")
    else:
        await ctx.send(f"🎂 Aucun anniversaire enregistré pour {member.mention}.")

@bot.command(name="anniversaires")
async def anniversaires(ctx):
    if not admin(ctx):
        return
    birthdays = DATA.setdefault("birthdays", {})
    if not birthdays:
        await ctx.send("🎂 Aucun anniversaire enregistré.")
        return
    rows = []
    for uid, info in birthdays.items():
        rows.append((int(info.get("month", 0)), int(info.get("day", 0)), uid))
    rows.sort()
    text = ["🎂 **Anniversaires enregistrés**"]
    for month, day, uid in rows:
        text.append(f"<@{uid}> — **{day:02d}/{month:02d}**")
    await ctx.send("\n".join(text))

@bot.command(name="absence")
async def absence(ctx, member: discord.Member, debut: str, fin: str):
    if not admin(ctx):
        await ctx.send("❌ Cette commande est réservée aux administratrices.")
        return
    if member.bot:
        await ctx.send("❌ Choisis un membre du groupe.")
        return
    try:
        start, end = parse_absence_period(debut, fin, now().date())
    except (ValueError, TypeError):
        await ctx.send(
            "❌ Dates invalides : la date de fin doit être égale ou postérieure à la date de début. "
            "Utilise `Lady_absence @membre JJ/MM/AAAA JJ/MM/AAAA`."
        )
        return

    async with data_lock:
        records = DATA.setdefault("absences", {})
        uid = str(member.id)
        previous = records.get(uid)
        records[uid] = {
            "debut": start.isoformat(),
            "fin": end.isoformat(),
        }
        try:
            save()
        except Exception:
            if previous is None:
                records.pop(uid, None)
            else:
                records[uid] = previous
            raise

    await ctx.send(
        f"💌 Absence enregistrée pour {member.mention} "
        f"du **{start:%d/%m/%Y}** au **{end:%d/%m/%Y}** inclus. "
        "Lady ne sanctionnera pas les semaines couvertes par cette absence."
    )

@absence.error
async def absence_error(ctx, error):
    if isinstance(error, commands.UserInputError):
        await ctx.send("💌 Utilise `Lady_absence @membre JJ/MM/AAAA JJ/MM/AAAA`.")
    else:
        print(f"[Lady_absence] {type(error).__name__}: {error}", flush=True)
        await ctx.send("⚠️ Erreur d'enregistrement. Vérifie la liste avec `Lady_absences`.")

@bot.command(name="absences")
async def absences(ctx):
    if not admin(ctx):
        await ctx.send("❌ Cette commande est réservée aux administratrices.")
        return
    abs_data = DATA.setdefault("absences", {})
    if not abs_data:
        await ctx.send("💌 Aucune absence enregistrée.")
        return

    reference = now().date()
    lines = []
    for uid, info in abs_data.items():
        try:
            start, end = parse_absence_period(info.get("debut"), info.get("fin"), reference)
            state = "terminée" if end < reference else ("à venir" if start > reference else "en cours")
            lines.append(f"<@{uid}> : **{start:%d/%m/%Y} → {end:%d/%m/%Y}** — {state}")
        except (ValueError, TypeError, AttributeError):
            lines.append(f"<@{uid}> : dates à corriger ({info.get('debut', '?')} → {info.get('fin', '?')})")
    header = "💌 **Absences enregistrées**"
    block = header + "\n"
    for line in lines:
        if len(block) + len(line) > 1800:
            await ctx.send(block)
            block = header + "\n"
        block += line + "\n"
    await ctx.send(block)

@bot.command(name="absence_enlever")
async def absence_enlever(ctx, member: discord.Member):
    if not admin(ctx):
        await ctx.send("❌ Cette commande est réservée aux administratrices.")
        return
    async with data_lock:
        records = DATA.setdefault("absences", {})
        uid = str(member.id)
        existed = records.pop(uid, None)
        if existed is not None:
            try:
                save()
            except Exception:
                records[uid] = existed
                raise
    if existed:
        await ctx.send(f"✅ L'absence de {member.mention} a été retirée. Les règles habituelles s'appliquent de nouveau.")
    else:
        await ctx.send(f"💌 Aucune absence enregistrée pour {member.mention}.")

@bot.command(name="fiche_modifier")
async def fiche_modifier(ctx, member: discord.Member, prenom: str, pseudo_vinted: str, anniversaire: str):
    if not admin(ctx):
        return
    parsed = parse_registration_birthday(anniversaire)
    if not parsed:
        await ctx.send("❌ Date invalide. Exemple : `lady_fiche_modifier @membre Prénom PseudoVinted 17/12`")
        return
    day, month = parsed
    uid = str(member.id)
    async with data_lock:
        old = DATA.setdefault("registrations", {}).get(uid, {})
        DATA["registrations"][uid] = {
            "first_name": prenom.strip(),
            "vinted_name": pseudo_vinted.strip(),
            "birthday": f"{day:02d}/{month:02d}",
            "registered_at": old.get("registered_at", now().isoformat()),
            "updated_at": now().isoformat(),
        }
        DATA.setdefault("birthdays", {})[uid] = {"day": day, "month": month}
        save()
    await ctx.send(
        f"✅ Fiche de {member.mention} mise à jour : **{prenom}** — "
        f"Vinted **{pseudo_vinted}** — 🎂 **{day:02d}/{month:02d}**."
    )

# ============================================================
# EVENEMENTS
# ============================================================

@bot.event
async def on_message(msg):
    if msg.author.bot:
        return

    if (msg.content or "").strip().casefold() == "lady_stat":
        await handle_stats_request(msg)
        return

    if (msg.content or "")[:5].casefold() == "lady_":
        await bot.process_commands(msg)
        return

    if msg.channel.id == SALON_ANNIVERSAIRES_ID:
        content = (msg.content or "").strip()
        match = re.search(r"(?<!\d)([0-3]?\d)[/-]([01]?\d)(?:[/-]\d{2,4})?(?!\d)", content)
        if match:
            try:
                day = int(match.group(1))
                month = int(match.group(2))
                datetime(2024, month, day)
            except ValueError:
                await temp_message(msg.channel, f"🎂 {msg.author.mention} cette date n'est pas valide.")
                return

            async with data_lock:
                DATA.setdefault("birthdays", {})[str(msg.author.id)] = {
                    "day": day,
                    "month": month,
                }
                save()

            await msg.channel.send(
                f"🎂 {msg.author.mention}, ton anniversaire du **{day:02d}/{month:02d}** est bien enregistré !"
            )
            return

    if msg.channel.id == SALON_VENTES_ID and msg.attachments:
        await sale(msg)

    if (
        msg.channel.id == SALON_GROUPE_SESSION_ID
        and VINTED.search(msg.content or "")
    ):
        await group_session_post(msg)
        try:
            await msg.edit(suppress=True)
        except (discord.Forbidden, discord.HTTPException):
            pass
        return

    if (
        msg.channel.id == SALON_SESSIONS_ID
        and session
        and VINTED.search(msg.content or "")
    ):
        accepted = False
        async with session_lock:
            if session and now() < session["end"]:
                await participation(msg)
                accepted = msg.id in session["links"]
                if accepted:
                    await refresh_session_announcement(session, msg.channel)
        if accepted:
            await add_return_reactions(msg)
        try:
            await msg.edit(suppress=True)
        except (discord.Forbidden, discord.HTTPException):
            pass

    await bot.process_commands(msg)

async def recover_stop_after_restart():
    global session
    async with session_lock:
        if session is not None:
            return
        info = DATA.get("active_session")
        if not isinstance(info, dict):
            return
        name = info.get("name")
        end = parse_dt(info.get("end"))
        if not name or not end:
            return
        channel = bot.get_channel(SALON_SESSIONS_ID)
        if channel is None:
            try:
                channel = await bot.fetch_channel(SALON_SESSIONS_ID)
            except Exception:
                return
        if end > now() and ("multiplier_participants" in info or "valentine_participants" in info):
            multiplier = "multiplier_participants" in info
            key = "multiplier_participants" if multiplier else "valentine_participants"
            uids = {int(uid) for uid in info[key]}
            session = {
                "name": name,
                "start": parse_dt(info.get("start")) or end - timedelta(minutes=10),
                "end": end,
                "kind": "normal",
                "free": True,
                "normal": set(uids),
                "participants": set(uids),
                "links": {
                    int(mid): int(uid) for mid, uid in
                    {**info.get("valentine_links", {}), **info.get("bow_links", {})}.items()
                },
                "no_return_links": {int(mid) for mid in info.get("bow_links", {})},
                "bow_claimed": bool(info.get("bow_claimed")),
                "is_multiplier": multiplier,
                "announcement_id": info.get("announcement_id"),
                "announcement_text": info.get("announcement_text"),
            }
            await refresh_session_announcement(session, channel)
            print(f"{name} reprise après redémarrage.", flush=True)
            return
        # Ne pas afficher un STOP anticipé pour une session de l'ancienne version.
        if end > now():
            return
        name = session_image_name(name, end)
        stop_img = SESSION_IMAGES.get(name, (None, None))[1]
        await send_image(channel, stop_img, fallback="stop.png")
        await settle_active_session(channel)

async def catch_up_missed_weekly_close():
    n = now()
    if n.weekday() != 0:
        return

    missed_sunday = n.date() - timedelta(days=1)
    key = missed_sunday.isoformat()

    async with data_lock:
        already_done = key in DATA.setdefault("weekly_closures", [])

    if already_done:
        return

    print(f"Rattrapage automatique de la clôture du {key}...", flush=True)
    for guild in bot.guilds:
        await weekly_close(guild, missed_sunday)

@bot.event
async def on_ready():
    print(f"Lady connectée : {bot.user} ({bot.user.id})", flush=True)
    print(f"Fichier de données : {DATA_FILE}", flush=True)
    audit_session_images()

    if not getattr(bot, "_lady_registration_view_added", False):
        bot.add_view(RegistrationView())
        bot._lady_registration_view_added = True

    for guild in bot.guilds:
        for member in guild.members:
            if not member.bot and (
                registered_first_week(member) or int(md(member.id).get("pp_week", 0)) >= WEEKLY_PP_REQUIRED
            ):
                await update_week_role(member)

    for guild in bot.guilds:
        await configure_group_access(guild)

    await recover_stop_after_restart()
    await catch_up_missed_weekly_close()

    if not scheduler.is_running():
        scheduler.start()
    if not weekly_scheduler.is_running():
        weekly_scheduler.start()
    if not sunday_reminder_scheduler.is_running():
        sunday_reminder_scheduler.start()
    if not monthly_sales_scheduler.is_running():
        monthly_sales_scheduler.start()
    if not quiz_scheduler.is_running():
        quiz_scheduler.start()
    if not sponsor_reminder_scheduler.is_running():
        sponsor_reminder_scheduler.start()
    if not birthday_scheduler.is_running():
        birthday_scheduler.start()
    if not monday_red_kick_scheduler.is_running():
        monday_red_kick_scheduler.start()
    if not group_session_warning_scheduler.is_running():
        group_session_warning_scheduler.start()

    for guild in bot.guilds:
        try:
            await refresh_invites(guild)
        except Exception as exc:
            print("Initialisation invitations impossible:", exc)

# ============================================================
# LANCEMENT
# ============================================================

bot.run(TOKEN)
