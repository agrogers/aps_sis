import importlib.util
from pathlib import Path
from xml.etree import ElementTree

from odoo.tests.common import TransactionCase
from odoo.tools.convert import convert_xml_import


MODULE_DIR = Path(__file__).resolve().parents[1]
PROMPT_XML = MODULE_DIR / 'data' / 'exam_import_vision_prompts.xml'
PROMPT_ID = 'prompt_exam_submission_answer_import'


def load_migration():
    path = MODULE_DIR / 'migrations' / '18.0.1.0.78' / 'post-migration.py'
    spec = importlib.util.spec_from_file_location('aps_sis_answer_prompt_migration', path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


class TestExamSubmissionAnswerPromptUpgrade(TransactionCase):
    def test_fresh_seed_has_blank_and_continuation_instructions(self):
        with PROMPT_XML.open('rb') as source:
            convert_xml_import(self.env, 'aps_sis_prompt_seed_test', source, mode='init')
        prompt = self.env.ref('aps_sis_prompt_seed_test.' + PROMPT_ID)

        self.assertEqual(prompt.default_prompt, prompt.prompt)
        for expected in (
            '"is_unanswered":boolean',
            'preceding question-only page is absent from the student scans',
            'question_identifier set to null',
            'completely unmarked',
            'omit the uncertain detection',
            'bbox is required for written answers',
            'Never guess a page number or question identifier',
        ):
            self.assertIn(expected, prompt.prompt)
        self.assertTrue(self.env['ir.model.data'].search([
            ('module', '=', 'aps_sis_prompt_seed_test'),
            ('name', '=', PROMPT_ID),
            ('noupdate', '=', True),
        ]))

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
