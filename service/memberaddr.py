"""The caller's own network address (TEC-2539).

The web app and the admin dashboard reach the API through Vercel's /api
rewrite, so request.remote_addr is a Vercel egress address, shared by every
member whose request Vercel happens to route through it. Vercel overwrites
X-Vercel-Forwarded-For with the caller's own address (measured 29 Dec 2026),
so that address is the member's when the header holds one.

A caller that skips Vercel can set the header itself. Whatever keys on this
address therefore has a backstop keyed on request.remote_addr, which the
caller cannot set: the FireHOL check could already be passed by going through
Vercel, and each limit keyed here has a higher one keyed on the caller's
real address (service/api/decorators.py).
"""
from __future__ import annotations

import ipaddress
from typing import Optional

from flask import request


def member_address() -> Optional[str]:
    forwarded = request.headers.get('X-Vercel-Forwarded-For', '').split(',')[0].strip()
    if forwarded:
        try:
            return str(ipaddress.ip_address(forwarded))
        except ValueError:
            pass
    return request.remote_addr
