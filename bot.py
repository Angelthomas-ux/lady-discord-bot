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
# LADY — VERSION INTÉGRALE OFFICIELLE
# ============================================================

TIMEZONE = ZoneInfo("Europe/Paris")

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

bot = commands.Bot(command_prefix="lady_", intents=intents, help_command=None)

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
# DONNÉES
# ============================================================

def fresh_data():
    return {
        "members": {},
        "sales_messages": [],
        "absences": {},
        "session_claims": [],
        "weekly_closures": [],
        "sponsor_joins": [],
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
        "daily_wheel_runs": [],
        "birthdays": {},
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
        raw.setdefault("quiz_claims", [])
        raw.setdefault("sales_daily", {})
        raw.setdefault("sales_monthly", {})
        raw.setdefault("monthly_sales_announced", [])
        raw.setdefault("group_session_chain", [])
        raw.setdefault("group_session_access", {})
        raw.setdefault("registrations", {})
        raw.setdefault("daily_wheel_runs", [])
        raw.setdefault("birthdays", {})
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
DATA.setdefault("daily_wheel_runs", [])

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

# ============================================================
# GESTION INTELLIGENTE DES IMAGES
# ============================================================

def find_image_file(base_name):
    if not base_name:
        return None
    p = BASE_DIR / base_name
    if p.exists():
        return p
    for ext in [".png", ".jpg", ".jpeg", ".PNG", ".JPG", ".JPEG"]:
        candidate = BASE_DIR / f"{base_name}{ext}"
        if candidate.exists():
            return candidate
    return None

async def send_image(channel, filename):
    file_path = find_image_file(filename)
    if file_path and file_path.exists():
        try:
            await channel.send(file=discord.File(file_path))
            return True
        except Exception as exc:
            print(f"Erreur envoi image {filename}: {exc}")
    else:
        print(f"Image introuvable : {filename}")
    return False

# ============================================================
# SESSIONS & NOMS DE TES IMAGES
# ============================================================

FIXED = [
    ("🌙 Nocturne", time(0, 30), time(8, 0), "normal"),
    ("☕ Petit déjeuner", time(9, 0), time(9, 30), "normal"),
    ("🍹 Apéro", time(11, 30), time(12, 0), "normal"),
    ("🍽️ Repas", time(12, 0), time(12, 30), "normal"),
    ("🚀 Méga Boost", time(14, 0), time(14, 30), "mega"),
    ("🍹 Apéro", time(18, 30), time(19, 0), "normal"),
    ("🍽️ Repas", time(19, 0), time(19, 30), "normal"),
    ("🚀 Méga Boost", time(21, 0), time(21, 30), "mega"),
]

FREE_SESSIONS = [
    "🛍️ Offre sur article",
    "👗 Dressing",
    "👗 Article",
    "🛍️ Lot et offre",
    "☀️ Printemps/Été",
    "🍂 Automne/Hiver",
    "👗 Femme",
    "👔 Homme",
    "🧸 Enfants",
    "⚠️ Retrait d'un avertissement",
    "💔 Retrait de favoris",
    "✖️ Multiplicateur Mystère",
    "🏷️ Petits Prix",
    "👑 Coup de Cœur",
    "⚡ Speed Session",
]

SESSION_IMAGES = {
    "🌙 Nocturne": ("Nocture", "stop nocturne"),
    "☕ Petit déjeuner": ("Session Petit Déjeuner aux Dou...", "Fin de la session Petit Déjeuner"),
    "🍹 Apéro": ("Session Apéro _ Lady's Boost", "stop"),
    "🍽️ Repas": ("repas", "stop"),
    "🚀 Méga Boost": ("méga boost", "stop méga boost"),
    "🛍️ Offre sur article": ("1 lien offre", "stop offre"),
    "👗 Dressing": ("session dressing", "stop dressing"),
    "👗 Article": ("stop article", "stop article"),
    "🛍️ Lot et offre": ("lot offre", "stop lot offre"),
    "☀️ Printemps/Été": ("été", "stop ete"),
    "🍂 Automne/Hiver": ("hiver", "stop hiver"),
    "👗 Femme": ("femme", "stop femme"),
    "👔 Homme": ("homme", "stop homme"),
    "🧸 Enfants": ("session enfants", "Fin de session enfants сия"),
    "⚠️ Retrait d'un avertissement": ("retrait avertissement", "stop avertissement"),
    "💔 Retrait de favoris": ("retrait fav", "stop retrait fav"),
    "✖️ Multiplicateur Mystère": ("multiplicateur mystère", "stop multiplicateur"),
    "🏷️ Petits Prix": ("petit prix", "stop petit prix"),
    "👑 Coup de Cœur": ("stop coeur", "stop coeur"),
    "⚡ Speed Session": ("session speed", "stop speed"),
}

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

async def claim_session(name, start):
    key = claim_key(name, start)
    async with data_lock:
        claims = DATA.setdefault("session_claims", [])
        if key in claims:
            return False
        claims.append(key)
        DATA["session_claims"] = claims[-100:]
        save()
    return True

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
    multi_count = random.randint(2, 6) if name == "✖️ Multiplicateur Mystère" else None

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
        "multi_count": multi_count,
        "links": {},
        "no_return_links": set(),
        "mega_10_unlocked": False,
        "mega_10_rewarded": set(),
    }

    async with data_lock:
        DATA["active_session"] = {
            "name": name,
            "end": end.isoformat(),
            "kind": kind,
        }
        save()

    start_img = SESSION_IMAGES.get(name, (None, None))[0]
    if start_img:
        await send_image(channel, start_img)

    if name == "👗 Dressing":
        text = (
            f"👗 **SESSION DRESSING**\n"
            f"Lady a choisi de liker **{dressing_count} articles** sur les dressings des participantes.\n"
            f"⏰ Fin à *{end.strftime('%H:%M')}*."
        )
    elif name == "🛍️ Lot et offre":
        text = (
            f"🛍️ **SESSION LOT ET OFFRE**\n"
            f"Lady a choisi un lot de **{lot_count} articles**.\n"
            f"Créez un lot de {lot_count} articles chez les autres participantes et faites une offre.\n"
            f"⏰ Fin à *{end.strftime('%H:%M')}*."
        )
    elif name == "💔 Retrait de favoris":
        text = (
            f"💔 **SESSION RETRAIT DE FAVORIS**\n"
            f"Posez le lien de votre dressing et retirez les favoris des autres dressings.\n"
            f"💗 Cette session compte bien **+1 PP**.\n"
            f"⏰ Fin à *{end.strftime('%H:%M')}*."
        )
    elif name == "✖️ Multiplicateur Mystère":
        text = (
            "@everyone\n"
            "✖️ **SESSION MULTIPLICATEUR MYSTÈRE** 🎲\n"
            f"Lady a tiré au sort : chaque participation validée rapporte **+{multi_count} PP** !\n"
            "🚫 **Aucun bonus n'est autorisé** pendant cette session : 🎁 🎀 👑 🎂\n"
            f"⏰ Fin à *{end.strftime('%H:%M')}*."
        )
    elif name == "🏷️ Petits Prix":
        text = (
            f"🏷️ **SESSION PETITS PRIX**\n"
            "Partagez vos pépites à petits prix pour déclencher des ventes coup de cœur !\n"
            f"⏰ Fin à *{end.strftime('%H:%M')}*."
        )
    elif name == "👑 Coup de Cœur":
        text = (
            f"👑 **SESSION COUP DE CŒUR**\n"
            "Postez votre article préféré ou la pièce maîtresse de votre dressing !\n"
            f"⏰ Fin à *{end.strftime('%H:%M')}*."
        )
    elif name == "⚡ Speed Session":
        text = (
            f"⚡ **SPEED SESSION EXPRESS (5 min)**\n"
            "Attention session ultra rapide ! Vous avez 5 minutes chrono pour poster.\n"
            f"⏰ Fin à *{end.strftime('%H:%M')}*."
        )
    elif name == "🧸 Enfants":
        text = (
            f"🧸 **SESSION ENFANTS**\n"
            "Mettez en avant vos articles bébés, enfants et jouets !\n"
            f"⏰ Fin à *{end.strftime('%H:%M')}*."
        )
    else:
        text = f"✨ **{name}**\n⏰ Fin à *{end.strftime('%H:%M')}*."

    await channel.send(text)

    if kind == "mega":
        discussion = bot.get_channel(SALON_DISCUSSION_ID)
        if discussion:
            try:
                await discussion.send("@everyone 🚀 *Le Méga Boost vient de commencer !*")
            except Exception:
                pass

    print(f"Session lancée: {name} jusqu'à {end:%H:%M}")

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
                    await member.timeout(timedelta(days=7), reason="3 avertissements")
                except Exception:
                    pass
    finally:
        pending_return_checks.discard(key)

