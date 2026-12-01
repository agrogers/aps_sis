from datetime import datetime
import json
import logging

from odoo import models, fields, api

_logger = logging.getLogger(__name__)


def _submission_sort_date(submission):
    """Return a consistent date value for ordering submissions.

    ``date_assigned`` is a Date field while ``create_date`` is a Datetime
    field.  Python cannot compare ``datetime.date`` and ``datetime.datetime``
    values when a recordset is sorted.
    """
    value = submission.date_assigned or submission.create_date
    if isinstance(value, datetime):
        value = value.date()
    return value or datetime.min.date()


class APSResourceTask(models.Model):
    _name = 'aps.resource.task'
    _description = 'APEX Task'
    _rec_name = 'display_name'
    
    _sql_constraints = [
        ('unique_resource_student', 'UNIQUE(resource_id, student_id)', 'This student is already assigned to this resource.'),
    ]

    display_name = fields.Char(compute='_compute_display_name', store=True)
    resource_id = fields.Many2one('aps.resources', string='Resource', required=True)
    subject_ids = fields.Many2many(related='resource_id.subjects', string='Subjects', readonly=True)
    student_id = fields.Many2one('res.partner', string='Student', domain=[('is_student', '=', True)], required=True)
    submission_count = fields.Integer(
        string='Attempts', 
        compute='_compute_submission_stats', store=True,
        help='The number of submissions made by the student for this task.')
    last_result = fields.Float(string='Last Result%', compute='_compute_submission_stats', store=True, default=None)
    avg_result = fields.Float(string='Average Result%', compute='_compute_submission_stats', store=True, default=None)
    weighted_result = fields.Float(string='Weighted Result%', compute='_compute_submission_stats', store=True, default=None)
    best_result = fields.Float(string='Best Result%', compute='_compute_submission_stats', store=True, default=None)
    avg_confidence_rating = fields.Float(
        string='Avg Confidence',
        compute='_compute_submission_stats',
        store=True,
        default=None,
        help='Average confidence rating across submissions where students provided one (1–5 scale).',
    )
    state = fields.Selection([
        ('created', 'Created'),
        ('assigned', 'Assigned'),
        ('reassigned', 'Reassigned'),
        ('due', 'Due'),
        ('early', 'Early'),
        ('on-time', 'On Time'),
        ('submitted', 'Submitted'),
        ('overdue', 'Overdue'),
        ('complete', 'Complete'),
        ('late', 'Late'),
    ], string='State', default='created')
    date_assigned = fields.Date(string='Date Assigned', compute='_compute_date_assigned', store=True)
    date_due = fields.Date(string='Due Date', compute='_compute_date_due', store=True)
    latest_submission_text = fields.Char(
        compute='_compute_latest_submission_data',
        store=True,
        string='Recent Submissions',
        help='The latest submission for this task based on the assignment date.'
    )
    submission_ids = fields.One2many('aps.resource.submission', 'task_id', string='Submissions')
    type_icon = fields.Image(
        string='Type Icon',
        compute="_compute_type_icon",
        store=True
    )
    is_current_user_faculty = fields.Boolean(compute='_compute_is_current_user_faculty')


    @api.depends()
    def _compute_is_current_user_faculty(self):
        teacher = self.env['aps.teacher'].search(
            [('partner_id', '=', self.env.user.partner_id.id)], limit=1
        )
        for record in self:
            record.is_current_user_faculty = bool(teacher)

    @api.depends('resource_id.type_id', 'resource_id.type_id.icon')
    def _compute_type_icon(self):
        # This is needed because without it the icon is never cached properly. 
        # That means there is a lot of annoying downloads on every page refresh.
        # It is duplicated in other models as well.
        self.fetch(['resource_id'])
        resources = self.mapped('resource_id')
        resources.fetch(['type_id'])
        resource_types = resources.mapped('type_id')
        resource_types.fetch(['icon'])

        tasks_by_type = {}
        for task in self:
            type_id = task.resource_id.type_id.id or False
            tasks_by_type.setdefault(type_id, self.browse())
            tasks_by_type[type_id] |= task

        for type_id, tasks in tasks_by_type.items():
            icon = self.env['aps.resource.types'].browse(type_id).icon if type_id else False
            tasks.type_icon = icon

    @api.depends('student_id', 'resource_id')
    def _compute_display_name(self):
        for rec in self:
            if rec.student_id and rec.resource_id:
                rec.display_name = f"{rec.student_id.name} - {rec.resource_id.name}"
            elif rec.student_id:
                rec.display_name = rec.student_id.name
            elif rec.resource_id:
                rec.display_name = rec.resource_id.name
            else:
                rec.display_name = "New Task"

    @api.model_create_multi
    def create(self, vals_list):
        """Override create to ensure proper record creation"""
        records = super().create(vals_list)
        return records

    def write(self, vals):
        """Override write to ensure proper updates"""
        result = super().write(vals)
        return result

    def _update_state_from_submissions(self):
        """Update task state based on submission states.
        
        Priority order:
        1. Overdue — if any submission is overdue (assigned + due_status == 'late')
        2. Assigned — if any submission is still in 'assigned' state
        3. Otherwise use the due_status of the most recent submission:
           - 'late' on submission → 'late' on task
           - 'not_submitted' on submission → 'overdue' on task
           - 'complete'/'submitted' submission → map to task state
        """
        for task in self:
            if not task.submission_ids:
                continue

            submissions = task.submission_ids

            # 1. Overdue: any submission that is assigned but past due
            if any(s.state == 'assigned' and s.due_status == 'late' for s in submissions):
                new_state = 'overdue'

            # 2. Assigned: any submission still in assigned state (not yet overdue)
            elif any(s.state == 'assigned' for s in submissions):
                new_state = 'assigned'

            # 3. All submissions are submitted/complete — use the most recent
            else:
                most_recent = submissions.sorted(
                    _submission_sort_date,
                    reverse=True
                )[:1]
                new_state = (
                    most_recent.state
                    if most_recent.due_status == 'locked'
                    else most_recent.due_status
                )
                if new_state == 'not_submitted':
                    new_state = 'overdue'

            if task.state != new_state:
                task.state = new_state

    @api.depends('submission_ids', 'submission_ids.date_assigned', 'submission_ids.create_date', 'submission_ids.state', 'submission_ids.result_percent', 'submission_ids.confidence_rating')
    def _compute_submission_stats(self):
        for rec in self:
            submissions = rec.submission_ids.filtered(lambda a: a.state in ['submitted', 'complete'] and a.score != -0.01).sorted(_submission_sort_date)
            rec.submission_count = len(submissions)
            if submissions:
                scores = submissions.mapped('result_percent')
                rec.last_result = scores[-1] if scores else False
                rec.avg_result = round(sum(scores) / len(scores), 2) if scores else False
                rec.best_result = max(scores) if scores else False
                
                # Calculate weighted result using last 10 submissions
                # Most recent gets highest weight (n, n-1, n-2, ..., 1)
                last_submissions = submissions[-10:]  # Get last 10 submissions
                if last_submissions:
                    weighted_sum = 0.0
                    weight_total = 0
                    num_submissions = len(last_submissions)
                    
                    for idx, submission in enumerate(last_submissions):
                        weight = idx + 1  # Weight: 1 for oldest, 2, 3, ..., n for most recent
                        weighted_sum += submission.result_percent * weight
                        weight_total += weight
                    
                    rec.weighted_result = round(weighted_sum / weight_total, 2) if weight_total > 0 else False
                else:
                    rec.weighted_result = False

                # Average confidence rating (exclude '0' = not set)
                rated_submissions = submissions.filtered(lambda s: s.confidence_rating and s.confidence_rating != '0')
                if rated_submissions:
                    ratings = [int(s.confidence_rating) for s in rated_submissions]
                    rec.avg_confidence_rating = round(sum(ratings) / len(rated_submissions), 2)
                else:
                    rec.avg_confidence_rating = False
            else:
                rec.last_result = False
                rec.avg_result = False
                rec.weighted_result = False
                rec.best_result = False
                rec.avg_confidence_rating = False

    @api.depends('submission_ids.date_due', 'submission_ids.state')
    def _compute_date_due(self):
        for rec in self:
            # Get the earliest submission date for assigned tasks. If all tasks are complete, keep date_due as is.
            submitted_dates = rec.submission_ids.filtered(lambda s: s.state=='assigned' and s.date_due).mapped('date_due')
            if submitted_dates:
                rec.date_due = min(submitted_dates)

    @api.depends('submission_ids.date_assigned', 'submission_ids.state')
    def _compute_date_assigned(self):
        for rec in self:
            # Get the earliest submission assignment date
            assigned_dates = rec.submission_ids.filtered(lambda s: s.state=='assigned' and s.date_assigned).mapped('date_assigned')
            if assigned_dates:
                rec.date_assigned = min(assigned_dates)

    @api.depends('submission_ids', 'submission_ids.date_assigned', 'submission_ids.create_date', 'submission_ids.state', 'submission_ids.result_percent')
    def _compute_latest_submission_data(self):
        for rec in self:
            # Skip computation for unsaved records to avoid interference
            if not rec.id:
                rec.latest_submission_text = json.dumps({'pills': []})
                continue
                
            # Get last 3 submissions, most recent first
            # The most recent are first because they are the ones that the user is most likely to want to see.
            # This looks weird though when there are a lot of submission created for far distant dates.
            submissions = rec.submission_ids.filtered(lambda s: s.submission_active).sorted(_submission_sort_date, reverse=True)[:3]
            
            pills = []
            state_colors = {
                'complete': 'success',
                'submitted': 'info',
                'assigned': 'secondary',
                'incomplete': 'secondary',
            }
            
            for sub in submissions:
                # Skip unsaved submissions
                if not sub.id:
                    continue
                    
                color = "border-0 bg-" + state_colors.get(sub.state, 'secondary') 
                if sub.state=='assigned' and sub.due_status == 'late':
                    color = "border-0 bg-danger"
                if sub.date_assigned:
                    date_str = f"{sub.date_assigned.day} {sub.date_assigned.strftime('%b %y')}"
                else:
                    date_str = 'No date'
                score_str = ""
                if sub.score != -0.01 and sub.out_of_marks != -0.01:
                    # Format numbers to show decimals only when needed
                    score_fmt = f"{sub.score:g}" if sub.score == int(sub.score) else f"{sub.score:.1f}"
                    marks_fmt = f"{sub.out_of_marks:g}" if sub.out_of_marks == int(sub.out_of_marks) else f"{sub.out_of_marks:.1f}"
                    score_str = f"{score_fmt}/{marks_fmt}"
                text = f"{date_str}: {score_str}" if score_str else date_str
                pills.append({
                    'type': 'submission',
                    'id': int(sub.id),
                    'res_model': 'aps.resource.submission',
                    'color': color,
                    'text': text,
                })
            
            # Add task pill - only if record is saved
            pills.append({
                'type': 'task',
                'id': int(rec.id),
                'res_model': rec._name,
                'color': 'border border-dark',
                'text': f'All ({len(rec.submission_ids)})',
            })
            
            rec.latest_submission_text = json.dumps({'pills': pills})

    @api.model
    def get_progress_data(self, task_id):
        """
        Returns progress data for the image_result widget.
        Returns weighted_result and up to 10 most recent submission result_percent values.
        """
        task = self.browse(task_id)
        if not task.exists():
            return {
                'weighted_result': 0,
                'submission_results': [],
            }
        
        # Get the 10 most recent submissions ordered by date_assigned desc
        # Exclude submissions with negative result_percent or score of -0.01
        submissions = task.submission_ids.filtered(
            lambda s: (s.result_percent or 0) >= 0 and s.score != -0.01 
        ).sorted(key=lambda s: s.date_assigned or '', reverse=True)[:10]
        
        return {
            'weighted_result': task.weighted_result or 0,
            'submission_results': [s.result_percent or 0 for s in submissions],
        }

    @api.model
    def get_progress_data_by_resource(self, resource_id, student_id):
        """
        Returns progress data for a task matching the given resource_id and student_id.
        Used by the resource_links widget when show_results option is enabled.
        """
        task = self.search([
            ('resource_id', '=', resource_id),
            ('student_id', '=', student_id)
        ], limit=1)
        
        if not task:
            return {
                'weighted_result': 0,
                'submission_results': [],
            }
        
        return self.get_progress_data(task.id)

    def action_create_submission(self):
        self.ensure_one()
        teacher = self.env['aps.teacher'].search(
            [('partner_id', '=', self.env.user.partner_id.id)], limit=1
        )
        return {
            'type': 'ir.actions.act_window',
            'name': 'Create Submission',
            'res_model': 'aps.resource.submission',
            'view_mode': 'form',
            'view_id': self.env.ref('aps_sis.view_aps_resource_submission_form').id,
            'context': {
                'default_task_id': self.id,
                'default_resource_id': self.resource_id.id,
                'default_assigned_by': teacher.id if teacher else False,
                'default_date_assigned': fields.Date.today(),
                'form_view_initial_mode': 'edit',
            },
            'target': 'current',
        }

    def _update_progress_from_quizzes(self):
        """Recalculate progress submissions from Progress Quiz tasks.

        For each affected (student, subject) pair:
        1. Find ALL tasks whose resource carries the "Progress Quiz" tag.
        2. Sum contributions: weighted_result / 90 * resource.weight / 100.
           (90 % is treated as full marks for a single quiz.)
        3. Find the "Progress"-type resource that shares the same subject.
        4. Create or update today's submission on that resource so that only
           one entry per day exists.
        """
        quiz_tag = self.env['aps.resource.tags'].search(
            [('name', '=', 'Progress Quiz')], limit=1,
        )
        if not quiz_tag:
            return

        # Collect unique (student, subject) pairs from the triggering tasks
        student_subject_pairs = set()
        for task in self:
            for subject in task.resource_id.subjects:
                student_subject_pairs.add((task.student_id.id, subject.id))

        if not student_subject_pairs:
            return

        today = fields.Date.today()
        Submission = self.env['aps.resource.submission']
        Task = self.env['aps.resource.task']

        for student_id, subject_id in student_subject_pairs:
            # All Progress-Quiz tasks for this student & subject
            quiz_tasks = Task.search([
                ('student_id', '=', student_id),
                ('resource_id.tag_ids', 'in', quiz_tag.ids),
                ('resource_id.subjects', 'in', [subject_id]),
            ])

            total_contribution = 0.0
            for qt in quiz_tasks:
                if not qt.weighted_result:
                    continue
                
                weight = qt.resource_id.weight or 0.0
                total_contribution += (qt.weighted_result / 90.0) * (weight / 100.0)

            # Convert fraction → percentage, cap at 100
            progress_percent = min(round(total_contribution * 100, 2), 100.0)

            # Locate the Progress-type resource for this subject
            progress_resource = self.env['aps.resources'].search([
                ('type_id.name', 'ilike', 'Progress'),
                ('subjects', 'in', [subject_id]),
            ], limit=1)
            if not progress_resource:
                _logger.debug(
                    'No Progress resource for subject %s — skipping quiz→progress update.',
                    subject_id,
                )
                continue

            # Find or create the student's task on the Progress resource
            progress_task = Task.search([
                ('resource_id', '=', progress_resource.id),
                ('student_id', '=', student_id),
            ], limit=1)
            if not progress_task:
                progress_task = Task.create({
                    'resource_id': progress_resource.id,
                    'student_id': student_id,
                })

            # Find today's submission (avoid duplicates per day)
            progress_sub = Submission.search([
                ('task_id', '=', progress_task.id),
                ('date_submitted', '=', today),
            ], limit=1)

            out_of_marks = progress_resource.marks or 100.0

            if progress_sub:
                progress_sub.write({
                    'score': round(progress_percent * out_of_marks / 100, 2),  # This is redundant (should always be 100) but explicit for clarity
                    'out_of_marks': out_of_marks,
                    'state': 'complete',
                    'auto_score': False,
                })
            else:
                Submission.create({
                    'task_id': progress_task.id,
                    'date_assigned': today,
                    'date_submitted': today,
                    'state': 'complete',
                    'score': round(progress_percent * out_of_marks / 100, 2),
                    'out_of_marks': out_of_marks,
                    'subjects': [(6, 0, [subject_id])],
                    'submission_active': True,
                    'auto_score': False,
                })