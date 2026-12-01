"""Wizard for assigning resources to students, with support for two distinct custom-naming mechanisms.

Custom Name Mechanisms
======================

1. Wizard-level: ``custom_submission_name`` (user override at assignment time)
   ---------------------------------------------------------------------------
   Set by the teacher in the wizard's "Submission Name" field.  This **always**
   determines the top-level resource's submission name, regardless of any
   resource-level custom names.  It is the authoritative prefix for the entire
   assignment tree.

   Flow:
     - ``default_get`` pre-fills it with the resource's ``display_name``.
     - The user can edit it freely; an onchange keeps ``submission_label`` in sync.
     - In ``action_assign_students`` it is passed as ``top_level_name`` to
       ``_resolve_submission_names()``, which uses it as the base name for the
       entire tree.
     - A warning message is shown when the value differs from the resource's
       original ``display_name``, indicating it applies to all selected resources.
     - For the top-level resource, an explicit overwrite in the creation loop
       ensures the wizard value is always used:
       ``if resource == top_level_resource and self.custom_submission_name``.

   Use case: "Call this 'Midterm Exam' just for this assignment."

2. Resource-level: ``aps.resource.custom.name`` (persistent parent→child mapping)
   --------------------------------------------------------------------------------
   Stored in the ``aps.resource.custom.name`` model (``custom_name.py``).  Each
   record defines a custom name for a resource **when it appears under a specific
   parent**.  Configured once by an admin/manager; applies automatically to every
   future assignment.

   **Important:** Resource-level custom names only apply to **child resources**.
   They are never applied to the top-level resource — the wizard's
   ``custom_submission_name`` always takes precedence for the top-level.

   Flow:
     - Records are pre-loaded into a ``custom_map`` keyed by
       ``(parent_id, child_id)`` inside ``_resolve_submission_names()``.
     - During the BFS tree walk, the top-level resource always uses the wizard
       name (``base_name``) and skips custom-name lookup entirely.
     - For each child resource, the suffix is resolved in priority order:
       1. Resource-level custom name for the parent→child link (if any).
       2. The resource's own ``name`` as fallback.
     - When a custom name is found, a **substitution rule**
       ``(original_name, custom_name)`` is created and cascaded to all
       descendants via longest-prefix matching.
     - The overlap-removal algorithm in ``_build_display_segment`` prevents
       redundant segments (e.g. "Math 🢒 (Math) Lab" → "Math 🢒 Lab").

   Use case: "Always call 'Q3' → 'Quiz 3' when it appears under 'Math'."

Interaction
===========
The two mechanisms are cleanly separated:

- **Top-level resource:** Always uses the wizard's ``custom_submission_name``.
  Resource-level custom names never apply.
- **Child resources:** The suffix is determined by resource-level custom name
  (if configured) or the resource's own name.  The prefix is the resolved
  parent display, which ultimately traces back to the wizard's custom name.

This means the wizard custom name always sets the prefix for the entire tree,
while resource-level custom names only remap specific child names beneath it.
"""

from odoo import models, fields, api
from .resources.model import HAS_QUESTION_SELECTION, HAS_ANSWER_SELECTION

class APSAssignStudentsWizardStudentLine(models.TransientModel):
    _name = 'aps.assign.students.wizard.student.line'
    _description = 'APEX Assign Students Wizard Student Line'
    _rec_name = 'student_name'
    _order = 'student_name'

    wizard_id = fields.Many2one('aps.assign.students.wizard', required=True, ondelete='cascade')
    student_id = fields.Many2one('res.partner', string='Student', domain=[('is_student', '=', True)], required=True)
    student_name = fields.Char(related='student_id.name', store=True, string='Name')
    weighted_result = fields.Float(string='Weighted %', digits=(5, 1), readonly=True)
    last_result = fields.Float(string='Last %', digits=(5, 1), readonly=True)

    @api.onchange('student_id')
    def _onchange_student_id(self):
        """Auto-fill task stats when a student is picked manually in the list."""
        if not self.student_id:
            self.weighted_result = 0.0
            self.last_result = 0.0
            return
        resource_id = self.wizard_id.resource_id.id if self.wizard_id and self.wizard_id.resource_id else False
        if resource_id:
            task = self.env['aps.resource.task'].search([
                ('resource_id', '=', resource_id),
                ('student_id', '=', self.student_id.id),
            ], limit=1)
            self.weighted_result = task.weighted_result if task else 0.0
            self.last_result = task.last_result if task else 0.0
        else:
            self.weighted_result = 0.0
            self.last_result = 0.0

