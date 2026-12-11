"""Refresh the question-page prompt for tightly bounded total exclusions."""

import logging
from pathlib import Path
from xml.etree import ElementTree

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

_PROMPT_ID = 'prompt_exam_import_question_analyse'


def migrate(cr, version):
    source = Path(__file__).resolve().parents[2] / 'data' / 'exam_import_vision_prompts.xml'
    root = ElementTree.parse(source).getroot()
    fields = root.findall(
        "./data/record[@id='%s'][@model='ai_prompts']/field[@name='prompt']" % _PROMPT_ID
    )
    if len(fields) != 1 or not fields[0].text or not fields[0].text.strip():
        raise ValueError('Expected exactly one non-empty question-page analysis prompt')

    env = api.Environment(cr, SUPERUSER_ID, {})
    prompt = env.ref('aps_sis.%s' % _PROMPT_ID, raise_if_not_found=False)
    if not prompt or prompt._name != 'ai_prompts':
        _logger.warning('Question-page analysis prompt %s was not found during upgrade', _PROMPT_ID)
        return
    prompt.write({'prompt': fields[0].text})
