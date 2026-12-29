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
