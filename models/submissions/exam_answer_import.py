import base64
import hashlib
import json
import logging
import math
import re
import time
from html import escape
from io import BytesIO

from lxml import html

from odoo import _, api, fields, models
from odoo.addons.aps_ai.models.batch_image_utils import BATCH_IMAGE_ATTACHMENT_PREFIX
from odoo.addons.aps_ai.models.exceptions import APSAIBatchQueued
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import is_html_empty

_logger = logging.getLogger(__name__)

_EXAM_ANSWER_IMPORT_PROCESSOR = 'exam_submission_answers'
_EXAM_ANSWER_IMPORT_COMMON_PROMPT = 'Exam Submission Answer Import Common'
_EXAM_ANSWER_IMPORT_PROMPT = 'Exam Submission Answer Import'
_EXAM_ANSWER_IMPORT_RESOURCE_ID_PROMPT = 'Exam Submission Answer Import by Resource ID'


class APSResourceSubmissionExamAnswerImport(models.Model):
    _inherit = 'aps.resource.submission'

    can_import_student_answers = fields.Boolean(
        compute='_compute_can_import_student_answers',
    )

    @api.depends('resource_id.type_id.name')
    def _compute_can_import_student_answers(self):
        allowed_types = {'Past Paper', 'Exam'}
        for submission in self:
            submission.can_import_student_answers = (
                submission.resource_id.type_id.name in allowed_types
            )

    def action_import_student_answers(self):
        return self._action_import_student_answers(batch_requested=False)

    def action_batch_import_student_answers(self):
        return self._action_import_student_answers(batch_requested=True)

    def _action_import_student_answers(self, batch_requested=False, request_origin='manual'):
        self.ensure_one()
        is_automatic = request_origin == 'automatic'
        if not is_automatic and not self._get_current_faculty():
            raise AccessError(_('Only faculty can import exam answers.'))
        if not self.can_import_student_answers and not is_automatic:
            raise UserError(_('Student answers can only be imported for Past Paper or Exam resources.'))

        if (
            not is_automatic
            and not self.ai_auto_mark_run_id
            and self.ai_auto_mark_state in ('pending', 'retry')
        ):
            self.sudo().write({
                'ai_auto_mark_state': 'idle',
                'ai_auto_mark_attempt_count': 0,
                'ai_auto_mark_last_error': False,
            })
        if not batch_requested:
            self._supersede_active_batch_ai_runs()

        fingerprint = self._get_exam_answer_import_fingerprint()
        image_tags = self._get_answer_image_tags()
        all_imports = self.env['aps.exam.paper.import'].sudo().search([
            ('resource_id', '=', self.resource_id.id),
        ])
        imports = all_imports.filtered(lambda record: record.state == 'completed')
        importer = imports if len(imports) == 1 else self.env['aps.exam.paper.import']
        resource_id_mode = (
            self.resource_id.type_id.name == 'Exam'
            and not all_imports
        )
        preflight_error = (
            _('Student answers can only be imported for Past Paper or Exam resources.')
            if not self.can_import_student_answers else False
        )
        model = False
        batch_model = False

        if not preflight_error and not resource_id_mode and len(imports) != 1:
            preflight_error = _(
                'Expected one completed exam import for this resource, but found %s.'
            ) % len(imports)
        elif not preflight_error and not image_tags:
            preflight_error = _('No embedded images were found in the Answer HTML.')
        elif not preflight_error and batch_requested:
            batch_model = self.env['aps.ai.model']._get_batch_generation_candidate(
                require_vision=True,
            )
            if not batch_model:
                preflight_error = _(
                    'No enabled OpenRouter Batch model with vision support is available for answer detection.'
                )
            else:
                model = batch_model
                try:
                    self._get_exam_answer_import_prompt_text(
                        resource_id_mode=resource_id_mode,
                    )
                except UserError as error:
                    preflight_error = str(error)
        elif not preflight_error:
            try:
                model = self._get_exam_answer_import_model(
                    importer if not resource_id_mode else False,
                    resource=self.resource_id if resource_id_mode else False,
                )
            except UserError as error:
                preflight_error = str(error)

        if not preflight_error:
            active_run = self.env['aps.ai.run'].sudo().search([
                ('submission_id', '=', self.id),
                ('import_id', '=', importer.id if importer else False),
                ('processor_key', '=', _EXAM_ANSWER_IMPORT_PROCESSOR),
                ('fingerprint', '=', fingerprint),
                ('state', 'in', ('queued', 'running', 'awaiting_batch')),
            ], limit=1)
            if active_run:
                self.sudo().write({'ai_processing_run_id': active_run.id})
                if is_automatic:
                    self.sudo().write({
                        'ai_auto_mark_state': (
                            'awaiting_batch'
                            if active_run.state == 'awaiting_batch'
                            else 'running' if active_run.state == 'running' else 'pending'
                        ),
                        'ai_auto_mark_run_id': active_run.id,
                    })
                return self._exam_answer_import_run_notification(active_run)

        attempt_number = (
            (self.ai_auto_mark_attempt_count or 0) + 1
            if is_automatic else 0
        )
        run_values = {
            'submission_id': self.id,
            'import_id': importer.id if importer else False,
            'requested_by_id': self._get_ai_run_requested_by_id(request_origin),
            'request_origin': request_origin,
            'attempt_number': attempt_number,
            'fingerprint': fingerprint,
            'processor_key': _EXAM_ANSWER_IMPORT_PROCESSOR,
            'ai_model_id': model.id if model else False,
            'state': 'failed' if preflight_error else 'queued',
            'status_message': (
                _('Import preflight failed.')
                if preflight_error
                else _('Queued and waiting for AI Batch dispatch...')
                if batch_requested
                else _('Queued student answer import...')
            ),
            'error_message': preflight_error or False,
            'exam_answer_import_result_log': False,
            'result_message': _('The student answer import could not be started.')
            if preflight_error else False,
            'finished_at': fields.Datetime.now() if preflight_error else False,
        }
        if batch_requested:
            run_values.update({
                'batch_requested': True,
                'batch_model_id': batch_model.id if batch_model else False,
                'batch_input_fingerprint': (
                    self._get_exam_answer_import_batch_fingerprint(batch_model, importer)
                    if batch_model and not preflight_error else False
                ),
            })
        run = self.env['aps.ai.run'].sudo().create(run_values)
        values = {'ai_processing_run_id': run.id}
        if is_automatic:
            values.update({
                'ai_auto_mark_state': 'failed' if preflight_error else 'pending',
                'ai_auto_mark_attempt_count': attempt_number,
                'ai_auto_mark_last_error': preflight_error or False,
                'ai_auto_mark_run_id': run.id,
            })
        self.sudo().write(values)
        if not preflight_error:
            run._queue_background_processing()
        return self._exam_answer_import_run_notification(run)

    def _start_auto_structured_exam_import(self):
        self.ensure_one()
        self._action_import_student_answers(
            batch_requested=self.ai_mode == 'batch',
            request_origin='automatic',
        )
        return self.ai_processing_run_id

    @staticmethod
    def _exam_answer_import_run_notification(run):
        return {
            'type': 'ir.actions.client',
            'tag': 'aps_ai_run_progress',
            'params': {
                'runId': run.id,
                'runModel': 'aps.ai.run',
                'title': (
                    _('Batch Import Answers')
                    if run.batch_requested else _('Import Student Answers')
                ),
            },
        }

    def _get_exam_answer_import_batch_fingerprint(self, model, importer=False):
        self.ensure_one()
        snapshot = {
            'source_fingerprint': self._get_exam_answer_import_fingerprint(),
            'import_id': importer.id if importer else False,
            'resource_id': self.resource_id.id,
            'resource_id_mode': not bool(importer),
            'model': {
                'id': model.id,
                'provider_id': model.provider_id.id,
                'model_key': model.model_key,
                'supports_vision': model.supports_vision,
                'supports_batch': model.supports_batch,
            },
        }
        if importer:
            snapshot['import_state'] = importer.state
            snapshot['pages'] = [
                {
                    'id': page.id,
                    'document_type': page.document_type,
                    'page_number': page.page_number,
                    'printed_page_number': page.printed_page_number,
                    'width': page.width,
                    'height': page.height,
                    'attachment_id': page.attachment_id.id,
                    'attachment_checksum': page.attachment_id.checksum or '',
                }
                for page in importer.page_ids.sorted(key=lambda page: page.id)
            ]
            snapshot['sections'] = [
                {
                    'id': section.id,
                    'sequence': section.sequence,
                    'source_key': section.source_key,
                    'display_label': section.display_label,
                    'root_key': section.root_key,
                    'hierarchy_level': section.hierarchy_level,
                    'resource_id': section.resource_id.id,
                    'question_regions': section.question_regions or [],
                }
                for section in importer.section_ids.sorted(key=lambda section: section.id)
            ]
        serialized = json.dumps(
            snapshot,
            sort_keys=True,
            ensure_ascii=False,
            default=str,
        )
        return hashlib.sha256(serialized.encode('utf-8')).hexdigest()

    def _queue_imported_submissions_for_batch_marking(self, targets, batch_model):
        results = []
        targets = targets.sorted(key=lambda target: (target.resource_id.id, target.id))
        for target in targets:
            try:
                marking_run, error_text = target._queue_imported_submission_for_batch_marking(
                    batch_model,
                )
            except UserError as error:
                marking_run = False
                error_text = str(error)
                target.sudo().write({
                    'ai_auto_mark_state': 'failed',
                    'ai_auto_mark_last_error': error_text,
                    'ai_auto_mark_run_id': False,
                })
            if marking_run:
                results.append({
                    'submission_id': target.id,
                    'resource': target.resource_id.display_name,
                    'status': 'queued',
                    'run_id': marking_run.id,
                    'detail': _('Batch marking queued as AI run %s.') % marking_run.id,
                })
            else:
                results.append({
                    'submission_id': target.id,
                    'resource': target.resource_id.display_name,
                    'status': 'failed',
                    'run_id': False,
                    'detail': error_text or _('Batch marking could not be queued.'),
                })
        return results

    @staticmethod
    def _format_batch_marking_results(results):
        lines = [_('Batch marking:')]
        for result in results:
            lines.append('%s: %s' % (result['resource'], result['detail']))
        return '\n'.join(lines)

    @api.model
    def _get_exam_answer_import_model(self, importer=False, resource=False):
        configured_model = False
        if importer:
            configured_model = (
                importer.single_page_ai_model_id
                or importer.ai_model_id
                or importer.ocr_ai_model_id
            )
        if configured_model:
            if (
                not configured_model.enabled
                or not configured_model.provider_id.enabled
                or not configured_model.supports_vision
            ):
                raise UserError(_(
                    'The exam import must use an enabled, vision-capable AI model for answer detection.'
                ))
            return configured_model

        candidates = self.env['aps.ai.model']._get_generation_candidates(
            resource=importer.resource_id if importer else resource,
            require_vision=True,
        )
        if not candidates:
            raise UserError(_('No enabled vision-capable AI model is available for answer detection.'))
        return candidates[:1]

    def _prepare_exam_answer_image(self, image_tag, run=False, image_number=False):
        image_bytes, _mime_type = self._get_submission_image_bytes(
            image_tag,
            purpose='exam answer import',
        )
        try:
            from PIL import Image, ImageOps
        except ImportError as error:
            raise UserError(_('Image cropping requires the Pillow package.')) from error

        try:
            with Image.open(BytesIO(image_bytes)) as source:
                normalized = ImageOps.exif_transpose(source).convert('RGB')
                try:
                    width, height = normalized.size
                    output = BytesIO()
                    normalized.save(output, format='PNG')
                    normalized_bytes = output.getvalue()
                finally:
                    normalized.close()
        except (Image.DecompressionBombError, OSError, ValueError) as error:
            raise UserError(_('An embedded answer image could not be decoded: %s') % error) from error

        batch_reference = False
        if run and run.batch_requested:
            checksum = hashlib.sha256(normalized_bytes).hexdigest()
            description = 'aps_exam_submission_answer_import_batch_image:%s:%s:%s' % (
                    run.id, image_number, checksum,
            )
            attachment_model = self.env['ir.attachment'].sudo()
            attachment = attachment_model.search([
                    ('res_model', '=', 'aps.ai.run'),
                    ('res_id', '=', run.id),
                    ('description', '=', description),
            ], limit=1)
            if not attachment:
                    attachment = attachment_model.create({
                        'name': 'student-answer-batch-%s-%s.png' % (run.id, image_number),
                        'type': 'binary',
                        'datas': base64.b64encode(normalized_bytes).decode('ascii'),
                        'mimetype': 'image/png',
                        'res_model': 'aps.ai.run',
                        'res_id': run.id,
                        'description': description,
                    })
            batch_reference = '%s%s' % (
                    BATCH_IMAGE_ATTACHMENT_PREFIX, attachment.id,
            )

        return {
            'bytes': normalized_bytes,
            'data_uri': 'data:image/png;base64,%s' % base64.b64encode(normalized_bytes).decode('ascii'),
            'batch_reference': batch_reference,
            'width': width,
            'height': height,
        }

    @staticmethod
    def _get_exam_answer_import_image_url(image):
        return image.get('batch_reference') or image['data_uri']

    def _get_exam_answer_import_prompt_text(self, resource_id_mode=False):
        prompt_name = (
            _EXAM_ANSWER_IMPORT_RESOURCE_ID_PROMPT
            if resource_id_mode else _EXAM_ANSWER_IMPORT_PROMPT
        )
        prompts = self.env['ai_prompts'].sudo()
        common_prompt = prompts.search([
            ('prompt_name', '=', _EXAM_ANSWER_IMPORT_COMMON_PROMPT),
        ], limit=1)
        specific_prompt = prompts.search([
            ('prompt_name', '=', prompt_name),
        ], limit=1)
        for prompt_name_to_check, prompt in (
            (_EXAM_ANSWER_IMPORT_COMMON_PROMPT, common_prompt),
            (prompt_name, specific_prompt),
        ):
            if not prompt or not prompt.enabled or not (prompt.prompt or '').strip():
                raise UserError(_(
                    'The exam answer import prompt "%s" must exist, be enabled, and contain prompt text.'
                ) % prompt_name_to_check)
        return '%s\n\n%s' % (
            common_prompt.prompt.strip(),
            specific_prompt.prompt.strip(),
        )

    def _detect_exam_answer_regions_by_resource_id(self, model, prompt_text, image):
        user_text = _(
            'Analyze this scanned student resource report. The image is exactly %(width)s by %(height)s pixels. '
            'Detect every visible student response and explicitly confirmed blank answer area, plus every '
            'printed resource marker in the exact format [ID# 1234]. Return pixel coordinates relative to '
            'this exact image.'
        ) % {
            'width': image['width'],
            'height': image['height'],
        }
        result = model._execute_logged_router_call(
            {
                'model': model.model_key,
                'messages': [
                    {'role': 'system', 'content': prompt_text},
                    {
                        'role': 'user',
                        'content': [
                            {'type': 'text', 'text': user_text},
                            {
                                'type': 'image_url',
                                'image_url': {'url': self._get_exam_answer_import_image_url(image)},
                            },
                        ],
                    },
                ],
                'temperature': 0,
                'max_completion_tokens': min(model.max_completion_tokens or 2400, 4000),
                'response_format': {'type': 'json_object'},
            },
            request_type='exam_submission_answer_regions_by_resource_id',
            related_record=self,
            prompt_names_used=[
                _EXAM_ANSWER_IMPORT_COMMON_PROMPT,
                _EXAM_ANSWER_IMPORT_RESOURCE_ID_PROMPT,
            ],
        )
        raw_content = model._extract_message_content(result['response_json'])
        response = model._parse_router_response_json(raw_content)
        if (
            not isinstance(response, dict)
            or not isinstance(response.get('answers'), list)
            or not isinstance(response.get('resource_markers'), list)
        ):
            raise ValidationError(_(
                'The vision model did not return valid answers and resource_markers lists.'
            ))
        if response.get('coordinate_system') != 'pixels':
            raise ValidationError(_('The vision model must return pixel coordinates.'))
        if (
            response.get('image_width') not in (None, image['width'])
            or response.get('image_height') not in (None, image['height'])
        ):
            raise ValidationError(_('The vision model returned coordinates for a different image size.'))
        for marker in response['resource_markers']:
            if (
                not isinstance(marker, dict)
                or not self._parse_exam_resource_id(marker.get('resource_id'))
            ):
                raise ValidationError(_('The vision model returned an invalid resource ID marker.'))
        return response, raw_content, result

    @staticmethod
    def _parse_exam_resource_id(value):
        if isinstance(value, bool):
            return False
        if isinstance(value, int):
            return value if value > 0 else False
        if isinstance(value, str) and value.strip().isdecimal():
            resource_id = int(value.strip())
            return resource_id if resource_id > 0 else False
        return False

    def _detect_exam_answer_regions(self, model, prompt_text, image):
        user_text = _(
            'Analyze this student exam scan. The image is exactly %(width)s by %(height)s pixels. '
            'Detect every visible student response and explicitly confirmed blank answer area. '
            'Report bounding rectangles for written responses in pixel coordinates relative to this exact '
            'image. Include all printed page numbers visible in the image, even if a page has no '
            'detected answer.'
        ) % {
            'width': image['width'],
            'height': image['height'],
        }
        result = model._execute_logged_router_call(
            {
                'model': model.model_key,
                'messages': [
                    {'role': 'system', 'content': prompt_text},
                    {
                        'role': 'user',
                        'content': [
                            {'type': 'text', 'text': user_text},
                            {
                                'type': 'image_url',
                                'image_url': {'url': self._get_exam_answer_import_image_url(image)},
                            },
                        ],
                    },
                ],
                'temperature': 0,
                'max_completion_tokens': min(model.max_completion_tokens or 2400, 4000),
                'response_format': {'type': 'json_object'},
            },
            request_type='exam_submission_answer_regions',
            related_record=self,
            prompt_names_used=[
                _EXAM_ANSWER_IMPORT_COMMON_PROMPT,
                _EXAM_ANSWER_IMPORT_PROMPT,
            ],
        )
        raw_content = model._extract_message_content(result['response_json'])
        response = model._parse_router_response_json(raw_content)
        if not isinstance(response, dict) or not isinstance(response.get('answers'), list):
            raise ValidationError(_('The vision model did not return an answers list.'))
        if not isinstance(response.get('pages_detected', []), list):
            raise ValidationError(_('The vision model returned an invalid pages_detected value.'))
        if response.get('coordinate_system') != 'pixels':
            raise ValidationError(_('The vision model must return pixel coordinates.'))
        if (
            response.get('image_width') not in (None, image['width'])
            or response.get('image_height') not in (None, image['height'])
        ):
            raise ValidationError(_('The vision model returned coordinates for a different image size.'))
        return response, raw_content, result

    @staticmethod
    def _normalise_exam_page_number(value):
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            return False
        value = str(value).strip()
        if not value:
            return False
        if value.isdecimal():
            return str(int(value))
        return re.sub(r'\s+', '', value).casefold()

    @staticmethod
    def _normalise_exam_identifier(value):
        return re.sub(r'[^a-z0-9]+', '', (value or '').casefold())

    @staticmethod
    def _exam_root_number(value):
        match = re.fullmatch(r'\s*(?:q(?:uestion)?\s*)?0*(\d+)\s*', value or '', re.I)
        return str(int(match.group(1))) if match else False

    @staticmethod
    def _exam_section_parent_identifier_context(section, importer):
        context = importer._empty_identifier_context()
        path = (section.source_key or '').split('/')
        parent_path = path[:-1]
        if not parent_path:
            return context

        root_segment = parent_path[0]
        root_label = section.root_key or (
            'Q%s' % root_segment if root_segment.isdecimal() else root_segment
        )
        context.update({
            'root_label': root_label,
            'root_segment': root_segment,
            'path': [root_segment],
        })
        if len(parent_path) > 1:
            part_segment = parent_path[1]
            context.update({
                'part_label': '%s%s' % (root_label, part_segment),
                'part_segment': part_segment,
                'path': parent_path[:2],
                'hierarchy_level': 2,
            })
        return context

    def _exam_section_matches_answer_identifier(
        self, importer, section, regions, question_identifier, identifier_rules, filename,
    ):
        requested = self._normalise_exam_identifier(question_identifier)
        aliases = [section.display_label, section.source_key]
        aliases.extend(
            region.get('detection_label')
            for region in regions
            if isinstance(region, dict)
        )
        if any(self._normalise_exam_identifier(alias) == requested for alias in aliases if alias):
            return True

        hierarchy_level = section.hierarchy_level
        kind = 'subpart' if hierarchy_level == 3 else 'part' if hierarchy_level == 2 else 'root'
        resolved = importer._resolve_rule_identifier(
            question_identifier,
            self._exam_section_parent_identifier_context(section, importer),
            identifier_rules,
            'question',
            filename,
            kind,
        )
        return bool(resolved and resolved.get('source_key') == section.source_key)

    def _find_exam_question_section(
        self, importer, printed_page_number, question_identifier, identifier_rules,
        answer_y_fraction=None,
    ):
        normalized_page = self._normalise_exam_page_number(printed_page_number)
        pages = importer.page_ids.filtered(
            lambda page: page.document_type == 'question'
            and self._normalise_exam_page_number(page.printed_page_number) == normalized_page
        )
        if not pages:
            return self.env['aps.exam.paper.section'], 'page_not_found', False
        if len(pages) != 1:
            return self.env['aps.exam.paper.section'], 'ambiguous_page', False

        page = pages[0]
        filename = ' '.join((
            importer.name or '',
            importer.question_attachment_id.name or '',
        )).casefold()
        candidates = self.env['aps.exam.paper.section']
        candidate_y_fractions = {}
        for section in importer.section_ids.filtered('resource_id'):
            regions = [
                region for region in (section.question_regions or [])
                if isinstance(region, dict)
                and str(region.get('page_number') or '') == str(page.page_number)
            ]
            if regions and self._exam_section_matches_answer_identifier(
                importer,
                section,
                regions,
                question_identifier,
                identifier_rules,
                filename,
            ):
                candidates |= section
                candidate_y_fractions[section.id] = self._exam_question_region_y_fraction(
                    regions, page,
                )

        if len(candidates) > 1 and answer_y_fraction is not None:
            candidates = candidates.filtered(
                lambda section: (
                    candidate_y_fractions.get(section.id) is None
                    or candidate_y_fractions[section.id] <= answer_y_fraction
                )
            )

        if not candidates:
            return candidates, 'question_not_found', page
        if len(candidates) != 1:
            return candidates, 'ambiguous_question', page
        return candidates, False, page

    @staticmethod
    def _exam_section_regions_on_page(section, page):
        return [
            region for region in (section.question_regions or [])
            if isinstance(region, dict)
            and str(region.get('page_number') or '') == str(page.page_number)
            and region.get('source_key') in (None, section.source_key)
        ]

    @staticmethod
    def _exam_question_region_y_fraction(regions, page):
        if not page.height:
            return None
        y_values = []
        for region in regions:
            y1 = region.get('y1')
            if isinstance(y1, bool):
                continue
            try:
                y1 = float(y1)
            except (TypeError, ValueError):
                continue
            if math.isfinite(y1) and 0 <= y1 < page.height:
                y_values.append(y1)
        return min(y_values) / page.height if y_values else None

    @staticmethod
    def _exam_answer_y_fraction(detection, image):
        bbox = detection.get('bbox') if isinstance(detection, dict) else None
        if not isinstance(bbox, dict):
            return None
        y1 = bbox.get('y1')
        image_height = image.get('height')
        if isinstance(y1, bool):
            return None
        try:
            y1 = float(y1)
            image_height = float(image_height)
        except (TypeError, ValueError):
            return None
        if (
            not math.isfinite(y1)
            or not math.isfinite(image_height)
            or image_height <= 0
            or not 0 <= y1 < image_height
        ):
            return None
        return y1 / image_height

    def _find_exam_continuation_section(self, importer, printed_page_number):
        empty = self.env['aps.exam.paper.section']
        normalized_page = self._normalise_exam_page_number(printed_page_number)
        pages = importer.page_ids.filtered(lambda page: page.document_type == 'question')
        current_pages = pages.filtered(
            lambda page: self._normalise_exam_page_number(page.printed_page_number) == normalized_page
        )
        if len(current_pages) > 1:
            return empty, 'ambiguous_page', False, False

        if current_pages:
            current_page = current_pages[0]
            explicit = importer.section_ids.filtered(
                lambda section: self._exam_section_regions_on_page(section, current_page)
                and any(
                    self._exam_section_regions_on_page(section, previous)
                    for previous in pages
                    if previous.page_number < current_page.page_number
                )
            )
            if explicit:
                # Parent/child mappings can overlap; only the most specific owner applies.
                explicit = explicit.filtered(lambda section: not any(
                    other.source_key.startswith(section.source_key + '/')
                    for other in explicit if other != section
                ))
                error = 'ambiguous_continuation' if len(explicit) != 1 else (
                    False if explicit.resource_id else 'question_resource_not_found'
                )
                return explicit, error, current_page, 'section_page'

        if not normalized_page.isdecimal():
            return empty, 'continuation_not_found', False, False
        preceding = pages.filtered(
            lambda page: (
                self._normalise_exam_page_number(page.printed_page_number) or ''
            ).isdecimal()
            and int(self._normalise_exam_page_number(page.printed_page_number)) < int(normalized_page)
            and any(
                self._exam_section_regions_on_page(section, page)
                for section in importer.section_ids
            )
        )
        if not preceding:
            return empty, 'continuation_not_found', False, False
        anchor_number = max(
            int(self._normalise_exam_page_number(page.printed_page_number))
            for page in preceding
        )
        anchors = pages.filtered(
            lambda page: self._normalise_exam_page_number(page.printed_page_number) == str(anchor_number)
        )
        if len(anchors) != 1:
            return empty, 'ambiguous_page', False, False
        anchor = anchors[0]
        candidates = importer.section_ids.filtered(
            lambda section: self._exam_section_regions_on_page(section, anchor)
        )
        last_sequence = max(candidates.mapped('sequence'))
        owners = candidates.filtered(lambda section: section.sequence == last_sequence)
        owners = owners.filtered(lambda section: not any(
            other.source_key.startswith(section.source_key + '/')
            for other in owners if other != section
        ))
        if len(owners) != 1:
            return owners, 'ambiguous_continuation', anchor, 'preceding_page'
        owner = owners[0]
        positions = {}
        for section in candidates:
            regions = self._exam_section_regions_on_page(section, anchor)
            try:
                positions[section.id] = min(
                    float(region['y1']) for region in regions
                )
            except (KeyError, TypeError, ValueError):
                continue
        if owner.id in positions and any(
            position > positions[owner.id] + max(1, anchor.height * 0.025)
            for section_id, position in positions.items() if section_id != owner.id
        ):
            return owners, 'ambiguous_continuation', anchor, 'preceding_page'
        error = False if owner.resource_id else 'question_resource_not_found'
        return owners, error, anchor, 'preceding_page'

    def _exam_answer_submission_belongs_to_source(self, submission):
        self.ensure_one()
        parent = submission.parent_submission_id
        visited = set()
        while parent:
            if parent == self:
                return True
            if parent.id in visited:
                return False
            visited.add(parent.id)
            parent = parent.parent_submission_id
        return False

    def _find_exam_question_submission(self, section):
        self.ensure_one()
        candidates = self.env['aps.resource.submission'].sudo().search([
            ('id', '!=', self.id),
            ('task_id.resource_id', '=', section.resource_id.id),
            ('task_id.student_id', '=', self.student_id.id),
        ])
        source_tree = candidates.filtered(
            self._exam_answer_submission_belongs_to_source
        )
        if source_tree:
            candidates = source_tree
        elif candidates.filtered('parent_submission_id'):
            candidates = self.env['aps.resource.submission']
        else:
            same_label = candidates.filtered(
                lambda submission: submission.submission_label == self.submission_label
            )
            if same_label:
                candidates = same_label

        if not candidates:
            return candidates, 'submission_not_found'
        if len(candidates) != 1:
            return candidates, 'ambiguous_submission'
        return candidates, False

    def _find_exam_resource_submission(self, resource):
        self.ensure_one()
        if resource == self.resource_id:
            return self.env['aps.resource.submission'], 'source_resource_skipped'
        candidates = self.env['aps.resource.submission'].sudo().search([
            ('id', '!=', self.id),
            ('task_id.resource_id', '=', resource.id),
            ('task_id.student_id', '=', self.student_id.id),
            ('submission_label', '=', self.submission_label or False),
        ])
        if not candidates:
            return candidates, 'submission_not_found'
        if len(candidates) != 1:
            return candidates, 'ambiguous_submission'
        return candidates, False

    @staticmethod
    def _validate_exam_answer_bounds(detection, image):
        if not isinstance(detection, dict):
            raise ValidationError(_('An answer detection must be an object.'))
        bbox = detection.get('bbox')
        if not isinstance(bbox, dict):
            raise ValidationError(_('An answer detection has no bounding rectangle.'))
        try:
            values = {}
            for key in ('x1', 'y1', 'x2', 'y2'):
                value = bbox.get(key)
                if isinstance(value, bool):
                    raise ValueError
                value = float(value)
                if not math.isfinite(value):
                    raise ValueError
                values[key] = round(value)
        except (TypeError, ValueError):
            raise ValidationError(_('Bounding rectangle coordinates must be finite numbers.'))
        if not (
            0 <= values['x1'] < values['x2'] <= image['width']
            and 0 <= values['y1'] < values['y2'] <= image['height']
        ):
            raise ValidationError(_('The answer bounding rectangle is outside the image or empty.'))
        return values

    @staticmethod
    def _exam_answer_import_result_line(result):
        labels = {
            'applied': _('Imported'),
            'image_failed': _('Image could not be processed'),
            'answer_invalid': _('Invalid answer detection'),
            'resource_id_not_found': _('No resource ID marker was available'),
            'resource_not_found': _('The printed resource ID was not found'),
            'source_resource_skipped': _('Skipped the source exam paper resource'),
            'page_not_found': _('Printed page not found'),
            'ambiguous_page': _('Printed page is ambiguous'),
            'question_not_found': _('Question was not matched'),
            'ambiguous_question': _('Question match is ambiguous'),
            'continuation_not_found': _('No preceding question was found for this continuation'),
            'ambiguous_continuation': _('Continuation question match is ambiguous'),
            'question_resource_not_found': _('The matched question has no linked resource'),
            'invalid_bounds': _('Bounding rectangle is invalid'),
            'submission_not_found': _('Student submission was not found'),
            'ambiguous_submission': _('Student submission is ambiguous'),
            'crop_failed': _('Crop could not be added'),
            'not_detected': _('No answer region was detected'),
            'no_sections': _('No imported question resources exist on this page'),
            'no_answers': _('No answer regions were returned'),
            'pending': _('Matched; waiting to add crop'),
            'pending_blank': _('Matched; waiting to record an unanswered question'),
            'blank_applied': _('No answer submitted'),
            'blank_preserved': _('Existing answer preserved'),
            'replacement_blocked': _('Import not applied'),
        }
        source = _('Image %s') % result.get('image_number', '?')
        page = result.get('page_number') or _('unknown page')
        question = result.get('question_identifier') or _('unknown question')
        label = labels.get(result.get('status'), result.get('status') or _('Unknown'))
        detail = result.get('detail') or ''
        if result.get('mapping_method') == 'preceding_page':
            detail = '%s%s' % (
                _('Continuation of %s from page %s. ') % (
                    result.get('question_identifier'), result.get('anchor_page_number'),
                ),
                detail,
            )
        elif result.get('mapping_method') == 'section_page':
            detail = _('Continuation matched by Section page mapping. ') + detail
        return '%s - page %s - %s: %s%s' % (
            source,
            page,
            question,
            label,
            (' - %s' % detail) if detail else '',
        )

    @classmethod
    def _format_exam_answer_import_log(cls, results):
        return '\n'.join(
            [cls._exam_answer_import_result_line(result) for result in results]
        ) or _('No answer regions were returned.')

    def _resolve_exam_answer_detection(
        self, importer, image, image_number, detection, identifier_rules,
    ):
        result = {
            'image_number': image_number,
            'status': 'answer_invalid',
            'question_identifier': False,
            'page_number': False,
        }
        if not isinstance(detection, dict):
            result['detail'] = _('Detection is not an object.')
            return result, False

        page_number = detection.get('printed_page_number')
        question_identifier = detection.get('question_identifier')
        is_continuation = detection.get('is_continuation', False)
        is_unanswered = detection.get('is_unanswered', False)
        result.update({
            'page_number': str(page_number or ''),
            'question_identifier': str(question_identifier or ''),
            'is_continuation': is_continuation,
            'is_unanswered': is_unanswered,
        })
        has_identifier = isinstance(question_identifier, str) and bool(question_identifier.strip())
        if (
            not self._normalise_exam_page_number(page_number)
            or not isinstance(is_continuation, bool)
            or not isinstance(is_unanswered, bool)
            or (not has_identifier and not (
                is_continuation and question_identifier in (None, '')
            ))
        ):
            result['detail'] = _(
                'The printed page number, question identifier or boolean flags are invalid. '
                'An unlabelled answer must be explicitly marked as a continuation.'
            )
            return result, False

        if has_identifier:
            sections, mapping_error, page = self._find_exam_question_section(
                importer,
                page_number,
                question_identifier.strip(),
                identifier_rules,
                self._exam_answer_y_fraction(detection, image),
            )
            result['mapping_method'] = 'page_identifier'
            root_number = self._exam_root_number(question_identifier)
            current_page_has_sections = page and any(
                self._exam_section_regions_on_page(section, page)
                for section in importer.section_ids
            )
            if (
                root_number
                and mapping_error in ('page_not_found', 'question_not_found')
                and (mapping_error == 'page_not_found' or is_continuation or not current_page_has_sections)
            ):
                owners, continuation_error, anchor, method = self._find_exam_continuation_section(
                    importer, page_number,
                )
                if (
                    len(owners) == 1
                    and root_number == self._exam_root_number(
                        owners.root_key or owners.source_key.split('/')[0]
                    )
                ):
                    sections, mapping_error, page = owners, continuation_error, anchor
                    result.update({
                        'mapping_method': method,
                        'anchor_page_number': anchor.printed_page_number if anchor else False,
                        'question_identifier': owners.display_label,
                        'is_continuation': True,
                    })
                elif len(owners) > 1 and any(
                    root_number == self._exam_root_number(
                        owner.root_key or owner.source_key.split('/')[0]
                    )
                    for owner in owners
                ):
                    sections, mapping_error, page = owners, 'ambiguous_continuation', anchor
                elif continuation_error == 'ambiguous_page':
                    sections, mapping_error, page = owners, continuation_error, anchor
        else:
            sections, mapping_error, page, method = self._find_exam_continuation_section(
                importer, page_number,
            )
            result['mapping_method'] = method
            result['anchor_page_number'] = page.printed_page_number if page else False
            if len(sections) == 1:
                result['question_identifier'] = sections.display_label
        if mapping_error:
            result['status'] = mapping_error
            result['detail'] = _('No unique imported question matches this page and identifier.')
            return result, False

        section = sections[0]
        result['section_id'] = section.id
        if not has_identifier:
            result['question_identifier'] = section.display_label
        if is_unanswered:
            result['status'] = 'pending_blank'
            return result, section
        try:
            result['bounds'] = self._validate_exam_answer_bounds(detection, image)
        except ValidationError as error:
            result['status'] = 'invalid_bounds'
            result['detail'] = str(error)
            return result, section

        result['status'] = 'pending'
        return result, section

    def _resolve_exam_answer_resource_id_detection(
        self, image, image_number, detection, previous_resource_id,
    ):
        result = {
            'image_number': image_number,
            'status': 'answer_invalid',
            'question_identifier': False,
            'page_number': False,
        }
        if not isinstance(detection, dict):
            result['detail'] = _('Detection is not an object.')
            return result, False

        page_number = detection.get('printed_page_number')
        is_unanswered = detection.get('is_unanswered')
        raw_resource_id = detection.get('resource_id')
        if raw_resource_id is None:
            resource_id = previous_resource_id
        else:
            resource_id = self._parse_exam_resource_id(raw_resource_id)
            if not resource_id:
                result.update({
                    'page_number': str(page_number or ''),
                    'detail': _('The detected resource ID is invalid.'),
                })
                return result, False

        result.update({
            'page_number': str(page_number or ''),
            'resource_id': resource_id or False,
            'question_identifier': '[ID# %s]' % resource_id if resource_id else False,
            'is_unanswered': is_unanswered,
        })
        if not resource_id:
            result.update({
                'status': 'resource_id_not_found',
                'detail': _('No resource ID was visible in the scans before this answer.'),
            })
            return result, False
        if resource_id == self.resource_id.id:
            result.update({
                'status': 'source_resource_skipped',
                'detail': _('The exam paper itself is never a target for imported answer crops.'),
            })
            return result, False
        if not isinstance(is_unanswered, bool):
            result['detail'] = _('The answer detection has an invalid is_unanswered value.')
            return result, False

        resource = self.env['aps.resources'].sudo().browse(resource_id).exists()
        if not resource:
            result.update({
                'status': 'resource_not_found',
                'detail': _('No resource has database ID %s.') % resource_id,
            })
            return result, False
        result['resource_name'] = resource.display_name
        if is_unanswered:
            result['status'] = 'pending_blank'
            return result, resource

        try:
            result['bounds'] = self._validate_exam_answer_bounds(detection, image)
        except ValidationError as error:
            result['status'] = 'invalid_bounds'
            result['detail'] = str(error)
            return result, resource

        result['status'] = 'pending'
        return result, resource

    def _exam_answer_import_owned_content(self, target, section=None, resource=None):
        self.ensure_one()
        owner_id = resource.id if resource else section.id
        import_id = section.import_id.id if section else False
        description_prefix = (
            'aps_exam_submission_answer_import_resource:'
            if resource else 'aps_exam_submission_answer_import:'
        )
        runs = self.env['aps.ai.run'].sudo().search([
            ('submission_id', '=', self.id),
            ('import_id', '=', import_id),
            ('processor_key', '=', _EXAM_ANSWER_IMPORT_PROCESSOR),
        ])
        run_ids = set(runs.ids)
        attachments = self.env['ir.attachment'].sudo().search([
            ('res_model', '=', 'aps.resource.submission'),
            ('res_id', '=', target.id),
            ('description', 'like', description_prefix + '%'),
        ])
        owned_ids = set()
        candidate_ids = {}
        for attachment in attachments:
            match = re.fullmatch(
                re.escape(description_prefix) + r'(\d+):(\d+):\d+',
                attachment.description or '',
            )
            if match:
                previous_run_id, previous_owner_id = int(match.group(1)), int(match.group(2))
                if previous_owner_id == owner_id or previous_run_id in run_ids:
                    candidate_ids[attachment.id] = (previous_run_id, previous_owner_id)
                    if previous_run_id in run_ids and previous_owner_id == owner_id:
                        owned_ids.add(attachment.id)
        existing_run_ids = set(self.env['aps.ai.run'].sudo().browse(
            [run_id for run_id, _owner_id in candidate_ids.values()]
        ).exists().ids)
        uncertain_ids = {
            attachment_id for attachment_id, (run_id, previous_owner_id) in candidate_ids.items()
            if run_id not in existing_run_ids or (run_id in run_ids and previous_owner_id != owner_id)
        }
        return owned_ids, uncertain_ids

    def _exam_answer_without_imported_content(self, answer, owned_ids, uncertain_ids, owner_id):
        root = html.fragment_fromstring(str(answer or ''), create_parent='div')
        removed = False
        uncertain = False
        for image in root.xpath('.//img[@src]'):
            match = re.fullmatch(r'/web/image/(\d+)(?:\?.*)?', image.get('src', ''))
            if not match:
                continue
            attachment_id = int(match.group(1))
            if attachment_id in uncertain_ids:
                uncertain = True
            if attachment_id not in owned_ids:
                continue
            parent = image.getparent()
            image.drop_tree()
            if parent.tag == 'p' and not len(parent) and not (parent.text or '').strip():
                parent.drop_tree()
            removed = True
        for node in root.xpath('.//p[contains(concat(" ", normalize-space(@class), " "), '
                               '" aps-exam-answer-import-blank ")]'):
            if (
                node.get('data-res_id') == str(self.id)
                and node.get('data-id') == str(owner_id)
                and ''.join(node.itertext()).strip() == _('No Answer Submitted')
            ):
                node.drop_tree()
                removed = True
        value = escape(root.text or '') + ''.join(
            html.tostring(child, encoding='unicode', method='html') for child in root
        )
        return value, removed, uncertain

    def _apply_exam_answer_group(
        self, run, items, image_tags, image_fingerprints, safe_to_replace,
        resource=False,
    ):
        section = items[0].get('section')
        resource = resource or items[0].get('resource')
        owner_id = resource.id if resource else section.id
        owner_label = (
            resource.display_name if resource else section.resource_id.display_name
        )
        results = [item['result'] for item in items]
        if resource:
            targets, target_error = self._find_exam_resource_submission(resource)
        else:
            targets, target_error = self._find_exam_question_submission(section)
        if target_error:
            for result in results:
                result['status'] = target_error
                if resource:
                    result['detail'] = _(
                        'Resource: %(resource)s. Student: %(student)s. Required label: %(label)s.'
                    ) % {
                        'resource': owner_label,
                        'student': self.student_id.display_name,
                        'label': self.submission_label or _('(no label)'),
                    }
                else:
                    result['detail'] = _('Resource: %s') % owner_label
            return

        target = targets[0].with_user(self.env.uid)
        batch_marking_eligible = bool(
            run.batch_requested
            and target.ai_action in ('mark_submission', 'mark_submission_use_answer')
            and not target._submission_ocr_is_enabled()
            and not target._uses_sample_comparison()
            and not target._uses_sample_scaling()
        )

        def write_target(values):
            if batch_marking_eligible:
                target.with_context(aps_skip_auto_ai_marking=True).write(values)
            else:
                target.write(values)

        for result in results:
            result['submission_id'] = target.id
        written = [item for item in items if not item['result']['is_unanswered']]
        if not written:
            if not is_html_empty(target.answer):
                for result in results:
                    result.update({
                        'status': 'blank_preserved',
                        'detail': _('The submission already contains an answer.'),
                    })
                return
            if not safe_to_replace:
                for result in results:
                    result.update({
                        'status': 'replacement_blocked',
                        'detail': _('An image or answer could not be reliably processed; no blank answer was recorded.'),
                    })
                return
            placeholder = (
                '<p class="aps-exam-answer-import-blank" data-res_id="%s" data-id="%s">%s</p>'
                % (self.id, owner_id, escape(_('No Answer Submitted')))
            )
            try:
                with self.env.cr.savepoint():
                    write_target({
                        'answer': placeholder,
                        'state': 'submitted',
                        'auto_score': target.auto_score,
                    })
            except Exception as error:
                _logger.exception('Failed to record a blank exam answer for submission %s', target.id)
                for result in results:
                    result.update({'status': 'crop_failed', 'detail': str(error)})
                return
            for result in results:
                result.update({'status': 'blank_applied', 'detail': _('Recorded on %s.') % target.display_name})
            return target if batch_marking_eligible else False

        try:
            from PIL import Image
        except ImportError as error:
            for result in results:
                result.update({'status': 'crop_failed', 'detail': str(error)})
            return

        try:
            with self.env.cr.savepoint():
                owned_ids, uncertain_ids = self._exam_answer_import_owned_content(
                    target,
                    section=section,
                    resource=resource,
                )
                answer_html, removed, uncertain = self._exam_answer_without_imported_content(
                    target.answer, owned_ids, uncertain_ids, owner_id,
                )
                if removed and not safe_to_replace:
                    for result in results:
                        result.update({
                            'status': 'replacement_blocked',
                            'detail': _('An image or answer could not be reliably processed; existing import retained.'),
                        })
                    return

                image_html = []
                for item in written:
                    image_number = item['image_number']
                    answer_number = item['answer_number']
                    result = item['result']
                    image = self._prepare_exam_answer_image(image_tags[image_number - 1])
                    if hashlib.sha256(image['bytes']).hexdigest() != image_fingerprints[image_number]:
                        raise ValidationError(_('The embedded image changed after answer detection.'))
                    bounds = self._validate_exam_answer_bounds({'bbox': result['bounds']}, image)
                    with Image.open(BytesIO(image['bytes'])) as source:
                        crop = source.crop((
                            bounds['x1'], bounds['y1'], bounds['x2'], bounds['y2'],
                        ))
                        try:
                            encoder = (
                                section.import_id
                                if section else self.env['aps.exam.paper.import']
                            )
                            crop_bytes = encoder._encode_webp(crop)
                        finally:
                            crop.close()
                    description_prefix = (
                        'aps_exam_submission_answer_import_resource:'
                        if resource else 'aps_exam_submission_answer_import:'
                    )
                    attachment = self.env['ir.attachment'].create({
                        'name': 'student-answer-%s-%s-%s.webp' % (
                            run.id, image_number, answer_number,
                        ),
                        'type': 'binary',
                        'datas': base64.b64encode(crop_bytes).decode('ascii'),
                        'mimetype': 'image/webp',
                        'res_model': 'aps.resource.submission',
                        'res_id': target.id,
                        'description': '%s%s:%s:%s' % (
                            description_prefix, run.id, owner_id, answer_number,
                        ),
                    })
                    image_html.append(
                        '<p><img src="/web/image/%s" class="img-fluid" '
                        'style="max-width: 100%%; height: auto;" alt="%s"></img></p>'
                        % (
                            attachment.id,
                            escape(
                                (section.display_label if section else False)
                                or result['question_identifier']
                            ),
                        )
                    )
                write_target({
                    'answer': answer_html + ''.join(image_html),
                    'state': 'submitted',
                    'auto_score': target.auto_score,
                })
        except Exception as error:
            _logger.exception(
                'Failed to crop or apply exam answers for resource %s, submission %s',
                owner_id, target.id,
            )
            for result in results:
                result.update({'status': 'crop_failed', 'detail': str(error)})
            return

        for result in results:
            if result['is_unanswered']:
                result.update({
                    'status': 'blank_preserved',
                    'detail': _('Student work was detected on another page.'),
                })
            else:
                detail = _('Added to %s.') % target.display_name
                if uncertain:
                    detail += ' ' + _('A previous crop with unknown ownership was retained.')
                result.update({'status': 'applied', 'detail': detail})
        return target if batch_marking_eligible else False

    def _exam_answer_crop_sort_key(self, pending):
        result = pending['result']
        page = self._normalise_exam_page_number(result['page_number'])
        return (
            0 if page.isdecimal() else 1,
            int(page) if page.isdecimal() else page,
            result.get('bounds', {}).get('y1', 0),
            pending['image_number'],
            pending['answer_number'],
        )

    def _process_exam_submission_answer_import_by_resource_id(self, run, started_perf):
        self.ensure_one()
        run.ensure_one()
        if (
            self.resource_id.type_id.name != 'Exam'
            or self.env['aps.exam.paper.import'].sudo().search_count([
                ('resource_id', '=', self.resource_id.id),
            ])
        ):
            raise UserError(_(
                'Resource ID answer import is only available for Exam resources without an Import Exam Paper record.'
            ))

        model = (
            run.batch_model_id
            if run.batch_requested else run.ai_model_id or self._get_exam_answer_import_model(
                resource=self.resource_id,
            )
        )
        model = run._prepare_batch_replay_model(model)
        if run.state not in ('queued', 'running'):
            return
        prompt_text = self._get_exam_answer_import_prompt_text(resource_id_mode=True)
        self.invalidate_recordset(['answer'])
        if self._get_exam_answer_import_fingerprint() != run.fingerprint:
            run._write_progress({
                'state': 'skipped',
                'status_message': _('Skipped because the embedded answer images changed.'),
                'result_message': _('No images were processed because the source images changed.'),
                'exam_answer_import_result_log': _('Skipped because the embedded answer images changed.'),
                'finished_at': fields.Datetime.now(),
            })
            return

        image_tags = self._get_answer_image_tags()
        results = []
        raw_responses = []
        pending_answers = []
        batch_mark_targets = self.env['aps.resource.submission']
        image_fingerprints = {}
        latest_resource_id = False
        image_count = len(image_tags)
        ai_responses = 0
        prompt_tokens = 0
        completion_tokens = 0
        estimated_cost = 0.0
        failure_messages = []

        for image_number, image_tag in enumerate(image_tags, 1):
            self.invalidate_recordset(['answer'])
            if self._get_exam_answer_import_fingerprint() != run.fingerprint:
                run._write_progress({
                    'state': 'skipped',
                    'status_message': _('Stopped because the embedded answer images changed.'),
                    'result_message': _('Processing stopped after the source images changed.'),
                    'exam_answer_import_result_log': self._format_exam_answer_import_log(results),
                    'finished_at': fields.Datetime.now(),
                    'duration_ms': int((time.perf_counter() - started_perf) * 1000),
                })
                return

            try:
                image = self._prepare_exam_answer_image(
                    image_tag,
                    run=run,
                    image_number=image_number,
                )
                response, raw_content, call_result = (
                    self._detect_exam_answer_regions_by_resource_id(model, prompt_text, image)
                )
            except APSAIBatchQueued:
                continue
            except Exception as error:
                _logger.exception(
                    'Could not analyze embedded exam answer image %s for submission %s',
                    image_number, self.id,
                )
                latest_resource_id = False
                results.append({
                    'image_number': image_number,
                    'status': 'image_failed',
                    'detail': str(error),
                })
                failure_messages.append(str(error))
                run._commit_background_work()
                run._write_progress({
                    'status_message': _('Could not analyze answer image %s of %s.') % (
                        image_number, image_count,
                    ),
                    'exam_answer_import_result_log': self._format_exam_answer_import_log(results),
                })
                continue

            ai_responses += 1
            image_fingerprints[image_number] = hashlib.sha256(image['bytes']).hexdigest()
            raw_responses.append({
                'image_number': image_number,
                'response': raw_content,
            })
            prompt_tokens += call_result.get('prompt_tokens') or 0
            completion_tokens += call_result.get('completion_tokens') or 0
            estimated_cost += call_result.get('estimated_cost') or 0.0

            for answer_number, detection in enumerate(response['answers'], 1):
                if isinstance(detection, dict) and detection.get('resource_id') is not None:
                    latest_resource_id = self._parse_exam_resource_id(
                        detection.get('resource_id')
                    )
                detection_with_context = (
                    dict(detection) if isinstance(detection, dict) else detection
                )
                if (
                    isinstance(detection_with_context, dict)
                    and detection_with_context.get('resource_id') is None
                ):
                    detection_with_context['resource_id'] = latest_resource_id
                result, resource = self._resolve_exam_answer_resource_id_detection(
                    image,
                    image_number,
                    detection_with_context,
                    latest_resource_id,
                )
                results.append(result)
                if result['status'] in ('pending', 'pending_blank'):
                    pending_answers.append({
                        'image_number': image_number,
                        'answer_number': answer_number,
                        'result': result,
                        'resource': resource,
                    })
                elif result.get('detail'):
                    failure_messages.append(result['detail'])

            if response['resource_markers']:
                latest_resource_id = self._parse_exam_resource_id(
                    response['resource_markers'][-1]['resource_id']
                )
            elif response['answers']:
                last_detection = response['answers'][-1]
                if isinstance(last_detection, dict) and last_detection.get('resource_id') is not None:
                    latest_resource_id = self._parse_exam_resource_id(
                        last_detection['resource_id']
                    )

            if not response['answers'] and not response['resource_markers']:
                results.append({
                    'image_number': image_number,
                    'status': 'no_answers',
                    'detail': _('No answer regions or resource ID markers were returned for this image.'),
                })
                failure_messages.append(results[-1]['detail'])
            run._commit_background_work()
            run._write_progress({
                'status_message': _('Analyzed image %s of %s.') % (
                    image_number, image_count,
                ),
                'exam_answer_import_result_log': self._format_exam_answer_import_log(results),
            })

        run._raise_if_batch_pending()
        safe_to_replace = all(
            result['status'] in ('pending', 'pending_blank', 'source_resource_skipped')
            for result in results
        )
        answer_groups = {}
        for pending in sorted(pending_answers, key=self._exam_answer_crop_sort_key):
            answer_groups.setdefault(pending['resource'].id, []).append(pending)
        for items in answer_groups.values():
            self.invalidate_recordset(['answer'])
            if self._get_exam_answer_import_fingerprint() != run.fingerprint:
                run._write_progress({
                    'state': 'skipped',
                    'status_message': _('Stopped because the embedded answer images changed.'),
                    'result_message': _('Processing stopped after the source images changed.'),
                    'exam_answer_import_result_log': self._format_exam_answer_import_log(results),
                    'finished_at': fields.Datetime.now(),
                    'duration_ms': int((time.perf_counter() - started_perf) * 1000),
                })
                return
            target = self._apply_exam_answer_group(
                run,
                items,
                image_tags,
                image_fingerprints,
                safe_to_replace,
                resource=items[0]['resource'],
            )
            if target:
                batch_mark_targets |= target
            for item in items:
                result = item['result']
                if (
                    result['status'] not in ('applied', 'blank_applied', 'blank_preserved')
                    and result.get('detail')
                ):
                    failure_messages.append(result['detail'])
            run._commit_background_work()
            run._write_progress({
                'status_message': _('Processed answers for %s.') % items[0]['resource'].display_name,
                'exam_answer_import_result_log': self._format_exam_answer_import_log(results),
            })

        batch_marking_results = self._queue_imported_submissions_for_batch_marking(
            batch_mark_targets,
            run.batch_model_id,
        ) if run.batch_requested else []
        result_log = self._format_exam_answer_import_log(results)
        if batch_marking_results:
            result_log += '\n\n' + self._format_batch_marking_results(batch_marking_results)
        preview_values = {
            'vision_responses': raw_responses,
            'answer_import_results': results,
        }
        if run.batch_requested:
            preview_values['batch_marking_results'] = batch_marking_results
        response_preview = json.dumps(preview_values, ensure_ascii=False, indent=2)
        issue_count = sum(
            result['status'] not in (
                'applied', 'blank_applied', 'blank_preserved', 'source_resource_skipped',
            )
            for result in results
        ) + sum(result['status'] != 'queued' for result in batch_marking_results)
        summary = _(
            'Imported %(imported)s answer crop(s); recorded %(blank)s unanswered result(s); '
            '%(issues)s result(s) need review.'
        ) % {
            'imported': sum(result['status'] == 'applied' for result in results),
            'blank': sum(result['status'] == 'blank_applied' for result in results),
            'issues': issue_count,
        }
        if run.batch_requested:
            summary += ' ' + _(
                'Batch marking queued for %(queued)s of %(total)s updated submission(s).'
            ) % {
                'queued': sum(
                    result['status'] == 'queued' for result in batch_marking_results
                ),
                'total': len(batch_marking_results),
            }
        if ai_responses:
            state = 'completed'
            status_message = _('Completed with issues.') if issue_count else _('Completed.')
            error_message = False
        else:
            state = 'failed'
            status_message = _('No image was analyzed successfully.')
            error_message = '\n'.join(failure_messages) or _(
                'No image was analyzed successfully.'
            )
        if run.batch_requested:
            run._set_batch_log_disposition(
                'applied' if ai_responses else 'error',
                _('The answer-import response was processed.')
                if ai_responses else _('No batch response could be applied.'),
            )
        run._write_progress({
            'state': state,
            'status_message': status_message,
            'result_message': summary,
            'error_message': error_message,
            'exam_answer_import_result_log': result_log,
            'response_preview': response_preview,
            'ai_model_id': model.id,
            'prompt_tokens': prompt_tokens,
            'completion_tokens': completion_tokens,
            'estimated_cost': estimated_cost,
            'finished_at': fields.Datetime.now(),
            'duration_ms': int((time.perf_counter() - started_perf) * 1000),
        })
        if run.request_origin == 'automatic':
            self.sudo().write({
                'ai_auto_mark_state': 'completed' if state == 'completed' else 'failed',
                'ai_auto_mark_last_error': error_message or False,
                'ai_auto_mark_run_id': run.id,
                'ai_processing_run_id': run.id,
            })

    def _process_exam_submission_answer_import(self, run, started_perf):
        self.ensure_one()
        run.ensure_one()
        importer = run.import_id
        if not importer:
            return self._process_exam_submission_answer_import_by_resource_id(
                run, started_perf,
            )
        if not importer or importer.state != 'completed':
            raise UserError(_('The completed exam import for this submission is no longer available.'))

        model = (
            run.batch_model_id
            if run.batch_requested else run.ai_model_id or self._get_exam_answer_import_model(importer)
        )
        model = run._prepare_batch_replay_model(model)
        if run.state not in ('queued', 'running'):
            return
        prompt_text = self._get_exam_answer_import_prompt_text()
        self.invalidate_recordset(['answer'])
        if self._get_exam_answer_import_fingerprint() != run.fingerprint:
            run._write_progress({
                'state': 'skipped',
                'status_message': _('Skipped because the embedded answer images changed.'),
                'result_message': _('No images were processed because the source images changed.'),
                'exam_answer_import_result_log': _('Skipped because the embedded answer images changed.'),
                'finished_at': fields.Datetime.now(),
            })
            return

        image_tags = self._get_answer_image_tags()
        results = []
        raw_responses = []
        pages_detected = set()
        sections_detected_by_page = {}
        continuation_pages = set()
        pending_answers = []
        batch_mark_targets = self.env['aps.resource.submission']
        image_fingerprints = {}
        identifier_rules = self.env['aps.exam.paper.question.identifier'].search(
            [('active', '=', True)],
            order='sequence, id',
        )
        image_count = len(image_tags)
        ai_responses = 0
        prompt_tokens = 0
        completion_tokens = 0
        estimated_cost = 0.0
        failure_messages = []

        for image_number, image_tag in enumerate(image_tags, 1):
            self.invalidate_recordset(['answer'])
            if self._get_exam_answer_import_fingerprint() != run.fingerprint:
                run._write_progress({
                    'state': 'skipped',
                    'status_message': _('Stopped because the embedded answer images changed.'),
                    'result_message': _('Processing stopped after the source images changed.'),
                    'exam_answer_import_result_log': self._format_exam_answer_import_log(results),
                    'finished_at': fields.Datetime.now(),
                    'duration_ms': int((time.perf_counter() - started_perf) * 1000),
                })
                return

            try:
                image = self._prepare_exam_answer_image(
                    image_tag,
                    run=run,
                    image_number=image_number,
                )
            except Exception as error:
                _logger.exception(
                    'Could not prepare embedded exam answer image %s for submission %s',
                    image_number, self.id,
                )
                results.append({
                    'image_number': image_number,
                    'status': 'image_failed',
                    'detail': str(error),
                })
                failure_messages.append(str(error))
                run._commit_background_work()
                run._write_progress({
                    'status_message': _('Could not read answer image %s of %s.') % (
                        image_number, image_count,
                    ),
                    'exam_answer_import_result_log': self._format_exam_answer_import_log(results),
                })
                continue

            try:
                response, raw_content, call_result = self._detect_exam_answer_regions(
                    model, prompt_text, image,
                )
            except APSAIBatchQueued:
                continue
            except Exception as error:
                _logger.exception(
                    'Vision answer detection failed for image %s of submission %s',
                    image_number, self.id,
                )
                results.append({
                    'image_number': image_number,
                    'status': 'image_failed',
                    'detail': str(error),
                })
                failure_messages.append(str(error))
                run._commit_background_work()
                run._write_progress({
                    'status_message': _('Could not analyze answer image %s of %s.') % (
                        image_number, image_count,
                    ),
                    'exam_answer_import_result_log': self._format_exam_answer_import_log(results),
                })
                continue

            ai_responses += 1
            image_fingerprints[image_number] = hashlib.sha256(image['bytes']).hexdigest()
            raw_responses.append({
                'image_number': image_number,
                'response': raw_content,
            })
            prompt_tokens += call_result.get('prompt_tokens') or 0
            completion_tokens += call_result.get('completion_tokens') or 0
            estimated_cost += call_result.get('estimated_cost') or 0.0

            for detected_page in response.get('pages_detected') or []:
                normalized = self._normalise_exam_page_number(detected_page)
                if normalized:
                    pages_detected.add(normalized)
            for detection in response['answers']:
                if isinstance(detection, dict):
                    normalized = self._normalise_exam_page_number(
                        detection.get('printed_page_number'),
                    )
                    if normalized:
                        pages_detected.add(normalized)

            for answer_number, detection in enumerate(response['answers'], 1):
                result, section = self._resolve_exam_answer_detection(
                    importer,
                    image,
                    image_number,
                    detection,
                    identifier_rules,
                )
                results.append(result)
                if section:
                    page_key = self._normalise_exam_page_number(result.get('page_number'))
                    sections_detected_by_page.setdefault(page_key, set()).add(section.id)
                    if result.get('is_continuation'):
                        continuation_pages.add(page_key)
                if result['status'] in ('pending', 'pending_blank'):
                    pending_answers.append({
                        'image_number': image_number,
                        'answer_number': answer_number,
                        'result': result,
                        'section': section,
                    })
                elif result.get('detail'):
                    failure_messages.append(result['detail'])

                run._commit_background_work()
                run._write_progress({
                    'status_message': _('Matched answer %s from image %s of %s.') % (
                        answer_number, image_number, image_count,
                    ),
                    'exam_answer_import_result_log': self._format_exam_answer_import_log(results),
                })

            if not response['answers']:
                results.append({
                    'image_number': image_number,
                    'status': 'no_answers',
                    'detail': _('No answer regions were returned for this image.'),
                })
                run._commit_background_work()
                run._write_progress({
                    'exam_answer_import_result_log': self._format_exam_answer_import_log(results),
                })

        run._raise_if_batch_pending()
        safe_to_replace = all(
            result['status'] in ('pending', 'pending_blank') for result in results
        )
        answer_groups = {}
        for pending in sorted(pending_answers, key=self._exam_answer_crop_sort_key):
            answer_groups.setdefault(pending['section'].id, []).append(pending)
        for items in answer_groups.values():
            self.invalidate_recordset(['answer'])
            if self._get_exam_answer_import_fingerprint() != run.fingerprint:
                run._write_progress({
                    'state': 'skipped',
                    'status_message': _('Stopped because the embedded answer images changed.'),
                    'result_message': _('Processing stopped after the source images changed.'),
                    'exam_answer_import_result_log': self._format_exam_answer_import_log(results),
                    'finished_at': fields.Datetime.now(),
                    'duration_ms': int((time.perf_counter() - started_perf) * 1000),
                })
                return
            target = self._apply_exam_answer_group(
                run, items, image_tags, image_fingerprints, safe_to_replace,
            )
            if target:
                batch_mark_targets |= target
            for item in items:
                result = item['result']
                if (
                    result['status'] not in ('applied', 'blank_applied', 'blank_preserved')
                    and result.get('detail')
                ):
                    failure_messages.append(result['detail'])
            run._commit_background_work()
            run._write_progress({
                'status_message': _('Processed answers for %s.') % items[0]['section'].display_label,
                'exam_answer_import_result_log': self._format_exam_answer_import_log(results),
            })

        for normalized_page in sorted(pages_detected):
            page_matches = importer.page_ids.filtered(
                lambda page: page.document_type == 'question'
                and self._normalise_exam_page_number(page.printed_page_number) == normalized_page
            )
            page_label = page_matches[:1].printed_page_number if page_matches else normalized_page
            if not page_matches:
                if normalized_page in continuation_pages:
                    continue
                results.append({
                    'image_number': 0,
                    'page_number': page_label,
                    'status': 'page_not_found',
                    'detail': _('No question-paper page in the import has this printed page number.'),
                })
                continue
            if len(page_matches) != 1:
                results.append({
                    'image_number': 0,
                    'page_number': page_label,
                    'status': 'ambiguous_page',
                    'detail': _('More than one question-paper page has this printed page number.'),
                })
                continue

            physical_page = page_matches.page_number
            page_sections = importer.section_ids.filtered(
                lambda section: section.resource_id and any(
                    isinstance(region, dict)
                    and str(region.get('page_number') or '') == str(physical_page)
                    for region in (section.question_regions or [])
                )
            )
            if not page_sections and normalized_page not in continuation_pages:
                results.append({
                    'image_number': 0,
                    'page_number': page_label,
                    'status': 'no_sections',
                    'detail': _('No linked question resources are mapped to this page.'),
                })
            for section in page_sections:
                if not any(
                    section.id in section_ids for section_ids in sections_detected_by_page.values()
                ):
                    results.append({
                        'image_number': 0,
                        'page_number': page_label,
                        'question_identifier': section.display_label,
                        'status': 'not_detected',
                        'detail': _('The scanned page was detected, but no answer region was returned for this question.'),
                    })

        batch_marking_results = self._queue_imported_submissions_for_batch_marking(
            batch_mark_targets,
            run.batch_model_id,
        ) if run.batch_requested else []
        result_log = self._format_exam_answer_import_log(results)
        if batch_marking_results:
            result_log += '\n\n' + self._format_batch_marking_results(batch_marking_results)
        preview_values = {
            'vision_responses': raw_responses,
            'answer_import_results': results,
        }
        if run.batch_requested:
            preview_values['batch_marking_results'] = batch_marking_results
        response_preview = json.dumps(preview_values, ensure_ascii=False, indent=2)
        issue_count = sum(
            result['status'] not in ('applied', 'blank_applied', 'blank_preserved')
            for result in results
        ) + sum(result['status'] != 'queued' for result in batch_marking_results)
        summary = _(
            'Imported %(imported)s answer crop(s); recorded %(blank)s unanswered result(s); '
            '%(issues)s result(s) need review.'
        ) % {
            'imported': sum(result['status'] == 'applied' for result in results),
            'blank': sum(result['status'] == 'blank_applied' for result in results),
            'issues': issue_count,
        }
        if run.batch_requested:
            summary += ' ' + _(
                'Batch marking queued for %(queued)s of %(total)s updated submission(s).'
            ) % {
                'queued': sum(
                    result['status'] == 'queued' for result in batch_marking_results
                ),
                'total': len(batch_marking_results),
            }
        if ai_responses:
            state = 'completed'
            status_message = _('Completed with issues.') if issue_count else _('Completed.')
            error_message = False
        else:
            state = 'failed'
            status_message = _('No image was analyzed successfully.')
            error_message = '\n'.join(failure_messages) or _(
                'No image was analyzed successfully.'
            )
        if run.batch_requested:
            run._set_batch_log_disposition(
                'applied' if ai_responses else 'error',
                _('The answer-import response was processed.')
                if ai_responses else _('No batch response could be applied.'),
            )
        run._write_progress({
            'state': state,
            'status_message': status_message,
            'result_message': summary,
            'error_message': error_message,
            'exam_answer_import_result_log': result_log,
            'response_preview': response_preview,
            'ai_model_id': model.id,
            'prompt_tokens': prompt_tokens,
            'completion_tokens': completion_tokens,
            'estimated_cost': estimated_cost,
            'finished_at': fields.Datetime.now(),
            'duration_ms': int((time.perf_counter() - started_perf) * 1000),
        })

    def _get_exam_answer_import_fingerprint(self):
        self.ensure_one()
        return hashlib.sha256('\n'.join(self._get_answer_image_tags()).encode('utf-8')).hexdigest()


