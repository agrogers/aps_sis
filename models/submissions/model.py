from datetime import datetime, time, timedelta
import re

import pytz
from odoo import SUPERUSER_ID, models, fields, api, _
from ..resources.model import HAS_QUESTION_SELECTION
from odoo.exceptions import AccessError, UserError
import logging

_logger = logging.getLogger(__name__)
sentinel_zero = -0.01
_SKIP_AUTO_MARK_REVIEWED_CTX = 'aps_skip_auto_mark_reviewed'

class APSResourceSubmission(models.Model):
    _name = 'aps.resource.submission'
    _description = 'APEX Submission'
    _rec_name = 'display_name'
    _inherit = ['mail.thread', 'mail.activity.mixin']

    def _refresh_weekly_submission_results(self, date_ranges=None):
        students = self.mapped('student_id')
        if date_ranges is not None:
            students = students.filtered(lambda student: student.id in date_ranges)
        result_model = self.env['aps.weekly.submission.result'].sudo()
        for student in students:
            date_range = (date_ranges or {}).get(student.id)
            result_model.rebuild_for_student(
                student.id,
                date_range[0] if date_range else False,
                date_range[1] if date_range else False,
            )

    def _weekly_submission_date_ranges(self):
        ranges = {}
        for submission in self:
            if not submission.student_id or not submission.date_submitted:
                continue
            student_id = submission.student_id.id
            current = ranges.get(student_id)
            if not current:
                ranges[student_id] = [submission.date_submitted, submission.date_submitted]
            else:
                current[0] = min(current[0], submission.date_submitted)
                current[1] = max(current[1], submission.date_submitted)
        return ranges

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        records._refresh_weekly_submission_results(records._weekly_submission_date_ranges())
        return records

    @api.returns('mail.message', lambda value: value.id)
    def message_post(self, *args, **kwargs):
        message = super().message_post(*args, **kwargs)
        if (
            kwargs.get('message_type') in ('comment', 'email')
            and not kwargs.get('tracking_value_ids')
            and not self.env.context.get(_SKIP_AUTO_MARK_REVIEWED_CTX)
            and self._get_current_faculty()
        ):
            self.with_context(**{_SKIP_AUTO_MARK_REVIEWED_CTX: True}).action_mark_reviewed()
        return message

    def write(self, vals):
        self._check_student_submission_unlocked()
        tracked = {
            'state', 'score', 'out_of_marks', 'date_submitted',
            'task_id', 'subjects',
        }
        before_ranges = self._weekly_submission_date_ranges()
        students_before = self.mapped('student_id')
        result = super().write(vals)
        if tracked.intersection(vals):
            result_model = self.env['aps.weekly.submission.result'].sudo()
            after_ranges = self._weekly_submission_date_ranges()
            date_ranges = dict(before_ranges)
            for student_id, current in after_ranges.items():
                previous = date_ranges.get(student_id)
                if previous:
                    previous[0] = min(previous[0], current[0])
                    previous[1] = max(previous[1], current[1])
                else:
                    date_ranges[student_id] = current
            for student in students_before | self.mapped('student_id'):
                date_range = date_ranges.get(student.id)
                result_model.rebuild_for_student(
                    student.id,
                    date_range[0] if date_range else False,
                    date_range[1] if date_range else False,
                )
        return result

    def _check_student_submission_unlocked(self):
        user = self.env.user
        if not user.has_group('aps_sis.group_aps_student'):
            return
        locked_submissions = self.filtered(
            lambda submission: (
                submission.student_id == user.partner_id
                and submission.due_status == 'locked'
            )
        )
        if locked_submissions:
            raise AccessError(_('This submission is locked and cannot be changed by the student.'))

    def copy(self, default=None):
        self._check_student_submission_unlocked()
        return super().copy(default)

    def _is_student_created_by_owner(self):
        self.ensure_one()
        return bool(
                self.student_id
                and self.student_id.is_student
                and self.create_uid.partner_id == self.student_id
        )

    def action_delete_self_created_submission(self):
        self.ensure_one()
        self._check_student_submission_unlocked()
        user = self.env.user
        if (
                not user.has_group('aps_sis.group_aps_student')
                or not user.partner_id.is_student
                or self.state != 'assigned'
                or self.student_id != user.partner_id
                or self.create_uid != user
                or not self._is_student_created_by_owner()
        ):
                raise AccessError(
                    _('You can only delete your own assigned submissions created by you.')
                )

        self.sudo().unlink()
        return self.env['ir.actions.act_window']._for_xml_id(
                'aps_sis.action_aps_resource_submissions_for_students'
        )

    def unlink(self):
        self._check_student_submission_unlocked()
        students = self.mapped('student_id')
        date_ranges = self._weekly_submission_date_ranges()
        result = super().unlink()
        result_model = self.env['aps.weekly.submission.result'].sudo()
        for student in students:
            date_range = date_ranges.get(student.id)
            result_model.rebuild_for_student(
                student.id,
                date_range[0] if date_range else False,
                date_range[1] if date_range else False,
            )
        return result
    
    display_name = fields.Char(
        compute='_compute_display_name', store=True,
        help='The submission name'
        )
    submission_name = fields.Char(
        string='Submission Name',
    )
    submission_name_normalized = fields.Char(
        string='Submission Name (Searchable)',
        compute='_compute_submission_name_normalized',
        store=True,
        help='Arrow characters replaced with > to allow plain-text searching.'
    )
    task_id = fields.Many2one('aps.resource.task', string='Task', required=True)
    resource_id = fields.Many2one('aps.resources', string='Resource', related='task_id.resource_id')
    type_id = fields.Many2one(
        'aps.resource.types',
        string='Resource Type',
        related='resource_id.type_id',
        readonly=True,
        store=True,
    )
    subject_categories = fields.Many2many(
        'aps.subject.category',
        'aps_submission_subject_category_rel',
        'submission_id',
        'category_id',
        string='Subject Categories',
        compute='_compute_subject_categories',
        readonly=True,
        store=True,
    )
    url = fields.Char(
        string='URL',
        tracking=True,
        help='Optional submission-specific URL override for the main assigned resource.'
    )
    subjects = fields.Many2many('aps.subject', string='Subjects')
    student_id = fields.Many2one('res.partner', string='Student', related='task_id.student_id')
    assigned_by = fields.Many2one('aps.teacher', string='Assigned By', default=lambda self: self._default_assigned_by())
    submission_label = fields.Char(
        string='Label',
        help='Identifier for grouping submissions, e.g., S1 Exam, Exam Prep, Homework .'
    )
    submission_order = fields.Integer(string='Submission Order')
    state = fields.Selection([
        ('assigned', 'Assigned'),
        ('submitted', 'Submitted'),
        ('complete', 'Finalised'),  # Leave the underlying value as 'complete' for easier sync with task state 
        ], string='State', default='assigned', 
        tracking=True,
        required=True)
    exam_condition = fields.Selection([
        ('no', 'No'),
        ('yes', 'Yes'),
        ('yes_release_scores', 'Yes-Release Scores'),
    ], string='Exam Conditions', default='no', tracking=True)
    is_exam_condition_active = fields.Boolean(
        string='Exam Conditions Active',
        compute='_compute_is_exam_condition_active',
    )
    permit_resubmission = fields.Boolean(
        string='Permit Resubmission',
        default=True,
        help='Allow students to unsubmit or resubmit this submission.',
    )
    progress = fields.Float(
        string='Progress %',
        default=0.0,
        digits=(5, 1),
        help='0 for assigned, 100 for submitted/finalised. Used by Course Explorer for student progress tracking.',
    )
    is_course_explorer = fields.Boolean(
        string='Course Explorer',
        default=False,
        index=True,
        help='Identifies submissions created for Course Explorer progress tracking.',
    )
    date_assigned = fields.Date(
        string='Date Assigned',
        default=fields.Date.today)
    time_assigned = fields.Float(
        string='Time Assigned',
        help='The specific time when this submission should become active as a decimal (e.g., 14.5 = 14:30). If not set, the submission becomes active at midnight on the assigned date.')
    date_submitted = fields.Date(
        string='Date Submitted', 
        help='The date when the submission was made by the student.',
        tracking=True)
    time_submitted = fields.Datetime(
        string='Time Submitted',
        readonly=True,
        copy=False,
        help='The latest time the student submitted this record.',
    )
    date_completed = fields.Date(
        string='Date Finalised', 
        help='The date when the submission was marked as finalised by the teacher. Submissions may be rejected.',
        tracking=True)
    date_due = fields.Date(string='Due Date', tracking=True)
    score = fields.Float(string='Score', digits=(16, 2), tracking=True, default=sentinel_zero)
    out_of_marks = fields.Float(string='Out of Marks', digits=(16, 1), store=True, tracking=True)
    out_of = fields.Integer(
        string='Out Of',
        compute='_compute_out_of',
        store=True,
    )
    result_percent = fields.Integer(string='Result %', compute='_compute_result_percent', store=True, tracking=True)
    due_status = fields.Selection([
        ('late', 'Late'),
        ('on-time', 'On Time'),
        ('early', 'Early'),
        ('not_submitted', 'Not Submitted'),
        ('locked', 'Locked'),
    ], string='Due Status', compute='_compute_due_status', store=True)
    days_till_due = fields.Integer(compute='_compute_days_till_due', store=True)  # creates a class used to highlight records when they are nearing their due date
    actual_duration = fields.Float(string='Actual Duration (hours)', digits=(16, 1))
    feedback = fields.Html(string='Feedback')
    has_answer = fields.Selection(string='Has Answer', related='resource_id.has_answer', readonly=True, store=True)
    answer = fields.Html(string='Answer')
    answer_word_count = fields.Integer(
        string='Word Count',
        compute='_compute_answer_word_count',
        store=True,
        help='Number of words in the student answer (HTML tags stripped).',
    )
    has_feedback = fields.Boolean(string='Has Feedback', compute='_compute_has_feedback', store=True)
    has_ai_feedback = fields.Boolean(string='Has AI Feedback', compute='_compute_has_ai_feedback', store=True,
        help='True when submission has feedback and the resource uses AI (ai_action != "none")')
    reviewed_by = fields.Many2many(
        'aps.teacher',
        'aps_submission_reviewed_by_rel',
        'submission_id',
        'faculty_id',
        string='Reviewed By',
        tracking=True,
    )
    review_requested_by = fields.Many2many(
        'aps.teacher',
        'aps_submission_review_request_rel',
        'submission_id',
        'faculty_id',
        string='Review Requested By',
        help='Faculty members who have been requested to review this submission.',
        tracking=True,
    )
    is_current_user_faculty = fields.Boolean(compute='_compute_is_current_user_faculty')
    is_current_user_reviewed = fields.Boolean(compute='_compute_is_current_user_reviewed')
    can_student_delete = fields.Boolean(compute='_compute_can_student_delete')
    model_answer = fields.Html(
        string='Model Answer',
        related='resource_id.answer',
        readonly=True,
        help='The model answer from the associated resource for comparison.'
    )
    model_answer_is_notes = fields.Boolean(
        string='Model Answer Is Notes',
        compute='_compute_model_answer_is_notes',
        store=False
    )
    has_question = fields.Selection(HAS_QUESTION_SELECTION, string='Has Question', 
        default='no', 
        help='A resource can use the parent\'s question if set to "Use Parent".',
        required=True,
        tracking=True)
    question = fields.Html(
        string='Question',
        help='The question from the associated resource.'
    )
    show_answer_and_question_side_by_side = fields.Boolean(
        string='Show answer and question side-by-side',
        compute='_compute_show_answer_and_question_side_by_side',
        inverse='_inverse_show_answer_and_question_side_by_side',
    )
    supporting_resources_buttons = fields.Json(
        string='Links',
        compute='_compute_supporting_resources_buttons',
        help='Links to resources associated with this submission (e.g., main resource and supporting resources).'
    )
    resource_notes = fields.Html(
        string='Notes',
        related='resource_id.notes',
        readonly=True,
        help='Notes from the associated resource.'
    )
    resource_has_notes = fields.Selection(
        string='Has Notes',
        related='resource_id.has_notes',
        readonly=True,
    )
    type_icon = fields.Image(
        string='Type Icon',
        compute="_compute_type_icon",
        store=True
    )
    subject_icons = fields.Image(
        string='Subject Icon',
        compute='_compute_subject_icons',
        help='Icon for the first subject associated with the resource',
        store=True,
    )
    submission_active = fields.Boolean(string='Active', compute="_compute_submission_active", default=False, store=True, 
        help='Indicates whether the submission is active and so visible to the student based on the assigned date. A submission becomes active when the assigned date is today or in the past.')
    active_datetime = fields.Datetime(string='Active Since', compute='_compute_active_datetime', store=True, help='The datetime when the submission became active. Used to trigger notifications for new active submissions.')
    notified_active = fields.Boolean(
        string='Notified',
        default=lambda self: not self.env.user.has_group('aps_sis.group_aps_teacher'),
        help='Indicates whether the user has been notified that this submission is active. Defaults to False for teachers and True for others.'
    )
    notification_state = fields.Selection(required=True, default='skipped', 
        selection= [('not_sent', 'Not Sent'), ('sent', 'Sent'), ('posted','Posted'), ('failed', 'Failed'), ('skipped', 'Skipped')], 
        string='Notification State', 
        help="Tracks the state of notifications for this submission. 'Not Sent' will allow the automated notification " \
        "process to attempt sending a notification. 'Sent' indicates an email has been sent while 'Posted' indicates that an Odoo message has been logged. " \
        "'Skipped' is the default for submissions that are not eligible for notifications and will be ignored by the notification process.")   
    allow_subject_editing = fields.Boolean(
        string='Allow Subject Editing',
        default=False,
        help='If enabled, users can edit the subjects associated with this resource. This is useful for resources that are shared across multiple subjects, where the subject association may need to be customized at the submission level.',
    )
    points_scale = fields.Integer(string='Points Scale', default=0)  # I need to save this here because the scale changes depending on how the resource is being used. End of semester exmams the point scale is not used. Non enforced work is.
    points = fields.Integer(
        string='Points', compute='_compute_points', store=True, 
        help='The points allocated to this submission.')
    default_notebook_page_per_user = fields.Json(
        help="Used by the system to manage default pages.",
        default=dict,
        )
    auto_score = fields.Boolean(
        string='Auto Score',
        default=True,
        help='If True, the score and answer summary are automatically calculated from child '
             'resource scores. Set to False when the score has been manually entered by a user. It does not apply to AI marking.',
        tracking=True,
    )
    confidence_rating = fields.Selection(
        selection=[
            ('0', 'Not set'),
            ('1', 'Low'),
            ('2', 'Medium'),
            ('3', 'High'),
        ],
        string='Confidence Rating',
        default='0',
        help='Student\'s self-assessed confidence for this task on a scale of 1–3 stars. '
             '0 means not set and is excluded from averages.',
    )
    parent_submission_id = fields.Many2one(
        'aps.resource.submission',
        string='Parent Submission',
        index=True,
        help='The initiating resource submission for the same student when assigned together. '
             'If that resource was not assigned, the nearest existing ancestor '
             'submission is used instead.',
    )

