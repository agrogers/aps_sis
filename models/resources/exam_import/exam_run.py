"""Background AI run processor for exam paper page analysis and OCR."""
import hashlib
import json
import logging
import time

from odoo import _, fields, models
from odoo.exceptions import UserError

from odoo.addons.aps_ai.models.exceptions import APSAIBatchQueued

from ..chapter_tagging import (
    chapter_summary_candidates_by_resource,
    create_chapter_tagging_run,
)

_logger = logging.getLogger(__name__)


class APSExamPaperImportRun(models.Model):
    _inherit = 'aps.ai.run'
    _order = 'create_date desc, id desc'

    page_ids = fields.Many2many(
        'aps.exam.paper.page', 'aps_exam_import_run_page_rel',
        'run_id', 'page_id', string='Pages', readonly=True,
    )
    processor_key = fields.Selection(selection_add=[
        ('exam_page_analysis', 'Exam Page Analysis'),
        ('exam_ocr', 'Exam OCR'),
    ], ondelete={
        'exam_page_analysis': 'set default',
        'exam_ocr': 'set default',
    })
    run_type = fields.Selection([('analysis', 'Page Analysis'), ('ocr', 'OCR')], default='analysis', readonly=True)
    completes_import = fields.Boolean(default=False, readonly=True, copy=False)
    ocr_section_ids = fields.Many2many(
        'aps.exam.paper.section', 'aps_exam_import_run_section_rel',
        'run_id', 'section_id', string='OCR Sections', readonly=True,
    )
    chapter_tagging_source_run_id = fields.Many2one(
        'aps.ai.run', string='Source OCR Run', readonly=True, index=True, copy=False,
        ondelete='set null',
    )
    chapter_tagging_run_ids = fields.One2many(
        'aps.ai.run', 'chapter_tagging_source_run_id', string='Chapter Tagging Runs',
    )

    def _get_processor_display_name(self):
        if self.processor_key in ('exam_page_analysis', 'exam_ocr'):
            return self.import_id.display_name or _('Exam Paper')
        return super()._get_processor_display_name()

    def _serialize_status(self):
        status = super()._serialize_status()
        if self.processor_key == 'exam_ocr' and self.state == 'completed':
            status['follow_up_runs'] = [
                {'id': run.id, 'label': run.resource_id.display_name}
                for run in self.chapter_tagging_run_ids.sorted(key=lambda item: item.id)
            ]
            status['follow_up_title'] = _('Textbook Chapter Tagging')
        return status

    def _get_batch_input_fingerprint(self):
        self.ensure_one()
        importer = self.import_id
        model = self.batch_model_id
        if not importer or not model:
            return False
        inputs = {
            'batch_processing': importer.batch_processing,
            'run_type': self.run_type,
            'model_id': model.id,
            'model_key': model.model_key,
            'provider_id': model.provider_id.id,
            'max_completion_tokens': model.max_completion_tokens,
            'records': [],
        }
        if self.processor_key == 'exam_page_analysis':
            for page in self.page_ids.sorted(key=lambda item: item.id):
                attachment = page.attachment_id
                inputs['records'].append({
                    'page_id': page.id,
                    'attachment_id': attachment.id,
                    'checksum': attachment.checksum or '',
                    'document_type': page.document_type,
                    'page_number': page.page_number,
                    'width': page.width,
                    'height': page.height,
                    'system_prompt': importer._vision_system_prompt(page.document_type),
                })
        elif self.processor_key == 'exam_ocr':
            for section in self.ocr_section_ids.sorted(key=lambda item: item.id):
                try:
                    resource = importer._ocr_resource_for_section(section)
                except UserError:
                    return False
                images = {}
                for document_type in ('question', 'answer'):
                    images[document_type] = [
                        {
                            'id': attachment.id,
                            'checksum': attachment.checksum or '',
                            'mimetype': attachment.mimetype or '',
                        }
                        for attachment in importer._section_images_from_resource_html(
                            resource, section, document_type,
                        )
                    ]
                inputs['records'].append({
                    'section_id': section.id,
                    'resource_id': resource.id,
                    'label': section.display_label,
                    'root_key': section.root_key or '',
                    'question_prompt': importer._build_ocr_system_prompt('question'),
                    'answer_prompt': importer._build_ocr_system_prompt('mark scheme'),
                    'images': images,
                })
        serialized = json.dumps(inputs, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
        return hashlib.sha256(serialized.encode('utf-8')).hexdigest()

    def _is_batch_request_current(self):
        self.ensure_one()
        if self.processor_key not in ('exam_page_analysis', 'exam_ocr'):
            return super()._is_batch_request_current()
        if not self.batch_requested or not self.batch_model_id or not self.import_id.exists():
            return False
        try:
            current_fingerprint = self._get_batch_input_fingerprint()
        except UserError:
            return False
        return bool(self.batch_input_fingerprint and current_fingerprint == self.batch_input_fingerprint)

    def _is_batch_call_log_current(self, call_log):
        self.ensure_one()
        if self.processor_key not in ('exam_page_analysis', 'exam_ocr'):
            return bool(
                self.state == 'awaiting_batch'
                and self.batch_waiting_log_id == call_log
                and call_log.batch_disposition == 'pending'
            )
        return bool(
            self.processor_key in ('exam_page_analysis', 'exam_ocr')
            and self.state == 'awaiting_batch'
            and call_log.batch_run_model == self._name
            and call_log.batch_run_id == self.id
            and call_log.batch_disposition == 'pending'
            and call_log.state in ('batch_queued', 'batch_submitted', 'success')
        )

    def _on_ai_batch_result_received(self, call_log):
        self.ensure_one()
        if self.processor_key not in ('exam_page_analysis', 'exam_ocr'):
            return super()._on_ai_batch_result_received(call_log)
        if not self._is_batch_call_log_current(call_log):
            if call_log.batch_disposition == 'pending':
                call_log.write({
                    'batch_disposition': 'ignored_superseded',
                    'batch_disposition_reason': _('A newer or terminal AI run superseded this result.'),
                })
            return False
        if not self._is_batch_request_current():
            self._finish_batch_ignored(
                'ignored_stale',
                _('The exam import inputs changed before the batch result arrived.'),
            )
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
            'status_message': _('Batch responses received; continuing exam processing...'),
        })
        self._queue_background_processing()
        return True

    def _on_ai_batch_request_failed(self, call_log, error):
        self.ensure_one()
        if self.processor_key not in ('exam_page_analysis', 'exam_ocr'):
            return super()._on_ai_batch_request_failed(call_log, error)
        if (
            self.state != 'awaiting_batch'
            or call_log.batch_run_model != self._name
            or call_log.batch_run_id != self.id
        ):
            return False
        self._set_batch_log_disposition(
            'error',
            _('The exam processing run could not continue after a batch request failed: %s') % error,
        )
        self.write({
            'state': 'failed',
            'batch_waiting_log_id': False,
            'status_message': _('Batch exam processing failed.'),
            'error_message': error,
            'finished_at': fields.Datetime.now(),
        })
        importer = self.import_id
        if importer:
            stage = _('OCR') if self.run_type == 'ocr' else _('Page Analysis')
            importer._record_issue(stage, error)
        return True

    def _on_ai_batch_request_stale(self, call_log):
        self.ensure_one()
        if self.processor_key not in ('exam_page_analysis', 'exam_ocr'):
            return super()._on_ai_batch_request_stale(call_log)
        if (
            self.state == 'awaiting_batch'
            and call_log.batch_run_model == self._name
            and call_log.batch_run_id == self.id
        ):
            self._finish_batch_ignored(
                'ignored_stale',
                _('The exam import inputs changed before the batch was submitted.'),
            )

    def _prepare_batch_replay_model(self, model):
        self.ensure_one()
        if not self.batch_requested:
            return model
        if not self._is_batch_request_current():
            self._finish_batch_ignored(
                'ignored_stale',
                _('The exam import inputs changed before batch processing could continue.'),
            )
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
            aps_ai_batch_replay_cursor=[0],
            aps_ai_batch_replayed_log_ids=[],
        )

    def _raise_if_batch_pending(self):
        self.ensure_one()
        if not self.batch_requested:
            return
        pending = self.env['aps.ai.call.log'].sudo().search([
            ('batch_run_model', '=', self._name),
            ('batch_run_id', '=', self.id),
            ('batch_disposition', '=', 'pending'),
            ('state', 'in', ('batch_queued', 'batch_submitted')),
        ], order='id', limit=1)
        if pending:
            raise APSAIBatchQueued(pending.id)

    def _get_exam_processing_model(self, importer):
        self.ensure_one()
        if self.batch_requested and self.batch_model_id:
            return self.batch_model_id
        if self.processor_key == 'exam_ocr':
            return (
                self.ai_model_id
                or importer.ocr_ai_model_id
                or importer.single_page_ai_model_id
                or importer.ai_model_id
            )
        return self.ai_model_id or importer.ai_model_id

    def _process_specialised_background(self, started_perf):
        if self.processor_key not in ('exam_page_analysis', 'exam_ocr'):
            return super()._process_specialised_background(started_perf)
        self.ensure_one()
        if self.state not in ('queued', 'running'):
            return
        started_perf = time.perf_counter()
        self._write_progress({
            'state': 'running',
            'status_message': _('Starting page analysis...'),
            'started_at': fields.Datetime.now(),
            'finished_at': False,
            'error_message': False,
        })
        importer = self.import_id
        try:
            model = self._get_exam_processing_model(importer)
            model = self._prepare_batch_replay_model(model)
            self.invalidate_recordset(['state'])
            if self.state not in ('queued', 'running'):
                return
            if self.run_type == 'ocr':
                self._process_ocr_run(importer, model, started_perf)
                return
            self._process_analysis_run(importer, model, started_perf)
        except APSAIBatchQueued:
            raise
        except Exception as exc:
            if self.batch_requested:
                self._set_batch_log_disposition(
                    'error',
                    _('The exam processing pipeline could not use the batch response: %s') % exc,
                )
            self._write_progress({
                'state': 'failed', 'status_message': _('Failed.'),
                'error_message': str(exc), 'finished_at': fields.Datetime.now(),
                'duration_ms': int((time.perf_counter() - started_perf) * 1000),
            })
            if importer:
                if self.run_type == 'ocr' and self.completes_import:
                    importer.write({
                        'state': 'completed',
                        'progress': 100,
                        'completed_at': fields.Datetime.now(),
                    })
                stage = _('OCR') if self.run_type == 'ocr' else _('Page Analysis')
                importer._record_issue(stage, exc)

    def _process_ocr_run(self, importer, model, started_perf):
        sections = self.ocr_section_ids.filtered('resource_id')
        updated = failed = 0
        failure_details = []
        activity_counts = {
            'provider_call': 0,
            'cache_hit': 0,
            'no_images': 0,
        }
        for index, section in enumerate(sections, 1):
            self._write_progress({'status_message': _('OCR %s section %s of %s...') % (
                section.display_label, index, len(sections),
            )})
            try:
                activity = importer._ocr_section(section, model=model)
                for source in activity.values():
                    activity_counts[source] += 1
                updated += 1
            except APSAIBatchQueued:
                section.write({'ocr_state': 'pending', 'ocr_error': False})
                continue
            except Exception as exc:
                failed += 1
                failure_details.append('%s: %s' % (section.display_label, exc))
                _logger.exception('OCR failed for exam paper section %s', section.display_label)
            self._commit_background_work()
            self._write_progress({'status_message': _('Completed OCR section %s.') % section.display_label})
        self._raise_if_batch_pending()
        tagging_runs, without_summary, ambiguous_summary, invalid_summary = (
            self._queue_chapter_tagging_runs()
        )
        self._commit_background_work()
        result_messages = [
            _('%s section(s) updated; %s failed.') % (updated, failed),
            _(
                'OCR activity: %s provider call(s) completed, %s local cache hit(s), '
                '%s document(s) skipped because no valid images were available.'
            ) % (
                activity_counts['provider_call'],
                activity_counts['cache_hit'],
                activity_counts['no_images'],
            ),
            _('Chapter tagging queued for %s resource(s).') % len(tagging_runs),
        ]
        if without_summary:
            result_messages.append(_(
                'No subject-matched textbook summary for %s resource(s): %s.'
            ) % (len(without_summary), self._format_resource_names(without_summary)))
        if ambiguous_summary:
            result_messages.append(_(
                'Multiple subject-matched textbook summaries for %s resource(s): %s.'
            ) % (len(ambiguous_summary), self._format_resource_names(ambiguous_summary)))
        if invalid_summary:
            invalid_details = [
                '%s (%s)' % item for item in invalid_summary[:8]
            ]
            if len(invalid_summary) > len(invalid_details):
                invalid_details.append(_('and %s more') % (len(invalid_summary) - len(invalid_details)))
            result_messages.append(_(
                'Could not queue chapter tagging for %s resource(s): %s.'
            ) % (
                len(invalid_summary),
                ', '.join(invalid_details),
            ))
        issue_details = list(failure_details)
        if activity_counts['no_images']:
            issue_details.append(_(
                'OCR skipped %s document(s) because no valid images were available.'
            ) % activity_counts['no_images'])
        if invalid_summary:
            issue_details.append(_('Could not queue chapter tagging for: %s.') % ', '.join(
                '%s (%s)' % item for item in invalid_summary
            ))
        if self.completes_import:
            importer.write({
                'state': 'completed',
                'progress': 100,
                'completed_at': fields.Datetime.now(),
            })
        if issue_details:
            importer._record_issue(_('OCR'), '\n'.join(issue_details))
        else:
            importer._clear_issues()
        if self.batch_requested:
            self._set_batch_log_disposition(
                'applied',
                _('The batch responses were applied to the exam import.'),
            )
        self._write_progress({
            'state': 'completed', 'status_message': _('Completed.'),
            'result_message': '\n'.join(result_messages),
            'finished_at': fields.Datetime.now(),
            'duration_ms': int((time.perf_counter() - started_perf) * 1000),
        })

    def _queue_chapter_tagging_runs(self):
        self.ensure_one()
        request_env = self.with_user(self.requested_by_id).env
        resource_ids = self.ocr_section_ids.filtered('resource_id').mapped('resource_id').ids
        resources = request_env['aps.resources'].browse(resource_ids).exists()
        candidates_by_resource = chapter_summary_candidates_by_resource(request_env, resources)
        run_ids = []
        without_summary = request_env['aps.resources']
        ambiguous_summary = request_env['aps.resources']
        invalid_summary = []
        for resource in resources:
            summaries = candidates_by_resource[resource.id]
            if not summaries:
                without_summary |= resource
                _logger.warning(
                    'Skipping chapter tagging for %s: no subject-matched textbook summary.',
                    resource.display_name,
                )
                continue
            if len(summaries) > 1:
                ambiguous_summary |= resource
                _logger.warning(
                    'Skipping chapter tagging for %s: %s subject-matched textbook summaries.',
                    resource.display_name,
                    len(summaries),
                )
                continue
            try:
                run = create_chapter_tagging_run(
                    resource,
                    summaries,
                    self.requested_by_id.id,
                    source_run=self,
                )
            except UserError as exc:
                invalid_summary.append((resource.display_name, str(exc)))
                _logger.warning(
                    'Skipping chapter tagging for %s: %s',
                    resource.display_name,
                    exc,
                )
                continue
            run_ids.append(run.id)
        runs = self.env['aps.ai.run'].sudo().browse(run_ids)
        return runs, without_summary, ambiguous_summary, invalid_summary

    @staticmethod
    def _format_resource_names(resources):
        names = resources.mapped('display_name')
        shown_names = names[:8]
        if len(names) > len(shown_names):
            shown_names.append(_('and %s more') % (len(names) - len(shown_names)))
        return ', '.join(shown_names)

    def _process_analysis_run(self, importer, model, started_perf):
        pages = self.page_ids.sorted(key=lambda page: (page.document_type, page.page_number))
        total = len(pages)
        for index, page in enumerate(pages, 1):
            self._write_progress({
                'status_message': _('Analysing %s page %s of %s...') % (
                    dict(page._fields['document_type'].selection).get(page.document_type, page.document_type),
                    index, total,
                ),
            })
            page.write({'ai_state': 'pending', 'error_message': False})
            last_error = None
            for attempt in range(3):
                try:
                    response, log_record = importer._analyse_page_image(model, page)
                    refinement_error = False
                    if page.document_type == 'question':
                        try:
                            response, refinement_log = importer._refine_question_region_y1(
                                model, page, response,
                            )
                            log_record = refinement_log or log_record
                        except APSAIBatchQueued:
                            raise
                        except Exception as exc:
                            refinement_error = _(
                                'Question-region Y1 refinement failed: %s'
                            ) % exc
                            _logger.exception(
                                'Question-region Y1 refinement failed for rendered page %s.',
                                page.display_name,
                            )
                            latest_log = self.env['aps.ai.call.log'].search([
                                ('related_model', '=', 'aps.exam.paper.page'),
                                ('related_res_id', '=', page.id),
                                ('request_type', '=', importer._EXAM_PAGE_ANALYSIS_REQUEST_TYPE),
                            ], order='create_date desc, id desc', limit=1)
                            if latest_log:
                                log_record = latest_log
                    page.write({
                        'ai_response': response,
                        'printed_page_number': importer._normalise_page_metadata(
                            response.get('printed_page_number'),
                        ),
                        'barcode_value': importer._normalise_page_metadata(response.get('barcode_value')),
                        'exclusion_regions': importer._merge_page_exclusion_regions(page, response),
                        'ai_state': 'complete',
                        'error_message': refinement_error,
                        'ai_call_log_id': log_record.id if log_record else False,
                    })
                    last_error = None
                    break
                except APSAIBatchQueued:
                    break
                except Exception as exc:
                    last_error = exc
                    latest_log = self.env['aps.ai.call.log'].search([
                        ('related_model', '=', 'aps.exam.paper.page'),
                        ('related_res_id', '=', page.id),
                        ('request_type', '=', 'exam_paper_page_analysis'),
                    ], order='create_date desc, id desc', limit=1)
                    if latest_log:
                        page.write({'ai_call_log_id': latest_log.id})
                    if attempt < 2 and 'empty completion' in str(exc).casefold():
                        _logger.warning(
                            'Retrying empty vision completion for %s (attempt %s/3).',
                            page.display_name, attempt + 2,
                        )
                        continue
                    break
            if not last_error and page.ai_state == 'pending':
                self._commit_background_work()
                continue
            if last_error:
                page.write({'ai_state': 'failed', 'error_message': str(last_error)})
                _logger.exception(
                    'Vision analysis failed for rendered page %s', page.display_name,
                    exc_info=(type(last_error), last_error, last_error.__traceback__),
                )
            self._commit_background_work()
            self._write_progress({'status_message': _('Completed page %s of %s.') % (index, total)})
        self._raise_if_batch_pending()
        completed_question_pages = importer.page_ids.filtered(
            lambda page: page.document_type == 'question' and page.ai_state == 'complete'
        )
        if completed_question_pages:
            importer._build_sections_from_page_analysis()
        # Move the import to "Analysed" once no pages remain to analyse.
        if not importer.page_ids.filtered(lambda item: item.ai_state != 'complete'):
            importer.write({'state': 'analysing', 'progress': 60})
        completed_pages = pages.filtered(lambda page: page.ai_state == 'complete')
        failed_pages = pages.filtered(lambda page: page.ai_state == 'failed')
        if failed_pages:
            importer._record_issue(
                _('Page Analysis'),
                '\n'.join(
                    '%s: %s' % (page.display_name, page.error_message or _('Analysis failed.'))
                    for page in failed_pages
                ),
            )
        else:
            importer._clear_issues()
        self._commit_background_work()
        if self.batch_requested:
            self._set_batch_log_disposition(
                'applied',
                _('The batch responses were applied to the exam import.'),
            )
        self._write_progress({
            'state': 'failed' if failed_pages else 'completed',
            'status_message': _('Completed with failures.') if failed_pages else _('Completed.'),
            'result_message': (
                _('%s of %s rendered page(s) analysed; %s failed.')
                % (len(completed_pages), total, len(failed_pages))
                if failed_pages
                else _('Analysed %s rendered page(s).') % len(completed_pages)
            ),
            'finished_at': fields.Datetime.now(),
            'duration_ms': int((time.perf_counter() - started_perf) * 1000),
        })