class APSAIExamSubmissionAnswerImportRun(models.Model):
    _inherit = 'aps.ai.run'

    processor_key = fields.Selection(selection_add=[
        (_EXAM_ANSWER_IMPORT_PROCESSOR, 'Exam Submission Answer Import'),
    ], ondelete={
        _EXAM_ANSWER_IMPORT_PROCESSOR: 'set default',
    })
    exam_answer_import_result_log = fields.Text(
        string='Student Answer Import Results',
        readonly=True,
    )

    def _get_processor_display_name(self):
        if self.processor_key == _EXAM_ANSWER_IMPORT_PROCESSOR:
            return self.submission_id.display_name or _('Exam Submission')
        return super()._get_processor_display_name()

    def _serialize_status(self):
        status = super()._serialize_status()
        if self.processor_key == _EXAM_ANSWER_IMPORT_PROCESSOR:
            status['result_details'] = self.exam_answer_import_result_log or ''
        return status

    def _is_batch_request_current(self):
        self.ensure_one()
        if self.processor_key != _EXAM_ANSWER_IMPORT_PROCESSOR:
            return super()._is_batch_request_current()
        submission = self.submission_id
        if not self.batch_requested or not self.batch_model_id or not submission.exists():
            return False
        submission.invalidate_recordset(['answer'])
        return bool(
            self.batch_input_fingerprint
            and submission._get_exam_answer_import_batch_fingerprint(
                self.batch_model_id,
                self.import_id,
            ) == self.batch_input_fingerprint
        )

    def _is_batch_call_log_current(self, call_log):
        self.ensure_one()
        if self.processor_key != _EXAM_ANSWER_IMPORT_PROCESSOR:
            parent_method = getattr(super(), '_is_batch_call_log_current', False)
            if parent_method:
                return parent_method(call_log)
            return bool(
                self.state == 'awaiting_batch'
                and self.batch_waiting_log_id == call_log
                and call_log.batch_disposition == 'pending'
            )
        return bool(
            self.state == 'awaiting_batch'
            and call_log.batch_run_model == self._name
            and call_log.batch_run_id == self.id
            and call_log.batch_disposition == 'pending'
            and call_log.state in ('batch_queued', 'batch_submitted', 'success')
        )

    def _on_ai_batch_result_received(self, call_log):
        self.ensure_one()
        if self.processor_key != _EXAM_ANSWER_IMPORT_PROCESSOR:
            return super()._on_ai_batch_result_received(call_log)
        if not self._is_batch_call_log_current(call_log):
            if call_log.batch_disposition == 'pending':
                call_log.write({
                    'batch_disposition': 'ignored_superseded',
                    'batch_disposition_reason': _('A newer or terminal answer-import run superseded this result.'),
                })
            return False
        if not self._is_batch_request_current():
            self._finish_batch_ignored(
                'ignored_stale',
                _('The answer-import source images changed before the batch result arrived.'),
            )
            self._cleanup_exam_answer_batch_images()
            return False
        outstanding = self.env['aps.ai.call.log'].sudo().search_count([
            ('batch_run_model', '=', self._name),
            ('batch_run_id', '=', self.id),
            ('batch_disposition', '=', 'pending'),
            ('state', 'in', ('batch_queued', 'batch_submitted')),
        ])
        if outstanding:
            return True
        self.write({
            'state': 'queued',
            'batch_waiting_log_id': False,
            'status_message': _('Batch responses received; continuing answer import...'),
        })
        self._queue_background_processing()
        return True

    def _on_ai_batch_request_failed(self, call_log, error):
        self.ensure_one()
        if self.processor_key != _EXAM_ANSWER_IMPORT_PROCESSOR:
            return super()._on_ai_batch_request_failed(call_log, error)
        if (
            self.state != 'awaiting_batch'
            or call_log.batch_run_model != self._name
            or call_log.batch_run_id != self.id
        ):
            return False
        self._set_batch_log_disposition(
            'error',
            _('The answer-import run could not continue after a batch request failed: %s') % error,
        )
        self.write({
            'state': 'failed',
            'batch_waiting_log_id': False,
            'status_message': _('Batch answer import failed.'),
            'error_message': error,
            'exam_answer_import_result_log': error,
            'finished_at': fields.Datetime.now(),
        })
        self._cleanup_exam_answer_batch_images()
        return True

    def _on_ai_batch_request_stale(self, call_log):
        self.ensure_one()
        if self.processor_key != _EXAM_ANSWER_IMPORT_PROCESSOR:
            return super()._on_ai_batch_request_stale(call_log)
        if (
            self.state == 'awaiting_batch'
            and call_log.batch_run_model == self._name
            and call_log.batch_run_id == self.id
        ):
            self._finish_batch_ignored(
                'ignored_stale',
                _('The answer-import source images changed before batch submission.'),
            )
            self._cleanup_exam_answer_batch_images()

    def _prepare_batch_replay_model(self, model):
        self.ensure_one()
        if self.processor_key != _EXAM_ANSWER_IMPORT_PROCESSOR or not self.batch_requested:
            parent_method = getattr(super(), '_prepare_batch_replay_model', False)
            return parent_method(model) if parent_method else model
        if not self._is_batch_request_current():
            self._finish_batch_ignored(
                'ignored_stale',
                _('The answer-import source images changed before batch processing could continue.'),
            )
            self._cleanup_exam_answer_batch_images()
            return model
        logs = self.env['aps.ai.call.log'].sudo().search([
            ('batch_run_model', '=', self._name),
            ('batch_run_id', '=', self.id),
            ('state', '=', 'success'),
            ('batch_disposition', '=', 'pending'),
        ], order='id')
        return model.with_context(
            aps_ai_batch_run_id=self.id,
            aps_ai_batch_run_model=self._name,
            aps_ai_batch_replay_log_ids=logs.ids,
            aps_ai_batch_replayed_log_ids=[],
        )

    def _raise_if_batch_pending(self):
        self.ensure_one()
        if self.processor_key != _EXAM_ANSWER_IMPORT_PROCESSOR or not self.batch_requested:
            parent_method = getattr(super(), '_raise_if_batch_pending', False)
            return parent_method() if parent_method else None
        pending = self.env['aps.ai.call.log'].sudo().search([
            ('batch_run_model', '=', self._name),
            ('batch_run_id', '=', self.id),
            ('batch_disposition', '=', 'pending'),
            ('state', 'in', ('batch_queued', 'batch_submitted')),
        ], order='id', limit=1)
        if pending:
            raise APSAIBatchQueued(pending.id)

    def _cleanup_exam_answer_batch_images(self):
        for run in self.filtered(lambda record: record.processor_key == _EXAM_ANSWER_IMPORT_PROCESSOR):
            self.env['ir.attachment'].sudo().search([
                ('res_model', '=', 'aps.ai.run'),
                ('res_id', '=', run.id),
                ('description', 'like', 'aps_exam_submission_answer_import_batch_image:%'),
            ]).unlink()

    def _process_background(self):
        result = super()._process_background()
        self.filtered(
            lambda run: (
                run.processor_key == _EXAM_ANSWER_IMPORT_PROCESSOR
                and run.state in ('completed', 'failed', 'skipped')
            )
        )._cleanup_exam_answer_batch_images()
        return result

    def _on_ai_queue_run_start(self):
        if self.processor_key != _EXAM_ANSWER_IMPORT_PROCESSOR:
            return super()._on_ai_queue_run_start()
        self.ensure_one()
        submission = self.submission_id
        if not submission.exists():
            self.write({
                'state': 'failed',
                'status_message': _('The source submission no longer exists.'),
                'error_message': _('The source submission for this run no longer exists.'),
                'exam_answer_import_result_log': _('The source submission for this run no longer exists.'),
                'finished_at': fields.Datetime.now(),
            })
            self._cleanup_exam_answer_batch_images()
            return
        submission.invalidate_recordset(['answer'])
        if (
            self.batch_requested and not self._is_batch_request_current()
        ) or submission._get_exam_answer_import_fingerprint() != self.fingerprint:
            self.write({
                'state': 'skipped',
                'status_message': _('Skipped because the embedded answer images changed.'),
                'result_message': _('No images were processed because the source images changed.'),
                'exam_answer_import_result_log': _('Skipped because the embedded answer images changed.'),
                'finished_at': fields.Datetime.now(),
            })
            self._cleanup_exam_answer_batch_images()

    def _process_specialised_background(self, started_perf):
        if self.processor_key != _EXAM_ANSWER_IMPORT_PROCESSOR:
            return super()._process_specialised_background(started_perf)
        self.ensure_one()
        if self.state not in ('queued', 'running'):
            return
        submission = self.submission_id.with_user(self.requested_by_id)
        submission._process_exam_submission_answer_import(self, started_perf)
