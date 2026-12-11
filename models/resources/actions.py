import re
import logging
import time
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit
from markupsafe import Markup
from odoo import _, models, api, fields
from odoo.exceptions import UserError
from .aps_resource_term_override import TERM_TAG_PREFIX, is_term_tag, resolve_term_tags

_logger = logging.getLogger(__name__)

_COURSE_EXPLORER_HIDE_CHILD_NOTES_TAG = 'course explorer: hide child notes'
_COURSE_EXPLORER_LINK_ONLY_TAG = 'include in course explorer'


class APSResource(models.Model):
    _inherit = 'aps.resources'

    def get_formview_action(self, access_uid=None):
        """Always open aps.resources records using the APEX action so the URL
        uses the 'apex-resources' path segment and the APEX menu stays highlighted,
        regardless of which app context the record was opened from."""
        action = self.env.ref('aps_sis.action_aps_resources').sudo().read()[0]
        action.update({
            'res_id': self.id,
            'views': [(False, 'form')],
        })
        return action

    def action_force_update_display_names(self):
        """Force recompute display names for all resources in hierarchical order."""
        all_resources = self.search([])
        updated = self.env['aps.resources']

        # Start with resources that have no parents (root level)
        to_process = all_resources.filtered(lambda r: not r.parent_ids)

        # Process in layers: update current layer, then find children of updated resources
        iteration = 0
        max_iterations = 100  # Safety limit to prevent infinite loops

        while to_process and iteration < max_iterations:
            # Update display names for current layer
            to_process._compute_display_name()
            updated |= to_process

            # Find next layer: resources whose parents are all in the updated set
            remaining = all_resources - updated
            next_layer = self.env['aps.resources']

            for resource in remaining:
                # Check if all parents of this resource have been updated
                if all(parent in updated for parent in resource.parent_ids):
                    next_layer |= resource

            to_process = next_layer
            iteration += 1

        # Handle any remaining resources (shouldn't happen unless there are cycles)
        remaining = all_resources - updated
        if remaining:
            remaining._compute_display_name()
            updated |= remaining

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Success',
                'message': f'Updated display names for {len(updated)} resources in {iteration} layers.',
                'sticky': False,
            }
        }

    def _get_declared_pace_cohort_keys(self, candidate_keys):
        """Return resource cohort labels matching the student's progression.

        A student's home-class enrolments provide the candidate level/year
        pairs. A Progress record is selected only when it declares one of
        those exact pairs. No level or academic year is inferred or reduced.
        """
        self.ensure_one()
        if not candidate_keys or not self.notes:
            return []
        plain_text = re.sub(r'<[^>]+>', '', self.notes)
        declared_keys = {
            match.group(1).strip()
            for match in re.finditer(
                r'(?:redline_)?(?:start_date|end_date)\s*\(([^)]+)\)\s*:',
                plain_text,
                re.IGNORECASE,
            )
        }
        return [
            declared
            for candidate in candidate_keys
            for declared in declared_keys
            if declared.casefold() == candidate.casefold()
        ]

    def get_pace_dates(self, student_id=None, cohort_keys=None):
        """
        Parse PACE start_date, end_date, redline_start_date, and redline_end_date
        from the notes field.

        Note: Since resource.subjects is a Many2many field, one resource can be associated
        with multiple subjects. The PACE dates parsed from this resource's notes field
        apply to ALL subjects linked to this resource.

        Expected format in notes:

            # Generic dates (fallback when no cohort match or student_id not given)
            start_date: 1/Aug/2025
            end_date: 31/Dec/2027

            # Cohort-specific dates (overrides generic when student_id matches)
            start_date (Y10 in 25/26): 1/Sep/2025
            end_date (Y10 in 25/26): 31/Dec/2027
            start_date (Y11 in 25/26): 1/Aug/2026
            end_date (Y11 in 25/26): 31/Dec/2027

            redline_start_date (Y10 in 25/26): 1/Nov/2025
            redline_end_date (Y10 in 25/26): 30/Jan/2027

        Cohort keys are derived from the student's enrolled home classes:
        each home class contributes "LevelShortName in AcadYearShortName",
        e.g. "Y10 in 25/26". All keys are tried in order; if none match,
        the unscoped generic dates are used as fallback.

        Returns dict with date objects or False for each key if not found.

        Can be called with:
        - `student_id` — looks up the student's cohort keys automatically
        - `cohort_keys` — a pre-resolved list of cohort keys (for multi-student contexts)
        - neither — uses only generic unscoped dates as fallback
        """
        self.ensure_one()

        result: dict[str, date | bool] = {
            'start_date': False,
            'end_date': False,
            'redline_start_date': False,
            'redline_end_date': False,
        }

        if not self.notes:
            return result

        # Remove HTML tags to get plain text
        plain_text = re.sub(r'<[^>]+>', '', self.notes)

        # Pattern to match dates in format: day/month/year where month can be short name or full name
        # Examples: 1/Aug/2025, 31/December/2027, 15/Jan/2026
        date_pattern = r'(\d{1,2})/([A-Za-z]+)/(\d{4})'

        def _parse_date_match(match):
            """Parse a regex match containing (day, month_str, year) groups into a date."""
            try:
                day, month_str, year = match.groups()
                date_str = f"{day} {month_str} {year}"
                for fmt in ['%d %B %Y', '%d %b %Y']:
                    try:
                        return datetime.strptime(date_str, fmt).date()
                    except ValueError:
                        continue
            except (ValueError, AttributeError):
                pass
            return False

        def _find_date(label, cohort_keys=None):
            """Try each cohort-specific format, then fall back to generic."""
            if cohort_keys:
                for cohort_key in cohort_keys:
                    escaped_key = re.escape(cohort_key)
                    cohort_pattern = rf'(?<!redline_){re.escape(label)}\s*\({escaped_key}\)\s*:\s*{date_pattern}'
                    cohort_match = re.search(cohort_pattern, plain_text, re.IGNORECASE)
                    if cohort_match:
                        return _parse_date_match(cohort_match)
            # Fallback: generic (no cohort)
            generic_pattern = rf'(?<!redline_){re.escape(label)}:\s*{date_pattern}'
            generic_match = re.search(generic_pattern, plain_text, re.IGNORECASE)
            if generic_match:
                return _parse_date_match(generic_match)
            return False

        def _find_redline_date(label, cohort_keys=None):
            """Try each cohort-specific redline format, then fall back to generic."""
            if cohort_keys:
                for cohort_key in cohort_keys:
                    escaped_key = re.escape(cohort_key)
                    cohort_pattern = rf'redline_{re.escape(label)}\s*\({escaped_key}\)\s*:\s*{date_pattern}'
                    cohort_match = re.search(cohort_pattern, plain_text, re.IGNORECASE)
                    if cohort_match:
                        return _parse_date_match(cohort_match)
            # Fallback: generic (no cohort)
            generic_pattern = rf'redline_{re.escape(label)}:\s*{date_pattern}'
            generic_match = re.search(generic_pattern, plain_text, re.IGNORECASE)
            if generic_match:
                return _parse_date_match(generic_match)
            return False

        # Determine cohort keys: explicit keys param > student_id lookup > None
        if cohort_keys is not None:
            pass  # use the passed-in list
        elif student_id:
            student = self.env['aps.student'].sudo().search([
                ('partner_id', '=', student_id),
            ], limit=1)
            cohort_keys = student._get_cohort_keys() if student else None

        # A student may have several active home classes. Only use a cohort
        # when this particular Progress resource declares that cohort in its
        # notes; never let an unrelated student cohort select these dates.
        cohort_keys = self._get_declared_pace_cohort_keys(cohort_keys)

        result['start_date'] = _find_date('start_date', cohort_keys) or False
        result['end_date'] = _find_date('end_date', cohort_keys) or False
        result['redline_start_date'] = _find_redline_date('start_date', cohort_keys) or False
        result['redline_end_date'] = _find_redline_date('end_date', cohort_keys) or False

        return result

    def action_assign_students(self):
        return {
            'type': 'ir.actions.act_window',
            'name': 'Assign Students to Resource',
            'res_model': 'aps.assign.students.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_resource_id': self.id,
                'dialog_size': 'extra-large',
            },
        }

    def action_open_all_submissions(self):
        """Open all submissions associated with this resource regardless of state."""
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('aps_sis.action_aps_resource_submissions')
        action['name'] = f'Submissions: {self.name}'
        action['domain'] = [('resource_id', '=', self.id)]
        action['context'] = {}
        return action

    def action_refresh_submissions(self):
        self.ensure_one()
        resources = self
        if self.refresh_submissions_scope == 'children':
            resources |= self._get_all_descendant_resources()
        submissions = self.env['aps.resource.submission']
        for resource in resources:
            resource_submissions = self.env['aps.resource.submission'].search([
                ('resource_id', '=', resource.id),
                ('state', '=', 'assigned'),
            ])
            resource_submissions.write({
                'has_question': resource.has_question,
                'question': resource.question,
            })
            submissions |= resource_submissions
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Submissions Refreshed'),
                'message': _('Updated the question on %s assigned submissions.', len(submissions)),
                'type': 'success',
                'sticky': False,
            },
        }

    def action_open_all_submissions_with_children(self):
        """Open submissions for this resource and all of its linked descendants."""
        self.ensure_one()
        resources = self | self._get_all_descendant_resources()
        action = self.env['ir.actions.act_window']._for_xml_id('aps_sis.action_aps_resource_submissions')
        action['name'] = f'All Submissions: {self.name}'
        action['domain'] = [('resource_id', 'in', resources.ids)]
        action['context'] = {}
        return action

    def action_open_recent_submissions(self):
        """Open submissions for this resource that are in 'submitted' state and submitted in the last 7 days."""
        self.ensure_one()
        seven_days_ago = fields.Date.today() - timedelta(days=7)
        action = self.env['ir.actions.act_window']._for_xml_id('aps_sis.action_aps_resource_submissions')
        action['name'] = f'Recent Submissions: {self.name}'
        action['domain'] = [
            ('resource_id', '=', self.id),
            ('state', '=', 'submitted'),
            ('date_submitted', '>=', str(seven_days_ago)),
        ]
        action['context'] = {}
        return action

    def action_open_child_resources_list(self):
        """Open child resources in a standard list/form view with navigation."""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': f'Linked Resources: {self.name}',
            'res_model': 'aps.resources',
            'view_mode': 'list,form',
            'domain': [('id', 'in', self.child_ids.ids)],
            'context': {
                'default_parent_ids': [(6, 0, [self.id])],
                'default_primary_parent_id': self.id,
                'default_subjects': self.subjects.ids,
                'default_order': 'sequence, name',
            },
            'target': 'current',
        }

    def action_print_resource_question_tree(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Print Resource Question Tree'),
            'res_model': 'aps.resource.question.tree.print.wizard',
            'view_mode': 'form',
            'view_id': self.env.ref(
                'aps_sis.view_aps_resource_question_tree_print_wizard_form'
            ).id,
            'target': 'new',
            'context': {'default_resource_id': self.id},
        }

    def action_open_all_child_resources_list(self):
        """Open all descendants of this resource in a standard list/form view."""
        self.ensure_one()
        descendants = self._get_all_descendant_resources()
        return {
            'type': 'ir.actions.act_window',
            'name': f'All Child Resources: {self.name}',
            'res_model': 'aps.resources',
            'view_mode': 'list,form',
            'domain': [('id', 'in', descendants.ids)],
            'context': {'default_subjects': self.subjects.ids},
            'target': 'current',
        }

    def _get_all_descendant_resources(self):
        self.ensure_one()
        descendants = self.env['aps.resources'].browse()
        frontier = self.child_ids
        while frontier:
            frontier -= descendants
            if not frontier:
                break
            descendants |= frontier
            frontier = self.env['aps.resources'].search([('parent_ids', 'in', frontier.ids)])
        return descendants

    def action_open_supporting_resources_list(self):
        """Open supporting resources in a standard list/form view with navigation."""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': f'Supporting Resources: {self.name}',
            'res_model': 'aps.resources',
            'view_mode': 'list,form',
            'domain': [('id', 'in', self.supporting_resource_ids.ids)],
            'context': {'default_subjects': self.subjects.ids},
            'target': 'current',
        }

    def action_delete(self):
        """Called by the form button to delete the record and close the form."""
        self.unlink()
        return {'type': 'ir.actions.act_window_close'}

    # ------------------------------------------------------------------
    # Open parent/grandparent source record in a popup dialog
    # ------------------------------------------------------------------

    def _get_field_source_record(self, field_name):
        """Walk up the primary_parent_id chain to find the record that actually
        owns the given field's content (i.e. has something other than
        'use_parent' for the corresponding has_* selection).

        Returns the source record, or False if none can be resolved.
        """
        self.ensure_one()
        has_field_map = {
            'question': 'has_question',
            'answer': 'has_answer',
            'notes': 'has_notes',
        }
        has_field = has_field_map.get(field_name)
        if not has_field:
            return self.primary_parent_id or False

        current = self.primary_parent_id
        visited = {self.id}
        while current:
            if current.id in visited:
                # Cycle detected – stop traversal
                break
            visited.add(current.id)
            if getattr(current, has_field, None) != 'use_parent':
                return current
            current = current.primary_parent_id
        return False

    def _action_open_field_source_popup(self, field_name, label):
        """Build and return a dialog action for editing the source record of
        the given inherited field.
        """
        self.ensure_one()
        source = self._get_field_source_record(field_name)
        if not source:
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': 'No Parent Found',
                    'message': f'Could not locate the parent record that provides the {label}.',
                    'type': 'warning',
                    'sticky': False,
                },
            }
        return {
            'type': 'ir.actions.act_window',
            'name': f'Edit Parent: {source.display_name}',
            'res_model': 'aps.resources',
            'res_id': source.id,
            'view_mode': 'form',
            'target': 'new',
        }

    def action_open_parent_notes_popup(self):
        return self._action_open_field_source_popup('notes', 'Notes')

    @api.model
    def get_notes_popup_action(self, resource_id):
        """Return an act_window action dict to open the notes popup for a resource.
        Uses sudo for the view lookup so students without ir.ui.view access can call this."""
        view = self.env['ir.model.data'].sudo()._xmlid_to_res_id(
            'aps_sis.view_aps_resource_notes_popup', raise_if_not_found=False
        )
        view_id = view or False
        return {
            'type': 'ir.actions.act_window',
            'name': 'Resource Notes',
            'res_model': 'aps.resources',
            'res_id': resource_id,
            'view_mode': 'form',
            'views': [[view_id, 'form']],
            'target': 'new',
        }

    def action_open_parent_question_popup(self):
        return self._action_open_field_source_popup('question', 'Question')

    def action_open_parent_answer_popup(self):
        return self._action_open_field_source_popup('answer', 'Answer')

    @staticmethod
    def _extract_top_headings_from_html(html_content):
        """Return a list of text strings for every heading at the top-most
        heading level present in *html_content*.

        E.g. if the HTML contains H2 and H3 tags but no H1, only the H2
        texts are returned (in document order).
        """
        class _HeadingCollector(HTMLParser):
            def __init__(self):
                super().__init__()
                self.headings = []          # list of (level, text)
                self._in_heading = False
                self._current_level = None
                self._current_text = []

            def handle_starttag(self, tag, attrs):
                if tag in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
                    self._in_heading = True
                    self._current_level = int(tag[1])
                    self._current_text = []

            def handle_endtag(self, tag):
                if tag in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
                    text = ''.join(self._current_text).strip()
                    if text:
                        self.headings.append((self._current_level, text))
                    self._in_heading = False
                    self._current_level = None
                    self._current_text = []

            def handle_data(self, data):
                if self._in_heading:
                    self._current_text.append(data)

        collector = _HeadingCollector()
        collector.feed(html_content)

        if not collector.headings:
            return []

        top_level = min(level for level, _ in collector.headings)
        return [text for level, text in collector.headings if level == top_level]

    def get_resource_tree(self):
        """Return the full resource hierarchy for the Tree View tab.

        Returns a dict with:
          - ancestors: list of dicts from root down to (but not including) this resource
          - current:   dict for this resource
          - children:  recursive list of child dicts

        Each node dict has: id, name, type_id, type_name, connection_type.
        ``connection_type`` is ``'linked'`` for mark-contributing children or
        ``'supporting'`` for supplementary children (rendered in italics in the
        UI).  Linked children are always listed before supporting children.
        """
        self.ensure_one()

        def _node(resource, connection_type='linked'):
            return {
                'id': resource.id,
                'name': resource.name or '',
                'type_id': resource.type_id.id if resource.type_id else False,
                'type_name': resource.type_id.name if resource.type_id else '',
                'connection_type': connection_type,
            }

        # Build the ancestor chain (single path upward, no cycles)
        ancestors = []
        current = self
        visited_up = {self.id}
        while True:
            parent = current.primary_parent_id
            if not parent:
                remaining = current.parent_ids.filtered(lambda p: p.id not in visited_up)
                parent = remaining.sorted(key=lambda p: (p.sequence or 0, p.id))[:1] if remaining else None
            if not parent or parent.id in visited_up:
                break
            visited_up.add(parent.id)
            ancestors.insert(0, _node(parent))
            current = parent

        # Build the descendant tree (depth-first, cycle-safe)
        def _build_children(resource, visited):
            result = []
            # Linked resources first (mark-contributing)
            for child in resource.child_ids.sorted(key=lambda r: (r.sequence or 0, r.id)):
                if child.id in visited:
                    continue
                visited.add(child.id)
                node = _node(child, 'linked')
                node['children'] = _build_children(child, visited)
                result.append(node)
            # Supporting resources second (shown in italics)
            for child in resource.supporting_resource_ids.sorted(key=lambda r: (r.sequence or 0, r.id)):
                if child.id in visited:
                    continue
                visited.add(child.id)
                node = _node(child, 'supporting')
                node['children'] = _build_children(child, visited)
                result.append(node)
            return result

        current_node = _node(self)
        current_node['children'] = _build_children(self, {self.id})

        return {
            'ancestors': ancestors,
            'current': current_node,
        }

    @api.model
    def get_course_explorer_assessment_preview(self, resource_id):
        """Return the question for a Course Explorer assessment preview."""
        if (
            isinstance(resource_id, bool)
            or not isinstance(resource_id, int)
            or resource_id <= 0
        ):
            raise UserError(_('A valid assessment resource is required.'))

        resource = self.browse(resource_id).exists()
        if not resource:
            raise UserError(_('The assessment resource could not be found.'))
        resource.check_access_rights('read')
        resource.check_access_rule('read')
        if not resource.type_id.assessment:
            raise UserError(_('This resource is not an assessment.'))

        submission = resource._find_assigned_assessment_submission(
            self.env.user.partner_id
        )
        today = fields.Date.today()
        if submission and submission.date_assigned and submission.date_assigned <= today:
            return {
                'action': resource._open_assessment_submission_action(submission),
            }

        question = resource.question or False
        if resource.has_question == 'use_parent':
            question = resource._question_from_parent() or False
        elif resource.has_question == 'no':
            question = False
        return {'question': question}

    def _find_assigned_assessment_submission(self, student):
        self.ensure_one()
        return self.env['aps.resource.submission'].search([
            ('task_id.resource_id', '=', self.id),
            ('task_id.student_id', '=', student.id),
            ('is_course_explorer', '=', False),
        ], order='id desc', limit=1)

    def _open_assessment_submission_action(self, submission):
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'aps.resource.submission',
            'res_id': submission.id,
            'views': [[False, 'form']],
            'target': 'current',
        }

    def action_get_or_create_submission(self):
        """Open or create the current student's submission for this resource.

        Non-quiz assessments are assigned through the same wizard workflow as
        teacher assignments. Other resources retain their Course Explorer
        progress-tracking submission behavior.
        """
        self.ensure_one()
        student = self.env.user.partner_id

        if (
            self.type_id.assessment
            and (self.type_id.name or '').strip().casefold() != 'quiz'
        ):
            return self._action_get_or_create_assigned_assessment_submission(student)

        task_model = self.env['aps.resource.task']
        submission_model = self.env['aps.resource.submission']

        # Find existing task for this resource + student
        task = task_model.search([
            ('resource_id', '=', self.id),
            ('student_id', '=', student.id),
        ], limit=1)

        # Find the most recent submission across all matching tasks. This is
        # deliberately not limited to the first task so legacy or imported
        # duplicate tasks cannot cause another submission to be created.
        submission = submission_model.search([
            ('task_id.resource_id', '=', self.id),
            ('task_id.student_id', '=', student.id),
            ('is_course_explorer', '=', True),
        ], order='id desc', limit=1)

        if not submission:
            # Create task if missing
            if not task:
                task = task_model.create({
                    'resource_id': self.id,
                    'student_id': student.id,
                    'state': 'assigned',
                })
            # Create a minimal submission with no due date
            submission = submission_model.create({
                'task_id': task.id,
                'submission_name': self.display_name or self.name or '',
                'submission_label': self.display_name or self.name or '',
                # Opening a quiz creates an incomplete submission for access,
                # not a student-facing assignment.
                'date_assigned': False,
                'state': 'assigned',
                'progress': 0.0,
                'is_course_explorer': True,
                'question': self.question if self.has_question == 'yes' else False,
                'has_question': self.has_question,
                'points_scale': self.points_scale,
                'subjects': self.subjects.ids,
            })

        return {
            'type': 'ir.actions.act_window',
            'res_model': 'aps.resource.submission',
            'res_id': submission.id,
            'views': [[False, 'form']],
            'target': 'current',
        }

    def _action_get_or_create_assigned_assessment_submission(self, student):
        self.ensure_one()
        submission_model = self.env['aps.resource.submission']
        submission = self._find_assigned_assessment_submission(student)

        if not submission:
            wizard_model = self.env['aps.assign.students.wizard'].sudo().with_context(
                default_resource_id=self.id,
            )
            wizard_values = wizard_model.default_get([
                'resource_id',
                'date_assigned',
                'date_due',
                'time_assigned',
                'custom_submission_name',
                'submission_label',
                'assigned_by',
                'url',
                'allow_subject_editing',
                'has_question',
                'question',
                'has_answer',
                'answer',
                'has_default_answer',
                'default_answer',
                'points_scale',
                'permit_resubmission',
                'exam_condition',
                'class_ids',
            ])
            classes = self.env['aps.class'].search([
                ('academic_year_id.is_current', '=', True),
                ('subject_id', 'in', self.subjects.ids),
            ])
            wizard_values.update({
                'resource_id': self.id,
                'date_due': False,
                'class_ids': [(6, 0, classes.ids)],
                'student_ids': [(6, 0, [student.id])],
                'student_line_ids': [(0, 0, {'student_id': student.id})],
                'affected_resource_line_ids': [(0, 0, {
                    'resource_id': self.id,
                    'selected': True,
                    'sequence': 10,
                })],
                'notify_student': False,
            })
            wizard = wizard_model.new(wizard_values)
            wizard._onchange_has_question()
            wizard.action_assign_students()
            submission = self._find_assigned_assessment_submission(student)

        if not submission:
            return False
        today = fields.Date.today()
        if not submission.date_assigned or submission.date_assigned > today:
            submission.write({'date_assigned': today})
        return self._open_assessment_submission_action(submission)

    def action_ai_test_mark(self):
        """Start a background AI run for the resource test prompt."""
        self.ensure_one()
        if self.ai_action == 'none':
            raise UserError(_('AI Action must not be "None" to use the test prompt.'))

        active_run = self.env['aps.ai.run'].sudo().search([
            ('resource_id', '=', self.id),
            ('state', 'in', ('queued', 'running')),
        ], limit=1, order='create_date desc, id desc')
        if active_run:
            return self._build_ai_run_notification(
                active_run,
                _('AI Marking In Progress'),
                _('AI marking is already running in the background for this resource.'),
            )

        run = self.env['aps.ai.run'].sudo().create({
            'resource_id': self.id,
            'requested_by_id': self.env.user.id,
            'state': 'queued',
            'status_message': _('Queued and waiting to start...'),
            'request_origin': 'manual',
        })
        run._queue_background_processing()
        return self._build_ai_run_notification(
            run,
            _('AI Marking Started'),
            _('AI marking is running in the background. You can close the progress dialog at any time.'),
        )

    @api.model
    def run_auto_assign(self):
        """Cron-called method: process all resources that have auto_assign=True and whose
        auto_assign_date is today or in the past."""
        today = fields.Date.today()
        resources = self.search([
            ('auto_assign', '=', True),
            ('auto_assign_date', '<=', today),
        ])
        for resource in resources:
            try:
                resource._do_auto_assign(today)
            except Exception as exc:
                safe_name = resource.display_name.encode('ascii', errors='replace').decode('ascii')
                _logger.exception('Auto-assign failed for resource %s (%s): %s', resource.id, safe_name, exc)

    def _do_auto_assign(self, today):
        """Perform one auto-assignment run for this resource."""
        self.ensure_one()

        # Respect end date
        if self.auto_assign_end_date and today > self.auto_assign_end_date:
            safe_name = self.display_name.encode('ascii', errors='replace').decode('ascii')
            _logger.info('Auto-assign skipped for resource %s (id=%s): past end date', safe_name, self.id)
            return

        assign_date = today
        if self.auto_assign_exclude_weekends and assign_date.weekday() >= 5:
            assign_date += timedelta(days=7 - assign_date.weekday())
            self.write({'auto_assign_date': assign_date})
            return

        task_model = self.env['aps.resource.task']
        submission_model = self.env['aps.resource.submission']

        # Determine students to assign.  Class and individual selections are
        # combined when all-student assignment is disabled; recordset union
        # removes students who belong to more than one selected class.
        student_partners = self._get_auto_assign_student_partners()

        if not student_partners:
            _logger.info('Auto-assign skipped for resource %s: no students found', self.display_name)
            return

        # Build submission name
        base_name = self.auto_assign_custom_name or self.display_name or self.name or ''
        submission_name = f'{base_name}'
        submission_label = f'{submission_name} ({today})'

        # Date/time for submissions
        assign_time = self.auto_assign_time or 0.0
        date_due = assign_date + timedelta(days=self.auto_assign_due_days or 6)

        # Collect resources to assign (this resource + all descendants, using wizard logic)
        all_descendants = self._get_all_descendants()
        resources_to_assign = self | all_descendants
        top_level = self

        # Resolve submission names using custom-name-aware helper
        name_map = resources_to_assign._resolve_submission_names(top_level, top_level_name=submission_name)

        assigned_count = 0
        # Map (resource_id, student_id) -> created submission id so children can
        # link to the parent submission created moments earlier.
        created_submission_map = {}
        for resource in resources_to_assign:
            # Compute submission name for this resource
            res_submission_name = name_map.get(resource.id, submission_name)

            # Question handling
            has_question = resource.has_question
            if has_question == 'no':
                use_question = False
            elif has_question == 'yes':
                use_question = resource.question or False
            elif has_question == 'use_parent':
                use_question = (resource.primary_parent_id.question if resource.primary_parent_id else False) or False
            else:
                use_question = False

            for student in student_partners:
                # Determine subjects for this student
                if len(self.subjects) < 2:
                    assigned_subjects = self.subjects
                else:
                    student_record = self.env['aps.student'].search([('partner_id', '=', student.id)], limit=1)
                    if student_record:
                        student_subjects = student_record.enrollment_ids.filtered(
                            lambda e: e.state == 'enrolled'
                        ).mapped('class_id.subject_id')
                        assigned_subjects = self.subjects & student_subjects
                    else:
                        assigned_subjects = self.subjects

                # Ensure task exists
                task = task_model.search([
                    ('resource_id', '=', resource.id),
                    ('student_id', '=', student.id),
                ], limit=1)
                if not task:
                    task = task_model.create({
                        'resource_id': resource.id,
                        'student_id': student.id,
                        'state': 'assigned',
                        'date_due': date_due,
                    })

                submission = submission_model.create({
                    'task_id': task.id,
                    'submission_label': submission_label,
                    'submission_name': res_submission_name,
                    'date_assigned': assign_date,
                    'time_assigned': assign_time,
                    'date_due': date_due,
                    'allow_subject_editing': self.allow_subject_editing,
                    'state': 'assigned',
                    'question': use_question,
                    'has_question': has_question,
                    'subjects': assigned_subjects.ids,
                    'points_scale': self.points_scale,
                    'notification_state': 'not_sent' if self.auto_assign_notify_student else 'skipped',
                })
                created_submission_map[(resource.id, student.id)] = submission.id
                assigned_count += 1

        # Link each created submission to its nearest existing ancestor
        # submission (supports arbitrarily deep chains with missing levels).
        created_submissions = submission_model.browse(created_submission_map.values())
        created_submissions._link_created_parent_submissions()

        # Advance next assign date
        frequency = self.auto_assign_frequency or 7
        next_date = assign_date + timedelta(days=frequency)

        # Append to log
        log_entry = (
            f'[{datetime.now().strftime("%Y-%m-%d %H:%M")}] '
            f'Assigned "{submission_name}": created {assigned_count} submission(s) '
            f'for {len(student_partners)} student(s) across {len(resources_to_assign)} resource(s). '
            f'Next run: {next_date}.'
        )
        existing_log = self.auto_assign_log or ''
        self.write({
            'auto_assign_date': next_date,
            'auto_assign_log': f'{log_entry}\n{existing_log}'.strip(),
        })

    def _get_auto_assign_student_partners(self):
        """Return the unique student partners targeted by Auto Assign."""
        self.ensure_one()

        if self.auto_assign_all_students:
            if self.subjects:
                enrollments = self.env['aps.student.class'].search([
                    ('state', '=', 'enrolled'),
                    ('class_id.subject_id', 'in', self.subjects.ids),
                ])
                return enrollments.mapped('student_id.partner_id')
            return self.env['res.partner']

        student_partners = self.auto_assign_student_ids
        if self.auto_assign_class_ids:
            enrollments = self.env['aps.student.class'].search([
                ('state', '=', 'enrolled'),
                ('class_id', 'in', self.auto_assign_class_ids.ids),
            ])
            student_partners |= enrollments.mapped('student_id.partner_id')
        return student_partners

    # ------------------------------------------------------------------
    # Resource Hierarchy client-action data
    # ------------------------------------------------------------------
    @api.model
    def get_hierarchy_data(self, subject_id=False):
        """Return the full resource hierarchy for the client-action view.

        Starting from resources with ``show_in_hierarchy=True``, walk down the
        child_ids tree collecting connected resources also flagged for the
        hierarchy.

        Args:
            subject_id: optional ``op.subject`` id to restrict to one subject.

        Returns a list of subject-root dicts, each containing BFS levels.
        """
        # 1. Determine subjects to display
        if subject_id:
            subjects = self.env['aps.subject'].browse(subject_id).exists()
        else:
            subjects = self.env['aps.subject'].search([], order='name')

        # 2. Find all hierarchy-eligible resources, prefetch children
        all_resources = self.search([('show_in_hierarchy', '=', True)])
        all_resources.mapped('child_ids')

        result = []
        for subject in subjects:
            subject_resources = all_resources.filtered(
                lambda r, s=subject: s in r.subjects
            )
            if not subject_resources:
                continue

            # Root = those whose parents are NOT in the subject set
            root_resources = subject_resources.filtered(
                lambda r, sr=subject_resources: not (r.parent_ids & sr)
            )
            if not root_resources:
                continue

            # BFS level-by-level
            levels = []
            current_level = root_resources.sorted(key=lambda r: (r.sequence or 0, r.name or ''))
            visited = set(current_level.ids)

            while current_level:
                level_data = []
                next_level = self.env['aps.resources']
                for res in current_level:
                    level_data.append({
                        'id': res.id,
                        'name': res.name or '',
                        'type_name': res.type_id.name if res.type_id else '',
                        'type_color': res.type_id.color if res.type_id else '',
                        'parent_ids': (res.parent_ids & subject_resources).ids,
                        'subject_ids': res.subjects.ids,
                    })
                    children = (res.child_ids & subject_resources).filtered(
                        lambda c: c.id not in visited
                    )
                    for child in children:
                        visited.add(child.id)
                    next_level |= children
                if level_data:
                    levels.append(level_data)
                current_level = next_level.sorted(
                    key=lambda r: (r.sequence or 0, r.name or '')
                )

            if levels:
                result.append({
                    'subject_id': subject.id,
                    'subject_name': subject.name or '',
                    'levels': levels,
                })

        return result

    @api.model
    def get_hierarchy_subjects(self):
        """Return subjects that have at least one hierarchy-visible resource."""
        resources = self.search([('show_in_hierarchy', '=', True)])
        subjects = resources.mapped('subjects')
        student_context = self._get_hierarchy_student_context()
        if student_context is not None:
            subjects &= student_context['subjects']
        return [
            {
                'id': s.id,
                'name': s.name,
                'color': (s.category_id.color_rgb or '') if s.category_id else '',
                'icon_url': ('/web/image/aps.subject/%d/icon' % s.id) if s.icon
                    else ('/web/image/aps.subject.category/%d/icon' % s.category_id.id) if s.category_id and s.category_id.icon
                    else '',
            }
            for s in subjects.sorted('name')
        ]

    @api.model
    def _get_hierarchy_student_context(self):
        """Return a student's enrolled subjects and current Term override cohort."""
        user = self.env.user
        if (
            not user.has_group('aps_sis.group_aps_student')
            or user.has_group('aps_sis.group_aps_manager')
        ):
            return None

        student = self.env['aps.student'].search([
            ('partner_id', '=', user.partner_id.id),
            ('active', '=', True),
        ], limit=1)
        if student:
            enrollments = student.enrollment_ids.filtered(
                lambda enrollment: (
                    enrollment.active
                    and enrollment.state == 'enrolled'
                    and enrollment.class_id.active
                )
            )
            subjects = enrollments.mapped('class_id.subject_id').filtered('active')
            level_id = student.level_id.id
        else:
            subjects = self.env['aps.subject']
            level_id = False

        academic_year = self.env['aps.academic.year'].search([
            ('is_current', '=', True),
            ('active', '=', True),
        ], limit=1)
        return {
            'subjects': subjects,
            'level_id': level_id,
            'academic_year_id': academic_year.id,
        }

    @api.model
    def _get_hierarchy_table_subjects(self, subject_id=False, category_id=False):
        domain = []
        if subject_id:
            domain = [('id', '=', subject_id)]
        elif category_id:
            domain = [('category_id', '=', category_id)]
        subjects = self.env['aps.subject'].search(domain, order='name')
        student_context = self._get_hierarchy_student_context()
        if student_context is not None:
            subjects &= student_context['subjects']
        return subjects

    @api.model
    def get_hierarchy_cohorts(self, subject_id=False, category_id=False):
        """Return active cohort pairs configured on resources in this hierarchy scope."""
        if self._get_hierarchy_student_context() is not None:
            return []

        subjects = self._get_hierarchy_table_subjects(subject_id, category_id)
        visible_resources = self.search([
            ('show_in_hierarchy', '=', True),
            ('subjects', 'in', subjects.ids),
        ])
        ancestors = visible_resources._get_hierarchy_primary_ancestors()
        overrides = self.env['aps.resource.term.override'].search([
            ('resource_id', 'in', ancestors.ids),
            ('level_id.active', '=', True),
            ('academic_year_id.active', '=', True),
        ])
        pairs = {
            (override.level_id.id, override.academic_year_id.id):
                (override.level_id, override.academic_year_id)
            for override in overrides
        }
        cohorts = []
        for (level_id, year_id), (level, year) in pairs.items():
            cohorts.append({
                'id': f'{level_id}:{year_id}',
                'level_id': level_id,
                'academic_year_id': year_id,
                'name': f'{level.display_name} - {year.display_name}',
                'is_current': year.is_current,
                'year_start': fields.Date.to_string(year.start_date),
                'level_sequence': level.sequence,
            })
        cohorts.sort(key=lambda c: (c['level_sequence'], c['name']))
        cohorts.sort(key=lambda c: c['year_start'], reverse=True)
        cohorts.sort(key=lambda c: not c['is_current'])
        return cohorts

    def _get_hierarchy_primary_ancestors(self):
        ancestors = self
        frontier = self
        while frontier:
            parent_ids = set(frontier.mapped('primary_parent_id').ids) - set(ancestors.ids)
            frontier = self.search([('id', 'in', list(parent_ids))]) if parent_ids else self.browse()
            ancestors |= frontier
        return ancestors

    def _get_hierarchy_effective_tag_ids(self, level_id, academic_year_id):
        ancestors = self._get_hierarchy_primary_ancestors()
        overrides = self.env['aps.resource.term.override'].search([
            ('resource_id', 'in', ancestors.ids),
            ('level_id', '=', level_id),
            ('academic_year_id', '=', academic_year_id),
        ])
        override_tags = {
            override.resource_id.id: override.term_tag_ids.ids
            for override in overrides
        }
        parent_ids = {
            resource.id: resource.primary_parent_id.id
            for resource in ancestors
        }
        effective = {}
        for resource in self:
            terms = resolve_term_tags(resource.id, parent_ids, override_tags)
            effective[resource.id] = (
                resource.tag_ids.ids if terms is None else
                list(dict.fromkeys(resource.tag_ids.filtered(lambda tag: not is_term_tag(tag)).ids + terms))
            )
        return effective

    @api.model
    def get_hierarchy_table_data(self, subject_id=False, category_id=False,
                               level_id=False, academic_year_id=False):
        """Return hierarchy data structured for HTML table rendering.

        Each subject group includes a tree with computed *colspan* values
        and the overall *max_depth* so the JS client can build rows of
        ``<td>`` elements with proper ``colspan`` / ``rowspan``.

        Args:
            subject_id: filter to a single subject (takes precedence).
            category_id: filter to all subjects in this category.
            level_id, academic_year_id: optional selected cohort for Term highlights.
        """
        student_context = self._get_hierarchy_student_context()
        subjects = self._get_hierarchy_table_subjects(subject_id, category_id)
        if student_context is not None:
            level_id = student_context['level_id']
            academic_year_id = student_context['academic_year_id']
        elif level_id or academic_year_id:
            if (
                type(level_id) is not int or type(academic_year_id) is not int
                or not any(
                    cohort['level_id'] == level_id
                    and cohort['academic_year_id'] == academic_year_id
                    for cohort in self.get_hierarchy_cohorts(subject_id, category_id)
                )
            ):
                raise UserError(_('Select an available year level and academic year cohort.'))

        all_resources = self.search([('show_in_hierarchy', '=', True)])
        all_resources.mapped('child_ids')  # prefetch
        all_resources.mapped('tag_ids')    # prefetch
        all_resources.mapped('supporting_resources_buttons')  # prefetch
        effective_tags = (
            all_resources._get_hierarchy_effective_tag_ids(level_id, academic_year_id)
            if level_id and academic_year_id else {}
        )

        def _build_node(resource, subject_resources, visited):
            children = (
                (resource.child_ids & subject_resources)
                .filtered(lambda c: c.id not in visited)
                .sorted(key=lambda r: (r.sequence or 0, r.name or ''))
            )
            child_nodes = []
            for child in children:
                visited.add(child.id)
                child_nodes.append(_build_node(child, subject_resources, visited))
            colspan = sum(c['colspan'] for c in child_nodes) if child_nodes else 1
            return {
                'id': resource.id,
                'name': resource.name or '',
                'children': child_nodes,
                'colspan': colspan,
                'has_children': bool(child_nodes),
                'tag_ids': effective_tags.get(resource.id, resource.tag_ids.ids),
                'has_notes': resource.has_notes or 'no',
                'links': resource.supporting_resources_buttons or [],
            }

        def _tree_depth(nodes):
            """0 for leaves only, 1 if one level of children, etc."""
            if not nodes:
                return 0
            max_d = 0
            for n in nodes:
                if n['children']:
                    max_d = max(max_d, 1 + _tree_depth(n['children']))
            return max_d

        result = []
        for subject in subjects:
            subject_resources = all_resources.filtered(
                lambda r, s=subject: s in r.subjects
            )
            if not subject_resources:
                continue
            root_resources = subject_resources.filtered(
                lambda r, sr=subject_resources: not (r.parent_ids & sr)
            ).sorted(key=lambda r: (r.sequence or 0, r.name or ''))
            if not root_resources:
                continue

            visited = set()
            root_nodes = []
            for root in root_resources:
                if root.id not in visited:
                    visited.add(root.id)
                    root_nodes.append(_build_node(root, subject_resources, visited))
            if not root_nodes:
                continue

            cat_color = ''
            if subject.category_id and subject.category_id.color_rgb:
                cat_color = subject.category_id.color_rgb

            # Prefer subject icon, fall back to category icon.
            # Return the /web/image URL so the browser loads it directly.
            if subject.icon:
                icon_url = '/web/image/aps.subject/%d/icon' % subject.id
            elif subject.category_id and subject.category_id.icon:
                icon_url = '/web/image/aps.subject.category/%d/icon' % subject.category_id.id
            else:
                icon_url = False

            result.append({
                'subject_id': subject.id,
                'subject_name': subject.name or '',
                'color': cat_color,
                'icon_url': icon_url,
                'roots': root_nodes,
                'total_cols': sum(n['colspan'] for n in root_nodes),
                'max_depth': _tree_depth(root_nodes),
            })

        return result

    @api.model
    def get_hierarchy_tags(self):
        """Return resource tags marked for hierarchy display."""
        tags = self.env['aps.resource.tags'].search([
            ('use_in_hierarchy', '=', True),
        ], order='name')
        return [
            {
                'id': t.id,
                'name': t.name,
                'color_hex': t.color_hex or '',
                'color_applies_to_fill': t.color_applies_to_fill,
                'color_applies_to_border': t.color_applies_to_border,
            }
            for t in tags
        ]

    # ------------------------------------------------------------------
    # Course Explorer client-action data
    # ------------------------------------------------------------------

    @api.model
    def _validate_course_explorer_cohort(self, subject_id, level_id, academic_year_id):
        if not (level_id or academic_year_id):
            return
        if (
            type(level_id) is not int or type(academic_year_id) is not int
            or not any(
                cohort['level_id'] == level_id
                and cohort['academic_year_id'] == academic_year_id
                for cohort in self.get_hierarchy_cohorts(subject_id)
            )
        ):
            raise UserError(_('Select an available year level and academic year cohort.'))

    @api.model
    def _get_course_explorer_term_badges(self, resources, level_id=False,
                                         academic_year_id=False):
        effective_tag_ids = (
            resources._get_hierarchy_effective_tag_ids(level_id, academic_year_id)
            if level_id and academic_year_id else {}
        )
        tag_model = self.env['aps.resource.tags']
        badges_by_resource = {}
        for resource in resources:
            tag_ids = effective_tag_ids.get(resource.id, resource.tag_ids.ids)
            term_tags = tag_model.browse(tag_ids).filtered(
                lambda tag: is_term_tag(tag) and tag.use_in_hierarchy
            ).sorted(key=lambda tag: tag.name or '')
            badges_by_resource[resource.id] = [
                {
                    'id': tag.id,
                    'name': tag.name,
                    'number': tag.name[len(TERM_TAG_PREFIX):].strip(),
                    'color': tag.color_hex or '',
                }
                for tag in term_tags
                if tag.name[len(TERM_TAG_PREFIX):].strip()
            ]
        return badges_by_resource

    @api.model
    def get_course_explorer_term_badges(self, subject_id=False, level_id=False,
                                        academic_year_id=False):
        """Return effective Term badges for the selected Course Explorer cohort."""
        self._validate_course_explorer_cohort(subject_id, level_id, academic_year_id)
        domain = [('show_in_hierarchy', '=', True)]
        allowed_subjects = self._get_course_explorer_allowed_subjects()
        if allowed_subjects is not None:
            domain.append(('subjects', 'in', allowed_subjects.ids))
        if subject_id:
            domain.append(('subjects', 'in', [subject_id]))
        resources = self.search(domain)
        resources.mapped('tag_ids')
        badges_by_resource = self._get_course_explorer_term_badges(
            resources, level_id, academic_year_id,
        )
        return [
            {
                'id': resource.id,
                'termBadges': badges_by_resource.get(resource.id, []),
            }
            for resource in resources
        ]

    @api.model
    def _get_course_explorer_allowed_subjects(self):
        """Return subjects available to the current Course Explorer user.

        Managers retain the unrestricted view. Teachers are limited to
        subjects of their assigned classes, while students are limited to
        subjects of their enrolled classes.
        """
        Subject = self.env['aps.subject']
        user = self.env.user
        if user.has_group('aps_sis.group_aps_manager'):
            return None

        partner = user.partner_id
        if user.has_group('aps_sis.group_aps_teacher'):
            classes = self.env['aps.class'].search([
                '|',
                ('teacher_ids', 'in', [partner.id]),
                ('assistant_teacher_ids', 'in', [partner.id]),
            ])
            subject_ids = classes.mapped('subject_id').ids
        elif (
            user.has_group('aps_sis.group_aps_student')
            and partner.is_student
        ):
            student = self.env['aps.student'].search(
                [('partner_id', '=', partner.id)],
                limit=1,
            )
            subject_ids = student.enrollment_ids.filtered(
                lambda enrollment: enrollment.state == 'enrolled'
            ).mapped('class_id.subject_id').ids
        else:
            return Subject

        return Subject.search([('id', 'in', subject_ids)])

    @api.model
    def get_course_explorer_subjects(self):
        """Return available subjects with hierarchy-visible resources and notes."""
        allowed_subjects = self._get_course_explorer_allowed_subjects()
        domain = [
            ('show_in_hierarchy', '=', True),
            ('has_notes', '!=', 'no'),
        ]
        if allowed_subjects is not None:
            domain.append(('subjects', 'in', allowed_subjects.ids))
        resources = self.search(domain)
        subjects = resources.mapped('subjects')
        if allowed_subjects is not None:
            subjects &= allowed_subjects
        return [
            {
                'id': subject.id,
                'name': subject.name or '',
                'resource_count': len(
                    resources.filtered(
                        lambda resource: subject in resource.subjects
                    )
                ),
            }
            for subject in subjects.sorted('name')
        ]

    @staticmethod
    def _add_lazy_loading(html):
        """Add loading="lazy" to all <img> tags that don't already have it."""
        if not html:
            return html
        # Match <img tags that don't already have loading= attribute
        return re.sub(
            r'(<img\b)(?![^>]*\bloading=)',
            r'\1 loading="lazy"',
            html,
        )

    def _resolve_notes(self):
        """Return the resource's own notes HTML, if it has any.

        Returns (resolved_notes_html, source_resource_id) or (False, False)
        if the resource has no notes (has_notes != 'yes').
        """
        self.ensure_one()
        html = self.notes or ''
        html = self._remove_course_explorer_table_of_contents(html)
        if any(
            (tag.name or '').strip().casefold()
            == _COURSE_EXPLORER_HIDE_CHILD_NOTES_TAG
            for tag in self.tag_ids
        ):
            html = self._truncate_course_explorer_notes(html)
        # NOTE: Lazy-loading and aspect-ratio injection are now applied in
        # the write()/create() overrides (overrides.py), so the HTML stored
        # in the database is already processed. No need to modify on read.
        # Old approach (removed):
        #   html = self._add_lazy_loading(html)
        #   html, changed = self._ensure_image_aspect_ratios(html)
        #   if changed:
        #       self.sudo().with_context(_skip_image_ratio_hook=True).write({'notes': html})
        return (Markup(html) if html else False), self.id

    @staticmethod
    def _remove_course_explorer_table_of_contents(html):
        """Remove Odoo editor table-of-contents embeds from Course Explorer HTML.

        The generated Course Explorer page has its own heading navigation, so
        the editor's ``tableOfContent`` embed is redundant and is not rendered
        correctly in this client action.
        """
        if not html:
            return html
        return re.sub(
            r'<div\b[^>]*\bdata-embedded=["\']tableOfContent["\'][^>]*>'
            r'(?:.*?</div\s*>|\s*/>)',
            '',
            html,
            flags=re.IGNORECASE | re.DOTALL,
        )

    @staticmethod
    def _truncate_course_explorer_notes(html):
        """Keep only the notes before the first HTML heading element.

        A resource with the ``Course Explorer: Hide Child Notes`` tag can be
        used as a notes source by child resources.  The parent note normally
        contains the parent text followed by headings for each child; the
        heading and everything after it must not be repeated in the child
        section.
        """
        if not html:
            return html
        return re.split(r'<h[1-6]\b[^>]*>', html, maxsplit=1, flags=re.IGNORECASE)[0]

    @api.model
    def get_course_explorer_data(self, subject_id=False, include_html=True):
        """Return tree and content data for the course explorer view.

        Builds a recursive tree of resources with ``show_in_hierarchy=True``.
        When ``subject_id`` is provided, both tree nodes and content are
        restricted to resources assigned to that subject. Resources with notes
        (``has_notes != 'no'``) are included as content nodes. Parent resources
        that have no notes of their own are still included when they match the
        selected subject and are ancestors of resources that have notes.

        Each content section resolves ``has_notes='use_parent'`` up the
        parent chain and deduplicates so identical inherited content is not
        rendered twice.

        Args:
            subject_id: optional ``aps.subject`` id.
            include_html: whether to include section notes in the result.

        Returns:
            dict with keys ``tree`` (list of root node dicts) and
            ``contentSections`` (list of section dicts).
        """
        started_at = time.perf_counter()
        _logger.info(
            "Course Explorer: building data for subject %s",
            subject_id or 'all',
        )

        # Base domain: hierarchy-visible resources
        base_domain = [('show_in_hierarchy', '=', True)]
        allowed_subjects = self._get_course_explorer_allowed_subjects()
        if allowed_subjects is not None:
            base_domain.append(('subjects', 'in', allowed_subjects.ids))
        if subject_id:
            base_domain.append(('subjects', 'in', [subject_id]))

        all_hier = self.search(base_domain)
        all_hier.mapped('child_ids')
        all_hier.mapped('parent_ids')
        all_hier.mapped('primary_parent_id')
        _logger.info(
            "Course Explorer: loaded %d hierarchy resources in %.3fs",
            len(all_hier),
            time.perf_counter() - started_at,
        )

        # Resources that have notes (or use_parent)
        has_notes_res = all_hier.filtered(lambda r: r.has_notes != 'no')

        # Include ancestor resources that are parents of has_notes resources
        # but don't have notes themselves — they serve as structural nodes.
        extra_parents = self.env['aps.resources']
        for res in has_notes_res:
            for parent in res.parent_ids:
                if parent in all_hier and parent.has_notes == 'no':
                    extra_parents |= parent

        # All resources that appear in the tree
        all_resources = has_notes_res | extra_parents
        all_resources.mapped('tag_ids')
        term_badges_by_resource = self._get_course_explorer_term_badges(all_resources)
        course_explorer_link_children = all_resources.mapped('child_ids')
        course_explorer_link_children.mapped('tag_ids')
        course_explorer_link_children = course_explorer_link_children.filtered(
            lambda child: (
                any(
                    (tag.name or '').strip().casefold()
                    == _COURSE_EXPLORER_LINK_ONLY_TAG
                    for tag in child.tag_ids
                )
                and not (child.type_id and child.type_id.assessment)
                and (child.url or (child.notes and child.has_question == 'no'))
            )
        )
        course_explorer_link_child_ids = set(course_explorer_link_children.ids)
        course_explorer_link_children.mapped('supporting_resources_buttons')
        filtered_ids = set(all_resources.ids)
        _logger.info(
            "Course Explorer: selected %d content/structural resources "
            "(%d with notes, %d structural parents)",
            len(all_resources),
            len(has_notes_res),
            len(extra_parents),
        )

        # Identify parents whose notes need to be truncated because they have
        # children that use_parent.  The parent keeps the introductory content
        # before the first child heading; the children render the sections
        # below those headings.
        suppressed_parents = set()
        for res in all_resources:
            if res.has_notes == 'yes':
                children_use_parent = any(
                    c.has_notes == 'use_parent'
                    for c in (res.child_ids & all_resources)
                )
                if children_use_parent:
                    suppressed_parents.add(res.id)

        # Build sections_map:
        # - Parents with has_notes='yes' that are suppressed → prefix + heading
        # - Children with has_notes='use_parent' → resolved notes + heading
        # - Other has_notes='yes' resources → own notes + heading
        # - No deduplication: each child gets unique resolved content
        sections_map = {}

        for res in all_resources:
            notes_html, source_id = res._resolve_notes()
            if res.id in suppressed_parents and notes_html:
                notes_html = Markup(self._truncate_course_explorer_notes(str(notes_html)))
            if not notes_html and res.id not in suppressed_parents:
                continue
            highlight_source, highlight_field = res._resolve_image_viewer_highlight_target('notes')
            sections_map[res.id] = {
                'id': res.id,
                'name': res.name or '',
                'html': notes_html or '',
                'visible': True,
                'headingOnly': not bool(notes_html),
                'resolvedFrom': source_id if source_id != res.id else False,
                'highlightSourceModel': highlight_source._name,
                'highlightSourceId': highlight_source.id,
                'highlightSourceField': highlight_field,
            }

        # Determine root nodes: resources whose parents are NOT in
        # the filtered set (or have no parents at all).
        def _is_root(resource):
            if not resource.parent_ids:
                return True
            return not bool(resource.parent_ids & all_resources)

        root_resources = all_resources.filtered(_is_root).sorted(
            key=lambda r: (r.sequence or 0, r.name or '')
        )

        # Build recursive tree
        visited = set()

        def _build_node(resource, depth=0):
            if resource.id in visited:
                return None
            visited.add(resource.id)
            children = (resource.child_ids & all_resources).filtered(
                lambda c: c.id not in visited
            ).sorted(key=lambda r: (r.sequence or 0, r.name or ''))
            child_nodes = []
            for child in children:
                if child.id in course_explorer_link_child_ids:
                    visited.add(child.id)
                    promoted_children = (
                        (child.child_ids & all_resources)
                        .filtered(lambda c: c.id not in visited)
                        .sorted(key=lambda r: (r.sequence or 0, r.name or ''))
                    )
                    for promoted_child in promoted_children:
                        node = _build_node(promoted_child, depth + 1)
                        if node:
                            child_nodes.append(node)
                    continue
                node = _build_node(child, depth + 1)
                if node:
                    child_nodes.append(node)
            return {
                'id': resource.id,
                'name': resource.name or '',
                'termBadges': term_badges_by_resource.get(resource.id, []),
                'has_notes': resource.has_notes or 'no',
                'depth': depth,
                'has_children': bool(child_nodes),
                'children': child_nodes,
            }

        tree = []
        for root in root_resources:
            if root.id not in visited:
                node = _build_node(root)
                if node:
                    tree.append(node)

        # Compute sectionId for every tree node:
        # 1. Nodes with a visible section → own id
        # 2. Structural parents → nearest descendant's section id
        # 3. If no descendant has a section → nearest ancestor's section id
        #
        # Also compute highlightIds: set of all section IDs that would
        # "belong" to this node (self + all descendants). Used so that
        # when a child is active but hidden (parent collapsed), the
        # parent gets highlighted instead.
        def _assign_section_ids(nodes, ancestor_section_id=False, depth=0):
            for node in nodes:
                sec = sections_map.get(node['id'])
                if sec:
                    sec['depth'] = depth
                if sec and sec['visible']:
                    node['sectionId'] = node['id']
                    _assign_section_ids(
                        node.get('children', []),
                        ancestor_section_id=node['id'],
                        depth=depth + 1,
                    )
                else:
                    desc_id = _find_first_visible_section(
                        node.get('children', [])
                    )
                    node['sectionId'] = desc_id or ancestor_section_id or False
                    _assign_section_ids(
                        node.get('children', []),
                        ancestor_section_id=node['sectionId'] or ancestor_section_id,
                        depth=depth + 1,
                    )
                # Collect all section IDs that belong to this subtree
                node['highlightIds'] = set()
                if node.get('sectionId'):
                    node['highlightIds'].add(node['sectionId'])
                for child in node.get('children', []):
                    node['highlightIds'].update(child.get('highlightIds', set()))

        def _find_first_visible_section(nodes):
            for node in nodes:
                sec = sections_map.get(node['id'])
                if sec and sec['visible']:
                    return node['id']
                result = _find_first_visible_section(node.get('children', []))
                if result:
                    return result
            return False

        _assign_section_ids(tree)

        _logger.info(
            "Course Explorer: built tree and %d content sections in %.3fs",
            len(sections_map),
            time.perf_counter() - started_at,
        )

        # Enrich each section with quiz-type child/supporting resources.
        # A quiz is any resource whose type has assessment=True.
        # Pre-fetch task data for the current student in a single query.
        student = self.env.user.partner_id

        def _has_student_visible_question(resource):
            return resource.has_question not in ('no', 'hidden')

        quiz_resource_ids = set()
        for res in all_resources:
            for child in res.child_ids:
                if (
                    child.type_id
                    and child.type_id.assessment
                    and _has_student_visible_question(child)
                ):
                    quiz_resource_ids.add(child.id)
            for sup in res.supporting_resource_ids:
                if (
                    sup.type_id
                    and sup.type_id.assessment
                    and _has_student_visible_question(sup)
                ):
                    quiz_resource_ids.add(sup.id)

        chapter_tags_by_section = {}
        chapter_tag_ids = set()
        for res in all_resources:
            chapter_tags = res.tag_ids.filtered(
                lambda tag: bool(
                    re.fullmatch(r'ch\d{2}', (tag.name or '').strip(), re.IGNORECASE)
                )
            )
            chapter_tags_by_section[res.id] = chapter_tags
            chapter_tag_ids.update(chapter_tags.ids)

        chapter_assessments_by_match = {}
        chapter_assessments_by_section = {}
        chapter_subjects = all_resources.mapped('subjects')
        if chapter_tag_ids and chapter_subjects:
            tagged_assessments = self.search([
                ('type_id.assessment', '=', True),
                ('has_question', 'not in', ['no', 'hidden']),
                ('tag_ids', 'in', list(chapter_tag_ids)),
                ('subjects', 'in', chapter_subjects.ids),
            ])
            tagged_assessments.mapped('tag_ids')
            tagged_assessments.mapped('subjects')
            chapter_tag_records = self.env['aps.resource.tags'].browse(
                list(chapter_tag_ids)
            )
            for assessment in tagged_assessments:
                if any(
                    tag.name == 'State:Finalised'
                    for tag in assessment.tag_ids
                ):
                    continue
                for tag in assessment.tag_ids & chapter_tag_records:
                    for subject in assessment.subjects & chapter_subjects:
                        match_key = (tag.id, subject.id)
                        if match_key not in chapter_assessments_by_match:
                            chapter_assessments_by_match[match_key] = self.browse()
                        chapter_assessments_by_match[match_key] |= assessment

        for res in all_resources:
            matches = self.browse()
            for tag in chapter_tags_by_section[res.id]:
                for subject in res.subjects:
                    matches |= chapter_assessments_by_match.get(
                        (tag.id, subject.id),
                        self.browse(),
                    )
            if matches:
                chapter_assessments_by_section[res.id] = matches
                quiz_resource_ids.update(matches.ids)

        task_map = {}  # resource_id -> task record
        if quiz_resource_ids and student:
            tasks = self.env['aps.resource.task'].search([
                ('resource_id', 'in', list(quiz_resource_ids)),
                ('student_id', '=', student.id),
            ])
            for task in tasks:
                task_map[task.resource_id.id] = task

        def _is_quiz_resource(resource):
            return bool(
                resource.type_id
                and (resource.type_id.name or '').strip().casefold() == 'quiz'
            )

        def _quiz_id_from_resource(resource):
            if not _is_quiz_resource(resource):
                return False
            try:
                values = parse_qs(urlsplit(resource.url or '').query).get('quiz_id', [])
                quiz_id = int(values[0]) if values else 0
            except (TypeError, ValueError):
                return False
            return quiz_id if quiz_id > 0 else False

        def _assessment_display_name(resource):
            name = resource.name or ''
            if not resource.type_id or resource.type_id.name != 'Question (Past Paper)':
                return name

            names = [name]
            parent = resource.primary_parent_id
            visited_ids = {resource.id}
            while parent and parent.id not in visited_ids:
                visited_ids.add(parent.id)
                names.append(parent.name or '')
                if parent.type_id and parent.type_id.name == 'Past Paper':
                    return ' > '.join(reversed(names))
                parent = parent.primary_parent_id
            return name

        _logger.info(
            "Course Explorer: quiz lookup found %d quiz resources and %d "
            "student tasks in %.3fs",
            len(quiz_resource_ids),
            len(task_map),
            time.perf_counter() - started_at,
        )

        for res in all_resources:
            sec = sections_map.get(res.id)
            if not sec:
                continue
            quizzes = []
            seen_quiz_ids = set()
            # Child resources that are quizzes
            for child in res.child_ids:
                if (
                    child.type_id
                    and child.type_id.assessment
                    and _has_student_visible_question(child)
                    and child.id not in seen_quiz_ids
                ):
                    seen_quiz_ids.add(child.id)
                    task = task_map.get(child.id)
                    quizzes.append({
                        'id': child.id,
                        'name': child.name or '',
                        'description': child.description or '',
                        'displayName': _assessment_display_name(child),
                        'typeName': child.type_id.name or '',
                        'isQuiz': _is_quiz_resource(child),
                        'quizId': _quiz_id_from_resource(child),
                        'outOfMarks': child.marks or 0,
                        'weightedResult': task.weighted_result if task else 0,
                        'attempts': task.submission_count if task else 0,
                        'lastResult': task.last_result if task else 0,
                        'state': task.state if task else 'unassigned',
                    })
            # Supporting resources that are quizzes
            for sup in res.supporting_resource_ids:
                if (
                    sup.type_id
                    and sup.type_id.assessment
                    and _has_student_visible_question(sup)
                    and sup.id not in seen_quiz_ids
                ):
                    seen_quiz_ids.add(sup.id)
                    task = task_map.get(sup.id)
                    quizzes.append({
                        'id': sup.id,
                        'name': sup.name or '',
                        'description': sup.description or '',
                        'displayName': _assessment_display_name(sup),
                        'typeName': sup.type_id.name or '',
                        'isQuiz': _is_quiz_resource(sup),
                        'quizId': _quiz_id_from_resource(sup),
                        'outOfMarks': sup.marks or 0,
                        'weightedResult': task.weighted_result if task else 0,
                        'attempts': task.submission_count if task else 0,
                        'lastResult': task.last_result if task else 0,
                        'state': task.state if task else 'unassigned',
                    })
            for assessment in chapter_assessments_by_section.get(res.id, self.browse()):
                if assessment.id in seen_quiz_ids:
                    continue
                seen_quiz_ids.add(assessment.id)
                task = task_map.get(assessment.id)
                quizzes.append({
                    'id': assessment.id,
                    'name': assessment.name or '',
                    'description': assessment.description or '',
                    'displayName': _assessment_display_name(assessment),
                    'typeName': assessment.type_id.name or '',
                    'isQuiz': _is_quiz_resource(assessment),
                    'quizId': _quiz_id_from_resource(assessment),
                    'outOfMarks': assessment.marks or 0,
                    'weightedResult': task.weighted_result if task else 0,
                    'attempts': task.submission_count if task else 0,
                    'lastResult': task.last_result if task else 0,
                    'state': task.state if task else 'unassigned',
                })
            sec['quizzes'] = quizzes
            non_assessment_supporting_ids = set(
                res.supporting_resource_ids.filtered(
                    lambda supporting: not supporting.type_id.assessment
                ).ids
            )
            sec['supportingResources'] = [
                link
                for link in (res.supporting_resources_buttons or [])
                if not link.get('is_main')
                and link.get('id') in non_assessment_supporting_ids
            ]
            supporting_link_ids = {
                link.get('id') for link in sec['supportingResources']
            }
            for child in res.child_ids.filtered(
                lambda item: item.id in course_explorer_link_child_ids
            ).sorted(key=lambda item: (item.sequence or 0, item.name or '')):
                main_link = next(
                    (
                        link
                        for link in (child.supporting_resources_buttons or [])
                        if link.get('is_main')
                    ),
                    None,
                )
                if not main_link and child.notes and child.has_question == 'no':
                    main_link = {
                        'id': child.id,
                        'name': child.name or child.display_name,
                        'url': None,
                        'icon_url': (
                            '/web/image/aps.resources/%d/type_icon' % child.id
                            if child.type_icon else False
                        ),
                        'type_name': child.type_id.name if child.type_id else 'Resource',
                        'is_main': False,
                        'out_of_marks': child.marks,
                        'link_type': 'notes',
                    }
                if main_link and main_link.get('id') not in supporting_link_ids:
                    sec['supportingResources'].append({
                        **main_link,
                        'is_main': False,
                    })
                    supporting_link_ids.add(main_link.get('id'))
            quiz_results = [
                q['weightedResult']
                for q in quizzes
                if q.get('isQuiz') and q.get('weightedResult')
            ]
            other_results = [
                q['weightedResult']
                for q in quizzes
                if not q.get('isQuiz') and q.get('weightedResult')
            ]
            quiz_average = (
                round(sum(quiz_results) / len(quiz_results), 1)
                if quiz_results else 0
            )
            other_average = (
                round(sum(other_results) / len(other_results), 1)
                if other_results else 0
            )
            available_averages = []
            if quiz_results:
                available_averages.append(quiz_average)
            if other_results:
                available_averages.append(other_average)
            sec.update({
                'quizAvgWeightedResult': quiz_average,
                'otherAvgWeightedResult': other_average,
                'hasQuizScore': bool(quiz_results),
                'hasOtherScore': bool(other_results),
                'hasScore': bool(available_averages),
                'avgWeightedResult': (
                    round(sum(available_averages) / len(available_averages), 1)
                    if available_averages else 0
                ),
            })

        # Propagate combined and split scores, assessment presence, and quiz
        # submission status to tree nodes.
        def _apply_avg_to_tree(nodes):
            for node in nodes:
                sec = sections_map.get(node['id'])
                if sec:
                    node['avgWeightedResult'] = sec.get('avgWeightedResult', 0)
                    node['quizAvgWeightedResult'] = sec.get('quizAvgWeightedResult', 0)
                    node['otherAvgWeightedResult'] = sec.get('otherAvgWeightedResult', 0)
                    node['hasQuizScore'] = sec.get('hasQuizScore', False)
                    node['hasOtherScore'] = sec.get('hasOtherScore', False)
                    node['hasScore'] = sec.get('hasScore', False)
                    node['hasQuizzes'] = bool(sec.get('quizzes'))
                    quizzes = sec.get('quizzes', [])
                    if quizzes:
                        node['allQuizzesSubmitted'] = all(
                            q.get('attempts', 0) > 0
                            for q in quizzes
                        )
                    else:
                        node['allQuizzesSubmitted'] = True
                else:
                    node['avgWeightedResult'] = 0
                    node['quizAvgWeightedResult'] = 0
                    node['otherAvgWeightedResult'] = 0
                    node['hasQuizScore'] = False
                    node['hasOtherScore'] = False
                    node['hasScore'] = False
                    node['hasQuizzes'] = False
                    node['allQuizzesSubmitted'] = True
                _apply_avg_to_tree(node.get('children', []))
        _apply_avg_to_tree(tree)

        # Collect content sections in tree traversal order (depth-first).
        # Parents appear before their children, each level sorted by
        # (sequence, name) — matching the visual tree order exactly.
        ordered_sections = []
        seen_section_ids = set()

        def _collect_sections(nodes):
            for node in nodes:
                sec = sections_map.get(node['id'])
                if sec and sec['visible'] and sec['id'] not in seen_section_ids:
                    sec['depth'] = node.get('depth', 0)
                    ordered_sections.append(sec)
                    seen_section_ids.add(sec['id'])
                _collect_sections(node.get('children', []))

        _collect_sections(tree)

        _logger.info(
            "Course Explorer: finished subject %s in %.3fs "
            "(%d tree roots, %d sections)",
            subject_id or 'all',
            time.perf_counter() - started_at,
            len(tree),
            len(ordered_sections),
        )

        if not include_html:
            for section in ordered_sections:
                section.pop('html', None)

        return {
            'tree': tree,
            'contentSections': ordered_sections,
        }

    @api.model
    def get_course_explorer_section_content(self, subject_id, resource_ids):
        """Return notes HTML for requested sections in a subject.

        Args:
            subject_id: optional ``aps.subject`` id.
            resource_ids: list of resource IDs from the Course Explorer tree.

        Returns:
            dict mapping each accessible resource ID to its notes HTML.
        """
        if not isinstance(resource_ids, (list, tuple)) or any(
            isinstance(resource_id, bool) or not isinstance(resource_id, int)
            for resource_id in resource_ids
        ):
            raise UserError(_('Resource IDs must be provided as a list of integers.'))

        requested_ids = set(resource_ids)
        if not requested_ids:
            return {}

        base_domain = [('show_in_hierarchy', '=', True)]
        allowed_subjects = self._get_course_explorer_allowed_subjects()
        if allowed_subjects is not None:
            base_domain.append(('subjects', 'in', allowed_subjects.ids))
        if subject_id:
            base_domain.append(('subjects', 'in', [subject_id]))

        all_hier = self.search(base_domain)
        has_notes_res = all_hier.filtered(lambda resource: resource.has_notes != 'no')
        extra_parents = self.env['aps.resources']
        for resource in has_notes_res:
            for parent in resource.parent_ids:
                if parent in all_hier and parent.has_notes == 'no':
                    extra_parents |= parent
        all_resources = has_notes_res | extra_parents
        requested_resources = all_resources.filtered(
            lambda resource: resource.id in requested_ids
        )

        suppressed_parents = set()
        for resource in requested_resources:
            if resource.has_notes == 'yes' and any(
                child.has_notes == 'use_parent'
                for child in (resource.child_ids & all_resources)
            ):
                suppressed_parents.add(resource.id)

        result = {}
        for resource in requested_resources:
            notes_html, _source_id = resource._resolve_notes()
            if resource.id in suppressed_parents and notes_html:
                notes_html = Markup(
                    self._truncate_course_explorer_notes(str(notes_html))
                )
            result[resource.id] = str(notes_html or '')
        return result

    # ------------------------------------------------------------------
    # Course Explorer student progress tracking
    # ------------------------------------------------------------------

    def _get_course_explorer_quiz_progress(self, resources, student_id):
        """Return optional Educational Games progress for Course Explorer.

        The Educational Games addon extends this hook without making
        ``aps_sis`` depend on it.  The returned mapping is keyed by resource
        ID and contains values such as ``quizProgress`` and question counts.
        """
        return None

    def _course_explorer_combined_progress_for_resource(self, resource, student_id, quiz_progress=None):
        """Return the combined progress for one resource without hierarchy aggregation."""
        submission = self.env['aps.resource.submission'].search([
            ('task_id.resource_id', '=', resource.id),
            ('task_id.student_id', '=', student_id),
            ('is_course_explorer', '=', True),
        ], order='date_assigned desc, id desc', limit=1)
        quiz_data = dict((quiz_progress or {}).get(resource.id, {}))
        manual_max = 50.0 if quiz_data.get('quizQuestionCount', 0) else 100.0
        manual_progress = manual_max if submission and submission.state == 'submitted' else 0.0
        quiz_component = float(quiz_data.get('quizProgress', 0.0))
        return manual_progress + quiz_component, manual_progress, quiz_component

    def _get_course_explorer_progress_data(self, resources, student_id):
        """Build combined Course Explorer progress for *resources*.

        Manual completion contributes 50 percentage points and the optional
        Educational Games question completion contributes the other 50.  The
        resource hierarchy is then averaged from the bottom up so parent
        progress reflects the combined child values rather than the stored
        manual-only submission progress.
        """
        started_at = time.perf_counter()
        quiz_progress = self._get_course_explorer_quiz_progress(resources, student_id)
        _logger.info(
            "Course Explorer progress: quiz progress completed for %d resources "
            "in %.3fs",
            len(resources),
            time.perf_counter() - started_at,
        )
        if quiz_progress is None:
            result = {}
            for resource in resources:
                data = resource._compute_resource_progress(student_id)
                result[resource.id] = data
            return result

        resource_ids = set(resources.ids)
        progress_by_id = {}

        submission_started_at = time.perf_counter()
        submissions = self.env['aps.resource.submission'].search([
            ('task_id.resource_id', 'in', list(resource_ids)),
            ('task_id.student_id', '=', student_id),
            ('is_course_explorer', '=', True),
        ], order='date_assigned desc, id desc')
        latest_submission_by_resource = {}
        for submission in submissions:
            resource_id = submission.task_id.resource_id.id
            if resource_id not in latest_submission_by_resource:
                latest_submission_by_resource[resource_id] = submission
        _logger.info(
            "Course Explorer progress: batched submission query took %.3fs "
            "(%d submissions)",
            time.perf_counter() - submission_started_at,
            len(submissions),
        )

        for resource in resources:
            submission = latest_submission_by_resource.get(resource.id)
            quiz_data = dict(quiz_progress.get(resource.id, {}))
            has_quiz_questions = bool(quiz_data.get('quizQuestionCount', 0))
            manual_max = 50.0 if has_quiz_questions else 100.0
            manual_progress = manual_max if submission and submission.state == 'submitted' else 0.0
            quiz_component = float(quiz_data.get('quizProgress', 0.0))
            progress_by_id[resource.id] = {
                'progress': manual_progress + quiz_component,
                'manualProgress': manual_progress,
                'manualProgressMax': manual_max,
                'quizProgress': quiz_component,
                'submissionState': submission.state if submission else None,
                'hasCheckbox': resource.has_notes != 'no',
                **quiz_data,
            }
        _logger.info(
            "Course Explorer progress: submission lookup completed for %d "
            "resources in %.3fs",
            len(resources),
            time.perf_counter() - started_at,
        )

        computed = {}
        active = set()

        def _combined_progress(resource):
            if resource.id in computed:
                return computed[resource.id]
            if resource.id in active:
                data = progress_by_id[resource.id]
                return {
                    'progress': data['progress'],
                    'manualProgress': data['manualProgress'],
                    'quizProgress': data['quizProgress'],
                }
            active.add(resource.id)

            child_resources = (resource.child_ids & resources).filtered(
                lambda child: child.id in resource_ids and child.show_in_hierarchy
            )
            child_values = [_combined_progress(child) for child in child_resources]
            own_data = progress_by_id[resource.id]

            if child_values:
                values = list(child_values)
                has_own_notes = resource.has_notes not in ('no', False)
                child_uses_parent_notes = any(
                    child.has_notes == 'use_parent' for child in child_resources
                )
                if has_own_notes and not child_uses_parent_notes:
                    values.append({
                        'progress': own_data['progress'],
                        'manualProgress': own_data['manualProgress'],
                        'quizProgress': own_data['quizProgress'],
                    })
                combined_progress = round(
                    sum(value['progress'] for value in values) / len(values),
                    1,
                )
                combined_manual_progress = round(
                    sum(value['manualProgress'] for value in values) / len(values),
                    1,
                )
                combined_quiz_progress = round(
                    combined_progress - combined_manual_progress,
                    1,
                )
            else:
                combined_progress = own_data['progress']
                combined_manual_progress = own_data['manualProgress']
                combined_quiz_progress = own_data['quizProgress']

            active.discard(resource.id)
            computed[resource.id] = {
                'progress': combined_progress,
                'manualProgress': combined_manual_progress,
                'quizProgress': combined_quiz_progress,
            }
            return computed[resource.id]

        for resource in resources:
            _combined_progress(resource)

        _logger.info(
            "Course Explorer progress: hierarchy aggregation completed in %.3fs",
            time.perf_counter() - started_at,
        )

        result = {}
        for resource in resources:
            data = dict(progress_by_id[resource.id])
            combined = computed.get(resource.id, {})
            data['progress'] = combined.get('progress', data['progress'])
            data['manualProgress'] = combined.get(
                'manualProgress',
                data['manualProgress'],
            )
            data['quizProgress'] = combined.get(
                'quizProgress',
                data['quizProgress'],
            )
            result[resource.id] = data
        return result

    def _compute_resource_progress(self, student_id):
        """Compute progress for a single resource for a given student.

        Returns a dict with:
          - progress: float 0-100
          - hasCheckbox: bool (True if this resource provided notes to the section)
          - submissionState: str or None
        """
        self.ensure_one()
        result = {
            'progress': 0.0,
            'manualProgress': 0.0,
            'manualProgressMax': 100.0,
            'quizProgress': 0.0,
            'hasCheckbox': False,
            'submissionState': None,
        }

        # Search across all matching tasks so progress follows an existing
        # submission even if more than one legacy task is present.
        submission = self.env['aps.resource.submission'].search([
            ('task_id.resource_id', '=', self.id),
            ('task_id.student_id', '=', student_id),
            ('is_course_explorer', '=', True),
        ], order='date_assigned desc, id desc', limit=1)
        if submission:
            result['manualProgress'] = 100.0 if submission.state == 'submitted' else 0.0
            result['progress'] = result['manualProgress'] + result['quizProgress']
            result['hasCheckbox'] = self.has_notes != 'no'
            result['submissionState'] = submission.state

        return result

    def _compute_children_average_progress(self, children_nodes, student_id):
        """Compute average progress from child tree nodes."""
        if not children_nodes:
            return 0.0
        total = sum(child.get('progress', 0.0) for child in children_nodes)
        return total / len(children_nodes) if children_nodes else 0.0

    @api.model
    def get_course_explorer_progress(self, student_id):
        """Return progress data for all resources in the tree for a given student.

        Includes both content resources (has_notes != 'no') and structural
        parent resources (has_notes == 'no') that serve as hierarchy nodes,
        so the tree always has complete progress data.

        Args:
            student_id: partner ID of the current student

        Returns:
            dict mapping resource_id -> progress data
        """
        started_at = time.perf_counter()
        if not student_id:
            return {}

        # Content resources
        has_notes_res = self.search([
            ('show_in_hierarchy', '=', True),
        ])

        # Structural parents: resources that are ancestors
        # of content resources — they need progress data for the tree display.
        extra_parents = self.env['aps.resources']
        for res in has_notes_res:
            for parent in res.parent_ids:
                if parent.show_in_hierarchy:
                    extra_parents |= parent

        all_resources = has_notes_res | extra_parents
        _logger.info(
            "Course Explorer progress: loaded %d resources in %.3fs",
            len(all_resources),
            time.perf_counter() - started_at,
        )
        result = self._get_course_explorer_progress_data(all_resources, student_id)
        _logger.info(
            "Course Explorer progress: finished in %.3fs (%d results)",
            time.perf_counter() - started_at,
            len(result),
        )
        return result

    @api.model
    def toggle_resource_completion(self, resource_id):
        """Toggle the completion state of a resource for the current student.

        - If no submission exists, create one (task + submission) with state='submitted' and progress=100
        - If submission exists with state='submitted', change to state='assigned' and progress=0
        - If submission exists with state='assigned', change to state='submitted' and progress=100

        Returns:
            dict with new state, progress, and parent progress updates
        """
        student = self.env.user.partner_id
        if not student:
            return {'error': 'No student partner found'}

        resource = self.browse(resource_id)
        if not resource.exists():
            return {'error': 'Resource not found'}

        quiz_progress = self._get_course_explorer_quiz_progress(resource, student.id)
        if quiz_progress is None:
            manual_completion_progress = 100.0
        else:
            quiz_data = quiz_progress.get(resource.id, {})
            manual_completion_progress = (
                50.0 if quiz_data.get('quizQuestionCount', 0) else 100.0
            )

        # Find or create task
        task = self.env['aps.resource.task'].search([
            ('resource_id', '=', resource.id),
            ('student_id', '=', student.id),
        ], limit=1)

        if not task:
            task = self.env['aps.resource.task'].create({
                'resource_id': resource.id,
                'student_id': student.id,
                'state': 'assigned',
            })

        # Find an existing submission across all tasks for this resource and
        # student. Do not limit the search to the first matching task.
        submission = self.env['aps.resource.submission'].search([
            ('task_id.resource_id', '=', resource.id),
            ('task_id.student_id', '=', student.id),
            ('is_course_explorer', '=', True),
        ], order='date_assigned desc, id desc', limit=1)

        if submission:
            # Toggle state
            if submission.state == 'submitted':
                submission.write({
                    'state': 'assigned',
                    # An incomplete Course Explorer item is progress-tracking
                    # data, not an active assignment in the student list.
                    'date_assigned': False,
                    'progress': 0.0,
                })
                new_state = 'assigned'
                new_progress = 0.0
            else:
                submission.write({
                    'state': 'submitted',
                    'date_assigned': fields.Date.today(),
                    'date_submitted': fields.Date.today(),
                    'progress': manual_completion_progress,
                })
                new_state = 'submitted'
                new_progress = 100.0
        else:
            # Create new submission with submitted state
            submission = self.env['aps.resource.submission'].create({
                'task_id': task.id,
                'submission_name': resource.display_name or resource.name or '',
                'date_assigned': fields.Date.today(),
                'state': 'submitted',
                'is_course_explorer': True,
                'date_submitted': fields.Date.today(),
                'progress': manual_completion_progress,
                'subjects': [(6, 0, resource.subjects.ids)],
            })
            new_state = 'submitted'
            new_progress = 100.0

            # Creation does not pass through the submission write override, so
            # explicitly propagate the first Course Explorer completion to all
            # ancestors as well.
            submission._propagate_progress_to_parents()

        # Collect parent updates from the auto-propagated data.
        # Walk the full ancestor chain (not just immediate parents) so
        # the UI can update progress rings on every level.
        parent_updates = {}
        visited = set()
        to_process = list(resource.parent_ids)
        while to_process:
            parent = to_process.pop(0)
            if parent.id in visited:
                continue
            visited.add(parent.id)
            parent_task = self.env['aps.resource.task'].search([
                ('resource_id', '=', parent.id),
                ('student_id', '=', student.id),
            ], limit=1)
            if parent_task:
                parent_sub = self.env['aps.resource.submission'].search([
                    ('task_id', '=', parent_task.id),
                    ('is_course_explorer', '=', True),
                ], order='date_assigned desc, id desc', limit=1)
                if parent_sub:
                    parent_updates[parent.id] = {
                        'progress': parent_sub.progress,
                        'name': parent.name or '',
                    }
            for grandparent in parent.parent_ids:
                if grandparent.id not in visited:
                    to_process.append(grandparent)

        progress_data = self._get_course_explorer_progress_data(
            self.search([]),
            student.id,
        )
        resource_progress = progress_data.get(resource.id, {})
        for parent_id, update in parent_updates.items():
            if parent_id in progress_data:
                update.update({
                    'progress': progress_data[parent_id]['progress'],
                    'manualProgress': progress_data[parent_id]['manualProgress'],
                    'manualProgressMax': progress_data[parent_id]['manualProgressMax'],
                    'quizProgress': progress_data[parent_id]['quizProgress'],
                })

        return {
            'resourceId': resource.id,
            'newState': new_state,
            'newProgress': resource_progress.get('progress', new_progress),
            'manualProgress': resource_progress.get('manualProgress', 0.0),
            'quizProgress': resource_progress.get('quizProgress', 0.0),
            'parentUpdates': parent_updates,
        }
