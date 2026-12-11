import json
import re
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from lxml import html

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests import Form, TransactionCase
from odoo.tests.common import new_test_user
from odoo.addons.aps_sis.models.submissions.model import sentinel_zero


class TestSubmissionAnswerQuestionPreference(TransactionCase):

    def test_preference_is_persistent_and_isolated_per_user(self):
        first_user = new_test_user(
            self.env,
            login='submission_question_preference_first',
            groups='base.group_user,aps_sis.group_aps_student',
        )
        second_user = new_test_user(
            self.env,
            login='submission_question_preference_second',
            groups='base.group_user,aps_sis.group_aps_student',
        )
        first_user.partner_id.is_student = True
        second_user.partner_id.is_student = True
        first_resource = self.env['aps.resources'].create({
            'name': 'First Submission Question Preference Resource',
            'has_question': 'yes',
            'question': '<p>Question</p>',
        })
        second_resource = self.env['aps.resources'].create({
            'name': 'Second Submission Question Preference Resource',
            'has_question': 'yes',
            'question': '<p>Question</p>',
        })
        first_task = self.env['aps.resource.task'].create({
            'resource_id': first_resource.id,
            'student_id': first_user.partner_id.id,
        })
        second_task = self.env['aps.resource.task'].create({
            'resource_id': second_resource.id,
            'student_id': first_user.partner_id.id,
        })
        other_user_task = self.env['aps.resource.task'].create({
            'resource_id': first_resource.id,
            'student_id': second_user.partner_id.id,
        })
        submissions = self.env['aps.resource.submission']
        first_submission = submissions.create({
            'task_id': first_task.id,
            'state': 'assigned',
        })
        second_submission = submissions.create({
            'task_id': second_task.id,
            'state': 'assigned',
        })
        other_user_submission = submissions.create({
            'task_id': other_user_task.id,
            'state': 'assigned',
        })

        first_submission.with_user(first_user).write({
            'show_answer_and_question_side_by_side': True,
        })

        self.assertTrue(
            first_submission.with_user(first_user).show_answer_and_question_side_by_side
        )
        self.assertTrue(
            second_submission.with_user(first_user).show_answer_and_question_side_by_side
        )
        self.assertFalse(
            other_user_submission.with_user(second_user).show_answer_and_question_side_by_side
        )


class TestAPSStickerAwardUrl(TransactionCase):

    def setUp(self):
        super().setUp()
        self.env['ir.config_parameter'].sudo().set_param(
            'web.base.url',
            'http://local.odoo1:8069',
        )

    def test_sticker_award_uses_current_request_url_root(self):
        with patch(
            'odoo.addons.aps_sis.models.submissions.actions.request'
        ) as current_request:
            current_request.httprequest.url_root = 'https://school.example/'
            base_url = self.env[
                'aps.resource.submission'
            ]._get_sticker_award_base_url()

        self.assertEqual(base_url, 'https://school.example')

    def test_submission_routes_share_one_sticker_scope(self):
        submission = SimpleNamespace(
            _name='aps.resource.submission',
            id=762234,
        )
        submission_model = self.env['aps.resource.submission']
        base_url = 'http://local.odoo1:8069'
        scopes = [
            submission_model._get_sticker_award_url_scope(
                submission,
                f'{base_url}/odoo/apex-my-submissions/762234',
                base_url,
            ),
            submission_model._get_sticker_award_url_scope(
                submission,
                f'{base_url}/odoo/aps.resource.submission/762234',
                base_url,
            ),
            submission_model._get_sticker_award_url_scope(
                submission,
                f'{base_url}/odoo/action-1121',
                base_url,
            ),
            submission_model._get_sticker_award_url_scope(
                submission,
                f'{base_url}/odoo/apex-dashboard/aps.resource.submission/'
                'aps.resource.submission/762234',
                base_url,
            ),
        ]

        self.assertEqual(
            scopes,
            [f'{base_url}/odoo/aps.resource.submission/762234'] * 4,
        )

    def test_sticker_award_catalog_uses_same_origin_image_url(self):
        sticker = self.env['aui.sticker'].sudo().create({
            'name': 'Award URL Test Sticker',
            'image_path': 'static/img/stickers/test.svg',
        })

        resolved = self.env[
            'aps.resource.submission'
        ]._resolve_sticker_award(sticker.id)

        self.assertEqual(
            resolved['image_url'],
            '/aui_enhancements/static/img/stickers/test.svg',
        )

    def test_sticker_scope_uses_configured_host_when_page_origin_differs(self):
        self.env['ir.config_parameter'].sudo().set_param(
            'web.base.url',
            'https://canonical.school',
        )
        submission = SimpleNamespace(
            _name='aps.resource.submission',
            id=746249,
        )
        scope = self.env[
            'aps.resource.submission'
        ]._get_sticker_award_url_scope(
            submission,
            'https://mvis.school/odoo/apex-aps-resource-submissions/746249',
            'http://odoo-internal:8069',
        )

        self.assertEqual(
            scope,
            'https://canonical.school/odoo/aps.resource.submission/746249',
        )


class TestAPSSubmissionMassUpdateWizard(TransactionCase):

    def test_selection_options_match_submission_fields(self):
        submissions = self.env['aps.resource.submission']
        wizard = self.env['aps.submission.mass.update.wizard']

        for field_name in ('state', 'due_status', 'notification_state'):
            with self.subTest(field_name=field_name):
                self.assertEqual(
                    wizard._fields[f'{field_name}_value'].selection,
                    submissions._fields[field_name].selection,
                )


class TestAPSResourceTaskSubmissionState(TransactionCase):

    def test_locked_resource_tag_sets_submission_due_status(self):
        tag = self.env['aps.resource.tags'].create({'name': 'State: Locked'})
        resource = self.env['aps.resources'].create({
            'name': 'Locked Submission Resource',
            'tag_ids': [(6, 0, tag.ids)],
        })
        task = self.env['aps.resource.task'].create({
            'resource_id': resource.id,
            'student_id': self.env['res.partner'].create({
                'name': 'Locked Submission Student',
                'is_student': True,
            }).id,
        })
        submission = self.env['aps.resource.submission'].create({
            'task_id': task.id,
            'state': 'assigned',
        })

        self.assertEqual(submission.due_status, 'locked')

    def test_locked_due_status_preserves_task_state(self):
        student = self.env['res.partner'].create({
            'name': 'Locked Completed Student',
            'is_student': True,
        })
        tag = self.env['aps.resource.tags'].create({'name': 'State: Locked'})
        resource = self.env['aps.resources'].create({
            'name': 'Locked Completed Resource',
            'tag_ids': [(6, 0, tag.ids)],
        })
        task = self.env['aps.resource.task'].create({
            'resource_id': resource.id,
            'student_id': student.id,
        })
        submission = self.env['aps.resource.submission'].create({
            'task_id': task.id,
            'state': 'complete',
            'date_submitted': fields.Date.today(),
        })

        task._update_state_from_submissions()

        self.assertEqual(submission.due_status, 'locked')
        self.assertEqual(task.state, 'complete')

    def test_not_submitted_submission_sets_task_overdue(self):
        student = self.env['res.partner'].create({
            'name': 'Overdue Submission Student',
            'is_student': True,
        })
        resource = self.env['aps.resources'].create({
            'name': 'Overdue Submission Resource',
        })
        task = self.env['aps.resource.task'].create({
            'resource_id': resource.id,
            'student_id': student.id,
        })
        submission = self.env['aps.resource.submission'].create({
            'task_id': task.id,
            'state': 'complete',
            'date_due': fields.Date.add(fields.Date.today(), days=-20),
            'date_completed': fields.Date.add(fields.Date.today(), days=-5),
            'date_submitted': False,
        })

        self.assertEqual(submission.due_status, 'not_submitted')

        task._update_state_from_submissions()

        self.assertEqual(task.state, 'overdue')


