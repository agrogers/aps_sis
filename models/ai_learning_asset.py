from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class APSLearningAsset(models.Model):
    _name = 'aps.learning.asset'
    _description = 'Reusable Learning Asset'
    _order = 'name, id'

    name = fields.Char(
        string='Name',
        required=True,
        index=True,
    )
    image = fields.Image(
        string='Image',
        required=True,
        max_width=2048,
        max_height=2048,
    )
    description = fields.Text(
        help=(
            'Describe the learning topic or what the image explains. '
            'Do not include student answers or private chat details in shared assets.'
        ),
    )
    alt_text = fields.Char(
        string='Alternative Text',
        help='Briefly describe the image for learners using assistive technology.',
    )
    topic = fields.Char(
        index=True,
        help='A concise topic label used to find and reuse this asset.',
    )
    subject_ids = fields.Many2many(
        'aps.subject',
        'aps_learning_asset_subject_rel',
        'asset_id',
        'subject_id',
        string='Subjects',
    )
    creation_method = fields.Selection(
        [
            ('ai_tutor', 'AI Tutor Generated'),
            ('manual', 'Manually Added'),
        ],
        string='Creation Method',
        required=True,
        default='manual',
        index=True,
    )
    generated_at = fields.Datetime(
        string='Generated At',
        index=True,
    )
    generation_model = fields.Char(
        string='Generation Model',
        help='Model name recorded as provenance when AI Tutor generated this image.',
    )
    generation_cost = fields.Float(
        string='Generation Cost',
        digits=(16, 6),
        readonly=True,
        copy=False,
        help='Provider-reported cost, or the model estimate when actual cost is unavailable.',
    )
    generation_cost_basis = fields.Selection(
        [
            ('provider_reported', 'Provider Reported'),
            ('estimated', 'Estimated'),
            ('unavailable', 'Unavailable'),
        ],
        string='Cost Basis',
        readonly=True,
        copy=False,
        default='unavailable',
    )
    tutor_owner_id = fields.Many2one(
        'res.users',
        string='Tutor Owner',
        index=True,
        ondelete='cascade',
        help='Private tutor-generated assets are visible only to this user.',
    )
    origin_model = fields.Char(
        string='Origin Model',
        index=True,
        groups='aps_sis.group_aps_teacher',
        help='Technical model name for the record that prompted asset creation; informational only.',
    )
    origin_res_id = fields.Integer(
        string='Origin Record ID',
        index=True,
        groups='aps_sis.group_aps_teacher',
        help='Record ID for the origin context; this is not a foreign-key relationship.',
    )
    context_model = fields.Char(
        string='Context Model',
        index=True,
        groups='aps_sis.group_aps_teacher',
        help='Technical model name of the record that initiated the tutor session.',
    )
    context_res_id = fields.Integer(
        string='Context Record ID',
        index=True,
        groups='aps_sis.group_aps_teacher',
        help='Record ID of the initiating context; this is not a foreign-key relationship.',
    )
    active = fields.Boolean(
        default=True,
        help='Archived assets are excluded from normal searches and future reuse.',
    )

    @api.constrains('origin_model', 'origin_res_id')
    def _check_origin_reference(self):
        for asset in self:
            if asset.origin_model or asset.origin_res_id:
                if not asset.origin_model or not asset.origin_res_id or asset.origin_res_id < 1:
                    raise ValidationError(
                        _('Origin Model and a positive Origin Record ID must be provided together.')
                    )

    @api.constrains('context_model', 'context_res_id')
    def _check_context_reference(self):
        for asset in self:
            if asset.context_model or asset.context_res_id:
                if not asset.context_model or not asset.context_res_id or asset.context_res_id < 1:
                    raise ValidationError(
                        _('Context Model and a positive Context Record ID must be provided together.')
                    )
