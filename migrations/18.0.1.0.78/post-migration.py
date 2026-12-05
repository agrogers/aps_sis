"""Refresh only the student answer import prompt for this upgrade."""

from pathlib import Path
from xml.etree import ElementTree
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    source = Path(__file__).resolve().parents[2] / 'data' / 'exam_import_vision_prompts.xml'
    root = ElementTree.parse(source).getroot()
    fields = root.findall(
        "./data/record[@id='prompt_exam_submission_answer_import'][@model='ai_prompts']"
        "/field[@name='prompt']"
    )
    if len(fields) != 1 or not fields[0].text or not fields[0].text.strip():
        raise ValueError('Expected exactly one non-empty student answer import prompt')

    env = api.Environment(cr, SUPERUSER_ID, {})
    prompt = env.ref('aps_sis.prompt_exam_submission_answer_import', raise_if_not_found=False)
    if not prompt or prompt._name != 'ai_prompts':
        _logger.warning('Student answer import prompt was not found during upgrade')
        return
    prompt.write({'prompt': fields[0].text})