class TestAPSResourceSubmissionAutoScore(TransactionCase):
    """Tests for the auto_score field and parent score calculation."""

    def setUp(self):
        super().setUp()
        # Create a student partner
        self.student = self.env['res.partner'].create({
            'name': 'Test Student',
            'is_student': True,
        })

        # Create parent resource with marks = sum of children (5+6+3=14)
        self.parent_resource = self.env['aps.resources'].create({
            'name': 'Q1',
            'marks': 14.0,
        })

        # Create three child resources
        self.child_resource_a = self.env['aps.resources'].create({
            'name': 'Q1a',
            'marks': 5.0,
            'parent_ids': [(6, 0, [self.parent_resource.id])],
            'primary_parent_id': self.parent_resource.id,
        })
        self.child_resource_b = self.env['aps.resources'].create({
            'name': 'Q1b',
            'marks': 6.0,
            'parent_ids': [(6, 0, [self.parent_resource.id])],
            'primary_parent_id': self.parent_resource.id,
        })
        self.child_resource_c = self.env['aps.resources'].create({
            'name': 'Q1c',
            'marks': 3.0,
            'parent_ids': [(6, 0, [self.parent_resource.id])],
            'primary_parent_id': self.parent_resource.id,
        })

        # Create tasks (parent + children) for the student
        self.parent_task = self.env['aps.resource.task'].create({
            'resource_id': self.parent_resource.id,
            'student_id': self.student.id,
        })
        self.child_task_a = self.env['aps.resource.task'].create({
            'resource_id': self.child_resource_a.id,
            'student_id': self.student.id,
        })
        self.child_task_b = self.env['aps.resource.task'].create({
            'resource_id': self.child_resource_b.id,
            'student_id': self.student.id,
        })
        self.child_task_c = self.env['aps.resource.task'].create({
            'resource_id': self.child_resource_c.id,
            'student_id': self.student.id,
        })

        # Create submissions with a shared label so parent can be found
        self.parent_submission = self.env['aps.resource.submission'].create({
            'task_id': self.parent_task.id,
            'submission_name': 'Q1',
            'submission_label': 'Exam2025',
            'auto_score': True,
        })
        self.child_sub_a = self.env['aps.resource.submission'].create({
            'task_id': self.child_task_a.id,
            'submission_name': 'Q1a',
            'submission_label': 'Exam2025',
            'submission_order': 1,
        })
        self.child_sub_b = self.env['aps.resource.submission'].create({
            'task_id': self.child_task_b.id,
            'submission_name': 'Q1b',
            'submission_label': 'Exam2025',
            'submission_order': 2,
        })
        self.child_sub_c = self.env['aps.resource.submission'].create({
            'task_id': self.child_task_c.id,
            'submission_name': 'Q1c',
            'submission_label': 'Exam2025',
            'submission_order': 3,
        })

    def test_auto_score_defaults_to_true(self):
        """New submissions should have auto_score=True by default."""
        sub = self.env['aps.resource.submission'].create({
            'task_id': self.parent_task.id,
            'submission_name': 'New',
        })
        self.assertTrue(sub.auto_score)

    def test_permit_resubmission_defaults_to_true(self):
        """Resubmission is permitted by default on submissions and in the Assign wizard."""
        submission = self.env['aps.resource.submission'].create({
            'task_id': self.parent_task.id,
            'submission_name': 'Resubmission setting',
        })
        self.assertTrue(submission.permit_resubmission)

        wizard_defaults = self.env['aps.assign.students.wizard'].with_context(
            default_resource_id=self.parent_resource.id
        ).default_get(['permit_resubmission'])
        self.assertTrue(wizard_defaults['permit_resubmission'])

        submission.permit_resubmission = False
        self.assertFalse(submission.permit_resubmission)

    def test_exam_condition_is_propagated_by_assignment_wizard(self):
        self.assertEqual(self.parent_submission.exam_condition, 'no')

        wizard = self.env['aps.assign.students.wizard'].with_context(
            default_date_assigned=False
        ).new({
            'resource_id': self.parent_resource.id,
            'custom_submission_name': 'Exam resource',
            'submission_label': 'Exam resource',
            'date_due': fields.Date.today(),
            'assigned_by': False,
            'exam_condition': 'yes_release_scores',
            'student_line_ids': [(0, 0, {'student_id': self.student.id})],
            'affected_resource_line_ids': [(0, 0, {
                'resource_id': self.parent_resource.id,
                'selected': True,
            }), (0, 0, {
                'resource_id': self.child_resource_a.id,
                'selected': True,
            })],
        })

        wizard.action_assign_students()

        assigned = self.env['aps.resource.submission'].search([
            ('task_id.resource_id', 'in', [
                self.parent_resource.id,
                self.child_resource_a.id,
            ]),
            ('exam_condition', '=', 'yes_release_scores'),
        ])
        self.assertEqual(len(assigned), 2)
        self.assertEqual(set(assigned.mapped('exam_condition')), {'yes_release_scores'})

    def test_assignment_due_status_applies_to_selected_resource_tree(self):
        grandchild = self.env['aps.resources'].create({
            'name': 'Q1a.i',
            'parent_ids': [(6, 0, [self.child_resource_a.id])],
            'primary_parent_id': self.child_resource_a.id,
        })
        second_student = self.env['res.partner'].create({
            'name': 'Second Due Status Student',
            'is_student': True,
        })
        self.parent_submission.write({
            'date_due': fields.Date.add(fields.Date.today(), days=-1),
        })
        self.assertEqual(self.parent_submission.due_status, 'late')

        label = 'Locked resource tree'
        wizard = self.env['aps.assign.students.wizard'].with_context(
            default_date_assigned=False
        ).create({
            'resource_id': self.parent_resource.id,
            'custom_submission_name': label,
            'submission_label': label,
            'date_assigned': fields.Date.add(fields.Date.today(), days=-1),
            'date_due': fields.Date.add(fields.Date.today(), days=7),
            'due_status': 'locked',
            'assigned_by': False,
            'notify_student': False,
            'student_line_ids': [
                (0, 0, {'student_id': self.student.id}),
                (0, 0, {'student_id': second_student.id}),
            ],
            'affected_resource_line_ids': [
                (0, 0, {'resource_id': self.parent_resource.id, 'selected': True}),
                (0, 0, {'resource_id': self.child_resource_a.id, 'selected': True}),
                (0, 0, {'resource_id': grandchild.id, 'selected': True}),
                (0, 0, {'resource_id': self.child_resource_b.id, 'selected': False}),
            ],
        })

        wizard.action_assign_students()

        submissions = self.env['aps.resource.submission'].search([
            ('submission_label', '=', label),
        ])
        self.assertEqual(len(submissions), 6)
        self.assertEqual(
            set(submissions.mapped('resource_id').ids),
            {self.parent_resource.id, self.child_resource_a.id, grandchild.id},
        )
        self.assertEqual(
            set(submissions.mapped('student_id').ids),
            {self.student.id, second_student.id},
        )
        submissions.flush_recordset(['due_status'])
        submissions.invalidate_recordset(['due_status'])
        self.assertEqual(set(submissions.mapped('due_status')), {'locked'})

        submissions.write({'submission_active': True})
        student_user = self._create_student_user()
        for submission in submissions.filtered(lambda sub: sub.student_id == self.student):
            with self.assertRaisesRegex(AccessError, 'locked'):
                submission.with_user(student_user).write({'answer': 'Not allowed'})

    def test_assignment_line_due_status_defaults_and_form_overrides(self):
        wizard = self.env['aps.assign.students.wizard'].create({
            'resource_id': self.parent_resource.id,
            'date_assigned': fields.Date.today(),
            'date_due': fields.Date.add(fields.Date.today(), days=7),
            'due_status': 'locked',
        })
        wizard._onchange_resource_id()
        wizard_form = Form(wizard)
        self.assertEqual(len(wizard_form.affected_resource_line_ids), 4)
        for index in range(4):
            with wizard_form.affected_resource_line_ids.edit(index) as line_form:
                self.assertEqual(line_form.due_status, 'locked')
                self.assertEqual(line_form.display_name, line_form.resource_id.name)
        with wizard_form.affected_resource_line_ids.edit(1) as line_form:
            line_form.due_status = 'late'
        with wizard_form.affected_resource_line_ids.edit(2) as line_form:
            line_form.due_status = False

        wizard = wizard_form.save()
        lines = wizard.affected_resource_line_ids
        lines.flush_recordset(['due_status'])
        lines.invalidate_recordset(['due_status'])
        self.assertEqual(lines.mapped('due_status'), ['locked', 'late', False, 'locked'])

        with Form(wizard) as wizard_form:
            wizard_form.due_status = 'early'
            for index in range(4):
                with wizard_form.affected_resource_line_ids.edit(index) as line_form:
                    self.assertEqual(line_form.due_status, 'early')
        self.assertEqual(set(lines.mapped('due_status')), {'early'})

    def test_assignment_resource_list_column_defaults(self):
        arch = self.env['aps.assign.students.wizard'].get_view(
            view_id=self.env.ref('aps_sis.view_aps_assign_students_wizard').id,
            view_type='form',
        )['arch']
        resource_list = html.fromstring(arch).xpath(
            "//field[@name='affected_resource_line_ids']/list"
        )[0]
        columns = {column.get('name'): column for column in resource_list}
        self.assertEqual(columns['display_name'].get('optional'), 'show')
        self.assertEqual(columns['due_status'].get('optional'), 'show')
        for field_name in ('url', 'supporting_resources_buttons'):
            self.assertEqual(columns[field_name].get('optional'), 'hide')
            self.assertFalse(columns[field_name].get('invisible'))
            self.assertFalse(columns[field_name].get('column_invisible'))

    def test_assignment_uses_each_resource_line_due_status(self):
        second_student = self.env['res.partner'].create({
            'name': 'Second Per-Resource Status Student',
            'is_student': True,
        })
        label = 'Per-resource due statuses'
        wizard = self.env['aps.assign.students.wizard'].create({
            'resource_id': self.parent_resource.id,
            'custom_submission_name': label,
            'submission_label': label,
            'date_assigned': fields.Date.today(),
            'date_due': fields.Date.add(fields.Date.today(), days=7),
            'due_status': 'locked',
            'assigned_by': False,
            'notify_student': False,
            'student_line_ids': [
                (0, 0, {'student_id': self.student.id}),
                (0, 0, {'student_id': second_student.id}),
            ],
            'affected_resource_line_ids': [
                (0, 0, {'resource_id': self.parent_resource.id, 'selected': True}),
                (0, 0, {
                    'resource_id': self.child_resource_a.id,
                    'selected': True,
                    'due_status': 'late',
                }),
                (0, 0, {
                    'resource_id': self.child_resource_b.id,
                    'selected': True,
                    'due_status': False,
                }),
                (0, 0, {
                    'resource_id': self.child_resource_c.id,
                    'selected': False,
                    'due_status': 'early',
                }),
            ],
        })

        wizard.action_assign_students()

        submissions = self.env['aps.resource.submission'].search([
            ('submission_label', '=', label),
        ])
        self.assertEqual(len(submissions), 6)
        submissions.flush_recordset(['due_status'])
        submissions.invalidate_recordset(['due_status'])
        expected_statuses = {
            self.parent_resource.id: 'locked',
            self.child_resource_a.id: 'late',
            self.child_resource_b.id: False,
        }
        for student in self.student | second_student:
            student_submissions = submissions.filtered(lambda sub: sub.student_id == student)
            self.assertEqual(
                {sub.resource_id.id: sub.due_status for sub in student_submissions},
                expected_statuses,
            )
        self.assertEqual(
            set(submissions.filtered(
                lambda sub: sub.resource_id == self.child_resource_a
            ).mapped('task_id.state')),
            {'overdue'},
        )

    def test_assignment_due_status_updates_task_state(self):
        teacher = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Due Status Teacher',
            'login': f'test_due_status_teacher_{self.student.id}',
            'groups_id': [(6, 0, [
                self.env.ref('base.group_user').id,
                self.env.ref('aps_sis.group_aps_teacher').id,
            ])],
        })
        resources = self.env['aps.resources'].with_user(teacher)
        parent = resources.create({'name': 'Teacher Due Status Parent'})
        child = resources.create({
            'name': 'Teacher Due Status Child',
            'parent_ids': [(6, 0, parent.ids)],
            'primary_parent_id': parent.id,
        })
        label = 'Explicitly late resources'
        wizard = self.env['aps.assign.students.wizard'].with_user(teacher).create({
            'resource_id': parent.id,
            'custom_submission_name': label,
            'submission_label': label,
            'date_assigned': fields.Date.today(),
            'date_due': fields.Date.add(fields.Date.today(), days=7),
            'due_status': 'late',
            'assigned_by': False,
            'notify_student': False,
            'student_line_ids': [(0, 0, {'student_id': self.student.id})],
            'affected_resource_line_ids': [
                (0, 0, {'resource_id': parent.id, 'selected': True}),
                (0, 0, {'resource_id': child.id, 'selected': True}),
            ],
        })

        wizard.action_assign_students()

        submissions = self.env['aps.resource.submission'].search([
            ('submission_label', '=', label),
        ])
        self.assertEqual(len(submissions), 2)
        self.assertEqual(set(submissions.mapped('resource_id').ids), {parent.id, child.id})
        self.assertEqual(set(submissions.mapped('due_status')), {'late'})
        self.assertEqual(set(submissions.mapped('task_id.state')), {'overdue'})

        submissions.with_user(teacher).write({
            'date_due': fields.Date.add(fields.Date.today(), days=8),
        })
        self.assertFalse(any(submissions.mapped('due_status')))

    def test_assignment_without_due_status_keeps_automatic_calculation(self):
        tag = self.env['aps.resource.tags'].create({'name': 'State: Locked'})
        self.parent_resource.write({'tag_ids': [(4, tag.id)]})
        label = 'Automatically calculated status'
        wizard_model = self.env['aps.assign.students.wizard']
        wizard = wizard_model.with_context(default_date_assigned=False).new({
            'resource_id': self.parent_resource.id,
            'custom_submission_name': label,
            'submission_label': label,
            'date_due': fields.Date.add(fields.Date.today(), days=-1),
            'assigned_by': False,
            'notify_student': False,
            'student_line_ids': [(0, 0, {'student_id': self.student.id})],
            'affected_resource_line_ids': [
                (0, 0, {'resource_id': self.parent_resource.id, 'selected': True}),
                (0, 0, {'resource_id': self.child_resource_a.id, 'selected': True}),
            ],
        })
        self.assertFalse(wizard.due_status)
        arch = wizard_model.get_view(
            view_id=self.env.ref('aps_sis.view_aps_assign_students_wizard').id,
            view_type='form',
        )['arch']
        self.assertTrue(html.fromstring(arch).xpath(
            "//field[@name='date_due']/following-sibling::field[@name='due_status']"
        ))
        self.assertEqual(
            wizard_model.fields_get(['due_status'])['due_status']['selection'],
            self.env['aps.resource.submission'].fields_get(['due_status'])['due_status']['selection'],
        )

        wizard.action_assign_students()

        submissions = self.env['aps.resource.submission'].search([
            ('submission_label', '=', label),
        ])
        self.assertEqual(len(submissions), 2)
        self.assertEqual(
            {sub.resource_id.id: sub.due_status for sub in submissions},
            {self.parent_resource.id: 'locked', self.child_resource_a.id: 'late'},
        )

    def test_assignment_batches_follower_subscriptions_by_student(self):
        second_student = self.env['res.partner'].create({
            'name': 'Second Test Student',
            'is_student': True,
        })
        label = 'Follower batching test'
        wizard = self.env['aps.assign.students.wizard'].with_context(
            default_date_assigned=False
        ).new({
            'resource_id': self.parent_resource.id,
            'custom_submission_name': label,
            'submission_label': label,
            'date_due': fields.Date.today(),
            'assigned_by': False,
            'student_line_ids': [
                (0, 0, {'student_id': self.student.id}),
                (0, 0, {'student_id': second_student.id}),
            ],
            'affected_resource_line_ids': [
                (0, 0, {
                    'resource_id': self.parent_resource.id,
                    'selected': True,
                }),
                (0, 0, {
                    'resource_id': self.child_resource_a.id,
                    'selected': True,
                }),
            ],
        })
        submission_model_class = type(self.env['aps.resource.submission'])
        original_message_subscribe = submission_model_class.message_subscribe
        subscribe_calls = []

        def track_message_subscribe(records, *args, **kwargs):
            subscribe_calls.append((
                tuple(records.ids),
                tuple(sorted(kwargs.get('partner_ids') or [])),
            ))
            return original_message_subscribe(records, *args, **kwargs)

        with patch.object(
            submission_model_class,
            'message_subscribe',
            track_message_subscribe,
        ):
            wizard.action_assign_students()

        created = self.env['aps.resource.submission'].search([
            ('submission_label', '=', label),
        ])
        student_ids = {self.student.id, second_student.id}
        grouped_calls = [
            (record_ids, partner_ids)
            for record_ids, partner_ids in subscribe_calls
            if len(record_ids) > 1
            and len(partner_ids) == 1
            and partner_ids[0] in student_ids
        ]
        self.assertEqual(len(created), 4)
        self.assertEqual(len(grouped_calls), 2)
        for submission in created:
            follower_ids = submission.message_follower_ids.mapped('partner_id').ids
            self.assertIn(submission.student_id.id, follower_ids)

    def test_parent_submission_lookup_is_reused_for_sibling_resources(self):
        submission_model_class = type(self.env['aps.resource.submission'])
        original_search = submission_model_class.search
        parent_lookup_domains = []

        def count_parent_search(records, domain=None, *args, **kwargs):
            if domain and any(
                isinstance(term, (tuple, list))
                and len(term) == 3
                and term[0] == 'task_id.resource_id'
                and term[1] == '='
                and term[2] == self.parent_resource.id
                for term in domain
            ):
                parent_lookup_domains.append(domain)
            return original_search(records, domain, *args, **kwargs)

        with patch.object(submission_model_class, 'search', count_parent_search):
            (self.child_sub_a | self.child_sub_b)._link_created_parent_submissions()

        self.assertEqual(len(parent_lookup_domains), 1)
        self.assertEqual(self.child_sub_a.parent_submission_id, self.parent_submission)
        self.assertEqual(self.child_sub_b.parent_submission_id, self.parent_submission)

    def test_assignment_links_all_reused_resources_directly_to_new_root_per_student(self):
        original_paper = self.env['aps.resources'].create({'name': 'Original paper'})
        exam = self.env['aps.resources'].create({'name': 'Reused questions exam'})
        finalised_tag = self.env['aps.resource.tags'].create({'name': 'State:Finalised'})
        self.parent_resource.write({
            'parent_ids': [(6, 0, (original_paper | exam).ids)],
            'primary_parent_id': original_paper.id,
            'tag_ids': [(4, finalised_tag.id)],
        })
        second_student = self.env['res.partner'].create({
            'name': 'Second Reused Exam Student',
            'is_student': True,
        })
        label = 'Reused questions assignment'
        original_task = self.env['aps.resource.task'].create({
            'resource_id': original_paper.id,
            'student_id': self.student.id,
        })
        original_submission = self.env['aps.resource.submission'].create({
            'task_id': original_task.id,
            'submission_label': label,
        })
        previous = self.env['aps.resource.submission']
        for _attempt in range(2):
            wizard = self.env['aps.assign.students.wizard'].create({
                'resource_id': exam.id,
                'custom_submission_name': label,
                'submission_label': label,
                'date_assigned': fields.Date.today(),
                'date_due': fields.Date.add(fields.Date.today(), days=7),
                'assigned_by': False,
                'notify_student': False,
                'student_line_ids': [
                    (0, 0, {'student_id': self.student.id}),
                    (0, 0, {'student_id': second_student.id}),
                ],
                'affected_resource_line_ids': [
                    (0, 0, {
                        'resource_id': resource.id,
                        'selected': True,
                        'sequence': sequence,
                    })
                    for sequence, resource in enumerate((
                        self.child_resource_a, self.parent_resource, exam,
                    ), 1)
                ],
            })

            wizard.action_assign_students()

            created = self.env['aps.resource.submission'].search([
                ('submission_label', '=', label),
                ('task_id.resource_id', 'in', (
                    exam | self.parent_resource | self.child_resource_a
                ).ids),
                ('id', 'not in', previous.ids),
            ])
            self.assertEqual(len(created), 6)
            for student in self.student | second_student:
                student_submissions = created.filtered(
                    lambda submission: submission.student_id == student
                )
                root = student_submissions.filtered(
                    lambda submission: submission.resource_id == exam
                )
                group = student_submissions.filtered(
                    lambda submission: submission.resource_id == self.parent_resource
                )
                part = student_submissions.filtered(
                    lambda submission: submission.resource_id == self.child_resource_a
                )
                self.assertFalse(root.parent_submission_id)
                self.assertEqual(group.state, 'complete')
                self.assertEqual(part.state, 'assigned')
                self.assertEqual(group.parent_submission_id, root)
                self.assertEqual(part.parent_submission_id, root)
            previous |= created
        self.assertFalse(original_submission.parent_submission_id)
        self.assertFalse(self.child_sub_a.parent_submission_id)

    def test_assignment_without_root_keeps_existing_ancestor_linking(self):
        grandchild = self.env['aps.resources'].create({
            'name': 'Q1a.i',
            'parent_ids': [(4, self.child_resource_a.id)],
            'primary_parent_id': self.child_resource_a.id,
        })
        wizard = self.env['aps.assign.students.wizard'].create({
            'resource_id': self.parent_resource.id,
            'submission_label': 'Exam2025',
            'date_assigned': fields.Date.today(),
            'date_due': fields.Date.add(fields.Date.today(), days=7),
            'assigned_by': False,
            'notify_student': False,
            'student_line_ids': [(0, 0, {'student_id': self.student.id})],
            'affected_resource_line_ids': [
                (0, 0, {'resource_id': self.parent_resource.id, 'selected': False}),
                (0, 0, {'resource_id': self.child_resource_a.id, 'selected': True}),
                (0, 0, {'resource_id': grandchild.id, 'selected': True}),
            ],
        })
        existing = self.env['aps.resource.submission'].search([
            ('task_id.student_id', '=', self.student.id),
        ])

        wizard.action_assign_students()

        created = self.env['aps.resource.submission'].search([
            ('task_id.student_id', '=', self.student.id),
            ('id', 'not in', existing.ids),
        ])
        self.assertEqual(len(created), 2)
        child = created.filtered(
            lambda submission: submission.resource_id == self.child_resource_a
        )
        nested = created.filtered(
            lambda submission: submission.resource_id == grandchild
        )
        self.assertEqual(child.parent_submission_id, self.parent_submission)
        self.assertEqual(nested.parent_submission_id, child)

    def test_exam_condition_visibility_and_hidden_supporting_resources(self):
        hidden_tag = self.env['aps.resource.tags'].create({'name': 'Hide in Exams'})
        visible_support = self.env['aps.resources'].create({
            'name': 'Visible supporting resource',
            'url': 'https://example.com/visible',
        })
        hidden_support = self.env['aps.resources'].create({
            'name': 'Hidden supporting resource',
            'url': 'https://example.com/hidden',
            'tag_ids': [(4, hidden_tag.id)],
        })
        self.parent_resource.write({
            'url': 'https://example.com/main',
            'supporting_resource_ids': [(6, 0, [visible_support.id, hidden_support.id])],
        })
        self.parent_submission.write({'exam_condition': 'yes'})

        self.assertTrue(self.parent_submission.is_exam_condition_active)
        links = self.parent_submission.supporting_resources_buttons
        self.assertIn(self.parent_resource.id, [link['id'] for link in links])
        self.assertIn(visible_support.id, [link['id'] for link in links])
        self.assertNotIn(hidden_support.id, [link['id'] for link in links])

        self.parent_submission.write({'exam_condition': 'yes_release_scores'})
        self.assertFalse(self.parent_submission.is_exam_condition_active)
        self.assertIn(
            hidden_support.id,
            [link['id'] for link in self.parent_submission.supporting_resources_buttons],
        )

        self.parent_submission.write({'exam_condition': 'yes', 'state': 'complete'})
        self.assertFalse(self.parent_submission.is_exam_condition_active)
        self.assertIn(
            hidden_support.id,
            [link['id'] for link in self.parent_submission.supporting_resources_buttons],
        )

    def test_teacher_dashboard_returns_submission_groups(self):
        due_date = fields.Date.today() + timedelta(days=2)
        self.parent_submission.write({'date_due': due_date})
        self.child_sub_c.write({
            'date_due': fields.Date.today() - timedelta(days=1),
        })
        self.child_sub_a.write({'state': 'submitted'})
        self.child_sub_a.write({'submission_name': 'Q1 🢒 Q1a'})
        self.child_sub_b.write({'state': 'complete'})
        paper_type = self.env['aps.resource.types'].create({'name': 'Paper'})
        question_type = self.env['aps.resource.types'].create({'name': 'Question'})
        part_type = self.env['aps.resource.types'].create({'name': 'Part'})
        self.parent_resource.write({'type_id': paper_type.id})
        (self.child_resource_a | self.child_resource_b | self.child_resource_c).write({
            'type_id': question_type.id,
        })
        alternate_parent = self.env['aps.resources'].create({
            'name': 'Alternate Parent',
        })
        self.child_resource_b.write({
            'parent_ids': [(6, 0, [self.parent_resource.id, alternate_parent.id])],
            'primary_parent_id': alternate_parent.id,
        })
        grandchild_resource = self.env['aps.resources'].create({
            'name': 'Q1a-i',
            'parent_ids': [(6, 0, [self.child_resource_a.id])],
            'primary_parent_id': self.child_resource_a.id,
            'type_id': part_type.id,
        })
        grandchild_task = self.env['aps.resource.task'].create({
            'resource_id': grandchild_resource.id,
            'student_id': self.student.id,
        })
        grandchild_submission = self.env['aps.resource.submission'].create({
            'task_id': grandchild_task.id,
            'submission_name': 'Q1 🢒 Q1a 🢒 Part i',
            'submission_label': 'Exam2025',
        })
        other_label_submission = self.env['aps.resource.submission'].create({
            'task_id': grandchild_task.id,
            'submission_name': 'Q1 🢒 Q1a 🢒 Part ii',
            'submission_label': 'Exam2025 extension',
        })

        data = self.env['aps.resources'].get_teacher_dashboard_data(days=-1)
        groups = {
            (group['resource_id'], group['label']): group
            for group in data['submission_groups']
        }
        parent = groups[(self.parent_resource.id, 'Exam2025')]
        child = groups[(self.child_resource_a.id, 'Exam2025')]

        self.assertEqual(parent['total'], 1)
        self.assertEqual(parent['date_due'], str(due_date))
        self.assertEqual(parent['days_till_due'], 2)
        self.assertEqual(parent['title'], self.parent_submission.submission_name)
        self.assertNotIn(str(self.parent_submission.date_assigned), parent['title'])
        self.assertEqual(parent['child_count'], 5)
        self.assertEqual(parent['child_assigned_count'], 2)
        self.assertEqual(parent['child_overdue_count'], 1)
        self.assertEqual(
            groups[(self.child_resource_c.id, 'Exam2025')]['assigned_ids'],
            [],
        )
        self.assertEqual(
            groups[(self.child_resource_c.id, 'Exam2025')]['overdue_ids'],
            [self.child_sub_c.id],
        )
        self.assertEqual(parent['child_submitted_count'], 1)
        self.assertEqual(parent['child_finalised_count'], 1)
        self.assertEqual(parent['child_resource_count'], 3)
        self.assertEqual(set(parent['child_submission_ids']), {
            self.child_sub_a.id, self.child_sub_b.id, self.child_sub_c.id,
            grandchild_submission.id, other_label_submission.id,
        })
        self.assertEqual(parent['parent_key'], False)
        self.assertEqual(child['parent_key'], parent['key'])
        self.assertEqual(child['total'], 1)
        self.assertEqual(child['title'], 'Q1a')
        self.assertEqual(child['child_count'], 2)
        self.assertEqual(
            set(child['child_submission_ids']),
            {grandchild_submission.id, other_label_submission.id},
        )
        self.assertEqual(child['submitted'], 1)
        self.assertEqual(
            groups[(self.child_resource_b.id, 'Exam2025')]['parent_key'],
            parent['key'],
        )
        grandchild = groups[(grandchild_resource.id, 'Exam2025')]
        self.assertEqual(grandchild['title'], 'Part i')
        other_label_group = groups[(grandchild_resource.id, 'Exam2025 extension')]
        self.assertEqual(other_label_group['parent_key'], child['key'])
        self.assertNotEqual(
            groups[(self.parent_resource.id, 'Exam2025')]['type_id'],
            child['type_id'],
        )
        self.assertTrue({
                self.parent_resource.id,
                self.child_resource_a.id,
                self.child_resource_b.id,
                self.child_resource_c.id,
            }.issubset({group['resource_id'] for group in data['submission_groups']}))

    def test_teacher_dashboard_returns_category_favourites(self):
        category = self.env['aps.subject.category'].create({
            'name': 'Favourite Resource Category',
        })
        subject = self.env['aps.subject'].create({
            'name': 'Favourite Resource Subject',
            'category_id': category.id,
        })
        resource = self.env['aps.resources'].create({
            'name': 'Favourite Category Resource',
            'subjects': [(6, 0, [subject.id])],
            'favourite_user_ids': [(4, self.env.uid)],
        })

        data = self.env['aps.resources'].get_teacher_dashboard_data(
            category_id=category.id,
            days=-1,
        )

        favourites = data['favourite_resources']
        self.assertEqual([item['id'] for item in favourites], [resource.id])
        self.assertEqual(favourites[0]['display_name'], resource.display_name)

        all_categories_data = self.env['aps.resources'].get_teacher_dashboard_data(
            category_id=False,
            days=-1,
        )
        self.assertIn(
            resource.id,
            {item['id'] for item in all_categories_data['favourite_resources']},
        )

    def _create_student_user(self):
        return self.env['res.users'].with_context(no_reset_password=True).create({
            'name': self.student.name,
            'login': f'test_submission_student_{self.student.id}',
            'partner_id': self.student.id,
            'groups_id': [(6, 0, [
                self.env.ref('base.group_user').id,
                self.env.ref('aps_sis.group_aps_student').id,
            ])],
        })

    def test_time_submitted_requires_student_actor(self):
        student_user = self._create_student_user()
        submission = self.env['aps.resource.submission'].create({
            'task_id': self.child_task_a.id,
            'date_submitted': '2026-09-01',
        })

        submission.with_user(student_user).write({'state': 'submitted'})
        first_timestamp = submission.time_submitted
        self.assertTrue(first_timestamp)
        self.assertEqual(str(submission.date_submitted), '2026-09-01')

        submission.with_user(student_user).write({'submission_name': 'Student edit'})
        self.assertEqual(submission.time_submitted, first_timestamp)

        submission.with_user(student_user).write({'state': 'assigned'})
        self.assertEqual(submission.time_submitted, first_timestamp)
        with patch('odoo.addons.aps_sis.models.submissions.overrides.fields.Datetime.now',
                   return_value='2026-09-02 10:15:00'):
            submission.with_user(student_user).write({'state': 'submitted'})
        self.assertEqual(str(submission.time_submitted), '2026-09-02 10:15:00')

        manager_user = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Submission Manager',
            'login': f'test_submission_manager_{self.student.id}',
            'groups_id': [(6, 0, [
                self.env.ref('base.group_user').id,
                self.env.ref('aps_sis.group_aps_manager').id,
            ])],
        })
        manager_submission = self.env['aps.resource.submission'].create({
            'task_id': self.child_task_b.id,
        })
        manager_submission.with_user(manager_user).write({'state': 'submitted'})
        self.assertFalse(manager_submission.time_submitted)

        sudo_submission = self.env['aps.resource.submission'].create({
            'task_id': self.child_task_c.id,
        })
        sudo_submission.with_user(student_user).sudo().write({'state': 'submitted'})
        self.assertFalse(sudo_submission.time_submitted)

    def test_time_submitted_on_student_create_only(self):
        student_user = self._create_student_user()
        submission = self.env['aps.resource.submission'].with_user(student_user).create({
            'task_id': self.child_task_a.id,
            'state': 'submitted',
        })
        self.assertTrue(submission.time_submitted)
        self.assertFalse(submission.date_submitted)

        teacher_submission = self.env['aps.resource.submission'].create({
            'task_id': self.child_task_b.id,
            'state': 'submitted',
            'time_submitted': '2026-09-01 10:00:00',
        })
        self.assertFalse(teacher_submission.time_submitted)

    def test_setting_score_sets_auto_score_false(self):
        """Writing a score without explicitly passing auto_score should set auto_score=False."""
        self.child_sub_a.write({'score': 3.0})
        self.assertFalse(self.child_sub_a.auto_score)

    def test_setting_answer_keeps_auto_score_enabled(self):
        """Writing an answer without changing the score should preserve auto_score."""
        self.child_sub_a.write({'answer': '<p>My answer</p>'})
        self.assertTrue(self.child_sub_a.auto_score)

    def test_auto_score_explicit_true_is_preserved(self):
        """Writing score with auto_score=True explicitly should keep auto_score=True."""
        self.child_sub_a.write({'score': 3.0, 'auto_score': True})
        self.assertTrue(self.child_sub_a.auto_score)

    def test_parent_score_updated_when_child_score_changes(self):
        """When all child scores are set and submitted, the parent submission
        (with auto_score=True) should be updated."""
        self.child_sub_a.write({'score': 2.0, 'auto_score': False, 'state': 'submitted'})
        self.child_sub_b.write({'score': 4.0, 'auto_score': False, 'state': 'submitted'})
        self.child_sub_c.write({'score': 3.0, 'auto_score': False, 'state': 'submitted'})

        # Re-read parent to get updated values
        self.parent_submission.invalidate_recordset()
        self.assertEqual(self.parent_submission.score, 9.0)

    def test_parent_answer_updated_with_summary(self):
        """Parent answer should contain a summary of child scores when auto_score=True."""
        self.child_sub_a.write({'score': 2.0, 'auto_score': False, 'state': 'submitted'})
        self.child_sub_b.write({'score': 4.0, 'auto_score': False, 'state': 'submitted'})
        self.child_sub_c.write({'score': 3.0, 'auto_score': False, 'state': 'submitted'})

        self.parent_submission.invalidate_recordset()
        answer = self.parent_submission.answer or ''
        self.assertIn('Q1a', answer)
        self.assertIn('Q1b', answer)
        self.assertIn('Q1c', answer)
        self.assertIn('TOTAL', answer)
        self.assertIn('9/14', answer)

    def test_parent_score_summary_preserves_images_below_replaced_text(self):
        self.parent_submission.write({
            'answer': (
                '<p>Old summary before <img src="/web/image/101" alt="First scan" '
                'width="400" class="img-fluid">old text after image.</p>'
                '<div><span><img src="/web/image/102?width=800&amp;height=600" '
                'alt="Second scan" style="width: 75%;"></span>Old trailing text.</div>'
            ),
            'auto_score': True,
        })
        original_images = [
            dict(image.attrib)
            for image in html.fragment_fromstring(
                self.parent_submission.answer, create_parent=True,
            ).iter('img')
        ]

        self.child_sub_a.write({'score': 2.0, 'auto_score': False, 'state': 'submitted'})
        self.child_sub_a.write({'score': 3.0, 'auto_score': False})

        answer = self.parent_submission.answer
        root = html.fragment_fromstring(answer, create_parent=True)
        self.assertEqual([dict(image.attrib) for image in root.iter('img')], original_images)
        self.assertLess(answer.index('TOTAL: 3/5'), answer.index('<img'))
        self.assertEqual(answer.count('TOTAL:'), 1)
        self.assertNotIn('Old summary', answer)
        self.assertNotIn('old text after image', answer)
        self.assertNotIn('Old trailing text', answer)
        self.assertNotIn('TOTAL: 2/5', answer)
        self.assertEqual(self.parent_submission.score, 3.0)
        self.assertEqual(self.parent_submission.out_of_marks, 5.0)
        self.assertTrue(self.parent_submission.auto_score)

    def test_parent_without_submitted_children_keeps_images_when_clearing_summary(self):
        self.parent_submission.write({
            'answer': '<p>Stale score text<img src="/web/image/103">stale tail.</p>',
            'auto_score': True,
        })

        self.parent_submission._recalculate_score_from_children()

        root = html.fragment_fromstring(self.parent_submission.answer, create_parent=True)
        self.assertEqual([image.get('src') for image in root.iter('img')], ['/web/image/103'])
        self.assertFalse(root.text_content().strip())
        self.assertEqual(self.parent_submission.score, sentinel_zero)
        self.assertEqual(self.parent_submission.out_of_marks, 0.0)

    def test_parent_without_contributing_children_keeps_images_when_clearing_summary(self):
        self.parent_resource.child_ids.write({'score_contributes_to_parent': False})
        self.parent_submission.write({
            'answer': '<p>Stale score text<img src="/web/image/104">stale tail.</p>',
            'auto_score': True,
        })

        self.parent_submission._recalculate_score_from_children()

        root = html.fragment_fromstring(self.parent_submission.answer, create_parent=True)
        self.assertEqual([image.get('src') for image in root.iter('img')], ['/web/image/104'])
        self.assertFalse(root.text_content().strip())
        self.assertEqual(self.parent_submission.score, sentinel_zero)
        self.assertEqual(self.parent_submission.out_of_marks, 0.0)

    def test_parent_not_updated_when_auto_score_false(self):
        """Parent score should NOT be updated when parent.auto_score=False."""
        self.parent_submission.write({'auto_score': False})
        original_score = self.parent_submission.score

        self.child_sub_a.write({'score': 2.0})

        self.parent_submission.invalidate_recordset()
        self.assertEqual(self.parent_submission.score, original_score)

    def test_reset_auto_score_to_true_triggers_recalculation(self):
        """When auto_score is reset from False to True, parent score should be recalculated."""
        # Manually set children's scores and mark them as submitted
        self.child_sub_a.write({'score': 2.0, 'auto_score': False, 'state': 'submitted'})
        self.child_sub_b.write({'score': 4.0, 'auto_score': False, 'state': 'submitted'})
        self.child_sub_c.write({'score': 3.0, 'auto_score': False, 'state': 'submitted'})

        # Disable auto_score on parent, then re-enable
        self.parent_submission.write({'auto_score': False, 'score': 0.0})
        self.parent_submission.write({'auto_score': True})

        self.parent_submission.invalidate_recordset()
        self.assertEqual(self.parent_submission.score, 9.0)

    def test_all_parents_updated_when_child_has_multiple_parents(self):
        """When a child resource belongs to multiple parents, all parent submissions
        with auto_score=True should be updated when the child score changes."""
        # Create a second parent resource that also contains child_resource_a
        parent_resource_2 = self.env['aps.resources'].create({
            'name': 'Q2',
            'marks': 10.0,
        })

        # Add the second parent to child_resource_a
        self.child_resource_a.write({
            'parent_ids': [(4, parent_resource_2.id)],
        })

        # Create task and submission for the second parent
        parent_task_2 = self.env['aps.resource.task'].create({
            'resource_id': parent_resource_2.id,
            'student_id': self.student.id,
        })
        parent_submission_2 = self.env['aps.resource.submission'].create({
            'task_id': parent_task_2.id,
            'submission_name': 'Q2',
            'submission_label': 'Exam2025',
            'auto_score': True,
        })

        # Set scores on all children of original parent and mark as submitted
        self.child_sub_b.write({'score': 4.0, 'auto_score': False, 'state': 'submitted'})
        self.child_sub_c.write({'score': 3.0, 'auto_score': False, 'state': 'submitted'})
        # Updating child_resource_a's score should trigger both parents
        self.child_sub_a.write({'score': 2.0, 'auto_score': False, 'state': 'submitted'})

        # Original parent_submission should be updated (sum of a+b+c = 9)
        self.parent_submission.invalidate_recordset()
        self.assertEqual(self.parent_submission.score, 9.0)

        # Second parent_submission_2 should also be updated (only child_a contributes = 2)
        parent_submission_2.invalidate_recordset()
        self.assertEqual(parent_submission_2.score, 2.0)

    def test_fmt_num_integer(self):
        """_fmt_num should return integer string for whole numbers."""
        Submission = self.env['aps.resource.submission']
        self.assertEqual(Submission._fmt_num(5.0), '5')
        self.assertEqual(Submission._fmt_num(14.0), '14')

    def test_fmt_num_decimal(self):
        """_fmt_num should return two decimal places for non-integer values."""
        Submission = self.env['aps.resource.submission']
        self.assertEqual(Submission._fmt_num(5.5), '5.50')
        self.assertEqual(Submission._fmt_num(3.14), '3.14')

    def test_child_excluded_from_parent_score_when_flag_false(self):
        """When a child resource has score_contributes_to_parent=False its score
        should not be included in the parent's auto-calculated score."""
        # Mark child_c as not contributing to parent score
        self.child_resource_c.write({'score_contributes_to_parent': False})

        self.child_sub_a.write({'score': 2.0, 'auto_score': False, 'state': 'submitted'})
        self.child_sub_b.write({'score': 4.0, 'auto_score': False, 'state': 'submitted'})
        # child_sub_c is scored but should be excluded; its state does not matter
        self.child_sub_c.write({'score': 3.0, 'auto_score': False})

        self.parent_submission.invalidate_recordset()
        # Only Q1a (2) + Q1b (4) = 6 should count; Q1c (3) is excluded
        self.assertEqual(self.parent_submission.score, 6.0)

    def test_excluded_child_not_in_parent_answer_summary(self):
        """The excluded child's name should not appear in the parent answer summary."""
        self.child_resource_c.write({'score_contributes_to_parent': False})

        self.child_sub_a.write({'score': 2.0, 'auto_score': False, 'state': 'submitted'})
        self.child_sub_b.write({'score': 4.0, 'auto_score': False, 'state': 'submitted'})
        self.child_sub_c.write({'score': 3.0, 'auto_score': False})

        self.parent_submission.invalidate_recordset()
        answer = self.parent_submission.answer or ''
        self.assertIn('Q1a', answer)
        self.assertIn('Q1b', answer)
        self.assertNotIn('Q1c', answer)

    def test_parent_not_updated_when_not_all_children_submitted(self):
        """Parent score should NOT be updated if some contributing children have
        not yet reached 'submitted' or 'complete' state."""
        # Submit only two of the three contributing children
        self.child_sub_a.write({'score': 2.0, 'auto_score': False, 'state': 'submitted'})
        self.child_sub_b.write({'score': 4.0, 'auto_score': False, 'state': 'submitted'})
        # child_sub_c remains in 'assigned' state
        self.child_sub_c.write({'score': 3.0, 'auto_score': False})

        self.parent_submission.invalidate_recordset()
        # Parent must NOT be updated because child_c is still 'assigned'
        self.assertEqual(self.parent_submission.score, sentinel_zero)

    def test_parent_updated_when_last_child_submits(self):
        """Parent score should be updated when the final contributing child
        transitions to 'submitted' state (even if scores were already set)."""
        # Set scores on all children but keep them in 'assigned' state first
        self.child_sub_a.write({'score': 2.0, 'auto_score': False, 'state': 'submitted'})
        self.child_sub_b.write({'score': 4.0, 'auto_score': False, 'state': 'submitted'})
        # child_sub_c has its score but is still assigned
        self.child_sub_c.write({'score': 3.0, 'auto_score': False})

        # Parent should not yet be updated
        self.parent_submission.invalidate_recordset()
        self.assertNotEqual(self.parent_submission.score, 9.0)

        # Now submit the last child — this should trigger the parent update
        self.child_sub_c.write({'state': 'submitted'})

        self.parent_submission.invalidate_recordset()
        self.assertEqual(self.parent_submission.score, 9.0)

    def test_best_score_used_for_duplicate_child_submissions(self):
        """When a child resource has two submissions sharing the same resource and
        label, only the one with the highest score should contribute to the parent."""
        # Create a second submission for child_resource_a with a higher score
        self.env['aps.resource.submission'].create({
            'task_id': self.child_task_a.id,
            'submission_name': 'Q1a',
            'submission_label': 'Exam2025',
            'submission_order': 1,
            'score': 4.0,
            'auto_score': False,
            'state': 'submitted',
        })

        # Original child_sub_a gets a lower score and is submitted
        self.child_sub_a.write({'score': 1.0, 'auto_score': False, 'state': 'submitted'})
        self.child_sub_b.write({'score': 4.0, 'auto_score': False, 'state': 'submitted'})
        self.child_sub_c.write({'score': 3.0, 'auto_score': False, 'state': 'submitted'})

        self.parent_submission.invalidate_recordset()
        # Best score for Q1a is 4 (from the duplicate), so total = 4 + 4 + 3 = 11
        self.assertEqual(self.parent_submission.score, 11.0)

    def test_toggling_flag_updates_parent_score_immediately(self):
        """Toggling score_contributes_to_parent on a child resource should immediately
        re-trigger the parent submission recalculation."""
        # Set all child scores and submit so they are eligible for parent aggregation.
        self.child_sub_a.write({'score': 2.0, 'auto_score': False, 'state': 'submitted'})
        self.child_sub_b.write({'score': 4.0, 'auto_score': False, 'state': 'submitted'})
        self.child_sub_c.write({'score': 3.0, 'auto_score': False, 'state': 'submitted'})

        self.parent_submission.invalidate_recordset()
        # All three children contribute: 2+4+3 = 9
        self.assertEqual(self.parent_submission.score, 9.0)

        # Now exclude child_c — parent should recalculate immediately
        self.child_resource_c.write({'score_contributes_to_parent': False})
        self.parent_submission.invalidate_recordset()
        self.assertEqual(self.parent_submission.score, 6.0)

        # Re-enable child_c — parent should include it again
        self.child_resource_c.write({'score_contributes_to_parent': True})
        self.parent_submission.invalidate_recordset()
        self.assertEqual(self.parent_submission.score, 9.0)


