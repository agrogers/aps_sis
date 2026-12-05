"""Refresh the exam page-analysis prompts for bottom exclusion zones."""

import logging
from pathlib import Path
from xml.etree import ElementTree

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

_PROMPT_IDS = (
    'prompt_exam_import_question_analyse',
    'prompt_exam_import_answer_analyse',
)


def migrate(cr, version):
    source = Path(__file__).resolve().parents[2] / 'data' / 'exam_import_vision_prompts.xml'
    root = ElementTree.parse(source).getroot()
    env = api.Environment(cr, SUPERUSER_ID, {})
    for prompt_id in _PROMPT_IDS:
        fields = root.findall(
            "./data/record[@id='%s'][@model='ai_prompts']/field[@name='prompt']" % prompt_id
        )
        if len(fields) != 1 or not fields[0].text or not fields[0].text.strip():
            raise ValueError('Expected exactly one non-empty exam page-analysis prompt: %s' % prompt_id)
        prompt = env.ref('aps_sis.%s' % prompt_id, raise_if_not_found=False)
        if not prompt or prompt._name != 'ai_prompts':
            _logger.warning('Exam page-analysis prompt %s was not found during upgrade', prompt_id)
            continue
        prompt.write({'prompt': fields[0].text})
