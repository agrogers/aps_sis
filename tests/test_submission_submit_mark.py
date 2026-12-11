from types import SimpleNamespace
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests.common import TransactionCase


class TestSubmissionSubmitAndMark(TransactionCase):
    def setUp(self):
        super().setUp()
        self.student = self.env['res.partner'].create({
            'name': 'Submit and Mark Student',
            'is_student': True,
        })
        self.other_student = self.env['res.partner'].create({
            'name': 'Other Submit and Mark Student',
            'is_student': True,
        })
        student_groups = [
            self.env.ref('base.group_user').id,
            self.env.ref('aps_sis.group_aps_student').id,
        ]
        self.student_user = self._create_student_user(self.student, student_groups, 'owner')
        self.other_student_user = self._create_student_user(
            self.other_student, student_groups, 'other'
        )
        self.resource = self.env['aps.resources'].create({
            'name': 'Submit and Mark Resource',
            'ai_action': 'manual',
        })
        task = self.env['aps.resource.task'].create({
            'resource_id': self.resource.id,
            'student_id': self.student.id,
        })
        self.submission = self.env['aps.resource.submission'].create({
            'task_id': task.id,
            'answer': '<p>Student answer</p>',
        })

    def _create_student_user(self, partner, groups, suffix):
        return self.env['res.users'].with_context(no_reset_password=True).create({
            'name': partner.name,
            'login': f'submit_and_mark_{suffix}_{partner.id}',
            'partner_id': partner.id,
            'groups_id': [(6, 0, groups)],
        })

    def test_student_can_submit_and_start_ai_marking(self):
        with patch.object(
            type(self.submission),
            '_start_ai_marking_background_run',
            autospec=True,
            return_value=(SimpleNamespace(id=42), True),
        ) as start_run:
            action = self.submission.with_user(
                self.student_user
            ).action_submit_and_mark_with_ai()

        self.submission.invalidate_recordset(['state', 'date_submitted'])
        self.assertEqual(self.submission.state, 'submitted')
        self.assertTrue(self.submission.date_submitted)
        self.assertEqual(action['params']['run_id'], 42)
        self.assertEqual(start_run.call_args.kwargs['request_origin'], 'manual')

    def test_submit_and_mark_rejects_disabled_ai_marking(self):
        self.resource.write({'ai_action': 'none'})

        with self.assertRaises(UserError):
            self.submission.with_user(
                self.student_user
            ).action_submit_and_mark_with_ai()

        self.assertEqual(self.submission.state, 'assigned')

    def test_submit_and_mark_rejects_active_exam_conditions(self):
        self.submission.write({'exam_condition': 'yes'})
        student_submission = self.submission.with_user(self.student_user)
        self.assertTrue(student_submission.is_exam_condition_active)

        with self.assertRaises(UserError):
            student_submission.action_submit_and_mark_with_ai()

        self.assertEqual(self.submission.state, 'assigned')

    def test_student_cannot_submit_another_students_submission(self):
        with self.assertRaises(AccessError):
            self.submission.with_user(
                self.other_student_user
            ).action_submit_and_mark_with_ai()
