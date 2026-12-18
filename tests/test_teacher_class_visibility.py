from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests.common import Form, TransactionCase, new_test_user


class TestTeacherClassVisibility(TransactionCase):

    def setUp(self):
        super().setUp()
        self.partner = self.env['res.partner'].create({
            'name': 'Class Visibility Teacher',
        })
        self.teacher = self.env['aps.teacher'].create({
            'partner_id': self.partner.id,
        })
        current_year = self.env['aps.academic.year'].create({
            'name': 'Class Visibility Current Year',
            'start_date': '2026-01-01',
            'end_date': '2026-12-31',
            'is_current': True,
        })
        previous_year = self.env['aps.academic.year'].create({
            'name': 'Class Visibility Previous Year',
            'start_date': '2025-01-01',
            'end_date': '2025-12-31',
        })
        self.current_class = self.env['aps.class'].create({
            'name': 'Class Visibility Current Class',
            'academic_year_id': current_year.id,
            'teacher_ids': [(6, 0, self.partner.ids)],
        })
        self.previous_class = self.env['aps.class'].create({
            'name': 'Class Visibility Previous Class',
            'academic_year_id': previous_year.id,
            'assistant_teacher_ids': [(6, 0, self.partner.ids)],
        })

    def test_toggle_shows_classes_from_all_academic_years(self):
        with Form(self.teacher) as teacher_form:
            self.assertEqual(
                set(teacher_form.class_ids.ids),
                set(self.current_class.ids),
            )

            teacher_form.show_all_classes = True

            self.assertEqual(
                set(teacher_form.class_ids.ids),
                set((self.current_class | self.previous_class).ids),
            )

    def test_assign_classes_by_role_preserves_existing_assignments(self):
        other = self.env['res.partner'].create({'name': 'Other Teacher'})
        self.current_class.write({'assistant_teacher_ids': [Command.link(other.id)]})
        wizard_model = self.env['aps.teacher.class.assign.wizard']

        wizard_model.create({
            'teacher_id': self.teacher.id,
            'role': 'assistant',
            'class_ids': [Command.set(self.current_class.ids)],
        }).action_assign()
        self.assertEqual(
            set(self.current_class.assistant_teacher_ids.ids),
            set((other | self.partner).ids),
        )
        self.assertIn(self.partner, self.current_class.teacher_ids)

        wizard_model.create({
            'teacher_id': self.teacher.id,
            'role': 'teacher',
            'class_ids': [Command.set(self.previous_class.ids)],
        }).action_assign()
        self.assertIn(self.partner, self.previous_class.teacher_ids)
        self.assertIn(self.partner, self.previous_class.assistant_teacher_ids)

    def test_assignment_dialog_defaults_and_adds_multiple_classes(self):
        extra_class = self.env['aps.class'].create({
            'name': 'Class Visibility Extra Class',
            'academic_year_id': self.current_class.academic_year_id.id,
        })
        action = self.teacher.action_assign_classes()
        wizard_model = self.env[action['res_model']].with_context(action['context'])
        with Form(wizard_model, view=action['view_id']) as wizard_form:
            self.assertEqual(wizard_form.teacher_id, self.teacher)
            wizard_form.role = 'assistant'
            wizard_form.class_ids.add(self.current_class)
            wizard_form.class_ids.add(extra_class)
        wizard_form.record.action_assign()
        self.assertIn(self.partner, self.current_class.assistant_teacher_ids)
        self.assertIn(self.partner, extra_class.assistant_teacher_ids)
        self.assertNotIn(self.partner, extra_class.teacher_ids)

    def test_assignment_respects_class_record_rules(self):
        user = new_test_user(
            self.env,
            login='class_assignment_limited_teacher',
            groups='base.group_user,aps_sis.group_aps_teacher',
        )
        with self.assertRaises(AccessError):
            wizard = self.env['aps.teacher.class.assign.wizard'].with_user(user).create({
                'teacher_id': self.teacher.id,
                'role': 'assistant',
                'class_ids': [Command.set(self.current_class.ids)],
            })
            wizard.action_assign()
