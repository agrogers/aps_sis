import base64
from unittest.mock import patch

from odoo.tests.common import TransactionCase


class TestQuestionTemplates(TransactionCase):
    def setUp(self):
        super().setUp()
        self.template_type = self.env.ref(
            'aps_sis.resource_type_question_template',
        )

    def _resource(self, name, **values):
        values.setdefault('name', name)
        return self.env['aps.resources'].create(values)

    def _template(self, parent, name, marks=3, sequence=10, **values):
        values.update({
            'name': name,
            'type_id': self.template_type.id,
            'marks': marks,
            'sequence': sequence,
        })
        template = self.env['aps.resources'].create(values)
        parent.write({
            'supporting_resource_ids': [(4, template.id)],
            'has_supporting_resources': 'yes',
        })
        return template

    def test_internal_ai_action_is_not_selectable(self):
        resource_actions = self.env['aps.resources']._fields['ai_action'].get_values(
            self.env,
        )
        mass_update_actions = self.env[
            'aps.resource.mass.update.wizard'
        ]._fields['ai_action_value'].get_values(self.env)

        self.assertNotIn('mark_submission_use_answer', resource_actions)
        self.assertNotIn('mark_submission_use_answer', mass_update_actions)

    def test_all_matching_templates_are_ordered_and_applied_additively(self):
        paper = self._resource('Template Paper')
        section = self._resource(
            'Template Section',
            parent_ids=[(4, paper.id)],
            primary_parent_id=paper.id,
        )
        question = self._resource(
            'Template Question',
            parent_ids=[(4, section.id)],
            primary_parent_id=section.id,
            has_question='yes',
            marks=3,
        )
        tags = self.env['aps.resource.tags'].create([
            {'name': 'Template Tag Far'},
            {'name': 'Template Tag Near'},
            {'name': 'Template Tag Existing'},
        ])
        prompts = self.env['ai_prompts'].create([
            {'prompt_name': 'Template Prompt Far'},
            {'prompt_name': 'Template Prompt Near'},
            {'prompt_name': 'Template Prompt Existing'},
        ])
        question.write({
            'tag_ids': [(4, tags[2].id)],
            'ai_prompt_ids': [(4, prompts[2].id)],
        })
        direct_template = self._template(
            question,
            'Direct Template',
            ai_summary=True,
        )
        far_template = self._template(
            paper,
            'Far Template',
            tag_ids=[(4, tags[0].id)],
            ai_prompt_ids=[(4, prompts[0].id)],
            ai_action='mark_submission',
            ai_instructions='<p>Far instructions</p>',
        )
        later_near_template = self._template(
            section,
            'Later Near Template',
            sequence=20,
            ai_action='mark_submission',
            ai_instructions='<p>Later same-level instructions</p>',
        )
        first_near_template = self._template(
            section,
            'First Near Template',
            sequence=5,
            tag_ids=[(4, tags[1].id)],
            ai_prompt_ids=[(4, prompts[1].id)],
            ai_action='manual',
            ai_summary=True,
            ai_instructions='<p>Nearest instructions</p>',
        )
        self._template(
            section,
            'Wrong Marks Template',
            marks=4,
            ai_action='mark_scanned_exam',
        )

        matched = question._find_question_templates()
        self.assertEqual(
            [template.id for template in matched],
            [
                direct_template.id,
                first_near_template.id,
                later_near_template.id,
                far_template.id,
            ],
        )

        question.write(question._question_template_values(matched))

        self.assertEqual(
            set(question.tag_ids.ids),
            set(tags.ids),
        )
        self.assertEqual(
            set(question.ai_prompt_ids.ids),
            set(prompts.ids),
        )
        self.assertEqual(question.ai_action, 'manual')
        self.assertTrue(question.ai_summary)
        self.assertIn('Nearest instructions', question.ai_instructions)

    def test_existing_scalar_settings_are_preserved(self):
        parent = self._resource('Existing Settings Parent')
        question = self._resource(
            'Existing Settings Question',
            parent_ids=[(4, parent.id)],
            primary_parent_id=parent.id,
            has_question='yes',
            marks=2,
            ai_action='mark_submission_use_answer',
            ai_instructions='<p>Existing instructions</p>',
        )
        self._template(
            parent,
            'Configured Template',
            marks=2,
            ai_action='manual',
            ai_instructions='<p>Template instructions</p>',
            ai_summary=True,
        )

        question.action_apply_question_templates()

        self.assertEqual(question.ai_action, 'mark_submission_use_answer')
        self.assertIn('Existing instructions', question.ai_instructions)
        self.assertTrue(question.ai_summary)

    def test_question_template_is_not_used_as_a_target(self):
        template = self._resource(
            'Template Resource',
            type_id=self.template_type.id,
            marks=3,
        )
        self.assertEqual(template._find_question_templates(), [])

    def test_build_uses_matching_template_or_existing_ai_defaults(self):
        self.env['aps.resource.types'].create({
            'name': 'Question (Past Paper)',
        })

        def build_question(name, add_template, include_part=False):
            resource = self._resource(name)
            attachments = self.env['ir.attachment'].create([
                {
                    'name': '%s Question.pdf' % name,
                    'datas': base64.b64encode(b'question').decode(),
                    'mimetype': 'application/pdf',
                    'res_model': 'aps.resources',
                    'res_id': resource.id,
                },
                {
                    'name': '%s Mark Scheme.pdf' % name,
                    'datas': base64.b64encode(b'mark scheme').decode(),
                    'mimetype': 'application/pdf',
                    'res_model': 'aps.resources',
                    'res_id': resource.id,
                },
            ])
            importer = self.env['aps.exam.paper.import'].create({
                'name': name,
                'resource_id': resource.id,
                'question_attachment_id': attachments[0].id,
                'mark_scheme_attachment_id': attachments[1].id,
            })
            section_values = [{
                'import_id': importer.id,
                'source_key': 'Q1',
                'root_key': 'Q1',
                'display_label': 'Q1',
                'maximum_mark': 0 if include_part else 4,
            }]
            if include_part:
                section_values.append({
                    'import_id': importer.id,
                    'source_key': 'Q1/a',
                    'root_key': 'Q1',
                    'display_label': 'Q1a',
                    'hierarchy_level': 2,
                    'maximum_mark': 4,
                })
            self.env['aps.exam.paper.section'].create(section_values)
            if add_template:
                self._template(
                    resource,
                    '%s Template' % name,
                    marks=4,
                    ai_summary=True,
                    ai_action='manual',
                )
            with patch.object(
                type(importer),
                '_build_section_image_html',
                return_value='',
            ):
                importer._build_resources()
            root = resource.child_ids[0]
            return root.child_ids[0] if include_part else root

        fallback_question = build_question('Template Build Fallback', False)
        self.assertEqual(fallback_question.ai_action, 'mark_submission')
        self.assertTrue(fallback_question.ai_summary)
        self.assertTrue(fallback_question.ai_analysis)
        self.assertTrue(fallback_question.ai_table_of_results)
        self.assertTrue(fallback_question.ai_targeted_feedback)

        templated_question = build_question('Template Build Match', True)
        self.assertEqual(templated_question.ai_action, 'manual')
        self.assertTrue(templated_question.ai_summary)
        self.assertFalse(templated_question.ai_analysis)
        self.assertFalse(templated_question.ai_table_of_results)
        self.assertFalse(templated_question.ai_targeted_feedback)

        templated_child = build_question(
            'Template Build Child Match',
            True,
            include_part=True,
        )
        self.assertEqual(templated_child.name, 'Q1a')
        self.assertEqual(templated_child.ai_action, 'manual')
        self.assertTrue(templated_child.ai_summary)
        self.assertFalse(templated_child.ai_analysis)

    def test_selection_action_recurses_to_question_descendants(self):
        paper = self._resource('Selected Paper')
        question = self._resource(
            'Selected Question',
            parent_ids=[(4, paper.id)],
            primary_parent_id=paper.id,
            has_question='yes',
            marks=3,
        )
        self._template(paper, 'Selected Template', ai_summary=True)

        action = paper.action_apply_question_templates()

        self.assertTrue(question.ai_summary)
        self.assertIn('1 question(s)', action['params']['message'])
