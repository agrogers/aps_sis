from odoo import Command, _, fields, models
from odoo.exceptions import UserError


class APSTeacherClassAssignWizard(models.TransientModel):
    _name = 'aps.teacher.class.assign.wizard'
    _description = 'Assign Classes to Teacher'

    teacher_id = fields.Many2one('aps.teacher', required=True, readonly=True)
    class_ids = fields.Many2many('aps.class', string='Classes', required=True)
    role = fields.Selection(
        [('teacher', 'Teacher'), ('assistant', 'Assistant Teacher')],
        required=True,
    )

    def action_assign(self):
        self.ensure_one()
        if not self.class_ids:
            raise UserError(_('Select at least one class.'))
        field_name = 'teacher_ids' if self.role == 'teacher' else 'assistant_teacher_ids'
        self.class_ids.write({field_name: [Command.link(self.teacher_id.partner_id.id)]})
        return {'type': 'ir.actions.act_window_close'}