async def end_session():
    global session
    if not session:
        return

    channel = bot.get_channel(SALON_SESSIONS_ID)
    if channel is None:
        try:
            channel = await bot.fetch_channel(SALON_SESSIONS_ID)
        except Exception:
            channel = None

    stop_img = SESSION_IMAGES.get(session["name"], (None, None))[1]
    if channel and stop_img:
        await send_image(channel, stop_img)

    if channel:
        await channel.send(f"🛑 **STOP — Fin de la session {session['name']}**")

    # Tirage de fin pour le Méga Boost : Couronne exclusive !
    if session["kind"] == "mega" and channel and channel.guild:
        participants = list(session.get("participants", set()))
        if len(participants) >= 3:
            winners = random.sample(participants, 3)
            w_gift, w_bow, w_crown = winners[0], winners[1], winners[2]

            async with data_lock:
                md(w_gift)["gifts"] = int(md(w_gift).get("gifts", 0)) + 1
                md(w_bow)["bows"] = int(md(w_bow).get("bows", 0)) + 1
                md(w_crown)["crown_until"] = (now() + timedelta(hours=24)).isoformat()
                save()

            m_gift = channel.guild.get_member(w_gift)
            m_bow = channel.guild.get_member(w_bow)
            m_crown = channel.guild.get_member(w_crown)

            txt = (
                "🎉 **Tirage au sort du Méga Boost !**\n"
                f"🎁 **1 Cadeau** pour {m_gift.mention if m_gift else w_gift}\n"
                f"🎀 **1 Nœud (lien sans rendre)** pour {m_bow.mention if m_bow else w_bow}\n"
                f"👑 **La Couronne (24h)** pour {m_crown.mention if m_crown else w_crown} !"
            )
            await channel.send(txt)

    old_session = session
    session = None

    async with data_lock:
        DATA["active_session"] = None
        save()

    if channel:
        bot.loop.create_task(return_check_after_10_minutes(old_session, channel))

