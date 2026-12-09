"""Admin > Users, tester links (TEC-2355).

  GET  /admin/tester-links              every link, newest first
  POST /admin/tester-links              make one: {"label": str} -> 201
  POST /admin/tester-links/<id>/revoke  stop one; its accounts keep the role

Admin sessions only. Each write is audited in the transaction that makes
it, by link id and label: the code is never in the audit log, and the API
returns it only inside a link's `url`.
"""
from __future__ import annotations

import duotypes as t
from database import api_tx
from service import tester_link
from service.admin import record_audit, require_admin
from service.api.decorators import aget, apost, validate


@aget('/admin/tester-links')
def get_admin_tester_links(s: t.SessionInfo):
    require_admin(s)
    with api_tx('read committed') as tx:
        return dict(links=tester_link.list_links(tx))


@apost('/admin/tester-links')
@validate(t.PostAdminTesterLink)
def post_admin_tester_link(req: t.PostAdminTesterLink, s: t.SessionInfo):
    require_admin(s)
    label = tester_link.clean_label(req.label)
    if label is None:
        return dict(error='bad_label'), 400
    with api_tx() as tx:
        link = tester_link.create_link(tx, label, s.email)
        record_audit(tx, s, 'tester_link.create',
                     metadata=dict(link_id=link['id'], label=label))
    return link, 201


@apost('/admin/tester-links/<int:link_id>/revoke')
def post_admin_tester_link_revoke(s: t.SessionInfo, link_id: int):
    require_admin(s)
    with api_tx() as tx:
        link = tester_link.revoke_link(tx, link_id)
        if link is None:
            return dict(error='not_found'), 404
        record_audit(tx, s, 'tester_link.revoke',
                     metadata=dict(link_id=link['id'], label=link['label']))
    return link
