"""waitingnotepush - sends the held pushes of the owner's notes (TEC-2266;
service/admin/waiting_note.py).

A note the owner writes from the admin's Waiting on a reply list goes as a
push as well as an email. When it is written in the member's quiet hours or
a rest period the push is held, and this sends it once both have passed.
Every 10 minutes. Nothing at all while AHAVAH_WAITING_NOTE_PUSH_ENABLED is
off. Each note's row is claimed (push_state 'held' to 'sent', under a row
lock) before its push, so a repeat tick, a restart or two passes at once
push nobody twice.
"""
from __future__ import annotations

import asyncio
import random

from service.admin import waiting_note
from service.cron.cronutil import MAX_RANDOM_START_DELAY, env_int, print_stacktrace

WAITING_NOTE_PUSH_POLL_SECONDS = env_int('DUO_CRON_WAITING_NOTE_PUSH_POLL_SECONDS', 10 * 60)

print(f'Hello from cron module: {__name__}')


def tick() -> dict:
    out = waiting_note.send_held()
    if out:
        print(f'waiting_note_push: {out}', flush=True)
    return out


async def waiting_note_push_forever() -> None:
    await asyncio.sleep(random.randint(0, MAX_RANDOM_START_DELAY))
    while True:
        await print_stacktrace(lambda: asyncio.to_thread(tick))
        await asyncio.sleep(WAITING_NOTE_PUSH_POLL_SECONDS)
