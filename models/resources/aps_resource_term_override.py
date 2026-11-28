import logging

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

TERM_TAG_PREFIX = 'Term '
_logger = logging.getLogger(__name__)


def is_term_tag(tag):
    return (tag.name or '').startswith(TERM_TAG_PREFIX)


def resolve_term_tags(resource_id, parent_ids, override_tags):
    visited = set()
    while resource_id:
        if resource_id in visited:
            _logger.warning('Cycle in Subject Overview Display Parent chain at resource %s', resource_id)
            break
        visited.add(resource_id)
        if resource_id in override_tags:
            return override_tags[resource_id]
        resource_id = parent_ids.get(resource_id)
    return None


class APSResourceTermOverride(models.Model):
    _name = 'aps.resource.term.override'
    _description = 'Subject Overview Cohort Term Override'
    _rec_name = 'resource_id'
    _order = 'academic_year_id desc, level_id, id'

    resource_id = fields.Many2one(
        'aps.resources', required=True, ondelete='cascade', index=True,
    )
    level_id = fields.Many2one(
        'aps.level', string='Year Level', required=True, ondelete='restrict',
    )
    academic_year_id = fields.Many2one(
        'aps.academic.year', string='Academic Year', required=True,
        ondelete='restrict',
        default=lambda self: self.env['aps.academic.year'].search(
            [('is_current', '=', True)], limit=1,
        ),
    )
    term_tag_ids = fields.Many2many(
        'aps.resource.tags', 'aps_resource_term_override_tag_rel',
        'override_id', 'tag_id', string='Term Tags',
        domain=[('name', '=like', TERM_TAG_PREFIX + '%')],
        help='Leave empty to suppress Term highlights for this cohort. '
             'Overrides also apply to descendants through Display Parent.',
    )

    _sql_constraints = [
        (
            'resource_cohort_unique',
            'unique(resource_id, level_id, academic_year_id)',
            'Only one Term override is allowed per resource and cohort.',
        ),
    ]

    @api.constrains('term_tag_ids')
    def _check_term_tags(self):
        for override in self:
            if any(not is_term_tag(tag) for tag in override.term_tag_ids):
                raise ValidationError(_('Term tag names must start with "Term ".'))

    @api.model_create_multi
    def create(self, vals_list):
        overrides = super().create(vals_list)
        overrides.mapped('resource_id').check_access('write')
        return overrides

    def write(self, vals):
        self.mapped('resource_id').check_access('write')
        if vals.get('resource_id'):
            self.env['aps.resources'].browse(vals['resource_id']).check_access('write')
        return super().write(vals)

    def unlink(self):
        self.mapped('resource_id').check_access('write')
        return super().unlink()
