"""Economy tab routes — token ledger, entitlement holders, subscriptions."""
from __future__ import annotations

import duotypes as t
from flask import request

from service.api.decorators import aget
from service.admin import MAX_DAYS, MAX_PAGE, dashboard, int_arg, require_admin
# TEC-2352: every Economy response says whether any payment is live
# (live_payments), so the tab can hide Subscriptions on whichever sub-tab it
# opens; the holders response carries the one member count.
from service.admin.queries import (
    Q_LEDGER, Q_LEDGER_COUNT, Q_LEDGER_KPIS,
    Q_ENTITLEMENT_HOLDERS, Q_ENTITLEMENT_KPIS,
    Q_SUBSCRIPTIONS_KPIS, Q_SUBSCRIPTIONS_ROWS,
)
from database import api_tx


_PAGE_SIZE = 20


@aget('/admin/economy/ledger')
def get_economy_ledger(s: t.SessionInfo):
    require_admin(s)
    reason = (request.args.get('reason') or '').strip()
    email = (request.args.get('email') or '').strip()
    # `days` is the period for the table AND its KPIs; 0, the default, is all
    # time. It used to default to 30 for the table alone (see Q_LEDGER).
    page = int_arg('page', 1, 1, MAX_PAGE)
    days = int_arg('days', 0, 0, MAX_DAYS)
    params = {
        'reason': reason,
        'email': email,
        'email_like': f'%{email}%' if email else '',
        'days': days,
        'limit': _PAGE_SIZE,
        'offset': (page - 1) * _PAGE_SIZE,
    }
    with api_tx('read committed') as tx:
        rows = [dict(r) for r in tx.execute(Q_LEDGER, params).fetchall()]
        total_row = tx.execute(Q_LEDGER_COUNT, params).fetchone()
        kpis = tx.execute(Q_LEDGER_KPIS, params).fetchone() or {}
        live = dashboard.live_payments(tx)
    return {
        'live_payments': live,
        'rows': rows,
        'total': int(total_row['total']) if total_row else 0,
        'page': page,
        'page_size': _PAGE_SIZE,
        'days': days,
        'kpis': dict(kpis),
    }


@aget('/admin/economy/entitlements')
def get_economy_entitlements(s: t.SessionInfo):
    require_admin(s)
    name = (request.args.get('name') or 'premium').strip()
    expires_within_days = int_arg('expires_within_days', 0, 0, MAX_DAYS)
    params = {'name': name, 'expires_within_days': expires_within_days}
    with api_tx('read committed') as tx:
        holders = [dict(r) for r in tx.execute(Q_ENTITLEMENT_HOLDERS, params).fetchall()]
        kpis = tx.execute(Q_ENTITLEMENT_KPIS, params).fetchone() or {}
        live = dashboard.live_payments(tx)
        members = dashboard.member_total(tx)
    return {'holders': holders, 'kpis': dict(kpis), 'live_payments': live, 'member_total': members}


@aget('/admin/economy/subscriptions')
def get_economy_subscriptions(s: t.SessionInfo):
    require_admin(s)
    with api_tx('read committed') as tx:
        kpis = tx.execute(Q_SUBSCRIPTIONS_KPIS).fetchone() or {}
        rows = [dict(r) for r in tx.execute(Q_SUBSCRIPTIONS_ROWS).fetchall()]
        live = dashboard.live_payments(tx)
    return {'kpis': dict(kpis), 'rows': rows, 'live_payments': live}