# ============================================================
# ATTRIBUTION DES POINTS & RÔLES (VALIDATION À 4 PP)
# ============================================================

async def award_pp(member, count=1):
    guild = member.guild
    async with data_lock:
        m = md(member.id)
        old_pp = int(m.get("pp_week", 0))
        new_pp = old_pp + count
        m["pp_week"] = new_pp
        m["pp_record"] = max(int(m.get("pp_record", 0)), new_pp)

        # Cadeaux tous les paliers de 6 PP
        if (new_pp // 6) > (old_pp // 6):
            m["gifts"] = int(m.get("gifts", 0)) + 1
            gift_awarded = True
        else:
            gift_awarded = False

        save()

    # Validation de la semaine dès 4 PP
    r_rose = discord.utils.get(guild.roles, name=ROLE_ROSE)
    r_vert = discord.utils.get(guild.roles, name=ROLE_VERT)

    if new_pp >= 4 and r_vert and r_rose:
        try:
            if r_rose in member.roles:
                await member.remove_roles(r_rose, reason="Semaine validée à 4 PP")
            if r_vert not in member.roles:
                await member.add_roles(r_vert, reason="Semaine validée à 4 PP")
        except Exception:
            pass

    if gift_awarded:
        try:
            await member.send("🎁 **Félicitations !** Tu as franchi un palier de 6 PP et remporté un **Cadeau 🎁** !")
        except Exception:
            pass

    return new_pp

async def temp_message(channel, text, delay=15):
    try:
        msg = await channel.send(text)
        await asyncio.sleep(delay)
        await msg.delete()
    except Exception:
        pass

def has_bonus_marker(content, marker):
    return marker in (content or "")

# ============================================================
# PARTICIPATION AUX SESSIONS
# ============================================================

async def handle_session_message(msg):
    global session
    if not session:
        return

    url = extract_vinted_url(msg.content)
    if not url:
        return

    uid = msg.author.id
    content = msg.content

    # Session Multiplicateur Mystère : aucun bonus autorisé, gain de 2 à 6 PP
    if session["name"] == "✖️ Multiplicateur Mystère":
        if any(has_bonus_marker(content, marker) for marker in ("🎁", "🎀", "👑", "🎂")):
            try:
                await msg.author.send(
                    "🚫 **Session Multiplicateur Mystère** : les bonus 🎁 🎀 👑 🎂 sont interdits pendant cette session. "
                    "Envoie uniquement ton lien normal pour remporter les PP mystères."
                )
            except Exception:
                pass
            await temp_message(
                msg.channel,
                f"🚫 {msg.author.mention} les bonus sont interdits pendant la Session Multiplicateur Mystère."
            )
            return

        session["links"][msg.id] = uid
        if uid not in session["normal"]:
            session["normal"].add(uid)
            session["participants"].add(uid)

            pts = session.get("multi_count", 2)
            current = 0
            for _ in range(pts):
                current = await award_pp(msg.author)

            await temp_message(
                msg.channel,
                f"✖️ {msg.author.mention} **+{pts} PP** — tu es maintenant à *{current}/4 PP* cette semaine."
            )
        return

    # Méga Boost : aucun bonus
    if session["kind"] == "mega":
        if any(has_bonus_marker(content, marker) for marker in ("🎁", "🎀", "👑", "🎂")):
            await temp_message(msg.channel, f"🚫 {msg.author.mention} aucun bonus n'est autorisé en Méga Boost.")
            return

        session["links"][msg.id] = uid
        if uid not in session["normal"]:
            session["normal"].add(uid)
            session["participants"].add(uid)
            current = await award_pp(msg.author)
            await temp_message(msg.channel, f"🚀 {msg.author.mention} **+1 PP** — tu es à *{current}/4 PP*.")

            if len(session["participants"]) >= 10 and not session["mega_10_unlocked"]:
                session["mega_10_unlocked"] = True
                await msg.channel.send("🎉 **Palier des 10 participantes atteint !** Tout le monde gagne **+1 Nœud 🎀** !")
                for p_uid in session["participants"]:
                    async with data_lock:
                        md(p_uid)["bows"] = int(md(p_uid).get("bows", 0)) + 1
                        save()
        return

    # Sessions classiques
    m = md(uid)
    is_gift = has_bonus_marker(content, "🎁")
    is_bow = has_bonus_marker(content, "🎀")
    is_crown = has_bonus_marker(content, "👑")
    is_bday = has_bonus_marker(content, "🎂")

    if is_bow:
        if int(m.get("bows", 0)) <= 0:
            await temp_message(msg.channel, f"🚫 {msg.author.mention} tu n'as pas de nœud 🎀 disponible.")
            return
        async with data_lock:
            m["bows"] = int(m.get("bows", 0)) - 1
            save()
        session["links"][msg.id] = uid
        session["no_return_links"].add(msg.id)
        session["participants"].add(uid)
        await temp_message(msg.channel, f"🎀 {msg.author.mention} Lien sans rendre validé !")
        return

    if is_gift:
        if int(m.get("gifts", 0)) <= 0:
            await temp_message(msg.channel, f"🚫 {msg.author.mention} tu n'as pas de cadeau 🎁 disponible.")
            return
        async with data_lock:
            m["gifts"] = int(m.get("gifts", 0)) - 1
            save()
        session["links"][msg.id] = uid
        session["participants"].add(uid)
        await temp_message(msg.channel, f"🎁 {msg.author.mention} Lien cadeau validé !")
        return

    if is_crown:
        if not active_until(m.get("crown_until")):
            await temp_message(msg.channel, f"🚫 {msg.author.mention} ta couronne 👑 n'est pas active.")
            return
        session["links"][msg.id] = uid
        session["participants"].add(uid)
        await temp_message(msg.channel, f"👑 {msg.author.mention} Lien couronne validé !")
        return

    if is_bday:
        if not active_until(m.get("birthday_until")):
            await temp_message(msg.channel, f"🚫 {msg.author.mention} ton bonus anniversaire 🎂 n'est pas actif.")
            return
        session["links"][msg.id] = uid
        session["participants"].add(uid)
        await temp_message(msg.channel, f"🎂 {msg.author.mention} Lien anniversaire validé !")
        return

    # Lien normal
    session["links"][msg.id] = uid
    if uid not in session["normal"]:
        session["normal"].add(uid)
        session["participants"].add(uid)
        current = await award_pp(msg.author)

        if session["name"] == "⚠️ Retrait d'un avertissement":
            async with data_lock:
                if int(m.get("warnings", 0)) > 0:
                    m["warnings"] -= 1
                    save()
            await temp_message(msg.channel, f"⚠️ {msg.author.mention} **+1 PP** et **-1 avertissement** !")
        else:
            await temp_message(msg.channel, f"🌸 {msg.author.mention} **+1 PP** — tu es à *{current}/4 PP*.")

# ============================================================
# GESTION AUTOMATIQUE DES SESSIONS (BOUCLE)
# ============================================================

@tasks.loop(seconds=30)
async def session_scheduler():
    global session, last_free_session
    n = now()

    # Fermeture de session arrivée à terme
    if session and n >= session["end"]:
        await end_session()
        return

    if session:
        return

    # Session fixe
    fixed = current_fixed(n)
    if fixed:
        name, start, end, kind = fixed
        if await claim_session(name, start):
            await begin_session(name, start, end, kind, is_free=False)
            return

    # Sessions libres entre 8h et 23h30
    if time(8, 0) <= n.time() < time(23, 30):
        next_fixed = next_fixed_start(n)
        available = (next_fixed - n).total_seconds() / 60

        # Si on a au moins 25 min avant la prochaine fixe
        if available >= 25:
            candidates = [s for s in FREE_SESSIONS if s != last_free_session]
            chosen = random.choice(candidates) if candidates else random.choice(FREE_SESSIONS)
            last_free_session = chosen

            duration = 5 if chosen == "⚡ Speed Session" else 20
            start = n
            end = n + timedelta(minutes=duration)

            if await claim_session(chosen, start):
                await begin_session(chosen, start, end, "normal", is_free=True)

# ============================================================
# QUIZ AMÉLIORÉ (15 QUESTIONS + PODIUM DE FIN)
# ============================================================

QUIZ_QUESTIONS = [
    # Mode & Vinted
    {"q": "Quelle marque espagnole de prêt-à-porter fait partie du groupe Inditex avec Bershka et Stradivarius ?", "a": "zara"},
    {"q": "Comment appelle-t-on le vêtement féminin composé d'une seule pièce reliant le haut et le pantalon ?", "a": "combinaison"},
    {"q": "Quelle est la matière naturelle obtenue à partir de la toison des moutons ?", "a": "laine"},
    {"q": "De quelle couleur est traditionnellement la robe de mariée en Occident ?", "a": "blanc"},
    {"q": "Quelle marque de luxe est célèbre pour son motif à carreaux beige, noir et rouge ?", "a": "burberry"},
    {"q": "Quel vêtement en denim a été popularisé par Levi Strauss ?", "a": "jean"},
    {"q": "Quel accessoire porte-t-on souvent autour du cou en hiver pour se tenir chaud ?", "a": "echarpe"},
    {"q": "Quelle enseigne suédoise de prêt-à-porter est connue pour son logo rouge aux deux lettres ?", "a": "h&m"},
    {"q": "Comment appelle-t-on de petites chaussures sans talon, très souples, inspirées de la danse ?", "a": "ballerines"},
    {"q": "Quel sac à main légendaire de la maison Hermès porte le nom d'une célèbre princesse de Monaco ?", "a": "kelly"},
    {"q": "Quelle matière douce et soyeuse est produite par des chenilles ?", "a": "soie"},
    {"q": "Quel est le mot français pour désigner des 'sneakers' ?", "a": "baskets"},
    {"q": "Quelle marque française de luxe a pour logo deux 'C' entrelacés ?", "a": "chanel"},
    {"q": "Quel accessoire de plage utilise-t-on pour protéger ses yeux du soleil ?", "a": "lunettes"},
    {"q": "De quel pays est originaire le traditionnel kimono ?", "a": "japon"},

    # Culture, Célébrités & Fun
    {"q": "Quelle chanteuse canadienne interprète 'My Heart Will Go On' dans Titanic ?", "a": "celine dion"},
    {"q": "Dans quelle ville française se trouve la célèbre Promenade des Anglais ?", "a": "nice"},
    {"q": "Quel animal a une trompe et de grandes oreilles ?", "a": "elephant"},
    {"q": "Quelle fleur rouge symbolise traditionnellement l'amour passionné ?", "a": "rose"},
    {"q": "Dans quel conte pour enfants l'héroïne perd-elle sa pantoufle de verre à minuit ?", "a": "cendrillon"},
    {"q": "Quel réseau social utilise un petit fantôme blanc sur fond jaune comme logo ?", "a": "snapchat"},
    {"q": "Combien de jours y a-t-il dans une année non bissextile ?", "a": "365"},
    {"q": "Quelle boisson chaude prépare-t-on en faisant infuser des feuilles séchées ?", "a": "the"},
    {"q": "Quel acteur incarne le pirate Jack Sparrow dans 'Pirates des Caraïbes' ?", "a": "johnny depp"},
    {"q": "De quelle couleur devient un flamant rose grâce à son alimentation riche en crevettes ?", "a": "rose"},
    {"q": "Quel gâteau au chocolat a le cœur coulant et fondant ?", "a": "fondant"},
    {"q": "Quelle est la capitale de l'Italie ?", "a": "rome"},
    {"q": "Quel petit gâteau rond et coloré à base de poudre d'amande est typique de Paris ?", "a": "macaron"},
    {"q": "Combien y a-t-il de saisons dans une année ?", "a": "4"},
    {"q": "Quel personnage Disney a un long nez qui s'allonge lorsqu'il ment ?", "a": "pinocchio"},
]

quiz_active = False

def normalize_text(text):
    text = unicodedata.normalize('NFKD', text or '').encode('ASCII', 'ignore').decode('utf-8')
    return re.sub(r'[^a-zA-Z0-9]', '', text).lower()

@tasks.loop(minutes=1)
async def quiz_scheduler():
    global quiz_active
    n = now()

    # 6 horaires par jour pour le quiz
    quiz_times = [time(10, 30), time(13, 0), time(15, 30), time(17, 30), time(20, 0), time(22, 30)]
    if n.time().replace(second=0, microsecond=0) not in quiz_times:
        return

    if quiz_active or session:
        return

    channel = bot.get_channel(SALON_JEU_ID)
    if not channel:
        return

    quiz_active = True
    try:
        await channel.send(
            "🧠 **LE QUIZ LADY COMMENCE !**\n"
            "15 questions rapides ! Répondez le plus vite possible dans ce salon.\n"
            "🏆 **À gagner à la fin pour le TOP 3 :**\n"
            "🥇 1ère : 🎀 **1 Nœud (lien sans rendre)**\n"
            "🥈 2ème : 🌸 **+1 PP supplémentaire**\n"
            "🥉 3ème : 🎁 **1 Cadeau**"
        )
        await asyncio.sleep(5)

        scores = {}
        questions = random.sample(QUIZ_QUESTIONS, min(15, len(QUIZ_QUESTIONS)))

        for i, item in enumerate(questions, start=1):
            await channel.send(f"❓ **Question {i}/15 :** {item['q']}")
            expected = normalize_text(item["a"])

            def check(m):
                return m.channel.id == channel.id and not m.author.bot and expected in normalize_text(m.content)

            try:
                winner_msg = await bot.wait_for("message", check=check, timeout=20.0)
                scores[winner_msg.author.id] = scores.get(winner_msg.author.id, 0) + 1
                await channel.send(f"✨ Bravo {winner_msg.author.mention} ! Bonne réponse : **{item['a'].capitalize()}**")
            except asyncio.TimeoutError:
                await channel.send(f"⏰ Temps écoulé ! La réponse était : **{item['a'].capitalize()}**")

            await asyncio.sleep(3)

        if not scores:
            await channel.send("🏁 **Fin du Quiz !** Aucune gagnante sur cette partie. À la prochaine ! 💕")
            return

        ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)
        txt = "🏆 **FIN DU QUIZ — PODIUM DES GAGNANTES !** 🏆\n\n"

        # 1ère place : 1 nœud
        p1 = channel.guild.get_member(ranked[0][0])
        async with data_lock:
            md(ranked[0][0])["bows"] = int(md(ranked[0][0]).get("bows", 0)) + 1
            save()
        txt += f"🥇 **1ère place :** {p1.mention if p1 else ranked[0][0]} avec {ranked[0][1]} pts — remporte **1 Nœud 🎀** !\n"

        # 2ème place : +1 PP
        if len(ranked) >= 2:
            p2 = channel.guild.get_member(ranked[1][0])
            if p2:
                await award_pp(p2, count=1)
            txt += f"🥈 **2ème place :** {p2.mention if p2 else ranked[1][0]} avec {ranked[1][1]} pts — remporte **+1 PP 🌸** !\n"

        # 3ème place : 1 cadeau
        if len(ranked) >= 3:
            p3 = channel.guild.get_member(ranked[2][0])
            async with data_lock:
                md(ranked[2][0])["gifts"] = int(md(ranked[2][0]).get("gifts", 0)) + 1
                save()
            txt += f"🥉 **3ème place :** {p3.mention if p3 else ranked[2][0]} avec {ranked[2][1]} pts — remporte **1 Cadeau 🎁** !\n"

        await channel.send(txt)

    finally:
        quiz_active = False

