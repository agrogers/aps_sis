import logging

from odoo import SUPERUSER_ID, api


_logger = logging.getLogger(__name__)


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    resources_model = env['aps.resources']
    last_id = 0
    count = 0

    while True:
        resources = resources_model.search([
            ('id', '>', last_id),
            ('type_id.name', '=ilike', 'Question (Past Paper)'),
            ('child_ids', '!=', False),
        ], order='id', limit=500)
        if not resources:
            break

        last_id = resources[-1].id
        resources._sync_past_paper_question_parent_tags()
        count += len(resources)

    _logger.info(
        'Synchronized child tags for %s Past Paper Question resources.',
        count,
    )
