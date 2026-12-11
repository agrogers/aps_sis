import importlib.util
from pathlib import Path
from xml.etree import ElementTree

from odoo.tests.common import TransactionCase
from odoo.tools.convert import convert_xml_import


MODULE_DIR = Path(__file__).resolve().parents[1]
PROMPT_XML = MODULE_DIR / 'data' / 'exam_import_vision_prompts.xml'
COMMON_PROMPT_ID = 'prompt_exam_submission_answer_import_common'
PROMPT_ID = 'prompt_exam_submission_answer_import'
RESOURCE_ID_PROMPT_ID = 'prompt_exam_submission_answer_import_resource_id'


def load_migration():
    path = MODULE_DIR / 'migrations' / '18.0.1.0.78' / 'post-migration.py'
    spec = importlib.util.spec_from_file_location('aps_sis_answer_prompt_migration', path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def load_shared_prompt_migration():
    path = MODULE_DIR / 'migrations' / '18.0.1.0.84' / 'post-migration.py'
    spec = importlib.util.spec_from_file_location('aps_sis_shared_answer_prompt_migration', path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


class TestExamSubmissionAnswerPromptUpgrade(TransactionCase):
    def test_fresh_seed_has_blank_and_continuation_instructions(self):
        with PROMPT_XML.open('rb') as source:
            convert_xml_import(self.env, 'aps_sis_prompt_seed_test', source, mode='init')
        common_prompt = self.env.ref(
            'aps_sis_prompt_seed_test.' + COMMON_PROMPT_ID
        )
        prompt = self.env.ref('aps_sis_prompt_seed_test.' + PROMPT_ID)
        resource_prompt = self.env.ref(
            'aps_sis_prompt_seed_test.' + RESOURCE_ID_PROMPT_ID
        )

        self.assertEqual(common_prompt.default_prompt, common_prompt.prompt)
        for expected in (
            'omit uncertain detections rather than guessing',
            'never crop to an X, check, circle, or box alone',
            'complete relevant row and any column headings',
            'An answer area may continue at the top of a later page',
        ):
            self.assertIn(expected, common_prompt.prompt)
        self.assertEqual(prompt.default_prompt, prompt.prompt)
        for expected in (
            '"is_unanswered":boolean',
            'preceding question-only page is absent from the student scans',
            'question_identifier=null',
            'bbox is required for written answers',
            'never guess an identifier from handwriting, page order, or a footer',
            'Omit an answer if its printed page number is absent or unreadable',
        ):
            self.assertIn(expected, prompt.prompt)
        self.assertIn('"question_identifier":string|null', prompt.prompt)
        self.assertNotIn('never crop to an X', prompt.prompt)
        self.assertIn('"resource_id":integer|null', resource_prompt.prompt)
        self.assertNotIn('never crop to an X', resource_prompt.prompt)
        self.assertIn(
            'Shared answer detection, crop-boundary',
            common_prompt.notes,
        )
        self.assertTrue(self.env['ir.model.data'].search([
            ('module', '=', 'aps_sis_prompt_seed_test'),
            ('name', '=', PROMPT_ID),
            ('noupdate', '=', True),
        ]))

    def test_runtime_prompt_combines_common_and_selected_pathway_only(self):
        submission_model = self.env['aps.resource.submission']
        common_prompt = self.env.ref('aps_sis.' + COMMON_PROMPT_ID)
        paper_prompt = self.env.ref('aps_sis.' + PROMPT_ID)
        resource_prompt = self.env.ref('aps_sis.' + RESOURCE_ID_PROMPT_ID)

        paper_text = submission_model._get_exam_answer_import_prompt_text()
        resource_text = submission_model._get_exam_answer_import_prompt_text(
            resource_id_mode=True
        )

        self.assertIn(common_prompt.prompt.strip(), paper_text)
        self.assertIn(paper_prompt.prompt.strip(), paper_text)
        self.assertNotIn(resource_prompt.prompt.strip(), paper_text)
        self.assertIn(common_prompt.prompt.strip(), resource_text)
        self.assertIn(resource_prompt.prompt.strip(), resource_text)
        self.assertNotIn(paper_prompt.prompt.strip(), resource_text)

    def test_migration_replaces_only_prompt_and_later_update_preserves_edits(self):
        prompt = self.env.ref('aps_sis.' + PROMPT_ID)
        other = self.env.ref('aps_sis.prompt_exam_import_answer_analyse')
        prompt.write({
            'prompt': 'Custom old prompt',
            'prompt_name': 'Custom prompt name',
            'notes': 'Custom notes',
            'enabled': False,
            'sequence': 42,
        })
        other.prompt = 'Other custom prompt'
        fields = ['prompt', 'default_prompt', 'prompt_name', 'notes', 'enabled',
                  'sequence', 'message_section']
        before = prompt.read(fields)[0]
        other_before = other.read(fields)[0]
        self.env.flush_all()

        load_migration().migrate(self.env.cr, '18.0.1.0.77')
        prompt.invalidate_recordset(['prompt'])
        after = prompt.read(fields)[0]
        expected = ElementTree.parse(PROMPT_XML).find(
            "./data/record[@id='%s']/field[@name='prompt']" % PROMPT_ID
        ).text
        self.assertEqual(after.pop('prompt'), expected)
        before.pop('prompt')
        self.assertEqual(after, before)
        self.assertEqual(other.read(fields)[0], other_before)

        prompt.prompt = 'Edited after migration'
        with PROMPT_XML.open('rb') as source:
            convert_xml_import(self.env, 'aps_sis', source, mode='update')
        self.assertEqual(prompt.prompt, 'Edited after migration')
        self.assertEqual(other.read(fields)[0], other_before)

    def test_version_84_migration_refreshes_common_and_path_prompts(self):
        prompts = {
            COMMON_PROMPT_ID: self.env.ref('aps_sis.' + COMMON_PROMPT_ID),
            PROMPT_ID: self.env.ref('aps_sis.' + PROMPT_ID),
            RESOURCE_ID_PROMPT_ID: self.env.ref(
                'aps_sis.' + RESOURCE_ID_PROMPT_ID
            ),
        }
        other = self.env.ref('aps_sis.prompt_exam_import_answer_analyse')
        for prompt_id, prompt in prompts.items():
            prompt.write({
                'prompt': 'Custom old prompt ' + prompt_id,
                'prompt_name': 'Custom prompt name ' + prompt_id,
                'notes': 'Custom notes ' + prompt_id,
                'enabled': False,
                'sequence': 42,
            })
        other.prompt = 'Other custom prompt'
        fields = [
            'prompt', 'default_prompt', 'prompt_name', 'notes',
            'enabled', 'sequence', 'message_section',
        ]
        before = {
            prompt_id: prompt.read(fields)[0]
            for prompt_id, prompt in prompts.items()
        }
        other_before = other.read(fields)[0]
        self.env.flush_all()

        load_shared_prompt_migration().migrate(self.env.cr, '18.0.1.0.83')

        xml_root = ElementTree.parse(PROMPT_XML).getroot()
        for prompt_id, prompt in prompts.items():
            prompt.invalidate_recordset(fields)
            after = prompt.read(fields)[0]
            for field_name in ('prompt', 'notes'):
                expected = xml_root.find(
                    "./data/record[@id='%s']/field[@name='%s']"
                    % (prompt_id, field_name)
                ).text
                self.assertEqual(after.pop(field_name), expected)
                before[prompt_id].pop(field_name)
            self.assertEqual(after, before[prompt_id])
        self.assertEqual(other.read(fields)[0], other_before)

    def test_migration_ignores_missing_xml_id(self):
        prompt = self.env.ref('aps_sis.' + PROMPT_ID)
        prompt.prompt = 'Unlinked custom prompt'
        self.env['ir.model.data'].search([
            ('module', '=', 'aps_sis'), ('name', '=', PROMPT_ID),
        ]).unlink()
        self.env.flush_all()

        load_migration().migrate(self.env.cr, '18.0.1.0.77')
        prompt.invalidate_recordset(['prompt'])
        self.assertEqual(prompt.prompt, 'Unlinked custom prompt')