# ============================================================
# ROUE DE LA CHANCE (TOUS LES SOIRS À 20H30)
# ============================================================

@tasks.loop(minutes=1)
async def wheel_scheduler():
    n = now()
    if n.time().hour != 20 or n.time().minute != 30:
        return

    today_str = n.date().isoformat()
    if today_str in DATA.get("daily_wheel_runs", []):
        return

    channel = bot.get_channel(SALON_DISCUSSION_ID)
    if not channel:
        return

    guild = channel.guild
    members = [m for m in guild.members if not m.bot]
    if not members:
        return

    winner = random.choice(members)
    prizes = [
        ("🎁 1 Cadeau", "gifts", 1),
        ("🎀 1 Nœud", "bows", 1),
        ("🌸 +1 PP direct", "pp", 1),
    ]
    prize_label, prize_key, prize_amount = random.choice(prizes)

    if prize_key == "pp":
        await award_pp(winner, count=1)
    else:
        async with data_lock:
            m = md(winner.id)
            m[prize_key] = int(m.get(prize_key, 0)) + prize_amount
            save()

    DATA.setdefault("daily_wheel_runs", []).append(today_str)
    DATA["daily_wheel_runs"] = DATA["daily_wheel_runs"][-60:]
    save()

    await channel.send(
        "@everyone\n"
        "🎡 **LA ROUE DE LA CHANCE DE LADY A TOURNÉ !** 🎡\n\n"
        f"La flèche s'est arrêtée sur... {winner.mention} ! 🎉\n"
        f"Tu remportes : **{prize_label}** ! Bravo à toi ! 💕"
    )

