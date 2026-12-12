"""AI vision analysis of rendered exam paper pages."""
import base64
import copy
import json
import logging
import math
import mimetypes

from odoo import _, api, models
from odoo.addons.aps_ai.models.batch_image_utils import BATCH_IMAGE_ATTACHMENT_PREFIX
from odoo.exceptions import UserError, ValidationError

_logger = logging.getLogger(__name__)


class APSExamPaperImportAnalyse(models.Model):
    _inherit = 'aps.exam.paper.import'

    _EXAM_PAGE_ANALYSIS_REQUEST_TYPE = 'exam_paper_page_analysis'
    _EXAM_VISION_PROMPT_NAMES = {
        'question': 'Exam Import Question Analyse',
        'mark_scheme': 'Exam Import Answer Analyse',
    }
    _EXAM_QUESTION_Y1_REFINEMENT_PROMPT_NAME = 'Exam Import Question Y1 Refinement'
    _BOTTOM_EXCLUSION_Y_OFFSET = 10
    _BOTTOM_EXCLUSION_EDGE_TOLERANCE = 5

    @staticmethod
    def _normalise_page_metadata(value):
        if isinstance(value, str):
            return value.strip() or False
        if isinstance(value, int) and not isinstance(value, bool):
            return str(value)
        return False

    def action_analyse_pages_with_ai(self):
        """Queue analysis of all rendered pages and show the shared progress dialog."""
        self.ensure_one()
        return self._execute_workflow_action(
            _('Page Analysis'),
            self._queue_page_analysis,
        )

    def _queue_page_analysis(self):
        run = self._create_page_analysis_run()
        if not run:
            # Nothing to analyse: the state was already updated, so re-open
            # the form to refresh the status bar and buttons.
            return self._open_form()
        return self._build_analysis_run_notification(run)

    def _create_page_analysis_run(self, page=None, model=None):
        if self.batch_processing:
            model = self._get_batch_ai_model()
        else:
            model = model or self.ai_model_id
        if not model or not model.enabled or not model.provider_id.enabled or not model.supports_vision:
            raise UserError(_('Select an enabled vision-capable AI model first.'))
        if page:
            pages = page
        else:
            pages = self.page_ids.filtered(lambda item: item.attachment_id)
            if self.analysis_scope == 'pending':
                pages = pages.filtered(lambda item: item.ai_state != 'complete')
        if not pages:
            if self.analysis_scope == 'pending' and not page:
                # Nothing left to analyse: mark the import as analysed.
                self.write({'state': 'analysing', 'progress': 60})
                return None
            raise UserError(_('No rendered question-paper pages are available.'))
        pages.write({'ai_state': 'pending', 'error_message': False})
        run = self.env['aps.ai.run'].sudo().create({
            'import_id': self.id,
            'page_ids': [(6, 0, pages.ids)],
            'processor_key': 'exam_page_analysis', 'ai_model_id': model.id,
            'requested_by_id': self.env.user.id,
            'state': 'queued',
            'status_message': _('Queued page analysis...'),
            'batch_requested': self.batch_processing,
            'batch_model_id': model.id if self.batch_processing else False,
        })
        if self.batch_processing:
            run.batch_input_fingerprint = run._get_batch_input_fingerprint()
        run._queue_background_processing()
        return run

    def _build_analysis_run_notification(self, run):
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {
                'title': _('Page Analysis Started'),
                'message': _('Page analysis is running in the background.'),
                'run_id': run.id, 'run_model': 'aps.ai.run',
                'title': _('Exam Paper Page Analysis'),
            },
        }

    @staticmethod
    def _image_data_uri(attachment):
        image_data = attachment.raw
        if not image_data:
            return False
        mime_type = attachment.mimetype or mimetypes.guess_type(attachment.name or '')[0] or 'image/png'
        return 'data:%s;base64,%s' % (mime_type, base64.b64encode(image_data).decode('ascii'))

    def _page_analysis_user_message(self, model, page_record):
        page_image = page_record.attachment_id
        if model.env.context.get('aps_ai_batch_run_id'):
            image_uri = '%s%s' % (BATCH_IMAGE_ATTACHMENT_PREFIX, page_image.id)
        else:
            image_uri = self._image_data_uri(page_image)
        if not image_uri:
            raise UserError(_('Rendered page %s is empty.') % page_image.name)
        content = [
            {'type': 'image_url', 'image_url': {'url': image_uri}},
            {'type': 'text', 'text': (
                'Analyse only page %s of the %s. Return only labels visibly printed on this page. '
                'The current image is exactly %sx%s pixels. Return all region coordinates as pixel '
                'coordinates relative to this exact image size. Include image_width=%s, image_height=%s, '
                'and coordinate_system="pixels" in the JSON response.'
                % (page_record.page_number, page_record.document_type, page_record.width, page_record.height,
                   page_record.width, page_record.height)
            )},
        ]
        if model.provider_id._is_openrouter():
            content[-1]['cache_control'] = {'type': 'ephemeral'}
        return {'role': 'user', 'content': content}

    def _analyse_page_image(self, model, page_record):
        payload = {
            'model': model.model_key,
            'messages': [
                {'role': 'system', 'content': self._vision_system_prompt(page_record.document_type)},
                self._page_analysis_user_message(model, page_record),
            ],
            'temperature': 0,
            'max_completion_tokens': model.max_completion_tokens,
            'response_format': {'type': 'json_object'},
        }
        result = model._execute_logged_router_call(
            payload,
            request_type=self._EXAM_PAGE_ANALYSIS_REQUEST_TYPE,
            related_record=page_record,
        )
        log_record = result.get('log_record')
        if log_record:
            page_record.write({'ai_call_log_id': log_record.id})
        response_json = model._parse_router_response_json(
            model._extract_message_content(result['response_json'])
        )
        if isinstance(response_json, list):
            if len(response_json) == 1 and isinstance(response_json[0], dict) and 'detections' in response_json[0]:
                response_json = response_json[0]
            elif all(isinstance(item, dict) for item in response_json):
                response_json = {'detections': response_json}
        if not isinstance(response_json, dict) or not isinstance(response_json.get('detections'), list):
            raise ValidationError(_(
                'Vision analysis for %s did not return the required detections JSON.'
            ) % page_record.attachment_id.name)
        return response_json, result.get('log_record')

    def _vision_question_y1_refinement_prompt(self):
        prompt = self.env['ai_prompts'].sudo().search([
            ('prompt_name', '=', self._EXAM_QUESTION_Y1_REFINEMENT_PROMPT_NAME),
        ], limit=1)
        if not prompt or not prompt.enabled or not (prompt.prompt or '').strip():
            raise UserError(_(
                'The exam-import prompt "%s" must exist, be enabled, and contain prompt text. '
                'Check the Prompt Templates menu.'
            ) % self._EXAM_QUESTION_Y1_REFINEMENT_PROMPT_NAME)
        return prompt.prompt

    def _refine_question_region_y1(self, model, page_record, response):
        if page_record.document_type != 'question':
            return response, False

        detections = response.get('detections') or []
        region_context = []
        for detection_index, detection in enumerate(detections):
            if not isinstance(detection, dict):
                raise ValidationError(_('Question-page detections must be JSON objects.'))
            for region_index, region in enumerate(detection.get('regions') or []):
                if not isinstance(region, dict):
                    raise ValidationError(_('Question regions must be JSON objects.'))
                region_context.append({
                    'detection_index': detection_index,
                    'region_index': region_index,
                    'raw_label': detection.get('raw_label') or detection.get('display_label') or '',
                    'question_summary': detection.get('question_summary') or '',
                    'bounds': {
                        key: region.get(key)
                        for key in ('x1', 'y1', 'x2', 'y2')
                    },
                })
        if not region_context:
            return response, False

        refinement_instruction = self._vision_question_y1_refinement_prompt()
        refinement_context = json.dumps(region_context, ensure_ascii=False, separators=(',', ':'))
        payload = {
            'model': model.model_key,
            'messages': [
                {'role': 'system', 'content': self._vision_system_prompt('question')},
                self._page_analysis_user_message(model, page_record),
                {'role': 'system', 'content': (
                    '%s\n\nRefine these existing regions only:\n%s'
                    % (refinement_instruction, refinement_context)
                )},
            ],
            'temperature': 0,
            'max_completion_tokens': model.max_completion_tokens,
            'response_format': {'type': 'json_object'},
        }
        result = model._execute_logged_router_call(
            payload,
            request_type=self._EXAM_PAGE_ANALYSIS_REQUEST_TYPE,
            related_record=page_record,
        )
        response_json = model._parse_router_response_json(
            model._extract_message_content(result['response_json'])
        )
        if not isinstance(response_json, dict) or not isinstance(response_json.get('refinements'), list):
            raise ValidationError(_('Question-region refinement did not return the required refinements JSON.'))
        return (
            self._apply_question_region_y1_refinements(response, response_json['refinements'], page_record),
            result.get('log_record'),
        )

    @staticmethod
    def _apply_question_region_y1_refinements(response, refinements, page_record):
        refined_response = copy.deepcopy(response)
        expected_regions = {}
        for detection_index, detection in enumerate(refined_response.get('detections') or []):
            if not isinstance(detection, dict):
                raise ValidationError(_('Question-page detections must be JSON objects.'))
            for region_index, region in enumerate(detection.get('regions') or []):
                if not isinstance(region, dict):
                    raise ValidationError(_('Question regions must be JSON objects.'))
                expected_regions[(detection_index, region_index)] = region

        supplied_coordinates = {}
        for item in refinements:
            if not isinstance(item, dict):
                raise ValidationError(_('Each question-region refinement must be a JSON object.'))
            detection_index = item.get('detection_index')
            region_index = item.get('region_index')
            if (
                isinstance(detection_index, bool) or not isinstance(detection_index, int)
                or isinstance(region_index, bool) or not isinstance(region_index, int)
            ):
                raise ValidationError(_('Question-region refinement indexes must be integers.'))
            key = (detection_index, region_index)
            if key not in expected_regions or key in supplied_coordinates:
                raise ValidationError(_('Question-region refinements contain an unknown or duplicate region.'))
            if isinstance(item.get('y1'), bool):
                raise ValidationError(_('Question-region refinement y1 coordinates must be numbers.'))
            region = expected_regions[key]
            if any(
                isinstance(region.get(coordinate), bool)
                for coordinate in ('y1', 'y2', 'original_y1', 'original_y2')
            ):
                raise ValidationError(_('Question-region coordinates must be numbers.'))
            try:
                y1 = float(item['y1'])
                original_y1 = float(region.get('original_y1', region['y1']))
                original_y2 = float(region.get('original_y2', region['y2']))
            except (KeyError, TypeError, ValueError, OverflowError):
                raise ValidationError(_('Question-region refinements must contain numeric y1 coordinates.'))
            if not all(math.isfinite(value) for value in (y1, original_y1, original_y2)):
                raise ValidationError(_('A refined question-region y1 coordinate is outside the valid page bounds.'))
            rounded_y1 = round(y1)
            adjusted_y2 = original_y2 - (original_y1 - rounded_y1)
            if (
                y1 < 0
                or rounded_y1 < 0
                or rounded_y1 > original_y1
                or y1 > original_y1
                or rounded_y1 >= adjusted_y2
                or original_y2 > page_record.height
                or adjusted_y2 > page_record.height
            ):
                raise ValidationError(_('A refined question-region y1 coordinate is outside the valid page bounds.'))
            supplied_coordinates[key] = (rounded_y1, adjusted_y2)

        if set(supplied_coordinates) != set(expected_regions):
            raise ValidationError(_('Question-region refinement must return one y1 coordinate for every region.'))

        for key, region in expected_regions.items():
            region['original_y1'] = region.get('original_y1', region['y1'])
            region['original_y2'] = region.get('original_y2', region['y2'])
            region['y1'], region['y2'] = supplied_coordinates[key]
        return refined_response

    def _merge_page_exclusion_regions(self, page, response):
        """Replace AI zones from this analysis while retaining manual zones."""
        manual_regions = [
            dict(region)
            for region in (page.exclusion_regions or [])
            if isinstance(region, dict) and region.get('source') == 'manual'
        ]
        used_ids = {str(region.get('id')) for region in manual_regions if region.get('id')}
        ai_regions = []
        for index, region in enumerate(response.get('exclusion_zones') or []):
            if not isinstance(region, dict):
                continue
            try:
                bounds = self._scale_region_to_page(region, page, response)
            except (TypeError, ValueError):
                continue
            if not (
                0 <= bounds['x1'] < bounds['x2'] <= page.width
                and 0 <= bounds['y1'] < bounds['y2'] <= page.height
            ):
                continue
            if (
                bounds['x1'] <= self._BOTTOM_EXCLUSION_EDGE_TOLERANCE
                and bounds['x2'] >= page.width - self._BOTTOM_EXCLUSION_EDGE_TOLERANCE
                and bounds['y2'] >= page.height - self._BOTTOM_EXCLUSION_EDGE_TOLERANCE
                and bounds['y1'] + self._BOTTOM_EXCLUSION_Y_OFFSET < bounds['y2']
            ):
                bounds['y1'] += self._BOTTOM_EXCLUSION_Y_OFFSET
            zone_number = index + 1
            while 'ai-%s' % zone_number in used_ids:
                zone_number += 1
            zone_id = 'ai-%s' % zone_number
            used_ids.add(zone_id)
            ai_regions.append({
                **bounds,
                'id': zone_id,
                'source': 'ai',
                'coordinate_system': 'pixels',
                'confidence': region.get('confidence'),
            })
        return manual_regions + ai_regions

    @api.model
    def _vision_system_prompt(self, document_type):
        prompt_name = self._EXAM_VISION_PROMPT_NAMES.get(document_type)
        if not prompt_name:
            raise ValidationError(_('Unsupported page type for vision analysis: %s') % document_type)
        prompt = self.env['ai_prompts'].sudo().search([
            ('prompt_name', '=', prompt_name),
        ], limit=1)
        if not prompt or not prompt.enabled or not (prompt.prompt or '').strip():
            raise UserError(_(
                'The exam-import prompt "%s" must exist, be enabled, and contain prompt text. '
                'Check the Prompt Templates menu.'
            ) % prompt_name)
        return prompt.prompt