class TestAPSResourceSubmissionProgressOrdering(TransactionCase):
    """Regression tests for current-progress selection used by dashboard APIs."""

    def test_same_day_higher_result_wins(self):
        submission_model = self.env['aps.resource.submission']
        existing = {
            'date': fields.Date.to_date('2026-03-24'),
            'result_percent': 45,
        }

        self.assertTrue(
            submission_model._should_replace_progress_result(
                existing,
                fields.Date.to_date('2026-03-24'),
                70,
            )
        )
        self.assertFalse(
            submission_model._should_replace_progress_result(
                existing,
                fields.Date.to_date('2026-03-24'),
                30,
            )
        )

    def test_newer_date_wins_before_result(self):
        submission_model = self.env['aps.resource.submission']
        existing = {
            'date': fields.Date.to_date('2026-03-23'),
            'result_percent': 95,
        }

        self.assertTrue(
            submission_model._should_replace_progress_result(
                existing,
                fields.Date.to_date('2026-03-24'),
                10,
            )
        )

    def test_collapse_progress_points_keeps_highest_same_day_score(self):
        submission_model = self.env['aps.resource.submission']
        points = [
            {
                'date': '2026-03-24',
                'result_percent': 40,
                'subject_id': 11,
                'subject_name': 'Math',
            },
            {
                'date': '2026-03-24',
                'result_percent': 72,
                'subject_id': 11,
                'subject_name': 'Math',
            },
            {
                'date': '2026-03-25',
                'result_percent': 65,
                'subject_id': 11,
                'subject_name': 'Math',
            },
            {
                'date': '2026-03-25',
                'result_percent': 55,
                'subject_id': 11,
                'subject_name': 'Math',
            },
        ]

        collapsed = submission_model._collapse_progress_points_by_date(points)

        self.assertEqual(len(collapsed), 2)
        self.assertEqual(collapsed[0]['date'], '2026-03-24')
        self.assertEqual(collapsed[0]['result_percent'], 72)
        self.assertEqual(collapsed[1]['date'], '2026-03-25')
        self.assertEqual(collapsed[1]['result_percent'], 65)