class APSAssignStudentsWizardLine(models.TransientModel):
    _name = 'aps.assign.students.wizard.line'
    _description = 'APEX Assign Students Wizard Line'
    _rec_name = 'display_name'
    _order = 'sequence, id'

    sequence = fields.Integer(string='Sequence', default=10)
    wizard_id = fields.Many2one('aps.assign.students.wizard', required=True)
    type_icon = fields.Binary(related='resource_id.type_icon', string='Icon', readonly=True)    
    resource_id = fields.Many2one('aps.resources', string='Resource', required=True)
    display_name = fields.Char(string='Name', compute='_compute_display_name', store=False)
    due_status = fields.Selection(
        selection=lambda self: self.env['aps.resource.submission']._fields['due_status']._description_selection(self.env),
        string='Due Status',
        compute='_compute_due_status',
        store=True,
        readonly=False,
        help='Defaults to the form Due Status. Override it for this resource, or choose Automatic for date- and tag-based calculation.',
    )
    description = fields.Text(string='Description', related='resource_id.description', readonly=True)
    has_question = fields.Selection(related='resource_id.has_question', readonly=True)
    has_answer = fields.Selection(related='resource_id.has_answer', readonly=True)
    has_default_answer = fields.Boolean(related='resource_id.has_default_answer', readonly=True, string='Default Answer')
    points_scale = fields.Integer(related='resource_id.points_scale', readonly=True)
    supporting_resources_buttons = fields.Json(related='resource_id.supporting_resources_buttons', string='Resource Links', readonly=True)    
    url = fields.Char(string='URL', related='wizard_id.url', readonly=True)
    selected = fields.Boolean(string='Assign', default=True)
    parent_custom_name_data = fields.Json(string='Custom Names', related='resource_id.parent_custom_name_data', readonly=True, required=False)
    parent_resource_id = fields.Many2one('aps.resources', string='Resource', required=False)
    submission_order = fields.Integer(string='Submission Order')

    @api.depends('resource_id.name')
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = rec.resource_id.name or ''

    @api.depends('wizard_id.due_status')
    def _compute_due_status(self):
        for line in self:
            line.due_status = line.wizard_id.due_status

