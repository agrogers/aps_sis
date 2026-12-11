from odoo import fields, models


class ResUsers(models.Model):
    _inherit = 'res.users'

    avatar_id = fields.Many2one(
        'aps.avatar',
        string='Profile Avatar',
    )
    avatar_image = fields.Image(
        string='Avatar Image',
    )

    points_balance = fields.Integer(
        string='Points Balance',
        default=0,
        help='Current spendable points balance for this user. Used to purchase media items in the APEX Media shop.',
    )
    show_answer_and_question_side_by_side = fields.Boolean(
        string='Show answer and question side-by-side',
        default=False,
    )

    @property
    def SELF_READABLE_FIELDS(self):
        return super().SELF_READABLE_FIELDS + [
            'avatar_id',
            'avatar_image',
            'points_balance',
            'show_answer_and_question_side_by_side',
        ]

    @property
    def SELF_WRITEABLE_FIELDS(self):
        return super().SELF_WRITEABLE_FIELDS + [
            'avatar_id',
            'avatar_image',
            'show_answer_and_question_side_by_side',
        ]
