import logging
import time

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from odoo.addons.aps_ai.models.exceptions import APSAIBatchQueued

_logger = logging.getLogger(__name__)


class APSAIRun(models.Model):
    _name = 'aps.ai.run'
    _description = 'APEX AI Background Run'
    _rec_name = 'display_name'
    _inherit = ['aps.ai.run.mixin']
    _order = 'create_date desc, id desc'

    import_id = fields.Many2one('aps.exam.paper.import', ondelete='cascade', readonly=True)
    submission_id = fields.Many2one('aps.resource.submission', ondelete='cascade', readonly=True)
    resource_id = fields.Many2one('aps.resources', ondelete='cascade', readonly=True)
    request_origin = fields.Selection(
        [('manual', 'Manual'), ('automatic', 'Automatic')],
        string='Request Origin',
        default='manual',
        required=True,
        readonly=True,
    )
    attempt_number = fields.Integer(readonly=True)
    queued_for_dispatch = fields.Boolean(default=False, readonly=True, copy=False, index=True)
    override_model_id = fields.Many2one('aps.ai.model', string='Override Model', readonly=True, ondelete='set null')
    batch_requested = fields.Boolean(readonly=True, copy=False, index=True)
    batch_model_id = fields.Many2one(
        'aps.ai.model',
        string='Batch Model',
        readonly=True,
        copy=False,
        ondelete='set null',
    )
    batch_input_fingerprint = fields.Char(readonly=True, copy=False, index=True)
    batch_waiting_log_id = fields.Many2one(
        'aps.ai.call.log',
        string='Waiting Batch Call',
        readonly=True,
        copy=False,
        ondelete='set null',
    )
    processor_key = fields.Selection(
        [
            ('standard', 'Standard AI Marking'),
            ('submission_ocr', 'Submission OCR'),
        ],
        default='standard', required=True, readonly=True,
    )
    fingerprint = fields.Char(readonly=True, copy=False, index=True)
    display_name = fields.Char(compute='_compute_display_name', store=True)
    related_record_id = fields.Integer(compute='_compute_related_record_id')

    @api.depends('import_id', 'submission_id', 'resource_id')
    def _compute_related_record_id(self):
        for record in self:
            target = record.import_id or record.submission_id or record.resource_id
            record.related_record_id = target.id if target else False

    def action_view_related_runs(self):
        self.ensure_one()
        if self.import_id:
            target_field = 'import_id'
            target_record = self.import_id
        elif self.submission_id:
            target_field = 'submission_id'
            target_record = self.submission_id
        elif self.resource_id:
            target_field = 'resource_id'
            target_record = self.resource_id
        else:
            return False

        return {
            'type': 'ir.actions.act_window',
            'name': _('Other AI Runs for %s') % target_record.display_name,
            'res_model': 'aps.ai.run',
            'views': [[False, 'list'], [False, 'form']],
            'domain': [
                (target_field, '=', target_record.id),
                ('id', '!=', self.id),
            ],
            'target': 'current',
        }

    @api.depends('submission_id.display_name', 'resource_id.display_name', 'state', 'create_date', 'processor_key')
    def _compute_display_name(self):
        state_labels = dict(self._fields['state'].selection)
        for record in self:
            if record.processor_key != 'standard':
                subject_label = record._get_processor_display_name()
            elif record.resource_id:
                subject_label = record.resource_id.display_name or _('Resource')
            else:
                subject_label = record.submission_id.display_name or _('Submission')
            state_label = state_labels.get(record.state, record.state or _('Unknown'))
            created = fields.Datetime.to_string(record.create_date) if record.create_date else ''
            record.display_name = '%s - %s%s' % (
                subject_label,
                state_label,
                (' - %s' % created) if created else '',
            )

    @api.model
    def cron_dispatch_automatic_runs(self, limit=20):
        return self.env['aps.ai.quick.run'].sudo().cron_dispatch_queued_ai_runs(limit=limit)

    def _get_processor_display_name(self):
        return _('AI Job')

    def _get_ai_queue_key(self):
        self.ensure_one()
        if self.submission_id and self.submission_id.student_id:
            return 'student:res.partner:%s' % self.submission_id.student_id.id
        if self.import_id:
            return 'record:aps.exam.paper.import:%s' % self.import_id.id
        if self.resource_id:
            return 'record:aps.resources:%s' % self.resource_id.id
        return super()._get_ai_queue_key()

    def _on_ai_queue_run_start(self):
        super()._on_ai_queue_run_start()
        self.ensure_one()
        if not self.submission_id.exists():
            return
        submission = self.submission_id.sudo()
        if self.processor_key == 'submission_ocr':
            if submission._get_submission_ocr_fingerprint() != self.fingerprint:
                self.write({
                    'state': 'skipped',
                    'status_message': _('Skipped because the answer changed.'),
                    'error_message': False,
                    'finished_at': fields.Datetime.now(),
                })
                submission._queue_submission_answer_ocr()
                return
            submission.write({'submission_ocr_state': 'running'})
            return
        if self.processor_key == 'exam_submission_answers':
            if self.request_origin == 'automatic' and not submission._is_auto_ai_marking_enabled():
                self.write({
                    'state': 'skipped',
                    'status_message': _('Skipped because structured exam processing is no longer enabled.'),
                    'error_message': False,
                    'finished_at': fields.Datetime.now(),
                })
                submission._reset_auto_ai_marking_state()
                return
            if self.request_origin == 'automatic':
                submission.write({
                    'ai_auto_mark_state': 'running',
                    'ai_auto_mark_run_id': self.id,
                    'ai_processing_run_id': self.id,
                })
            return
        if submission._has_pending_submission_ocr():
            self.write({
                'state': 'failed',
                'status_message': _('Waiting for submission OCR.'),
                'error_message': _('The marking run was stopped because required OCR is not complete.'),
                'finished_at': fields.Datetime.now(),
            })
            if self.request_origin == 'automatic':
                submission.write({
                    'ai_auto_mark_state': 'pending',
                    'ai_auto_mark_run_id': False,
                })
            return
        if self.request_origin == 'automatic' and submission.ai_last_model_id:
            self.write({
                'state': 'skipped',
                'status_message': _('Skipped because the submission was already marked.'),
                'error_message': False,
                'finished_at': fields.Datetime.now(),
            })
            submission.write({'ai_auto_mark_state': 'completed'})
            return
        if self.request_origin == 'automatic' and not submission._is_auto_ai_marking_enabled():
            self.write({
                'state': 'skipped',
                'status_message': _('Skipped because automatic AI marking is no longer enabled.'),
                'error_message': False,
                'finished_at': fields.Datetime.now(),
            })
            submission._reset_auto_ai_marking_state()
            return
        if (
            self.request_origin == 'automatic'
            and submission._get_ai_context_content_status(
                submission._get_ai_marking_student_answer_html(),
                student_answer=True,
            ) == 'absent'
        ):
            self.write({
                'state': 'skipped',
                'status_message': _('Skipped because the submission no longer has an answer to mark.'),
                'error_message': False,
                'finished_at': fields.Datetime.now(),
            })
            submission.write({
                'ai_auto_mark_state': 'pending',
                'ai_auto_mark_attempt_count': max(0, submission.ai_auto_mark_attempt_count - 1),
            })
            return
        content_preflight = submission._get_ai_marking_content_preflight()
        if content_preflight:
            self.write({
                'state': 'failed',
                'status_message': _('Marking context is missing.'),
                'error_message': content_preflight['error_text'],
                'finished_at': fields.Datetime.now(),
            })
            feedback_html = content_preflight['feedback_html']
            if submission.ai_action == 'mark_scanned_exam' and submission.feedback:
                feedback_html = '%s<hr/>%s' % (submission.feedback, feedback_html)
            submission.write({'feedback': feedback_html})
            if self.request_origin == 'automatic':
                submission.write({
                    'ai_auto_mark_state': 'failed',
                    'ai_auto_mark_last_error': content_preflight['error_text'],
                    'ai_auto_mark_run_id': self.id,
                })
            return
        if self.request_origin != 'automatic':
            return
        progress_values = {
            'ai_auto_mark_state': 'running',
            'ai_auto_mark_run_id': self.id,
        }
        if submission.ai_action != 'mark_scanned_exam' or not submission.feedback:
            progress_values['feedback'] = submission._build_auto_ai_progress_feedback(self.attempt_number)
        submission.write(progress_values)
        submission._post_auto_ai_note(
            _('Automatic AI marking attempt %s has started.') % self.attempt_number
        )

    def _on_ai_queue_run_failure(self, error):
        super()._on_ai_queue_run_failure(error)
        self.ensure_one()
        if self.batch_requested:
            self._set_batch_log_disposition(
                'error',
                _('The marking run failed before the batch response could be applied.'),
            )
        if self.processor_key == 'submission_ocr' and self.submission_id.exists():
            submission = self.submission_id.sudo()
            if submission.submission_ocr_fingerprint == self.fingerprint:
                submission.write({
                    'submission_ocr_state': 'failed',
                    'submission_ocr_error': str(error),
                })
                submission._apply_deferred_submission_actions()
                submission._queue_auto_ai_marking_after_submit()
            return
        if self.request_origin == 'automatic' and self.submission_id.exists():
            self.submission_id.sudo()._handle_auto_ai_run_failure(self, str(error))

    def _process_background(self):
        self.ensure_one()
        if self.state not in ('queued', 'running'):
            return

        if self.processor_key == 'submission_ocr':
            self._process_submission_ocr_background()
            return

        started_at = fields.Datetime.now()
        started_perf = time.perf_counter()
        self._write_progress({
            'state': 'running',
            'status_message': _('Preparing AI marking...'),
            'started_at': started_at,
            'finished_at': False,
            'result_message': False,
            'error_message': False,
            'thinking_text': False,
            'response_preview': False,
            'ai_model_id': False,
            'prompt_tokens': 0,
            'completion_tokens': 0,
            'estimated_cost': 0.0,
            'duration_ms': 0,
        })

        try:
            if self.processor_key != 'standard':
                self._process_specialised_background(started_perf)
            elif self.resource_id or self.submission_id:
                self._process_background_record(started_perf)
            else:
                raise UserError(_('This standard AI run is not linked to a resource or submission.'))
        except APSAIBatchQueued as exc:
            self.invalidate_recordset(['state'])
            if self.state not in ('queued', 'running'):
                call_log = self.env['aps.ai.call.log'].sudo().browse(exc.call_log_id).exists()
                if call_log and call_log.state == 'batch_queued':
                    call_log.write({
                        'state': 'cancelled',
                        'batch_disposition': 'cancelled',
                        'batch_disposition_reason': _('The marking run was cancelled before batch submission.'),
                    })
                return
            self._write_progress({
                'state': 'awaiting_batch',
                'batch_waiting_log_id': exc.call_log_id,
                'status_message': _(
                    'Waiting for the OpenRouter batch to complete. This will take some time. '
                    'Check progress in the AI module under Batches.'
                ),
                'error_message': False,
            })
            if (
                self.request_origin == 'automatic'
                and self.submission_id.exists()
                and self.submission_id.ai_auto_mark_run_id == self
            ):
                self.submission_id.sudo().write({
                    'ai_auto_mark_state': 'awaiting_batch',
                })
        except Exception as exc:
            from .utils import _exception_to_text
            error_text = _exception_to_text(exc)
            if self.batch_requested:
                self._set_batch_log_disposition(
                    'error',
                    _('The marking pipeline could not use the batch response: %s') % error_text,
                )
            self._recover_background_failure(exc, started_perf)
            if self.request_origin == 'automatic' and self.submission_id.exists():
                self.submission_id.sudo()._handle_auto_ai_run_failure(self, error_text)
                self._commit_background_work()

    def _process_specialised_background(self, started_perf):
        raise UserError(_('No processor is registered for AI run type %s.') % self.processor_key)

    def _process_submission_ocr_background(self):
        self.ensure_one()
        submission = self.submission_id.sudo()
        started_perf = time.perf_counter()
        started_at = fields.Datetime.now()
        self._write_progress({
            'state': 'running',
            'status_message': _('Transcribing the submitted answer...'),
            'started_at': started_at,
            'finished_at': False,
            'error_message': False,
        })
        outcome = 'failed'
        error_text = False
        try:
            if not submission.exists():
                raise UserError(_('The submission for this OCR run no longer exists.'))
            if submission._get_submission_ocr_fingerprint() != self.fingerprint:
                outcome = 'skipped'
            else:
                applied = submission._process_answer_image_ocr(expected_fingerprint=self.fingerprint)
                if applied:
                    outcome = 'succeeded'
                elif submission._get_submission_ocr_fingerprint() != self.fingerprint:
                    outcome = 'skipped'
                else:
                    outcome = 'failed'
                    error_text = _('OCR did not return transcription text.')
        except Exception as exc:
            error_text = str(exc)
            _logger.exception('Background submission OCR failed for submission %s', submission.id)

        if (
            outcome != 'skipped'
            and submission.exists()
            and submission.submission_ocr_fingerprint == self.fingerprint
        ):
            submission.write({
                'submission_ocr_state': outcome,
                'submission_ocr_error': error_text,
            })
            submission._apply_deferred_submission_actions()
            submission._queue_auto_ai_marking_after_submit()

        if outcome == 'succeeded':
            run_state = 'completed'
            status_message = _('Completed.')
        elif outcome == 'skipped':
            run_state = 'skipped'
            status_message = _('Skipped because the answer changed.')
        else:
            run_state = 'failed'
            status_message = _('OCR attempt failed.')

        self._write_progress({
            'state': run_state,
            'status_message': status_message,
            'result_message': _('A text version was added to the submission.') if outcome == 'succeeded' else False,
            'error_message': error_text,
            'finished_at': fields.Datetime.now(),
            'duration_ms': int((time.perf_counter() - started_perf) * 1000),
        })

    def _process_background_record(self, started_perf):
        self.ensure_one()
        record = (self.resource_id or self.submission_id).with_user(self.requested_by_id)
        is_resource = record._name == 'aps.resources'
        target_label = _('resource') if is_resource else _('submission')
        if self.batch_requested and not self._is_batch_request_current():
            self._finish_batch_ignored(
                'ignored_stale',
                _('The submission marking inputs changed before the batch result was applied.'),
            )
            return
        self._write_progress({'status_message': _('Waiting for the AI provider response...')})
        result = record._generate_ai_feedback_result(ai_run=self)
        self.invalidate_recordset(['state'])
        if self.state not in ('queued', 'running'):
            return
        if self.batch_requested and not self._is_batch_request_current():
            self._finish_batch_ignored(
                'ignored_stale',
                _('The submission marking inputs changed before the batch result was applied.'),
            )
            return
        if (
            not is_resource
            and record._has_pending_submission_ocr()
        ):
            error_text = _('The answer requires OCR before it can be marked.')
            self._write_progress({
                'state': 'failed',
                'status_message': _('Stopped because submission OCR is pending.'),
                'error_message': error_text,
                'finished_at': fields.Datetime.now(),
                'duration_ms': int((time.perf_counter() - started_perf) * 1000),
            })
            if self.request_origin == 'automatic':
                record.sudo().write({
                    'ai_auto_mark_state': 'pending',
                    'ai_auto_mark_attempt_count': max(0, record.ai_auto_mark_attempt_count - 1),
                    'ai_auto_mark_run_id': False,
                })
            return
        result['reasoning_text'] = result.get('reasoning_text') or self.thinking_text or ''
        self._write_progress({
            'status_message': _('Writing AI feedback to the %s...') % target_label,
        })
        record._apply_ai_feedback_result(result)
        self._commit_background_work()
        record._on_ai_feedback_run_success(
            result,
            request_origin=self.request_origin,
            run=self,
        )
        self._commit_background_work()
        if self.batch_requested:
            self._set_batch_log_disposition(
                'applied',
                _('The batch response was applied to the submission.'),
            )
        duration_ms = int((time.perf_counter() - started_perf) * 1000)
        self._write_progress({
            'state': 'completed',
            'status_message': _('Completed.'),
            'result_message': _('AI feedback was added using %s.') % (
                result.get('model_name') or _('the configured AI model')
            ),
            'finished_at': fields.Datetime.now(),
            'duration_ms': duration_ms,
            'ai_model_id': result.get('model_id') or False,
            'prompt_tokens': result.get('prompt_tokens') or 0,
            'completion_tokens': result.get('completion_tokens') or 0,
            'estimated_cost': result.get('estimated_cost') or 0.0,
            'thinking_text': result.get('reasoning_text') or self.thinking_text or False,
            'response_preview': result.get('raw_content') or self.response_preview or False,
        })

    def _is_batch_request_current(self):
        self.ensure_one()
        if not self.batch_requested or not self.batch_model_id or not self.submission_id.exists():
            return False
        return bool(
            self.batch_input_fingerprint
            and self.submission_id._get_ai_batch_marking_fingerprint(self.batch_model_id)
            == self.batch_input_fingerprint
        )

    def _on_ai_batch_result_received(self, call_log):
        self.ensure_one()
        if (
            self.state != 'awaiting_batch'
            or self.batch_waiting_log_id != call_log
        ):
            if call_log.batch_disposition not in (
                'cancelled', 'ignored_stale', 'ignored_superseded',
            ):
                call_log.write({
                    'batch_disposition': 'ignored_superseded',
                    'batch_disposition_reason': _('A newer or terminal AI run superseded this result.'),
                })
            return False
        if not self._is_batch_request_current():
            self._finish_batch_ignored(
                'ignored_stale',
                _('The submission marking inputs changed before the result arrived.'),
            )
            return False
        self.write({
            'state': 'queued',
            'batch_waiting_log_id': False,
            'status_message': _('Batch response received; continuing submission marking...'),
        })
        self._queue_background_processing()
        return True

    def _on_ai_batch_request_failed(self, call_log, error):
        self.ensure_one()
        if (
            self.state != 'awaiting_batch'
            or self.batch_waiting_log_id != call_log
        ):
            return False
        self._set_batch_log_disposition(
            'error',
            _('The marking run could not continue after a batch request failed: %s') % error,
        )
        self.write({
            'state': 'failed',
            'batch_waiting_log_id': False,
            'status_message': _('Batch marking failed.'),
            'error_message': error,
            'finished_at': fields.Datetime.now(),
        })
        if self.request_origin == 'automatic' and self.submission_id.exists():
            self.submission_id.sudo()._handle_auto_ai_run_failure(self, error)
        return True

    def _retry_failed_batch_request(self, call_log):
        self.ensure_one()
        if (
            self.state != 'failed'
            or not self.batch_requested
            or call_log.batch_run_model != self._name
            or call_log.batch_run_id != self.id
        ):
            return False
        submission = self.submission_id.exists()
        if (
            not submission
            or submission.state != 'submitted'
            or not self.batch_model_id
            or not self._is_batch_request_current()
        ):
            return 'stale'

        active_run = self.env['aps.ai.run'].sudo().search([
            ('submission_id', '=', submission.id),
            ('processor_key', '=', 'standard'),
            ('state', 'in', ('queued', 'running', 'awaiting_batch')),
        ], limit=1)
        if active_run:
            return 'superseded'

        requester = self.requested_by_id.exists()
        if not requester or not requester.active:
            return False
        submission.with_user(requester).action_batch_queue()
        return 'queued'

    def _supersede_batch_run(self):
        self.ensure_one()
        if not self.batch_requested or self.state in ('completed', 'failed', 'skipped'):
            return
        reason = _('A newer Batch Queue request superseded this run.')
        logs = self.env['aps.ai.call.log'].sudo().search([
            ('batch_run_model', '=', self._name),
            ('batch_run_id', '=', self.id),
            ('batch_disposition', '=', 'pending'),
        ])
        for call_log in logs:
            if call_log.state == 'batch_queued':
                call_log.write({
                    'state': 'cancelled',
                    'batch_request_payload': False,
                    'batch_disposition': 'cancelled',
                    'batch_disposition_reason': reason,
                    'error_message': reason,
                })
            else:
                call_log.write({
                    'batch_disposition': 'ignored_superseded',
                    'batch_disposition_reason': reason,
                })
        self.write({
            'state': 'skipped',
            'batch_waiting_log_id': False,
            'status_message': reason,
            'finished_at': fields.Datetime.now(),
        })

    def _on_ai_batch_request_stale(self, call_log):
        self.ensure_one()
        if self.state == 'awaiting_batch' and self.batch_waiting_log_id == call_log:
            self._finish_batch_ignored(
                'ignored_stale',
                _('The submission marking inputs changed before the batch was submitted.'),
            )

    def _on_ai_queue_run_cancel(self):
        self.ensure_one()
        if not self.batch_requested:
            return
        reason = _('The AI run was cancelled; any provider response will not be applied.')
        logs = self.env['aps.ai.call.log'].sudo().search([
            ('batch_run_model', '=', self._name),
            ('batch_run_id', '=', self.id),
            ('batch_disposition', '=', 'pending'),
        ])
        for call_log in logs:
            values = {
                'batch_disposition': 'cancelled',
                'batch_disposition_reason': reason,
            }
            if call_log.state == 'batch_queued':
                values.update({
                    'state': 'cancelled',
                    'batch_request_payload': False,
                    'error_message': reason,
                })
            call_log.write(values)

    def _finish_batch_ignored(self, disposition, reason):
        self.ensure_one()
        logs = self.env['aps.ai.call.log'].sudo().search([
            ('batch_run_model', '=', self._name),
            ('batch_run_id', '=', self.id),
            ('batch_disposition', '=', 'pending'),
        ])
        for call_log in logs:
            if call_log.state == 'batch_queued':
                call_log.write({
                    'state': 'cancelled',
                    'batch_request_payload': False,
                    'batch_disposition': 'cancelled',
                    'batch_disposition_reason': reason,
                    'error_message': reason,
                })
            else:
                call_log.write({
                    'batch_disposition': disposition,
                    'batch_disposition_reason': reason,
                })
        self.write({
            'state': 'skipped',
            'batch_waiting_log_id': False,
            'status_message': reason,
            'finished_at': fields.Datetime.now(),
        })
        if self.request_origin == 'automatic' and self.submission_id.exists():
            self.submission_id.sudo().write({
                'ai_auto_mark_state': 'failed',
                'ai_auto_mark_last_error': reason,
                'ai_auto_mark_run_id': self.id,
            })

    def _set_batch_log_disposition(self, disposition, reason):
        self.ensure_one()
        logs = self.env['aps.ai.call.log'].sudo().search([
            ('batch_run_model', '=', self._name),
            ('batch_run_id', '=', self.id),
            ('batch_disposition', '=', 'pending'),
        ])
        logs.write({
            'batch_disposition': disposition,
            'batch_disposition_reason': reason,
        })