# ============================================================
# VOTE ADMIN POUR LA PROCHAINE SESSION
# ============================================================

class SessionVoteView(discord.ui.View):
    def __init__(self, choices):
        super().__init__(timeout=120)
        self.choices = choices
        self.votes = {c: set() for c in choices}

        for c in choices:
            btn = discord.ui.Button(label=c, style=discord.ButtonStyle.primary)
            btn.callback = self.make_callback(c)
            self.add_item(btn)

    def make_callback(self, choice):
        async def callback(interaction: discord.Interaction):
            uid = interaction.user.id
            for c in self.choices:
                self.votes[c].discard(uid)
            self.votes[choice].add(uid)
            await interaction.response.send_message(f"✅ Ton vote pour **{choice}** est bien enregistré !", ephemeral=True)
        return callback

@bot.command(name="vote")
@commands.has_permissions(administrator=True)
async def cmd_vote(ctx):
    choices = random.sample(FREE_SESSIONS, 3)
    view = SessionVoteView(choices)
    msg = await ctx.send(
        "🗳️ **VOTEZ POUR LA PROCHAINE SESSION LIBRE !**\n"
        "Vous avez **2 minutes** pour cliquer sur votre session préférée :",
        view=view
    )
    await asyncio.sleep(120)
    for item in view.children:
        item.disabled = True
    await msg.edit(view=view)

    counts = {c: len(view.votes[c]) for c in choices}
    winner = max(counts, key=counts.get)
    await ctx.send(f"🎉 **Session gagnante : {winner}** avec {counts[winner]} vote(s) !")

# ============================================================
# ÉVÉNEMENTS DU BOT
# ============================================================

@bot.event
async def on_ready():
    print(f"Lady est connectée sous {bot.user} !")
    if not session_scheduler.is_running():
        session_scheduler.start()
    if not quiz_scheduler.is_running():
        quiz_scheduler.start()
    if not wheel_scheduler.is_running():
        wheel_scheduler.start()

@bot.event
async def on_message(msg):
    if msg.author.bot:
        return

    if msg.channel.id == SALON_SESSIONS_ID:
        await handle_session_message(msg)

    await bot.process_commands(msg)

# ============================================================
# DÉMARRAGE
# ============================================================

if __name__ == "__main__":
    bot.run(TOKEN)
