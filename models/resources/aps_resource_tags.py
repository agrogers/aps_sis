from odoo import _, models, fields
from odoo.exceptions import ValidationError

from .aps_resource_term_override import TERM_TAG_PREFIX

class ResourceTags(models.Model):
    _name = 'aps.resource.tags'
    _description = 'APEX Resource Tags'

    name = fields.Char(string='Name', required=True)
    description = fields.Text(string='Description')
    color = fields.Integer(string='Color Index')
    color_hex = fields.Char(string='Hex Color', help='Hex colour used in hierarchy view (e.g. #FF5733)')
    use_in_hierarchy = fields.Boolean(
        string='Use in Hierarchy',
        default=False,
        help=(
            'Include this tag in the Subject Overview hierarchy tag controls. '
            'Selecting it highlights matching resources using the configured '
            'configured fill and border colors.'
        ),
    )
    color_applies_to_fill = fields.Boolean(string='Color Applies to Fill', default=True)
    color_applies_to_border = fields.Boolean(string='Color Applies to Border', default=True)

    def write(self, vals):
        if 'name' in vals and not (vals['name'] or '').startswith(TERM_TAG_PREFIX):
            if self.env['aps.resource.term.override'].sudo().search_count([
                ('term_tag_ids', 'in', self.ids),
            ], limit=1):
                raise ValidationError(_(
                    'Tags used in cohort Term overrides must keep the "Term " prefix.'
                ))
        return super().write(vals)