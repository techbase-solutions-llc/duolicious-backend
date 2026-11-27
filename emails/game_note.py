"""One email to members about the two-person game, How well do we fit?
(TEC-2217, 27 Nov 2026). The game had been live since 20 Oct with one line
in one social post and no email, push or ad: 8 two-person games had been
started and no second player had ever joined.

DRAFT WORDING. The owner reads a proof before it goes to any member. Change
it only with his approval.

Plain paragraphs and one button inside the standard brand shell, with no
title image or chip, as the owner's notes are. The facts are the game's
own: about 15 questions and about 2 minutes (the web's guide to preparing
for marriage), neither player sees the other's answers and both see the
score (the game's send screen), and the result names where they agree most
and what is worth talking about (the reveal).

`first_name` is None when the member's name is empty, and the greeting is
then just "Shalom,".
"""
from __future__ import annotations

import html as _html

from emails.base import INK_SOFT, MUTED, SANS, button, render

SUBJECT = "A 2 minute game to play with someone"

PREHEADER = "You both answer the same questions, and you both see one score."

BUTTON = "Play the game"

_P = f"margin:0 0 16px;font-family:{SANS};font-size:17px;line-height:1.55;color:{INK_SOFT};"

PARAGRAPHS = (
    "Ahavah has a short game called How well do we fit? It has about 15 questions on the "
    "Sabbath, the feasts, family, home and where you would live, and it takes about 2 minutes.",
    "You answer first. Then you send a link to one person, and they answer the same questions. "
    "Neither of you sees the other’s answers. You both see one score, where you agree most "
    "and what is worth talking about.",
    "You can play with a match from your chat: tap More, then Play the game together. You can "
    "also send the link to anyone you choose, and they do not need an account.",
)


def _greeting(first_name: str | None) -> str:
    return f"Shalom {first_name}," if first_name else "Shalom,"


def _p(text: str, extra: str = "") -> str:
    return f'<p class="e-text" style="{_P}{extra}">{_html.escape(text)}</p>'


def note_html(first_name: str | None, play_url: str, unsubscribe_url: str) -> str:
    paras = "\n".join([_p(_greeting(first_name))] + [_p(t) for t in PARAGRAPHS])
    unsub = _html.escape(unsubscribe_url, quote=True)
    body = f"""
{paras}
{button(BUTTON, _html.escape(play_url, quote=True))}
"""
    footer = f"""
Ahavah &middot; Matchmaking for Torah-observant believers.<br/>
You're receiving this because you're a member of Ahavah.
<div style="margin-top:14px;">
  <a href="{unsub}" style="color:{MUTED};font-weight:600;text-decoration:underline;">Unsubscribe</a>
</div>
"""
    return render(title=_html.escape(SUBJECT), preheader=PREHEADER, body_html=body, footer_html=footer)


def note_text(first_name: str | None, play_url: str, unsubscribe_url: str) -> str:
    blocks = [
        _greeting(first_name),
        *PARAGRAPHS,
        f"{BUTTON}: {play_url}",
        f"Unsubscribe: {unsubscribe_url}",
    ]
    return "\n\n".join(blocks) + "\n"
