"""Curated Stoic & perseverance lines (ancient / public-domain authors) for the daily planner.

Selection is deterministic per (date, time slot) so the screen doesn't flicker between quotes,
and every day starts on a different line.
"""

from __future__ import annotations

import hashlib
from datetime import date
from typing import List, Sequence, Tuple

QUOTES: Tuple[Tuple[str, str], ...] = (
    # Marcus Aurelius, Meditations
    ("You have power over your mind, not outside events. Realize this, and you will find strength.", "Marcus Aurelius"),
    ("The impediment to action advances action. What stands in the way becomes the way.", "Marcus Aurelius"),
    ("Waste no more time arguing what a good man should be. Be one.", "Marcus Aurelius"),
    ("Do every act of your life as if it were your last.", "Marcus Aurelius"),
    ("Confine yourself to the present.", "Marcus Aurelius"),
    ("When you arise in the morning, think of what a privilege it is to be alive.", "Marcus Aurelius"),
    ("If it is not right, do not do it. If it is not true, do not say it.", "Marcus Aurelius"),
    ("The happiness of your life depends on the quality of your thoughts.", "Marcus Aurelius"),
    ("Very little is needed to make a happy life. It is all within yourself.", "Marcus Aurelius"),
    ("Look well into thyself; there is a source of strength which will always spring up.", "Marcus Aurelius"),
    ("At dawn, when you have trouble getting out of bed, tell yourself: I am rising to do the work of a human being.", "Marcus Aurelius"),
    ("Never esteem anything as of advantage to you that will make you break your word or lose your self-respect.", "Marcus Aurelius"),
    # Seneca, Letters & On the Shortness of Life
    ("It is not that we have a short time to live, but that we waste a lot of it.", "Seneca"),
    ("While we are postponing, life speeds by.", "Seneca"),
    ("Begin at once to live, and count each separate day as a separate life.", "Seneca"),
    ("Hold every hour in your grasp. Lay hold of today's task, and you will depend less on tomorrow's.", "Seneca"),
    ("We suffer more often in imagination than in reality.", "Seneca"),
    ("Difficulties strengthen the mind, as labor does the body.", "Seneca"),
    ("No man was ever wise by chance.", "Seneca"),
    ("As long as you live, keep learning how to live.", "Seneca"),
    ("He who is everywhere is nowhere.", "Seneca"),
    ("Let us prepare our minds as if we had come to the very end of life.", "Seneca"),
    # Epictetus, Discourses & Enchiridion
    ("First say to yourself what you would be; then do what you have to do.", "Epictetus"),
    ("How long are you going to wait before you demand the best for yourself?", "Epictetus"),
    ("No man is free who is not master of himself.", "Epictetus"),
    ("Men are disturbed not by things, but by the views they take of them.", "Epictetus"),
    ("Wealth consists not in having great possessions, but in having few wants.", "Epictetus"),
    ("No great thing is created suddenly.", "Epictetus"),
    # Mortality (public-domain translations: G. Long's Meditations, R. M. Gummere's Seneca)
    ("Do not act as if you had ten thousand years to live. Death hangs over you.", "Marcus Aurelius"),
    ("While you live, while it is in your power, be good.", "Marcus Aurelius"),
    ("Nothing is ours, except time.", "Seneca"),
    ("We die every day.", "Seneca"),
    ("Life is long, if you know how to use it.", "Seneca"),
    # Fighters & athletes who lived it
    ("If I give my word, I have to follow this.", "Khabib Nurmagomedov"),
    ("I hated every minute of training, but I said: don't quit. Suffer now and live the rest of your life as a champion.", "Muhammad Ali"),
    ("Everybody has a plan until they get punched in the mouth.", "Mike Tyson"),
    ("There's no talent here, this is hard work. This is an obsession.", "Conor McGregor"),
    ("I fear not the man who has practiced 10,000 kicks once, but the man who has practiced one kick 10,000 times.", "Bruce Lee"),
    ("Be water, my friend.", "Bruce Lee"),
    ("I've failed over and over and over again in my life. And that is why I succeed.", "Michael Jordan"),
    ("Everything negative, pressure, challenges, is all an opportunity for me to rise.", "Kobe Bryant"),
    ("You are in danger of living a life so comfortable and soft that you will die without ever realizing your true potential.", "David Goggins"),
    # Qur'an & Sunnah
    ("Indeed, with hardship comes ease.", "Qur'an 94:6"),
    ("Allah does not burden a soul beyond what it can bear.", "Qur'an 2:286"),
    ("Allah does not change the condition of a people until they change what is in themselves.", "Qur'an 13:11"),
    ("By time. Mankind is surely in loss, except those who believe, do good, and urge one another to truth and to patience.", "Qur'an 103"),
    ("The most beloved deeds to Allah are those done consistently, even if they are small.", "Prophet Muhammad (pbuh) · Bukhari"),
    ("Be in this world as if you were a stranger or a traveler.", "Prophet Muhammad (pbuh) · Bukhari"),
    ("Take advantage of five before five: your youth before old age, your health before sickness, your wealth before poverty, your free time before busyness, and your life before death.", "Prophet Muhammad (pbuh) · al-Hakim"),
    ("Hold yourselves to account before you are held to account.", "Umar ibn al-Khattab"),
    # Perseverance
    ("It does not matter how slowly you go, as long as you do not stop.", "Confucius"),
    ("Fall seven times, stand up eight.", "Japanese proverb"),
    ("Well done is better than well said.", "Benjamin Franklin"),
    ("Lost time is never found again.", "Benjamin Franklin"),
    ("Energy and persistence conquer all things.", "Benjamin Franklin"),
    ("Make haste slowly.", "Festina lente"),
    ("Remember that you must die. Then live.", "Memento mori"),
    ("Love your fate, whatever it brings.", "Amor fati"),
    ("Through hardship, to the stars.", "Per aspera ad astra"),
)


def all_quotes(custom: Sequence[Tuple[str, str]] = ()) -> List[Tuple[str, str]]:
    return [q for q in custom if q and q[0]] + list(QUOTES)


def daily_cycle(day: date, custom: Sequence[Tuple[str, str]] = (), creed: Tuple[str, str] = ("", "")) -> List[Tuple[str, str]]:
    """Quote order for one day: a stable shuffle of everything, with your own quotes and creed woven in often."""
    import random

    base = list(QUOTES)
    rng = random.Random(day.toordinal())
    rng.shuffle(base)
    mine = [q for q in custom if q and q[0]]
    if creed and creed[0]:
        mine = [creed] + mine
    out: List[Tuple[str, str]] = []
    for i, q in enumerate(base):
        out.append(q)
        if mine and i % 6 == 5:
            out.append(mine[(i // 6) % len(mine)])
    return out


def hold_seconds(quote: Tuple[str, str], base_s: float = 5.0) -> float:
    """~5 s for a short line, a little longer for long ones so they stay readable."""
    return min(base_s * 2.2, base_s + max(0, len(quote[0]) - 60) * 0.05)


def pick_quote(day: date, slot: int, custom: Sequence[Tuple[str, str]] = ()) -> Tuple[str, str]:
    """Stable quote for a (day, slot); your own quotes appear twice as often as the built-ins."""
    pool = [q for q in custom if q and q[0]] * 2 + list(QUOTES)
    if not pool:
        return ("Begin.", "")
    seed = hashlib.sha256(day.isoformat().encode()).digest()
    offset = int.from_bytes(seed[:4], "big")
    return pool[(offset + slot * 7) % len(pool)]