# region - Computed Fields

    @api.depends('resource_id', 'resource_id.subject_categories')
    def _compute_subject_categories(self):
        for record in self:
            record.subject_categories = [(6, 0, record.resource_id.sudo().subject_categories.ids)]

    @api.depends('date_submitted', 'date_due', 'state', 'points_scale')
    def _compute_points(self):
        for record in self:
            if record.state in ['complete', 'submitted'] and record.date_submitted:
                if not record.date_due:
                    points = 1  # on time if no due date. This means that the user has chosen to resubmit something. Set the points low so they can't easily resubmit multiple times to farm points but still give them some points for resubmitting. 
                else:
                    days_from_due_date = record.date_submitted - record.date_due
                    days_diff = days_from_due_date.days
                    
                    if days_diff > 2:  # very late (more than 2 days after due)
                        points = 1
                    elif days_diff > 0:  # late (1-2 days after due)
                        points = 2
                    elif days_diff >= -1:  # on time (on due date or 1 day early)
                        points = 3
                    elif days_diff >= -2:  # early (2 days early)
                        points = 4
                    else:  # very early (more than 2 days early)
                        points = 5

                record.points = int(points * record.points_scale)
            else:
                record.points = 0

    @api.depends(
        'resource_id.supporting_resources_buttons',
        'resource_id.supporting_resource_ids.tag_ids.name',
        'url',
        'exam_condition',
        'state',
        'is_exam_condition_active',
    )
    def _compute_supporting_resources_buttons(self):
        for record in self:
            links = record.resource_id.sudo().supporting_resources_buttons or []
            if record.is_exam_condition_active:
                hidden_resource_ids = {
                    resource.id
                    for resource in record.resource_id.supporting_resource_ids
                    if any(tag.name.strip().casefold() == 'hide in exams' for tag in resource.tag_ids)
                }
                links = [
                    link for link in links
                    if link.get('is_main') or link.get('id') not in hidden_resource_ids
                ]
            if record.url:
                overridden_links = []
                for link in links:
                    updated_link = dict(link)
                    if updated_link.get('is_main'):
                        updated_link['url'] = record.url
                    overridden_links.append(updated_link)
                record.supporting_resources_buttons = overridden_links
            else:
                record.supporting_resources_buttons = links

    @api.depends('exam_condition', 'state')
    def _compute_is_exam_condition_active(self):
        for record in self:
            record.is_exam_condition_active = (
                record.exam_condition == 'yes'
                and record.state != 'complete'
                and not record.is_current_user_faculty
            )

    @api.depends('type_id', 'type_id.icon')
    def _compute_type_icon(self):
        # Depends on the stored type_id (not resource_id) to avoid traversing
        # aps.resources during recompute, which would trigger resource access rules
        # and fail for teachers who can see submissions across all subjects.
        self.fetch(['type_id'])
        resource_types = self.mapped('type_id')
        resource_types.fetch(['icon'])

        submissions_by_type = {}
        for submission in self:
            type_id = submission.type_id.id or False
            submissions_by_type.setdefault(type_id, self.browse())
            submissions_by_type[type_id] |= submission

        for type_id, submissions in submissions_by_type.items():
            icon = self.env['aps.resource.types'].browse(type_id).icon if type_id else False
            submissions.type_icon = icon

    @api.depends('subjects', 'subjects.icon')
    def _compute_subject_icons(self):
        # Create a clean Environment executing strictly under SUPERUSER
        # Without the SUPERUSER environment, non-admin users might face SVG sanitization issues when accessing subject icons.
        sudo_env = self.env(user=SUPERUSER_ID)

        self.fetch(['subjects'])
        submissions_by_subject = {}
        for submission in self:
            subject_id = submission.subjects[:1].id or False
            submissions_by_subject.setdefault(subject_id, self.browse())
            submissions_by_subject[subject_id] |= submission

        subjects = self.env['aps.subject'].browse([
            subject_id for subject_id in submissions_by_subject if subject_id
        ])
        subjects.fetch(['icon'])

        for subject_id, submissions in submissions_by_subject.items():
            icon = self.env['aps.subject'].browse(subject_id).icon if subject_id else False
            # Writing as SUPERUSER bypasses non-admin SVG sanitization.
            submissions.with_env(sudo_env).subject_icons = icon
    

    @api.depends('date_due','state')
    def _compute_days_till_due(self):
        today = fields.Date.today()
        for record in self:
            if not record.date_due or record.state != 'assigned':
                record.days_till_due = 999  # Arbitrary large number for no due date, essentially "not due"
                continue
            
            record.days_till_due = (record.date_due - today).days

    @api.depends('date_assigned', 'time_assigned')
    def _compute_submission_active(self):
        # There are problems with the way Odoo handles timezones and datetimes. Odoo stores datetimes in UTC 
        # and converts to local time based on the user's timezone. 
        # However, for the purpose of activating submissions based on the assigned date and time, 
        # we want to use a fixed timezone (Myanmar) regardless of the user's actual timezone. 
        # This is because the activation of submissions should be consistent for all users based on Myanmar local time.
        
        # I would prefer to filter records in the cron itself but I cant. I could filter just for non-active records
        # but that would cause problems with records that need to be deactivated when the assigned date is in the future. So instead I fetch all records that could possibly be active or inactive based on the assigned date and then filter them in Python. This is not ideal but it is necessary due to the limitations of Odoo's timezone handling and the need for consistent activation based on Myanmar local time.
        # Having two separate cron jobs for activation and deactivation would improve things because I can run the activaiton cron every minute and the deactivation cron every hour for example. But for simplicity I will keep it as one cron job that runs every 15 minutes and checks for both activation and deactivation candidates.
        
        # Hardcoded timezone for Myanmar (UTC+6:30, no DST) / this needs to be changed to use the TZ of the user who created the record or the server action
        FIXED_TZ_NAME = 'Asia/Yangon'
        tz = pytz.timezone(FIXED_TZ_NAME)

        # Current time in UTC (what Odoo uses internally)
        now_utc = fields.Datetime.now()

        # Current local time/date in Myanmar timezone (for domain filtering)
        now_local = now_utc.astimezone(tz)
        today_local = now_local.date()
        today_str = today_local.strftime('%Y-%m-%d')

        # Fetch only potential candidates based on date in Myanmar local time
        candidates_domain = [
            '|',
            '&', ('submission_active', '=', False), ('date_assigned', '<=', today_str),
            '&', ('submission_active', '=', True),
                 '|', ('date_assigned', '=', False), ('date_assigned', '>', today_str),
        ]

        candidates = self.search(candidates_domain)

        to_activate = self.env['aps.resource.submission']
        to_deactivate = self.env['aps.resource.submission']

        for record in candidates:
            if record.submission_active:
                # Already active → deactivate if date is future or missing
                to_deactivate |= record
                continue

            # Activation candidates (inactive)
            if not record.date_assigned:
                continue  # no date → skip or handle separately

            # Interpret date_assigned + time_assigned as local Myanmar time
            local_date = fields.Date.from_string(record.date_assigned)

            if not record.time_assigned or record.time_assigned == 0:
                # No time specified → activate at 00:00 Myanmar time
                local_dt_naive = datetime.combine(local_date, time(0, 0))
            else:
                # time_assigned is float hours (e.g. 13.5 → 13:30)
                hours = int(record.time_assigned)
                minutes = int((record.time_assigned - hours) * 60)
                local_dt_naive = datetime.combine(local_date, time(hours, minutes))

            # Make it timezone-aware (assume input was meant in Myanmar local time)
            local_dt_aware = tz.localize(local_dt_naive, is_dst=None)  # is_dst=None raises error on ambiguous times (rare)

            # Convert to naive UTC datetime for comparison with Odoo's now_utc
            assign_utc = local_dt_aware.astimezone(pytz.UTC).replace(tzinfo=None)

            # Activate if current UTC time has passed the assigned UTC time
            if now_utc >= assign_utc:
                to_activate |= record

        # Apply batch updates
        if to_activate:
            to_activate.write({'submission_active': True})
        if to_deactivate:
            to_deactivate.write({'submission_active': False})

    @api.model
    def recompute_submission_active_status(self):
        """Cron entrypoint: run auto-assign then recompute submission active flags."""
        try:
            # Reuse this minute-based cron to drive scheduled resource auto-assignment.
            self.env['aps.resources'].run_auto_assign()
        except Exception as exc:
            _logger.exception('Auto-assign step failed during recompute cron: %s', exc)

        submissions = self.search([])
        submissions._compute_submission_active()

    @api.depends('date_assigned', 'submission_active')
    def _compute_active_datetime(self):
        for record in self:
            if record.submission_active and not record.active_datetime:
                record.active_datetime = fields.Datetime.now()
            elif not record.submission_active:
                record.active_datetime = False

    @api.depends('feedback')
    def _compute_has_feedback(self):
        for record in self:
            feedback_text = str(record.feedback or '')
            feedback_text = feedback_text.replace('<br>', '\n').replace('<br/>', '\n').replace('<br />', '\n')
            for tag in ('</p>', '</div>', '</li>', '</h1>', '</h2>', '</h3>', '</h4>'):
                feedback_text = feedback_text.replace(tag, '\n')
            feedback_text = re.sub(r'<[^>]+>', '', feedback_text)
            feedback_text = feedback_text.replace('&nbsp;', ' ').strip()
            record.has_feedback = bool(feedback_text)

    @api.depends('feedback', 'resource_id.ai_action')
    def _compute_has_ai_feedback(self):
        for record in self:
            # Check if submission has feedback and the resource's ai_action is not 'none'
            feedback_text = str(record.feedback or '')
            feedback_text = feedback_text.replace('<br>', '\n').replace('<br/>', '\n').replace('<br />', '\n')
            for tag in ('</p>', '</div>', '</li>', '</h1>', '</h2>', '</h3>', '</h4>'):
                feedback_text = feedback_text.replace(tag, '\n')
            feedback_text = re.sub(r'<[^>]+>', '', feedback_text)
            feedback_text = feedback_text.replace('&nbsp;', ' ').strip()
            has_feedback = bool(feedback_text)
            ai_enabled = record.resource_id.ai_action and record.resource_id.ai_action != 'none'
            record.has_ai_feedback = has_feedback and ai_enabled

    @api.depends('date_assigned')
    def _compute_date_due(self):
        for record in self:
            if record.date_assigned:
                # Set due date to 7 days after assignment
                record.date_due = fields.Date.add(record.date_assigned, days=7)
            else:
                record.date_due = False

    @api.depends(
        'date_due',
        'date_submitted',
        'date_completed',
        'state',
        'resource_id.tag_ids.name',
    )
    def _compute_due_status(self):
        
        now = fields.Date.today()
        for record in self:
            if any(
                ''.join(tag.name.casefold().split()) == 'state:locked'
                for tag in record.resource_id.sudo().tag_ids
            ):
                record.due_status = 'locked'
                continue

            if (
                record.date_due
                and not record.date_submitted
                and record.state == 'complete'
                and now > fields.Date.add(record.date_due, days=14)
            ):
                record.due_status = 'not_submitted'
                continue
           
            # Use completion date if submission is complete, otherwise use current date
            # Handle case where date_submitted is not set yet during state transition
            if record.state in ['submitted', 'complete'] and record.date_submitted:
                compare_date = record.date_submitted
            else:
                compare_date = now
            
            if not record.date_due:
                if record.state == 'assigned':
                    record.due_status = False
                else:
                    record.due_status = 'on-time'
            else:
                # Early: submitted 1 day or more before due date
                due_date_minus_1 = fields.Date.add(record.date_due, days=-1)

                if record.date_due and compare_date < due_date_minus_1:
                    # if the submission is well before the due date
                    record.due_status = 'early' if record.state in ['submitted', 'complete'] else False                    
                elif compare_date <= record.date_due:
                    # If the submission is within 1 day of the due date then it is on-time
                    record.due_status = 'on-time' if record.state in ['submitted', 'complete'] else False
                else:  
                    # If due date has passed, then the submission is late regardless of State
                    record.due_status = 'late'

    @api.model
    def cron_mark_not_submitted(self):
        """Finalize assigned submissions with no work two weeks after the due date."""
        cutoff_date = fields.Date.add(fields.Date.today(), days=-14)
        submissions = self.search([
            ('state', '=', 'assigned'),
            ('date_submitted', '=', False),
            ('date_due', '!=', False),
            ('date_due', '<=', cutoff_date),
        ])
        if submissions:
            submissions.write({
                'state': 'complete',
                'date_completed': fields.Date.today(),
            })
        return True

    @api.model
    def cron_cleanup_student_self_created_submissions(self):
        cutoff = fields.Datetime.now() - timedelta(days=2)
        candidates = self.sudo().search([
            ('state', '=', 'assigned'),
            ('create_date', '<=', cutoff),
            ('create_uid.partner_id.is_student', '=', True),
        ])
        submissions = candidates.filtered(
            lambda submission: submission._is_student_created_by_owner()
        )
        deleted_count = len(submissions)
        if submissions:
            submissions.unlink()
            _logger.info(
                'Deleted %s expired student-created assigned submissions',
                deleted_count,
            )
        return deleted_count

    @api.depends()
    def _compute_is_current_user_faculty(self):
        faculty = self._get_current_faculty()
        for record in self:
            record.is_current_user_faculty = bool(faculty)

    @api.depends_context('uid')
    def _compute_show_answer_and_question_side_by_side(self):
        value = self.env.user.show_answer_and_question_side_by_side
        for record in self:
            record.show_answer_and_question_side_by_side = value

    def _inverse_show_answer_and_question_side_by_side(self):
        if self:
            self.env.user.show_answer_and_question_side_by_side = (
                self[0].show_answer_and_question_side_by_side
            )

    @api.depends('state', 'student_id', 'student_id.is_student', 'create_uid')
    def _compute_can_student_delete(self):
        user = self.env.user
        partner = user.partner_id
        is_student_user = (
            user.has_group('aps_sis.group_aps_student')
            and partner.is_student
        )
        for record in self:
            record.can_student_delete = bool(
                is_student_user
                and record.state == 'assigned'
                and record.student_id == partner
                and record.create_uid == user
            )

    @api.depends('reviewed_by')
    def _compute_is_current_user_reviewed(self):
        faculty = self._get_current_faculty()
        for record in self:
            record.is_current_user_reviewed = bool(faculty) and (faculty in record.reviewed_by)

    @api.depends('answer')
    def _compute_answer_word_count(self):
        for record in self:
            if record.answer:
                text = re.sub(r'<[^>]+>', '', record.answer)
                record.answer_word_count = len(text.split()) if text.strip() else 0
            else:
                record.answer_word_count = 0

    @api.depends('resource_id.has_answer', 'resource_id.primary_parent_id.has_answer')
    def _compute_model_answer_is_notes(self):
        for record in self:
            resource = record.resource_id
            record.model_answer_is_notes = bool(
                resource
                and (
                    resource.has_answer == 'yes_notes'
                    or (resource.has_answer == 'use_parent' and resource.primary_parent_id and resource.primary_parent_id.has_answer == 'yes_notes')
                )
            )

    @api.depends('out_of_marks')
    def _compute_out_of(self):
        for record in self:
            record.out_of = int(round(record.out_of_marks or 0.0))

    @api.depends('score', 'out_of_marks')  # Needed to trigger recompute when related model fields change fields change
    def _compute_result_percent(self):
        """Auto-calculate result_percent based on score and out_of_marks"""
        for record in self:
            if record.score == sentinel_zero or not record.out_of_marks or record.out_of_marks == sentinel_zero:
                record.result_percent = 0
            elif record.out_of_marks:
                record.result_percent = int(round((record.score / record.out_of_marks) * 100))
        
    _ARROW_REPLACEMENTS = [
        ('\u1f892', '>'),  # 🢒 heavy right-pointing angle quotation mark ornament
        ('\u2192', '>'),  # →
        ('\u21d2', '>'),  # ⇒
        ('\u27f6', '>'),  # ⟶
        ('\u2794', '>'),  # ➔
        ('\u25ba', '>'),  # ►
        ('\u25b6', '>'),  # ▶
    ]

    @api.depends('submission_name')
    def _compute_submission_name_normalized(self):
        for record in self:
            name = record.submission_name or ''
            for arrow, replacement in self._ARROW_REPLACEMENTS:
                name = name.replace(arrow, replacement)
            record.submission_name_normalized = name

    @api.depends('date_assigned', 'submission_name')
    def _compute_display_name(self):
        for record in self:
            name = record.submission_name or ''
            assigned_date = fields.Date.to_string(record.date_assigned) if record.date_assigned else ''
            if name and assigned_date:
                record.display_name = f"{name} ({assigned_date})"
            else:
                record.display_name = name or assigned_date

