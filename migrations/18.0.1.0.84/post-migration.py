"""Refresh shared and pathway-specific student answer import prompts."""

import logging
from pathlib import Path
from xml.etree import ElementTree

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

_PROMPT_IDS = (
    'prompt_exam_submission_answer_import_common',
    'prompt_exam_submission_answer_import',
    'prompt_exam_submission_answer_import_resource_id',
)


def migrate(cr, version):
    source = Path(__file__).resolve().parents[2] / 'data' / 'exam_import_vision_prompts.xml'
    root = ElementTree.parse(source).getroot()
    env = api.Environment(cr, SUPERUSER_ID, {})

    for prompt_id in _PROMPT_IDS:
        values = {}
        for field_name in ('prompt', 'notes'):
            fields = root.findall(
                "./data/record[@id='%s'][@model='ai_prompts']/field[@name='%s']"
                % (prompt_id, field_name)
            )
            if len(fields) != 1 or not fields[0].text or not fields[0].text.strip():
                raise ValueError(
                    'Expected exactly one non-empty student answer import %s: %s'
                    % (field_name, prompt_id)
                )
            values[field_name] = fields[0].text

        prompt = env.ref('aps_sis.%s' % prompt_id, raise_if_not_found=False)
        if not prompt or prompt._name != 'ai_prompts':
            _logger.warning('Student answer import prompt %s was not found during upgrade', prompt_id)
            continue
        prompt.write(values)