class TestCourseExplorerSubmissionLifecycle(TransactionCase):
    """Course Explorer keeps one undated progress submission per resource."""

    def setUp(self):
        super().setUp()
        self.student = self.env.user.partner_id
        self.grandparent = self.env['aps.resources'].create({
            'name': 'Course',
            'has_notes': 'no',
        })
        self.parent = self.env['aps.resources'].create({
            'name': 'Unit',
            'has_notes': 'no',
            'parent_ids': [(6, 0, [self.grandparent.id])],
            'primary_parent_id': self.grandparent.id,
        })
        self.resource = self.env['aps.resources'].create({
            'name': 'Lesson',
            'has_notes': 'yes',
            'notes': '<p>Lesson notes</p>',
            'parent_ids': [(6, 0, [self.parent.id])],
            'primary_parent_id': self.parent.id,
        })

    def _course_submissions(self, resource):
        return self.env['aps.resource.submission'].search([
            ('resource_id', '=', resource.id),
            ('student_id', '=', self.student.id),
            ('is_course_explorer', '=', True),
        ])

    def _create_student_user(self):
        student = self.env['res.partner'].create({
            'name': 'Submission Cleanup Student',
            'is_student': True,
        })
        user = self.env['res.users'].with_context(
            no_reset_password=True,
        ).create({
            'name': student.name,
            'login': f'test_submission_cleanup_{student.id}',
            'partner_id': student.id,
            'groups_id': [(6, 0, [
                self.env.ref('base.group_user').id,
                self.env.ref('aps_sis.group_aps_student').id,
            ])],
        })
        return student, user

    def _create_course_explorer_submission(
        self,
        student,
        creator,
        state='assigned',
        age_days=0,
        name='Cleanup Test Submission',
    ):
        task = self.env['aps.resource.task'].sudo().search([
            ('resource_id', '=', self.resource.id),
            ('student_id', '=', student.id),
        ], limit=1)
        if not task:
            task = self.env['aps.resource.task'].sudo().create({
                'resource_id': self.resource.id,
                'student_id': student.id,
            })

        return self.env['aps.resource.submission'].with_user(creator).create({
            'task_id': task.id,
            'submission_name': name,
            'state': state,
            'is_course_explorer': True,
            'date_assigned': False,
            'create_date': fields.Datetime.now() - timedelta(days=age_days),
        })

    def test_cleanup_removes_only_old_student_created_assigned_submissions(self):
        student, student_user = self._create_student_user()
        old_self_created = self._create_course_explorer_submission(
            student,
            student_user,
            age_days=3,
            name='Old Student Submission',
        )
        recent_self_created = self._create_course_explorer_submission(
            student,
            student_user,
            age_days=1,
            name='Recent Student Submission',
        )
        old_submitted = self._create_course_explorer_submission(
            student,
            student_user,
            state='submitted',
            age_days=3,
            name='Old Submitted Student Submission',
        )
        old_teacher_created = self._create_course_explorer_submission(
            student,
            self.env.user,
            age_days=3,
            name='Old Teacher Submission',
        )

        deleted_count = self.env[
            'aps.resource.submission'
        ].cron_cleanup_student_self_created_submissions()

        self.assertEqual(deleted_count, 1)
        self.assertFalse(old_self_created.exists())
        self.assertTrue(recent_self_created.exists())
        self.assertTrue(old_submitted.exists())
        self.assertTrue(old_teacher_created.exists())

    def test_student_can_delete_only_their_own_assigned_submission(self):
        student, student_user = self._create_student_user()
        self_created = self._create_course_explorer_submission(
            student,
            student_user,
            name='Student Deletable Submission',
        )
        teacher_created = self._create_course_explorer_submission(
            student,
            self.env.user,
            name='Teacher Created Submission',
        )
        submitted = self._create_course_explorer_submission(
            student,
            student_user,
            state='submitted',
            name='Submitted Student Submission',
        )

        self.assertTrue(self_created.with_user(student_user).can_student_delete)
        self.assertFalse(teacher_created.with_user(student_user).can_student_delete)
        self.assertFalse(submitted.with_user(student_user).can_student_delete)

        with self.assertRaises(AccessError):
            teacher_created.with_user(
                student_user,
            ).action_delete_self_created_submission()
        with self.assertRaises(AccessError):
            submitted.with_user(
                student_user,
            ).action_delete_self_created_submission()

        action = self_created.with_user(
            student_user,
        ).action_delete_self_created_submission()
        self.assertFalse(self_created.exists())
        self.assertEqual(action['res_model'], 'aps.resource.submission')

    def test_opening_resource_creates_one_undated_inactive_submission(self):
        action = self.resource.action_get_or_create_submission()
        submission = self.env['aps.resource.submission'].browse(action['res_id'])

        self.assertTrue(submission.is_course_explorer)
        self.assertEqual(submission.state, 'assigned')
        self.assertFalse(submission.date_assigned)
        self.assertFalse(submission.submission_active)
        self.assertEqual(len(self._course_submissions(self.resource)), 1)

        second_action = self.resource.action_get_or_create_submission()
        self.assertEqual(second_action['res_id'], submission.id)
        self.assertEqual(len(self._course_submissions(self.resource)), 1)

    def test_opening_non_quiz_assessment_uses_assignment_wizard(self):
        assessment_type = self.env['aps.resource.types'].create({
            'name': 'Written Assessment',
            'assessment': True,
        })
        assessment = self.env['aps.resources'].create({
            'name': 'Written Assessment 1',
            'type_id': assessment_type.id,
            'has_question': 'yes',
            'question': '<p>Answer the question.</p>',
            'points_scale': 4,
        })

        preview = assessment.get_course_explorer_assessment_preview(assessment.id)
        self.assertEqual(preview['question'], assessment.question)
        self.assertNotIn('action', preview)
        self.assertFalse(self.env['aps.resource.task'].search_count([
            ('resource_id', '=', assessment.id),
            ('student_id', '=', self.student.id),
        ]))
        self.assertFalse(self.env['aps.resource.submission'].search_count([
            ('task_id.resource_id', '=', assessment.id),
            ('task_id.student_id', '=', self.student.id),
        ]))

        action = assessment.action_get_or_create_submission()
        submission = self.env['aps.resource.submission'].browse(action['res_id'])

        self.assertEqual(submission.state, 'assigned')
        self.assertEqual(submission.date_assigned, fields.Date.today())
        self.assertFalse(submission.date_due)
        self.assertFalse(submission.task_id.date_due)
        self.assertEqual(submission.submission_name, assessment.display_name)
        self.assertEqual(submission.question, assessment.question)
        self.assertEqual(submission.points_scale, assessment.points_scale)
        self.assertFalse(submission.is_course_explorer)
        self.assertEqual(submission.notification_state, 'skipped')

        future_date = fields.Date.add(fields.Date.today(), days=1)
        submission.write({'date_assigned': future_date})
        submission._compute_submission_active()
        self.assertFalse(submission.submission_active)

        preview = assessment.get_course_explorer_assessment_preview(assessment.id)
        self.assertEqual(preview['question'], assessment.question)
        self.assertNotIn('action', preview)

        second_action = assessment.action_get_or_create_submission()
        self.assertEqual(second_action['res_id'], submission.id)
        self.assertEqual(submission.date_assigned, fields.Date.today())
        self.assertEqual(
            self.env['aps.resource.submission'].search_count([
                ('task_id.resource_id', '=', assessment.id),
                ('task_id.student_id', '=', self.student.id),
                ('is_course_explorer', '=', False),
            ]),
            1,
        )

    def test_available_assessment_preview_opens_existing_submission_directly(self):
        assessment_type = self.env['aps.resource.types'].create({
            'name': 'Available Written Assessment',
            'assessment': True,
        })
        assessment = self.env['aps.resources'].create({
            'name': 'Available Written Assessment 1',
            'type_id': assessment_type.id,
            'has_question': 'yes',
            'question': '<p>Answer the available question.</p>',
        })
        action = assessment.action_get_or_create_submission()
        submission = self.env['aps.resource.submission'].browse(action['res_id'])
        past_date = fields.Date.add(fields.Date.today(), days=-1)
        submission.write({'date_assigned': past_date})

        preview = assessment.get_course_explorer_assessment_preview(assessment.id)

        self.assertEqual(preview['action']['res_id'], submission.id)
        self.assertEqual(submission.date_assigned, past_date)

    def test_undated_assessment_submission_is_activated_on_attempt(self):
        assessment_type = self.env['aps.resource.types'].create({
            'name': 'Undated Written Assessment',
            'assessment': True,
        })
        assessment = self.env['aps.resources'].create({
            'name': 'Undated Written Assessment 1',
            'type_id': assessment_type.id,
            'has_question': 'yes',
            'question': '<p>Answer the undated question.</p>',
        })
        action = assessment.action_get_or_create_submission()
        submission = self.env['aps.resource.submission'].browse(action['res_id'])
        submission.write({'date_assigned': False})

        preview = assessment.get_course_explorer_assessment_preview(assessment.id)
        self.assertEqual(preview['question'], assessment.question)
        self.assertNotIn('action', preview)
        self.assertFalse(submission.date_assigned)

        attempt_action = assessment.action_get_or_create_submission()

        self.assertEqual(attempt_action['res_id'], submission.id)
        self.assertEqual(submission.date_assigned, fields.Date.today())

    def test_student_can_create_and_open_non_quiz_assessment(self):
        student_user = self.env['res.users'].with_context(
            no_reset_password=True,
        ).create({
            'name': self.student.name,
            'login': f'test_course_explorer_student_{self.student.id}',
            'partner_id': self.student.id,
            'groups_id': [(6, 0, [
                self.env.ref('base.group_user').id,
                self.env.ref('aps_sis.group_aps_student').id,
            ])],
        })
        assessment_type = self.env['aps.resource.types'].create({
            'name': 'Student Written Assessment',
            'assessment': True,
        })
        assessment = self.env['aps.resources'].create({
            'name': 'Student Written Assessment 1',
            'type_id': assessment_type.id,
            'has_question': 'yes',
            'question': '<p>Answer the question.</p>',
            'points_scale': 4,
        })

        action = assessment.with_user(student_user).action_get_or_create_submission()

        self.assertTrue(action)
        submission = self.env['aps.resource.submission'].with_user(
            student_user,
        ).browse(action['res_id'])
        self.assertEqual(submission.task_id.resource_id, assessment)
        self.assertEqual(submission.question, assessment.question)
        self.assertFalse(submission.is_course_explorer)

    def test_completion_reuses_submission_and_dates_it(self):
        self.resource.action_get_or_create_submission()
        result = self.env['aps.resources'].toggle_resource_completion(self.resource.id)
        submission = self._course_submissions(self.resource)

        self.assertEqual(result['newState'], 'submitted')
        self.assertEqual(len(submission), 1)
        self.assertEqual(submission.state, 'submitted')
        self.assertEqual(submission.progress, 100.0)
        self.assertEqual(submission.date_assigned, fields.Date.today())
        self.assertEqual(submission.date_submitted, fields.Date.today())
        self.assertTrue(submission.submission_active)

        self.env['aps.resources'].toggle_resource_completion(self.resource.id)
        submission.invalidate_recordset()
        self.assertEqual(len(self._course_submissions(self.resource)), 1)
        self.assertEqual(submission.state, 'assigned')
        self.assertEqual(submission.progress, 0.0)
        self.assertFalse(submission.date_assigned)
        self.assertFalse(submission.submission_active)

    def test_completion_creates_undated_assigned_parent_chain(self):
        result = self.env['aps.resources'].toggle_resource_completion(self.resource.id)

        self.assertEqual(result['newState'], 'submitted')
        for resource in (self.parent, self.grandparent):
            task = self.env['aps.resource.task'].search([
                ('resource_id', '=', resource.id),
                ('student_id', '=', self.student.id),
            ])
            submission = self._course_submissions(resource)
            self.assertEqual(len(task), 1)
            self.assertEqual(len(submission), 1)
            self.assertEqual(submission.state, 'assigned')
            self.assertFalse(submission.date_assigned)
            self.assertGreater(submission.progress, 0.0)

        # Repeating completion must reuse every Course Explorer record.
        self.env['aps.resources'].toggle_resource_completion(self.resource.id)
        self.env['aps.resources'].toggle_resource_completion(self.resource.id)
        for resource in (self.resource, self.parent, self.grandparent):
            self.assertEqual(len(self._course_submissions(resource)), 1)

    def test_ordinary_submission_is_not_reused_as_course_explorer_submission(self):
        task = self.env['aps.resource.task'].create({
            'resource_id': self.resource.id,
            'student_id': self.student.id,
        })
        ordinary = self.env['aps.resource.submission'].create({
            'task_id': task.id,
            'submission_name': 'Teacher assignment',
            'date_assigned': fields.Date.today(),
            'state': 'assigned',
        })

        self.env['aps.resources'].toggle_resource_completion(self.resource.id)

        self.assertFalse(ordinary.is_course_explorer)
        self.assertEqual(len(self._course_submissions(self.resource)), 1)
        self.assertEqual(ordinary.state, 'assigned')
        self.assertEqual(ordinary.date_assigned, fields.Date.today())

    def test_global_repair_marks_leaves_and_rebuilds_parents(self):
        task = self.env['aps.resource.task'].create({
            'resource_id': self.resource.id,
            'student_id': self.student.id,
        })
        leaf = self.env['aps.resource.submission'].create({
            'task_id': task.id,
            'submission_name': 'Existing leaf',
            'state': 'submitted',
            'progress': 100.0,
            'date_assigned': fields.Date.today(),
            'date_submitted': fields.Date.today(),
        })

        result = self.env['aps.resource.submission'].action_repair_course_explorer_submissions()

        leaf.invalidate_recordset()
        self.assertTrue(leaf.is_course_explorer)
        self.assertEqual(result['leaf_candidates'], 1)
        self.assertEqual(len(self._course_submissions(self.parent)), 1)
        self.assertEqual(len(self._course_submissions(self.grandparent)), 1)
        for resource in (self.parent, self.grandparent):
            parent_submission = self._course_submissions(resource)
            self.assertEqual(parent_submission.state, 'assigned')
            self.assertFalse(parent_submission.date_assigned)

        second_result = self.env['aps.resource.submission'].action_repair_course_explorer_submissions()
        self.assertEqual(second_result['repaired'], 0)
        self.assertEqual(len(self._course_submissions(self.resource)), 1)
        self.assertEqual(len(self._course_submissions(self.parent)), 1)
        self.assertEqual(len(self._course_submissions(self.grandparent)), 1)


