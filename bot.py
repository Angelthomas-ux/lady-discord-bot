async def end_session():
    global session
    if not session:
        return

    channel = bot.get_channel(SALON_SESSIONS_ID)
    stop_img = SESSION_IMAGES.get(session["name"], (None, None))[1]
    if channel and stop_img:
        await send_image(channel, stop_img)

    if channel:
        await channel.send(f"🛑 **STOP — Fin de la session {session['name']} !**")

    # Tirage au sort Méga Boost (Cadeau, Nœud, Couronne)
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
                mc["crown_until"] = (now() + timedelta(hours=24)).isoformat()
                save()

            m_gift = channel.guild.get_member(w_gift)
            m_bow = channel.guild.get_member(w_bow)
            m_crown = channel.guild.get_member(w_crown)

            await channel.send(
                f"🎉 **TIRAGE AU SORT DU MÉGA BOOST** 🎉\n"
                f"🎁 **Cadeau :** {m_gift.mention if m_gift else w_gift} (+1 point cadeau)\n"
                f"🎀 **Nœud :** {m_bow.mention if m_bow else w_bow} (+1 point nœud)\n"
                f"👑 **Couronne (24h) :** {m_crown.mention if m_crown else w_crown} *(Points doublés !)*\n"
                f"*(La couronne est active pendant 24 heures)*"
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