class APSAssignStudentsWizard(models.TransientModel):
    _name = 'aps.assign.students.wizard'
    _description = 'APEXAssign Students to Resource Wizard'
    _rec_name = 'custom_submission_name'

    resource_id = fields.Many2one('aps.resources', string='Resource', required=True, readonly=True)
    date_assigned = fields.Date(string='Date Assigned', required=True, default=fields.Date.today)
    time_assigned = fields.Float(
        string='Time Assigned',
        help='The specific time when this submission should become active as a decimal (e.g., 14.5 = 14:30). If not set, the submission becomes active at midnight on the assigned date.')
    date_due = fields.Date(string='Due Date', required=True)
    due_status = fields.Selection(
        selection=lambda self: self.env['aps.resource.submission']._fields['due_status']._description_selection(self.env),
        string='Due Status',
        help=(
            'Default initial due status for every resource and student. Changing it resets the resource rows, '
            'which can then be overridden individually. Leave blank for automatic calculation. '
            'Changes to submission dates, state, or resource tags can recalculate the status.'
        ),
    )
    student_ids = fields.Many2many('res.partner', string='Students', domain=[('is_student', '=', True)], required=False)
    student_line_ids = fields.One2many('aps.assign.students.wizard.student.line', 'wizard_id', string='Students')
    assigned_by = fields.Many2one('aps.teacher', string='Assigned By', default=lambda self: self._default_assigned_by())
    custom_submission_name = fields.Char(string='Submission Name')
    url = fields.Char(string='URL', help='Optional URL override for the main assigned resource.')
    warning_message = fields.Char(string='Warning', compute='_compute_warning_message', store=False)
    submission_label = fields.Char(string='Submission Label', help='Identifier for grouping submissions, e.g., S1 Exam, Exam Prep, Homework')
    affected_resource_line_ids = fields.One2many('aps.assign.students.wizard.line', 'wizard_id', string='Affected Resources')
    
    allow_subject_editing = fields.Boolean(
        string='Allow Subject Editing',
        store=True
    )

    has_question = fields.Selection(HAS_QUESTION_SELECTION, string='Has Question', 
        default='no', 
        help='A resource can use the parent\'s question if set to "Use Parent". This applies ONLY to the top-level resource. ' \
        'Child resources will always use their own question setting.',
        required=True,
)
    question = fields.Html(string='Question')
    parent_question = fields.Html(string='Parent Question', store=False)

    has_answer = fields.Selection(HAS_ANSWER_SELECTION, string='Has Answer', 
        default='no', 
        help='Resources can include model answers to a question. A resource can use the parent\'s answer if set to "Use Parent".',
        required=True,
)
    answer = fields.Html(string='Answer', help='Model answer for the resource question.')    

    has_default_answer = fields.Boolean(
        string='Use Default Answer', 
        default=False, 
        help='Resources can include a default answer to a question. This is helpful if you wish to provide a template for students to fill in.',
        required=True,
)
    default_answer = fields.Html(string='Default Answer', help='Default answer template for the resource question.')    

    class_ids = fields.Many2many('aps.class', string='Classes')
    points_scale = fields.Integer(string='Points Scale', default=1, help='Scales the points allocated to the submission. This is useful for resources that are used in different contexts with different grading schemes.')
    notify_student = fields.Boolean(string='Notify Student', default=True, help='If enabled, students will receive a notification when they are assigned to the resource.')
    permit_resubmission = fields.Boolean(
        string='Permit Resubmission',
        default=True,
        help='Allow students to unsubmit or resubmit their submissions.',
    )
    exam_condition = fields.Selection([
        ('no', 'No'),
        ('yes', 'Yes'),
        ('yes_release_scores', 'Yes-Release Scores'),
    ], string='Exam Conditions', default='no')

    can_assign = fields.Boolean(string='Can Assign', compute='_compute_can_assign', store=False) # Helper field to enable/disable assign button based on whether any students and any resources are selected

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        resource = self.env['aps.resources'].browse(res.get('resource_id'))
        res['custom_submission_name'] = resource.display_name
        label = resource.display_name
        if res.get('date_assigned'):
            label += f' ({res["date_assigned"]})'
        res['submission_label'] = label        

        if res.get('date_assigned'):
            from datetime import timedelta
            res['date_due'] = res['date_assigned'] + self.env['aps.resources']._default_assignment_duration()

        # Copy any matching simple field values from the resource to the wizard defaults
        if resource and resource.exists():
            # Fields we should not copy or that are handled separately
            skip_fields = {
                'id', 'display_name', 'name', 'affected_resource_line_ids',
                'student_ids', 'submission_label', 'submission_order', 'assigned_by',
                'resource_id', 'warning_message', 'can_assign', 'parent_question',
                'parent_answer', 'time_assigned', 'due_status',
            }
            for fname in self._fields:
                if fname in skip_fields:
                    continue
                # respect requested fields_list if provided
                if fields_list and fname not in fields_list:
                    continue
                # only copy if the resource model has the field
                if fname in resource._fields:
                    try:
                        val = resource[fname]
                        # store into default dict
                        res[fname] = val
                    except Exception:
                        # guard against unexpected read/compute errors
                        continue

            # Auto-enable has_default_answer if any resource in the hierarchy has it set
            # (the loop above already copies from the top-level resource; this extends
            # the check to all descendants so the toggle activates even when only a child
            # resource carries a default answer)
            if not res.get('has_default_answer'):
                descendants = resource._get_all_descendants()
                if any(r.has_default_answer for r in descendants):
                    res['has_default_answer'] = True

    
        return res

    @api.onchange('has_question')
    def _onchange_has_question(self):
        if self.resource_id:
            if self.has_question == 'no':
                self.question = False
            elif self.has_question == 'yes':
                self.question = self.resource_id.question if self.resource_id.question else False
            elif self.has_question == 'hidden':
                self.question = self.resource_id.question if self.resource_id.question else False
            elif self.has_question == 'use_parent':
                self.question = self.resource_id._question_from_parent()

    @api.onchange('date_assigned')
    def _onchange_date_due(self):
        if self.date_assigned:
            from datetime import timedelta
            self.date_due = self.date_assigned + self.env['aps.resources']._default_assignment_duration()

    @api.onchange('custom_submission_name', 'date_assigned')
    def _onchange_custom_submission_name(self):
        base = self.custom_submission_name or self.resource_id.display_name or ''
        if self.date_assigned:
            self.submission_label = f'{base} ({self.date_assigned})'
        else:
            self.submission_label = base

    @api.depends('student_line_ids', 'affected_resource_line_ids')
    def _compute_can_assign(self):
        for rec in self:
            has_students = bool(rec.student_line_ids)
            has_selected_resources = any(line.selected for line in rec.affected_resource_line_ids)
            rec.can_assign = has_students and has_selected_resources

    @api.depends('custom_submission_name', 'resource_id', 'affected_resource_line_ids')
    def _compute_warning_message(self):
        for rec in self:
            if rec.custom_submission_name and rec.custom_submission_name != rec.resource_id.display_name:
                selected_resources_count = len(rec.affected_resource_line_ids.filtered(lambda l: l.selected))
                rec.warning_message = f'This applies to all {selected_resources_count} selected resources.'
            else:
                rec.warning_message = False

    def _build_student_lines(self, partners):
        """Build student_line_ids command list from a set of res.partner records,
        looking up weighted_result and last_result from the top-level task."""
        lines = []
        resource_id = self.resource_id.id if self.resource_id else False
        for partner in partners:
            task = False
            if resource_id:
                task = self.env['aps.resource.task'].search([
                    ('resource_id', '=', resource_id),
                    ('student_id', '=', partner.id),
                ], limit=1)
            lines.append((0, 0, {
                'student_id': partner.id,
                'weighted_result': task.weighted_result if task else 0.0,
                'last_result': task.last_result if task else 0.0,
            }))
        return lines

    @api.onchange('student_ids')
    def _onchange_student_ids_to_lines(self):
        """Sync student_line_ids whenever student_ids changes.
        Skips rebuild if lines already match (e.g. built explicitly by _onchange_class_ids)."""
        current_ids = set(self.student_ids.ids)
        line_ids = set(self.student_line_ids.mapped('student_id').ids)
        if current_ids and current_ids == line_ids:
            return
        self.student_line_ids = [(5, 0, 0)]
        if self.student_ids:
            self.student_line_ids = self._build_student_lines(self.student_ids)

    @api.onchange('student_line_ids')
    def _onchange_student_lines_to_ids(self):
        """Keep student_ids in sync when lines are added/removed directly in the list."""
        line_ids = self.student_line_ids.mapped('student_id').ids
        current_ids = self.student_ids.ids
        if set(line_ids) != set(current_ids):
            self.student_ids = line_ids or False

    @api.onchange('class_ids')
    def _onchange_class_ids(self):
        """Update student list when classes change"""
        if self.class_ids:
            # Find all students enrolled in the selected classes
            enrollments = self.env['aps.student.class'].search([
                ('state', '=', 'enrolled'),
                ('class_id', 'in', self.class_ids.ids),
            ])
            student_partners = enrollments.mapped('student_id.partner_id')
        else:
            student_partners = self.env['res.partner']

        self.student_ids = student_partners or False
        self.student_line_ids = [(5, 0, 0)]
        if student_partners:
            self.student_line_ids = self._build_student_lines(student_partners)

    @api.onchange('resource_id')
    def _onchange_resource_id(self):
        if self.resource_id:
            
            all_descendants = self.resource_id._get_all_descendants()
            lines = [(0, 0, {
                'resource_id': self.resource_id.id,
                'selected': self.resource_id.has_question in ['yes', 'hidden', 'use_parent'], # Pre-select top-level resource if it has a question or uses parent's question, otherwise leave unselected since it likely serves as a container for the child resources
                'sequence': 10,
            })]
            sequence = 20
            for descendant in all_descendants:
                selected = descendant.has_question in ['yes', 'hidden', 'use_parent'] # Pre-select resources that have a question or use parent's question, otherwise leave unselected since they likely serve as containers for their child resources
                lines.append((0, 0, {
                    'resource_id': descendant.id,
                    'parent_resource_id': self.resource_id.id,
                    'selected': selected,
                    'sequence': sequence,
                }))
                sequence += 10
            self.affected_resource_line_ids = lines
            # Refresh student line stats now that resource_id is known
            if self.student_ids:
                self.student_line_ids = [(5, 0, 0)]
                self.student_line_ids = self._build_student_lines(self.student_ids)

            # Default class_ids to current academic year classes matching the resource's subjects
            if self.resource_id.subjects:
                self.class_ids = self.env['aps.class'].search([
                    ('academic_year_id.is_current', '=', True),
                    ('subject_id', 'in', self.resource_id.subjects.ids),
                ])
            else:
                self.class_ids = False
        else:
            self.affected_resource_line_ids = False
            self.class_ids = False

    def _default_assigned_by(self):
        """Get the teacher record for the current user"""
        teacher = self.env['aps.teacher'].search(
            [('partner_id', '=', self.env.user.partner_id.id)], limit=1
        )
        return teacher.id if teacher else False

    def _get_initial_state_from_tags(self, resource):
        """Return the initial submission state based on special tags on the resource.

        Tag              → state value
        State:Finalised  → 'complete'
        State:Submitted  → 'submitted'
        (none)           → 'assigned'  (default)

        If both 'State:Finalised' and 'State:Submitted' are present,
        'State:Finalised' takes precedence.
        """
        tags = resource.tag_ids
        if tags.filtered(lambda t: t.name == 'State:Finalised'):
            return 'complete'
        if tags.filtered(lambda t: t.name == 'State:Submitted'):
            return 'submitted'
        return 'assigned'

    def action_assign_students(self):
        task_model = self.env['aps.resource.task']
        submission_model = self.env['aps.resource.submission']
        top_level_resource = self.resource_id
        # Get all resources to assign: selected resources from the list, ordered by sequence
        selected_resources = self.env['aps.resources']
        order = 1
        for line in self.affected_resource_line_ids.sorted('sequence'):
            if line.selected:
                selected_resources |= line.resource_id
                # Set order on the line for later use
                line.submission_order = order
                order += 1

        students = self.student_line_ids.mapped('student_id')
        student_ids = students.ids
        wizard_subjects = self.class_ids.mapped('subject_id')
        student_subjects = {}
        if len(wizard_subjects) >= 2:
            student_records = self.env['aps.student'].search([
                ('partner_id', 'in', student_ids),
            ])
            student_subjects = {
                student.partner_id.id: student.enrollment_ids.filtered(
                    lambda enrollment: enrollment.state == 'enrolled'
                ).mapped('class_id.subject_id')
                for student in student_records
            }

        # Resolve submission names for the entire tree using custom names
        top_name = self.custom_submission_name or None
        name_map = selected_resources._resolve_submission_names(
            top_level_resource, top_level_name=top_name,
        )

        selected_resource_ids = selected_resources.ids
        selected_resource_id_set = set(selected_resource_ids)
        selected_lines = {
            line.resource_id.id: line
            for line in self.affected_resource_line_ids
            if line.selected and line.resource_id.id in selected_resource_id_set
        }
        existing_tasks = task_model.search([
            ('resource_id', 'in', selected_resource_ids),
            ('student_id', 'in', student_ids),
        ])
        task_by_key = {
            (task.resource_id.id, task.student_id.id): task
            for task in existing_tasks
        }
        missing_task_values = []
        for resource in selected_resources:
            for student in students:
                if (resource.id, student.id) not in task_by_key:
                    missing_task_values.append({
                        'resource_id': resource.id,
                        'student_id': student.id,
                        'state': 'assigned',
                        'date_due': self.date_due,
                    })
        if missing_task_values:
            created_tasks = task_model.create(missing_task_values)
            task_by_key.update({
                (task.resource_id.id, task.student_id.id): task
                for task in created_tasks
            })

        submission_values = []
        for resource in selected_resources:
            # Find the order for this resource
            line = selected_lines.get(resource.id)
            submission_order = line.submission_order if line else 0
            # Submission name resolved by the tree-aware helper
            submission_name = name_map.get(resource.id, resource.name or '')

            # Set the question based on the resource's setting and the wizard's fields
            # If the resource is the top_level_resource, use the wizard's has_question and question field settings. 
            # Otherwise, use the resource's has_question and question.
            if resource == top_level_resource:
                # The question HTML field is already prefilled with the correct question based on the resource's has_question setting in the onchange of resource_id, 
                # so we can just use that value directly without needing to check the has_question field again here. 
                # This also allows the user to override the question for the top-level resource if they want to.
                has_question = self.has_question
                parent_question = question = self.question 
            else:
                has_question = resource.has_question
                question = resource.question
                parent_question = question  # use_parent: use this resource's own question field

            if has_question == 'no':
                use_question = False
            elif has_question == 'yes':
                use_question = question if question else False
            elif has_question == 'hidden':
                use_question = question if question else False
            elif has_question == 'use_parent':
                # Copy question from resource if not explicitly provided
                use_question = parent_question if parent_question else False

            # Determine initial submission state from resource tags
            initial_state = self._get_initial_state_from_tags(resource)

            for student in students:
                task = task_by_key[(resource.id, student.id)]
                # Derive subjects from the selected classes
                if len(wizard_subjects) < 2:
                    # If there is only one subject across selected classes then assume that is what should be
                    # assigned to the student regardless of what subjects they are currently taking.
                    assigned_subjects = wizard_subjects
                else:
                    # Intersect with wizard subjects
                    assigned_subjects = wizard_subjects & student_subjects.get(
                        student.id, self.env['aps.subject']
                    )
                # The wizard's custom_submission_name always determines the
                # top-level resource's submission name (it is pre-filled from
                # default_get and can be edited by the teacher).  Resource-level
                # custom names (aps.resource.custom.name) only apply to child
                # resources, never the top-level.
                if resource == top_level_resource and self.custom_submission_name:
                    submission_name_value = self.custom_submission_name
                else:
                    submission_name_value = submission_name
                # Each resource carries its own default_answer; use wizard fields
                # only for the top-level resource (where the teacher may have edited
                # them), and the resource's own fields for every child resource.
                if resource == top_level_resource:
                    use_default_answer = self.default_answer if self.has_default_answer and self.default_answer else False
                else:
                    use_default_answer = resource.default_answer if resource.has_default_answer and resource.default_answer else False
                # Create submission. Multiple submissions allowed per task.
                submission_values.append({
                    'task_id': task.id,
                    'assigned_by': self.assigned_by.id if self.assigned_by else False,
                    'submission_label': self.submission_label,
                    'submission_order': submission_order,
                    'submission_name': submission_name_value,
                    'url': self.url if resource == top_level_resource else False,
                    'date_assigned': self.date_assigned,
                    'time_assigned': self.time_assigned,
                    'date_due': self.date_due,
                    'allow_subject_editing': self.allow_subject_editing,
                    'permit_resubmission': self.permit_resubmission,
                    'exam_condition': self.exam_condition,
                    'state': initial_state,
                    'question': use_question,
                    'has_question': has_question,
                    'answer': use_default_answer,
                    'subjects': assigned_subjects.ids,
                    'points_scale': self.points_scale,
                    'notification_state': 'not_sent' if self.notify_student else 'skipped',
                })
        if submission_values:
            created_submissions = submission_model.create(submission_values)
            # Link each submission to its parent submission (nearest existing
            # ancestor within the same label group). Parent submissions were
            # created in the same batch, so a post-create pass is required.
            created_submissions._link_created_parent_submissions()
            status_groups = created_submissions.grouped(
                lambda submission: selected_lines[submission.resource_id.id].due_status
            )
            if any(status_groups):
                # Settle the computed values before applying the explicit status.
                created_submissions.flush_recordset(['due_status'])
                for due_status, submissions in status_groups.items():
                    if due_status:
                        submissions.write({'due_status': due_status})
                created_submissions.mapped('task_id')._update_state_from_submissions()
            
        return {'type': 'ir.actions.act_window_close'}