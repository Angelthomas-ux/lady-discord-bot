import os
import json
import random
import asyncio
import re
from datetime import datetime, timedelta, time
from pathlib import Path
from zoneinfo import ZoneInfo

import discord
from discord.ext import commands, tasks

# ============================================================
# LADY — VERSION OFFICIELLE AVEC VÉRIFICATION DES RETOURS MP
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
pending_return_checks = set()

def fresh_data():
    return {
        "members": {},
        "session_claims": [],
        "registrations": {},
        "daily_wheel_runs": [],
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
        raw.setdefault("session_claims", [])
        raw.setdefault("registrations", {})
        raw.setdefault("daily_wheel_runs", [])
        return raw
    except Exception as exc:
        print("Erreur lecture lady_data.json:", exc)
        return fresh_data()

DATA = load_data()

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

# ============================================================
# GESTION DES IMAGES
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
    return False

# ============================================================
# SESSIONS & PLANNING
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

SESSION_IMAGES = {
    "🌙 Nocturne": ("Nocture.png", "Arrête nocturne.png"),
    "☕ Petit déjeuner": ("Session Petit Déjeuner aux Douceurs Dorées.png", "Fin de la session Petit Déjeuner.png"),
    "🍹 Apéro": ("Session Apéro _ Lady's Boost.png", "stop.png"),
    "🍽️ Repas": ("repas.png", "stop.png"),
    "🚀 Méga Boost": ("méga boost.png", "Arrête Méga boost.png"),
    "🛍️ Offre sur article": ("1 lien offre.png", "Arrête offre.png"),
    "👗 Dressing": ("session dressing.png", "stop dressing.png"),
    "🛍️ Lot et offre": ("lot offre.png", "stop lot offre.png"),
    "☀️ Printemps/Été": ("été.png", "Arrête ete.png"),
    "🍂 Automne/Hiver": ("hiver.png", "Arrête hiver.png"),
    "👗 Femme": ("femme.png", "Arrête femme.png"),
    "👔 Homme": ("homme.png", "Arrête homme.png"),
    "🧸 Enfants": ("Session enfant.png", "Fin de session enfants сия.png"),
    "⚠️ Retrait d'un avertissement": ("retrait avertissement.png", "Arrête avertissement.png"),
    "💔 Retrait de favoris": ("retrait fav.png", "arrête de retrouver fav.png"),
    "✖️ Multiplicateur Mystère": ("multiplicateur mystère.png", "Arrête multiplicateur.png"),
    "🏷️ Petits Prix": ("petit prix.png", "arrête petit prix.png"),
    "👑 Coup de Cœur": ("stop coeur.png", "Arrête coeur.png"),
    "⚡ Speed Session": ("Session speed.png", "Arrête speed.png"),
}


session = None

def current_fixed(n=None):
    n = n or now()
    for name, start_t, end_t, kind in FIXED:
        start = datetime.combine(n.date(), start_t, tzinfo=TIMEZONE)
        end = datetime.combine(n.date(), end_t, tzinfo=TIMEZONE)
        if start <= n < end:
            return name, start, end, kind
    return None

async def begin_session(name, start, end, kind):
    global session
    channel = bot.get_channel(SALON_SESSIONS_ID)
    if not channel:
        try:
            channel = await bot.fetch_channel(SALON_SESSIONS_ID)
        except Exception:
            return

    dressing_count = random.randint(3, 10) if name == "👗 Dressing" else None
    lot_count = random.randint(2, 10) if name == "🛍️ Lot et offre" else None
    multi_count = random.randint(2, 6) if name == "✖️ Multiplicateur Mystère" else None

    session = {
        "name": name,
        "start": start,
        "end": end,
        "kind": kind,
        "participants": set(),
        "dressing_count": dressing_count,
        "lot_count": lot_count,
        "multi_count": multi_count,
        "links": {},
        "no_return_links": set(),
    }

    start_img = SESSION_IMAGES.get(name, (None, None))[0]
    if start_img:
        await send_image(channel, start_img)

    if name == "👗 Dressing":
        text = f"👗 **SESSION DRESSING** : Liker **{dressing_count} articles** sur les dressings.\n⏰ Fin à *{end.strftime('%H:%M')}*."
    elif name == "🛍️ Lot et offre":
        text = f"🛍️ **SESSION LOT ET OFFRE** : Créez un lot de **{lot_count} articles** et faites une offre.\n⏰ Fin à *{end.strftime('%H:%M')}*."
    elif name == "✖️ Multiplicateur Mystère":
        text = f"@everyone ✖️ **MULTIPLICATEUR MYSTÈRE** 🎲 : **+{multi_count} PP** par lien !\n🚫 Bonus interdits (🎁 🎀 👑).\n⏰ Fin à *{end.strftime('%H:%M')}*."
    elif name == "⚡ Speed Session":
        text = f"⚡ **SPEED SESSION EXPRESS** (5 min chrono) !\n⏰ Fin à *{end.strftime('%H:%M')}*."
    else:
        text = f"✨ **{name}**\n⏰ Fin à *{end.strftime('%H:%M')}*."

    await channel.send(text)

# ============================================================
# VÉRIFICATION DES LIENS RENDUS & RAPPEL MP
# ============================================================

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
            jump_links = "\n".join(f"🔗 {msg.jump_url}" for msg in missing)
            try:
                await member.send(
                    f"⚠️ **{old_session['name']} terminée**\n\n"
                    f"Tu n'es pas encore à jour ! Il te manque **{len(missing)} lien(s)**.\n"
                    "Tu as **10 minutes** pour te mettre à jour, sinon tu recevras un avertissement.\n\n"
                    f"**Liens manquants :**\n{jump_links}"
                )
            except Exception:
                pass

        if not waiting:
            return

        deadline = now() + timedelta(minutes=10)
        while waiting and now() < deadline:
            await asyncio.sleep(20)
            for uid, member in list(waiting.items()):
                missing = await missing_return_messages(member, old_session, channel)
                if not missing:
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
            missing = await missing_return_messages(member, old_session, channel)
            if not missing:
                continue

            async with data_lock:
                m = md(member.id)
                m["warnings"] = int(m.get("warnings", 0)) + 1
                warnings = m["warnings"]
                save()

            try:
                await member.send(
                    f"⚠️ Tu n'étais toujours pas à jour après 10 minutes : "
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
    stop_img = SESSION_IMAGES.get(session["name"], (None, None))[1]
    if channel and stop_img:
        await send_image(channel, stop_img)

    if channel:
        await channel.send(f"🛑 **STOP — Fin de la session {session['name']}**")

    # Tirage au sort Méga Boost (Cadeau, Nœud, Couronne 24h)
    if session["kind"] == "mega" and channel and channel.guild:
        participants = list(session.get("participants", set()))
        if len(participants) >= 3:
            winners = random.sample(participants, 3)
            w_gift, w_bow, w_crown = winners[0], winners[1], winners[2]

            async with data_lock:
                mg = md(w_gift)
                mg["gifts"] = int(mg.get("gifts", 0)) + 1
                mb = md(w_bow)
                mb["bows"] = int(mb.get("bows", 0)) + 1
                mc = md(w_crown)
                mc["crown_until"] = (now() + timedelta(days=1)).isoformat()
                save()

            m_gift = channel.guild.get_member(w_gift)
            m_bow = channel.guild.get_member(w_bow)
            m_crown = channel.guild.get_member(w_crown)

            await channel.send(
                f"🎉 **TIRAGE AU SORT DU MÉGA BOOST** 🎉\n\n"
                f"🎁 **Cadeau :** {m_gift.mention if m_gift else w_gift}\n"
                f"🎀 **Nœud :** {m_bow.mention if m_bow else w_bow}\n"
                f"👑 **Couronne (24h) :** {m_crown.mention if m_crown else w_crown} !\n"
                f"*(La couronne est active pendant 24 heures)* ✨"
            )

    old_session = session
    session = None

    if channel:
        bot.loop.create_task(return_check_after_10_minutes(old_session, channel))

        # Enchaîner automatiquement une session au hasard de 10 min
        fixed_now = current_fixed()
        if fixed_now:
            f_name, f_start, f_end, f_kind = fixed_now
            await begin_session(f_name, f_start, f_end, f_kind)
        else:
            fixed_names = {f[0] for f in FIXED}
            available = [name for name in SESSION_IMAGES.keys() if name not in fixed_names]
            if old_session and old_session.get("name") in available and len(available) > 1:
                available.remove(old_session.get("name"))
            if available:
                next_name = random.choice(available)
                s_start = now()
                s_end = s_start + timedelta(minutes=10)
                kind = "mega" if "Méga" in next_name else "normal"
                await begin_session(next_name, s_start, s_end, kind)

# ============================================================
# RÉCEPTION DES MESSAGES & POINTS
# ============================================================

@bot.event
async def on_message(message):
    if message.author.bot:
        return

    # Inscription
    if message.channel.id == SALON_INSCRIPTION_ID:
        url = extract_vinted_url(message.content)
        if url:
            async with data_lock:
                DATA["registrations"][str(message.author.id)] = {"url": url, "date": now().isoformat()}
                save()
            try:
                await message.add_reaction("✅")
            except Exception:
                pass
            return

    # Ventes
    if message.channel.id == SALON_VENTES_ID:
        async with data_lock:
            m = md(message.author.id)
            m["sales_week"] = int(m.get("sales_week", 0)) + 1
            save()
        try:
            await message.add_reaction("🎉")
        except Exception:
            pass

    # Sessions
    if message.channel.id == SALON_SESSIONS_ID and session:
        url = extract_vinted_url(message.content)
        if url:
            uid = message.author.id
            is_no_return = False

            if session.get("multi_count"):
                bonus_points = session["multi_count"]
            else:
                bonus_points = 1
                async with data_lock:
                    m = md(uid)
                    if m.get("bows", 0) > 0 and "🎀" in message.content:
                        m["bows"] -= 1
                        is_no_return = True
                        save()
                    elif active_until(m.get("crown_until")):
                        bonus_points = 2
                    elif active_until(m.get("birthday_until")):
                        bonus_points = 2

            async with data_lock:
                m = md(uid)
                m["pp_week"] = int(m.get("pp_week", 0)) + bonus_points
                m["pp_record"] = max(int(m.get("pp_record", 0)), m["pp_week"])
                
                # Rôle Vert automatique dès 4 PP
                current_pp = m["pp_week"]
                if current_pp >= 4 and message.guild:
                    r_vert = discord.utils.get(message.guild.roles, name=ROLE_VERT)
                    r_rose = discord.utils.get(message.guild.roles, name=ROLE_ROSE)
                    if r_vert and r_vert not in message.author.roles:
                        await message.author.add_roles(r_vert)
                    if r_rose and r_rose in message.author.roles:
                        await message.author.remove_roles(r_rose)

                # Cadeau bonus à 6 PP
                if current_pp == 6:
                    m["gifts"] = int(m.get("gifts", 0)) + 1

                save()

            session["participants"].add(uid)
            session["links"][message.id] = uid
            if is_no_return:
                session["no_return_links"].add(message.id)

            try:
                await message.add_reaction("🌸")
            except Exception:
                pass

    await bot.process_commands(message)

# ============================================================
# BOUCLE DES SESSIONS & ROUE DE 20H30
# ============================================================

@tasks.loop(seconds=15)
async def session_loop():
    global session
    n = now()

    if session and n >= session["end"]:
        await end_session()

    fixed = current_fixed(n)
    if fixed and not session:
        name, start, end, kind = fixed
        key = f"{name}|{start.strftime('%Y-%m-%dT%H:%M')}"
        if key not in DATA.get("session_claims", []):
            async with data_lock:
                DATA.setdefault("session_claims", []).append(key)
                DATA["session_claims"] = DATA["session_claims"][-100:]
                save()
            await begin_session(name, start, end, kind)

    # Roue de 20h30
    if n.hour == 20 and n.minute == 30 and n.second < 20:
        today_str = n.strftime("%Y-%m-%d")
        if today_str not in DATA.get("daily_wheel_runs", []):
            async with data_lock:
                DATA.setdefault("daily_wheel_runs", []).append(today_str)
                save()
            discussion = bot.get_channel(SALON_DISCUSSION_ID)
            if discussion and discussion.guild:
                members = [m for m in discussion.guild.members if not m.bot]
                if members:
                    winner = random.choice(members)
                    gift_type = random.choice(["🎁 1 Cadeau", "🎀 1 Nœud", "🌸 +1 PP"])
                    async with data_lock:
                        mw = md(winner.id)
                        if "Cadeau" in gift_type:
                            mw["gifts"] = int(mw.get("gifts", 0)) + 1
                        elif "Nœud" in gift_type:
                            mw["bows"] = int(mw.get("bows", 0)) + 1
                        else:
                            mw["pp_week"] = int(mw.get("pp_week", 0)) + 1
                        save()
                    await discussion.send(
                        f"🎡 **ROUE DE LA CHANCE DU SOIR (20h30)** 🎡\n\n"
                        f"La roue tourne... et s'arrête sur {winner.mention} !\n"
                        f"Tu remportes : **{gift_type}** ! Félicitations ! ✨"
                    )

@bot.event
async def on_ready():
    print(f"Lady est connectée sous le nom de {bot.user} !")
    if not session_loop.is_running():
        session_loop.start()

bot.run(TOKEN)