class TestAPSAITargetedFeedback(TransactionCase):

    def test_build_submission_answer_chunks_preserves_table_rows(self):
        ai_model = self.env['aps.ai.model']
        answer_html = (
            '<p>Answer in the table below:</p>'
            '<table><tbody>'
            '<tr><th>Change</th><th>Initial state</th><th>Final state</th></tr>'
            '<tr><td>melting</td><td>solid</td><td>liquid</td></tr>'
            '<tr><td>sublimation</td><td>solid</td><td>gas</td></tr>'
            '</tbody></table>'
        )

        chunk_data = ai_model._build_submission_answer_chunks(answer_html)

        self.assertEqual(
            chunk_data['chunks'],
            [
                {'id': 'c1', 'text': 'Answer in the table below:\n'},
                {'id': 'c2', 'text': 'Change | Initial state | Final state\n'},
                {'id': 'c3', 'text': 'melting | solid | liquid\n'},
                {'id': 'c4', 'text': 'sublimation | solid | gas\n'},
            ],
        )
        self.assertIn('data-chunk-id="c2"', chunk_data['chunked_html'])
        self.assertIn('data-chunk-id="c4"', chunk_data['chunked_html'])

    def test_build_submission_answer_chunks_preserves_html_block_boundaries(self):
        ai_model = self.env['aps.ai.model']
        answer_html = '<div>Dog</div><div>Cat</div><div>Milk</div>'

        chunk_data = ai_model._build_submission_answer_chunks(answer_html)

        self.assertEqual(chunk_data['chunks'], [
            {'id': 'c1', 'text': 'Dog'},
            {'id': 'c2', 'text': 'Cat'},
            {'id': 'c3', 'text': 'Milk'},
        ])
        self.assertIn('data-chunk-id="c1"', chunk_data['chunked_html'])
        self.assertIn('<div class="aps-ai-answer-chunk" data-chunk-id="c1">Dog</div>', chunk_data['chunked_html'])
        self.assertIn('<div class="aps-ai-answer-chunk" data-chunk-id="c2">Cat</div>', chunk_data['chunked_html'])
        self.assertIn('<div class="aps-ai-answer-chunk" data-chunk-id="c3">Milk</div>', chunk_data['chunked_html'])

    def test_build_submission_answer_chunks_splits_html_block_into_sentences(self):
        ai_model = self.env['aps.ai.model']
        answer_html = '<div>Cat is an animal. Dog is also an animal.</div>'

        chunk_data = ai_model._build_submission_answer_chunks(answer_html)

        self.assertEqual(chunk_data['chunks'], [
            {'id': 'c1', 'text': 'Cat is an animal.'},
            {'id': 'c2', 'text': 'Dog is also an animal.'},
        ])
        self.assertIn('<div><span class="aps-ai-answer-chunk" data-chunk-id="c1">Cat is an animal.</span> <span class="aps-ai-answer-chunk" data-chunk-id="c2">Dog is also an animal.</span></div>', chunk_data['chunked_html'])

    def test_build_submission_answer_chunks_preserves_paragraph_breaks(self):
        ai_model = self.env['aps.ai.model']
        answer_html = (
            '<div class="o-paragraph">The first paragraph explains the first idea. '
            'It continues with additional details.</div>'
            '<div class="o-paragraph">The second paragraph introduces another idea. '
            'It also includes additional details.</div>'
        )

        chunk_data = ai_model._build_submission_answer_chunks(answer_html)

        self.assertEqual(len(chunk_data['chunks']), 4)
        self.assertEqual(
            [chunk['text'].endswith('\n') for chunk in chunk_data['chunks']],
            [False, True, False, True],
        )

    def test_build_submission_answer_chunks_preserves_full_text(self):
        ai_model = self.env['aps.ai.model']
        answer_html = '<p>Photosynthesis occurs in leaves, not in roots. Water is absorbed by root hairs.</p>'

        chunk_data = ai_model._build_submission_answer_chunks(answer_html)

        self.assertGreaterEqual(len(chunk_data['chunks']), 2)
        self.assertEqual(chunk_data['chunks'][0]['id'], 'c1')
        self.assertIn('data-chunk-id="c1"', chunk_data['chunked_html'])

        reconstructed = ' '.join(chunk['text'] for chunk in chunk_data['chunks'])
        normalized_original = re.sub(r'\s+', ' ', ai_model._html_to_text(answer_html)).strip()
        normalized_reconstructed = re.sub(r'\s+', ' ', reconstructed).strip()
        self.assertEqual(normalized_reconstructed, normalized_original)

    def test_extract_targeted_feedback_filters_invalid_chunk_ids(self):
        ai_model = self.env['aps.ai.model']
        chunk_data = {
            'chunks': [
                {'id': 'c1', 'text': 'Photosynthesis occurs in leaves,'},
                {'id': 'c2', 'text': 'not in roots.'},
            ],
            'chunked_html': '<span data-chunk-id="c1">Photosynthesis occurs in leaves,</span><span data-chunk-id="c2">not in roots.</span>',
        }
        parsed = {
            'html': '<h3>Feedback</h3><ul><li>Photosynthesis does not occur in roots.</li></ul>',
            'feedback': [
                {'id': 'f1', 'type': 'concept_error', 'severity': 'major'},
                {'id': 'f2', 'type': 'positive', 'severity': 'minor'},
            ],
            'links': [
                {'feedback_id': 'f1', 'chunk_ids': ['c2', 'c404', 'c2']},
                {'feedback_id': 'f2', 'chunk_ids': ['c999']},
                {'feedback_id': 'f3', 'chunk_ids': ['c1']},
            ],
        }

        targeted = ai_model._extract_targeted_feedback(parsed, json.dumps(parsed), chunk_data)

        self.assertEqual(targeted['feedback_items'][0]['id'], 'f1')
        self.assertEqual(targeted['feedback_links'], [{'feedback_id': 'f1', 'chunk_ids': ['c2']}])

    def test_extract_targeted_feedback_links_awarded_and_unawarded_attempts(self):
        ai_model = self.env['aps.ai.model']
        chunk_data = {
            'chunks': [
                {'id': 'c1', 'text': 'A relevant explanation.'},
                {'id': 'c2', 'text': 'Supporting evidence.'},
            ],
            'chunked_html': (
                '<span data-chunk-id="c1">A relevant explanation.</span>'
                '<span data-chunk-id="c2">Supporting evidence.</span>'
            ),
        }
        parsed = {
            'results_table': (
                '| Markpoint | Marks |\n'
                '| --- | ---: |\n'
                '| Identifies the cause | 1 |\n'
                '| Mentions transfer but not its direction | 0 |\n'
                '| No relevant attempt | 0 |'
            ),
            'feedback': [
                {'id': 'f1', 'text': 'Identifies the cause', 'type': 'success'},
                {'id': 'f2', 'text': 'Clarify transfer direction', 'type': 'info'},
                {'id': 'f3', 'text': 'No relevant attempt', 'type': 'error'},
            ],
            'links': [
                {
                    'feedback_id': 'f1',
                    'chunk_ids': ['c1', 'c404', 'c1'],
                    'table_row_indices': [1, 1, 0, -1, '2', True],
                },
                {
                    'feedback_id': 'f2',
                    'chunk_ids': ['c2'],
                    'table_row_indices': [2, 2, 0],
                },
                {
                    'feedback_id': 'f3',
                    'chunk_ids': [],
                    'table_row_indices': [3],
                },
                {
                    'feedback_id': 'f404',
                    'chunk_ids': ['c1'],
                    'table_row_indices': [2],
                },
            ],
        }

        targeted = ai_model._extract_targeted_feedback(parsed, json.dumps(parsed), chunk_data)

        self.assertEqual(
            targeted['feedback_links'],
            [
                {
                    'feedback_id': 'f1',
                    'chunk_ids': ['c1'],
                    'table_row_indices': [1],
                },
                {
                    'feedback_id': 'f2',
                    'chunk_ids': ['c2'],
                    'table_row_indices': [2],
                },
            ],
        )

    def test_output_schema_describes_awarded_results_table_links(self):
        ai_model = self.env['aps.ai.model']
        prompts = self.env['ai_prompts'].new([
            {'prompt_name': 'Results Table Test', 'message_section': 'results_table'},
            {'prompt_name': 'Targeted Feedback Test', 'message_section': 'targeted_feedback'},
        ])

        schema = ai_model._build_output_schema(prompts, out_of_marks=2)

        self.assertIn('"table_row_indices": [1]', schema)
        self.assertIn('evidence of a student attempt', schema)
        self.assertIn('whether or not it was awarded', schema)