# endregion - Computed Fields

    def _get_faculty_for_current_user(self):
        """Get the teacher record for the current user"""
        teacher = self.env['aps.teacher'].search(
            [('partner_id', '=', self.env.user.partner_id.id)], limit=1
        )
        return teacher if teacher else False

    def _default_assigned_by(self):
        """Get the faculty record for the current user"""
        faculty = self._get_faculty_for_current_user()
        return faculty.id if faculty else False

    def _get_current_faculty(self):
        """Get the faculty record for the current user"""
        return self._get_faculty_for_current_user()

# region - Submission Hierarchy

    def _find_ancestor_submission(self, resource_map=None, lookup_cache=None):
        """Find the nearest ancestor submission for this record.

        Walks the resource hierarchy upward via ``primary_parent_id`` and, at
        each level, looks for a submission of the same student and label for
        that ancestor resource. Supports arbitrarily deep chains: if the
        immediate parent resource has no submission, the walk continues to the
        grandparent, great-grandparent, and so on, attaching to the nearest
        existing ancestor submission. Returns False when no ancestor has a
        submission.

        :param resource_map: optional ``dict[(resource_id, student_id)] -> submission_id``
            covering freshly created submissions that are not yet reliably
            searchable. When provided it is consulted before a domain search.
        ``lookup_cache``: optional dictionary shared across a bulk link operation;
            it caches found and missing ancestor searches by resource, student,
            and submission label.
        """
        self.ensure_one()
        resource = self.resource_id
        student_id = self.task_id.student_id.id
        label = self.submission_label
        seen = set()
        while resource and resource.primary_parent_id:
            ancestor = resource.primary_parent_id
            if ancestor.id in seen:
                break  # defensive: cyclic hierarchy guard
            seen.add(ancestor.id)

            candidate_id = None
            if resource_map:
                candidate_id = resource_map.get((ancestor.id, student_id))
            if not candidate_id:
                cache_key = (ancestor.id, student_id, label or False)
                if lookup_cache is not None and cache_key in lookup_cache:
                    candidate_id = lookup_cache[cache_key]
                else:
                    domain = [
                        ('task_id.resource_id', '=', ancestor.id),
                        ('task_id.student_id', '=', student_id),
                    ]
                    if label:
                        domain.append(('submission_label', '=', label))
                    candidate = self.sudo().search(domain, order='submission_order, id', limit=1)
                    candidate_id = candidate.id or False
                    if lookup_cache is not None:
                        lookup_cache[cache_key] = candidate_id
            if candidate_id:
                return candidate_id
            resource = ancestor
        return False

    def _link_created_parent_submissions(self, assignment_resource=None):
        """Set parent_submission_id on freshly created submissions.

        When the initiating assignment resource was included, link all other
        submissions directly to its newly created submission for that student.
        Otherwise, resolve parents from the resource hierarchy.

        Builds a (resource_id, student_id) -> submission_id map from the newly
        created records so parents created in the same batch (which did not
        exist as searchable records when the child vals were built) can be
        linked, then resolves each record's nearest ancestor submission.
        """
        if not self:
            return
        if assignment_resource:
            for submissions in self.grouped('student_id').values():
                root = submissions.filtered(
                    lambda submission: submission.resource_id == assignment_resource
                )
                if root:
                    (submissions - root).write({'parent_submission_id': root.id})
                else:
                    submissions._link_created_parent_submissions()
            return
        resource_map = {}
        for record in self:
            key = (record.task_id.resource_id.id, record.task_id.student_id.id)
            resource_map.setdefault(key, record.id)
        lookup_cache = {}
        for record in self:
            parent_id = record._find_ancestor_submission(
                resource_map=resource_map,
                lookup_cache=lookup_cache,
            )
            if parent_id and parent_id != record.id:
                record.parent_submission_id = parent_id

    def action_backfill_parent_submissions(self):
        """Backfill parent_submission_id for existing submissions.

        Groups the selected submissions by (student, label), builds a
        resource -> submission map per group, then links each submission to
        the nearest existing ancestor submission. Usable as a server action
        on the submission list view or called programmatically.
        """
        groups = {}
        for record in self:
            key = (record.task_id.student_id.id, record.submission_label or False)
            groups.setdefault(key, []).append(record)

        writes = {}
        for records in groups.values():
            resource_map = {}
            for record in records:
                resource_map.setdefault(
                    (record.task_id.resource_id.id, record.task_id.student_id.id),
                    record.id,
                )
            for record in records:
                parent_id = record._find_ancestor_submission(resource_map=resource_map)
                if parent_id and parent_id != record.id:
                    writes[record.id] = parent_id

        # Batch writes grouped by target parent to minimise write() calls.
        by_parent = {}
        for submission_id, parent_id in writes.items():
            by_parent.setdefault(parent_id, self.env['aps.resource.submission'])
            by_parent[parent_id] |= self.env['aps.resource.submission'].browse(submission_id)
        for parent_id, children in by_parent.items():
            children.write({'parent_submission_id': parent_id})
        _logger.info('Backfilled parent_submission_id on %s submissions', len(writes))
        return True

# endregion - Submission Hierarchy
