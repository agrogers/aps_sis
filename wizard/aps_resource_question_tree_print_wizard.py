from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class APSResourceQuestionTreePrintWizard(models.TransientModel):
    _name = 'aps.resource.question.tree.print.wizard'
    _description = 'Resource Question Tree Print Options'

    resource_id = fields.Many2one(
        'aps.resources',
        string='Resource',
        required=True,
        readonly=True,
    )
    depth_to_print = fields.Integer(
        string='Depth to Print',
        default=1,
        required=True,
        help='Maximum number of Linked Resources levels below the root. '
        'Use 0 to print only the root resource.',
    )
    include_id = fields.Boolean(
        string='Include ID#',
        default=False,
        help='Print each resource ID as [ID# 12345] on the right of its heading.',
    )
    include_root_question = fields.Boolean(
        string='Include root node Question',
        default=True,
    )
    include_resource_name = fields.Boolean(
        string='Include resource name',
        default=True,
        help='Print each resource name above its Question content.',
    )
    show_root_question_heading_only = fields.Boolean(
        string='Show root question heading only',
        default=False,
        help='Show the root question label, such as Q2 for Q2a.i, only above '
        'the first printed question. Resource ID markers remain independent.',
    )
    only_leaf_nodes = fields.Boolean(
        string='Print only Leaf nodes',
        default=False,
        help='Include Question HTML only for resources with no Linked Resources.',
    )
    page_break_after_root = fields.Boolean(
        string='Page Break after Root Node',
        default=False,
    )
    page_break_after_each_resource = fields.Boolean(
        string='Page Break after each resource',
        default=False,
    )
    include_page_numbers = fields.Boolean(
        string='Include page numbers',
        default=True,
    )

    @api.constrains('depth_to_print')
    def _check_depth_to_print(self):
        if any(wizard.depth_to_print < 0 for wizard in self):
            raise ValidationError(
                _('Depth to Print must be zero or a positive integer.')
            )

    def action_print_report(self):
        self.ensure_one()
        data = {
            'depth_to_print': self.depth_to_print,
            'include_id': self.include_id,
            'include_root_question': self.include_root_question,
            'include_resource_name': self.include_resource_name,
            'show_root_question_heading_only': self.show_root_question_heading_only,
            'only_leaf_nodes': self.only_leaf_nodes,
            'page_break_after_root': self.page_break_after_root,
            'page_break_after_each_resource': (
                self.page_break_after_each_resource
            ),
            'include_page_numbers': self.include_page_numbers,
        }
        for field_name, value in data.items():
            self.env['ir.default'].set(
                self._name, field_name, value, user_id=self.env.uid,
            )
        return self.env.ref(
            'aps_sis.action_report_aps_resource_question_tree'
        ).report_action(self.resource_id, data=data)
