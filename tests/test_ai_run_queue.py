import base64
from datetime import datetime
from unittest.mock import patch

from odoo.modules.registry import Registry
from odoo.tests.common import TransactionCase


class TestAutomaticAiRunQueue(TransactionCase):
    def setUp(self):
        super().setUp()
        self.resource = self.env['aps.resources'].create({
            'name': 'Automatic AI queue test',
            'ai_action': 'mark_submission',
        })

    def test_import_link_is_optional_for_other_run_types(self):
        self.assertFalse(self.env['aps.ai.run']._fields['import_id'].required)

    def _create_submissions(self, count):
        students = self.env['res.partner'].create([
            {'name': 'AI Queue Student %s' % index, 'is_student': True}
            for index in range(count)
        ])
        tasks = self.env['aps.resource.task'].create([
            {'resource_id': self.resource.id, 'student_id': student.id}
            for student in students
        ])
        return self.env['aps.resource.submission'].create([
            {
                'task_id': task.id,
                'answer': '<p>Student answer %s</p>' % index,
                'state': 'submitted',
            }
            for index, task in enumerate(tasks, 1)
        ])

    def _create_batch_model(self):
        provider = self.env['aps.ai.provider'].create({
            'name': 'Batch marking test provider',
            'api_base_url': 'https://openrouter.ai/api/v1',
        })
        return self.env['aps.ai.model'].create({
            'name': 'Batch marking test model',
            'model_key': 'test/batch-marking',
            'provider_id': provider.id,
            'supports_batch': True,
        })

    def _create_batch_success_log(self, model, run_id):
        call_log = model._create_call_log(
            request_type='submission_feedback',
            endpoint='https://openrouter.ai/api/v1/chat/completions',
            request_payload='{}',
            response_text='{"choices":[]}',
            prompt_tokens=1,
            completion_tokens=1,
            estimated_cost=0.0,
            duration_ms=1,
            state='success',
        )
        call_log.write({
            'batch_run_model': 'aps.ai.run',
            'batch_run_id': run_id,
            'batch_request_hash': 'test-request-hash',
            'batch_disposition': 'pending',
        })
        return call_log

    def _create_active_batch_run(self, submission, model, call_state):
        run = self.env['aps.ai.run'].create({
            'submission_id': submission.id,
            'requested_by_id': self.env.user.id,
            'state': 'awaiting_batch',
            'batch_requested': True,
            'batch_model_id': model.id,
            'batch_input_fingerprint': submission._get_ai_batch_marking_fingerprint(model),
        })
        call_log = self._create_batch_success_log(model, run.id)
        call_log.write({
            'state': call_state,
            'batch_request_payload': '{}',
        })
        run.write({'batch_waiting_log_id': call_log.id})
        submission.write({
            'ai_auto_mark_state': 'awaiting_batch',
            'ai_auto_mark_run_id': run.id,
            'ai_processing_run_id': run.id,
        })
        return run, call_log

    def test_cron_queues_candidates_on_shared_dispatcher(self):
        submissions = self._create_submissions(21)
        submission_model = self.env['aps.resource.submission']

        submission_model.cron_process_auto_ai_marking()

        runs = self.env['aps.ai.run'].search([
            ('submission_id', 'in', submissions.ids),
        ])
        self.assertEqual(len(runs), 21)
        self.assertTrue(all(runs.mapped(lambda run: run.state == 'queued')))
        self.assertTrue(all(runs.mapped('queue_key')))
        self.assertFalse(runs.filtered('queued_for_dispatch'))

        submission_model.cron_process_auto_ai_marking()

        runs.invalidate_recordset()
        self.assertEqual(len(runs), 21)
        self.assertTrue(all(runs.mapped(lambda run: run.state == 'queued')))
        self.assertTrue(all(runs.mapped('queue_key')))
        self.assertFalse(runs.filtered('queued_for_dispatch'))

    def test_submission_and_quick_runs_share_student_lane_in_fifo_order(self):
        submission = self._create_submissions(1)
        student_id = submission.student_id.id
        submission_run = self.env['aps.ai.run'].create({
            'submission_id': submission.id,
            'requested_by_id': self.env.user.id,
        })
        quick_run = self.env['aps.ai.quick.run'].create({
            'requested_by_id': self.env.user.id,
            'student_partner_id': student_id,
            'user_text': 'Student-scoped AI job',
        })

        submission_run._queue_background_processing()
        quick_run._queue_background_processing()

        self.assertEqual(submission_run.queue_key, 'student:res.partner:%s' % student_id)
        self.assertEqual(quick_run.queue_key, submission_run.queue_key)
        self.assertEqual(quick_run.queue_shard, submission_run.queue_shard)
        self.assertLess(submission_run.queue_sequence, quick_run.queue_sequence)
        next_run = self.env['aps.ai.quick.run']._get_next_ai_queue_run(submission_run.queue_key)
        self.assertEqual(next_run, submission_run)

    def test_student_lane_advisory_lock_excludes_another_cursor(self):
        lock_key = 'aps_ai_queue:student:res.partner:test-%s' % self.env.uid
        self.env.cr.execute(
            'SELECT pg_try_advisory_lock(hashtextextended(%s, 0))',
            [lock_key],
        )
        self.assertTrue(self.env.cr.fetchone()[0])

        try:
            with Registry(self.env.cr.dbname).cursor() as other_cr:
                other_cr.execute(
                    'SELECT pg_try_advisory_lock(hashtextextended(%s, 0))',
                    [lock_key],
                )
                self.assertFalse(other_cr.fetchone()[0])
        finally:
            self.env.cr.execute(
                'SELECT pg_advisory_unlock(hashtextextended(%s, 0))',
                [lock_key],
            )
            self.assertTrue(self.env.cr.fetchone()[0])

    def test_queue_metadata_serializes_datetime_context(self):
        context_datetime = datetime(2026, 10, 7, 9, 30)
        run = self.env['aps.ai.quick.run'].with_context(
            cron_datetime=context_datetime,
        ).create({
            'requested_by_id': self.env.user.id,
            'user_text': 'Context serialization test',
        })

        run._assign_ai_queue_metadata()

        self.assertEqual(run.queue_context['cron_datetime'], str(context_datetime))

    def test_related_runs_action_filters_same_submission_and_excludes_current(self):
        submission = self._create_submissions(1)
        runs = self.env['aps.ai.run'].create([
            {
                'submission_id': submission.id,
                'requested_by_id': self.env.user.id,
                'state': 'completed',
            },
            {
                'submission_id': submission.id,
                'requested_by_id': self.env.user.id,
                'state': 'failed',
            },
        ])

        action = runs[0].action_view_related_runs()

        self.assertEqual(runs[0].related_record_id, submission.id)
        self.assertEqual(action['res_model'], 'aps.ai.run')
        self.assertEqual(action['views'], [[False, 'list'], [False, 'form']])
        self.assertEqual(
            action['domain'],
            [('submission_id', '=', submission.id), ('id', '!=', runs[0].id)],
        )

    def test_batch_fingerprint_changes_when_marking_input_changes(self):
        submission = self._create_submissions(1)
        model = self._create_batch_model()

        original = submission._get_ai_batch_marking_fingerprint(model)
        submission.write({'answer': '<p>Edited student answer.</p>'})

        self.assertNotEqual(
            original,
            submission._get_ai_batch_marking_fingerprint(model),
        )

    def test_batch_queue_action_creates_manual_batch_run(self):
        self.resource.write({
            'question': '<p>What is 1 + 1?</p>',
            'has_question': 'yes',
            'ai_use_question': True,
        })
        if not self.env['aps.teacher'].search([
            ('partner_id', '=', self.env.user.partner_id.id),
        ], limit=1):
            self.env['aps.teacher'].create({
                'partner_id': self.env.user.partner_id.id,
            })
        submission = self._create_submissions(1)
        model = self._create_batch_model()
        run_model = self.env['aps.ai.run']

        with patch.object(type(run_model), '_queue_background_processing', autospec=True):
            action = submission.action_batch_queue()

        run = run_model.search([('submission_id', '=', submission.id)], limit=1)
        self.assertEqual(action['tag'], 'display_notification')
        self.assertEqual(action['params']['run_id'], run.id)
        self.assertEqual(run.state, 'queued')
        self.assertTrue(run.batch_requested)
        self.assertEqual(run.batch_model_id, model)
        self.assertEqual(run.request_origin, 'manual')

    def test_batch_queue_accepts_image_submission_with_vision_model(self):
        self.resource.write({
            'question': '<p>What is shown?</p>',
            'has_question': 'yes',
            'ai_use_question': True,
        })
        if not self.env['aps.teacher'].search([
            ('partner_id', '=', self.env.user.partner_id.id),
        ], limit=1):
            self.env['aps.teacher'].create({
                'partner_id': self.env.user.partner_id.id,
            })
        submission = self._create_submissions(1)
        submission.answer = (
            '<p>My answer is in this picture.</p>'
            '<p><img src="/web/image/1"></p>'
        )
        text_model = self._create_batch_model()
        vision_model = self.env['aps.ai.model'].create({
            'name': 'Vision batch marking test model',
            'model_key': 'test/vision-batch-marking',
            'provider_id': text_model.provider_id.id,
            'supports_batch': True,
            'supports_vision': True,
            'priority': text_model.priority + 1,
        })

        with patch.object(type(self.env['aps.ai.run']), '_queue_background_processing', autospec=True):
            action = submission.action_batch_queue()

        run = self.env['aps.ai.run'].browse(action['params']['run_id'])
        self.assertTrue(run.batch_requested)
        self.assertEqual(run.batch_model_id, vision_model)

    def _create_failed_batch_retry_case(self):
        self.resource.write({
            'question': '<p>What is 1 + 1?</p>',
            'has_question': 'yes',
            'ai_use_question': True,
        })
        requester = self.env['res.users'].sudo().create({
            'name': 'Batch Retry Requester',
            'login': 'batch-retry-requester',
            'active': True,
            'groups_id': [(6, 0, [self.env.ref('base.group_system').id])],
        })
        if not self.env['aps.teacher'].search([
            ('partner_id', '=', requester.partner_id.id),
        ], limit=1):
            self.env['aps.teacher'].create({
                'partner_id': requester.partner_id.id,
            })
        submission = self._create_submissions(1)
        model = self._create_batch_model()
        run = self.env['aps.ai.run'].create({
            'submission_id': submission.id,
            'requested_by_id': requester.id,
            'state': 'failed',
            'batch_requested': True,
            'batch_model_id': model.id,
            'batch_input_fingerprint': submission._get_ai_batch_marking_fingerprint(model),
        })
        batch = self.env['aps.ai.batch'].create({
            'provider_id': model.provider_id.id,
            'model_id': model.id,
            'model_key': model.model_key,
            'endpoint': '/v1/chat/completions',
            'state': 'failed',
            'retryable': True,
            'request_count': 1,
        })
        call_log = model._create_call_log(
            request_type='submission_feedback',
            endpoint='https://openrouter.ai/api/v1/chat/completions',
            request_payload='{"messages":[]}',
            response_text=False,
            prompt_tokens=0,
            completion_tokens=0,
            estimated_cost=0.0,
            duration_ms=0,
            related_record=submission,
            state='error',
        )
        call_log.write({
            'batch_id': batch.id,
            'batch_custom_id': 'request-retry-test',
            'batch_run_model': run._name,
            'batch_run_id': run.id,
            'batch_disposition': 'error',
        })
        return submission, run, batch, call_log

    def test_failed_batch_retry_creates_fresh_run_and_preserves_audit(self):
        submission, failed_run, batch, failed_log = self._create_failed_batch_retry_case()
        self.assertTrue(failed_run._is_batch_request_current())
        self.assertEqual(failed_log.batch_run_model, failed_run._name)
        self.assertEqual(failed_log.batch_run_id, failed_run.id)
        self.assertEqual(submission.state, 'submitted')
        self.assertTrue(failed_run.batch_model_id)
        self.assertTrue(failed_run.requested_by_id.active)
        self.assertEqual(batch.retryable_call_count, 1)
        self.assertFalse(self.env['aps.ai.run'].search([
            ('submission_id', '=', submission.id),
            ('processor_key', '=', 'standard'),
            ('state', 'in', ('queued', 'running', 'awaiting_batch')),
        ]))

        with patch.object(type(failed_run), '_queue_background_processing', autospec=True):
            action = batch.action_retry_failed()

        self.assertEqual(action['params']['type'], 'success')
        retried_runs = self.env['aps.ai.run'].search([
            ('submission_id', '=', submission.id),
            ('id', '!=', failed_run.id),
        ])
        self.assertEqual(len(retried_runs), 1)
        retried_run = retried_runs
        self.assertNotEqual(retried_run, failed_run)
        self.assertEqual(retried_run.state, 'queued')
        self.assertTrue(retried_run.batch_requested)
        self.assertEqual(failed_run.state, 'failed')
        self.assertEqual(batch.state, 'failed')
        self.assertEqual(failed_log.state, 'error')
        self.assertEqual(failed_log.batch_id, batch)
        self.assertEqual(failed_log.batch_disposition, 'retry_queued')
        self.assertEqual(batch.retryable_call_count, 0)

    def test_failed_batch_retry_skips_changed_submission(self):
        submission, failed_run, batch, failed_log = self._create_failed_batch_retry_case()
        submission.write({'answer': '<p>Changed after the failed request.</p>'})

        action = batch.action_retry_failed()

        self.assertEqual(action['params']['type'], 'warning')
        self.assertEqual(failed_run.state, 'failed')
        self.assertEqual(batch.state, 'failed')
        self.assertEqual(failed_log.state, 'error')
        self.assertEqual(failed_log.batch_disposition, 'ignored_stale')
        self.assertEqual(batch.retryable_call_count, 0)
        self.assertEqual(
            self.env['aps.ai.run'].search_count([('submission_id', '=', submission.id)]),
            1,
        )

    def test_batch_result_resumes_run_only_when_submission_is_unchanged(self):
        submission = self._create_submissions(1)
        model = self._create_batch_model()
        fingerprint = submission._get_ai_batch_marking_fingerprint(model)
        run = self.env['aps.ai.run'].create({
            'submission_id': submission.id,
            'requested_by_id': self.env.user.id,
            'state': 'awaiting_batch',
            'batch_requested': True,
            'batch_model_id': model.id,
            'batch_input_fingerprint': fingerprint,
        })
        call_log = self._create_batch_success_log(model, run.id)
        run.write({'batch_waiting_log_id': call_log.id})

        with patch.object(type(run), '_queue_background_processing', autospec=True) as enqueue:
            self.assertTrue(run._on_ai_batch_result_received(call_log))

        self.assertEqual(run.state, 'queued')
        enqueue.assert_called_once_with(run)

    def test_stale_batch_result_is_retained_but_not_resumed(self):
        submission = self._create_submissions(1)
        model = self._create_batch_model()
        fingerprint = submission._get_ai_batch_marking_fingerprint(model)
        run = self.env['aps.ai.run'].create({
            'submission_id': submission.id,
            'requested_by_id': self.env.user.id,
            'state': 'awaiting_batch',
            'batch_requested': True,
            'batch_model_id': model.id,
            'batch_input_fingerprint': fingerprint,
        })
        call_log = self._create_batch_success_log(model, run.id)
        run.write({'batch_waiting_log_id': call_log.id})
        submission.write({'answer': '<p>Changed after the request.</p>'})

        with patch.object(type(run), '_queue_background_processing', autospec=True) as enqueue:
            self.assertFalse(run._on_ai_batch_result_received(call_log))

        self.assertEqual(run.state, 'skipped')
        self.assertEqual(call_log.state, 'success')
        self.assertEqual(call_log.batch_disposition, 'ignored_stale')
        enqueue.assert_not_called()

    def test_superseding_batch_run_retains_submitted_result_for_audit(self):
        submission = self._create_submissions(1)
        model = self._create_batch_model()
        run = self.env['aps.ai.run'].create({
            'submission_id': submission.id,
            'requested_by_id': self.env.user.id,
            'state': 'awaiting_batch',
            'batch_requested': True,
            'batch_model_id': model.id,
            'batch_input_fingerprint': submission._get_ai_batch_marking_fingerprint(model),
        })
        call_log = self._create_batch_success_log(model, run.id)
        run.write({'batch_waiting_log_id': call_log.id})

        run._supersede_batch_run()

        self.assertEqual(run.state, 'skipped')
        self.assertEqual(call_log.state, 'success')
        self.assertEqual(call_log.batch_disposition, 'ignored_superseded')

    def test_immediate_marking_cancels_batch_request_before_dispatch(self):
        if not self.env['aps.teacher'].search([
            ('partner_id', '=', self.env.user.partner_id.id),
        ], limit=1):
            self.env['aps.teacher'].create({
                'partner_id': self.env.user.partner_id.id,
            })
        submission = self._create_submissions(1)
        model = self._create_batch_model()
        batch_run, call_log = self._create_active_batch_run(
            submission,
            model,
            'batch_queued',
        )
        run_model = self.env['aps.ai.run']

        with patch.object(type(run_model), '_queue_background_processing', autospec=True):
            submission.action_start_mark_with_ai()

        self.assertEqual(batch_run.state, 'skipped')
        self.assertEqual(call_log.state, 'cancelled')
        self.assertEqual(call_log.batch_disposition, 'cancelled')
        self.assertFalse(call_log.batch_request_payload)
        self.assertFalse(submission.ai_processing_run_id.batch_requested)

    def test_immediate_marking_ignores_already_submitted_batch_result(self):
        if not self.env['aps.teacher'].search([
            ('partner_id', '=', self.env.user.partner_id.id),
        ], limit=1):
            self.env['aps.teacher'].create({
                'partner_id': self.env.user.partner_id.id,
            })
        submission = self._create_submissions(1)
        model = self._create_batch_model()
        batch_run, call_log = self._create_active_batch_run(
            submission,
            model,
            'batch_submitted',
        )
        run_model = self.env['aps.ai.run']

        with patch.object(type(run_model), '_queue_background_processing', autospec=True):
            submission.action_start_mark_with_ai()

        self.assertEqual(batch_run.state, 'skipped')
        self.assertEqual(call_log.state, 'batch_submitted')
        self.assertEqual(call_log.batch_disposition, 'ignored_superseded')
        self.assertFalse(submission.ai_processing_run_id.batch_requested)

    def test_submission_status_reports_batch_provider_wait(self):
        self.resource.ai_action = 'mark_scanned_exam'
        submission = self._create_submissions(1)
        model = self._create_batch_model()
        run = self.env['aps.ai.run'].create({
            'submission_id': submission.id,
            'requested_by_id': self.env.user.id,
            'state': 'awaiting_batch',
            'batch_requested': True,
            'batch_model_id': model.id,
            'batch_input_fingerprint': submission._get_ai_batch_marking_fingerprint(model),
        })
        call_log = self._create_batch_success_log(model, run.id)
        call_log.write({'state': 'batch_submitted'})
        run.write({'batch_waiting_log_id': call_log.id})
        submission.ai_processing_run_id = run

        self.assertEqual(
            submission.ai_processing_status,
            'Submitted to an AI batch; waiting for results.',
        )

    def test_submission_status_marks_run_failures_as_errors(self):
        self.resource.ai_action = 'mark_scanned_exam'
        submission = self._create_submissions(1)
        run = self.env['aps.ai.run'].create({
            'submission_id': submission.id,
            'requested_by_id': self.env.user.id,
            'state': 'failed',
            'error_message': 'No embedded images were found.',
        })
        submission.ai_processing_run_id = run

        self.assertTrue(submission.ai_processing_status_error)
        self.assertEqual(
            submission.ai_processing_status,
            'AI processing failed: No embedded images were found.',
        )

    def test_run_fails_before_dispatch_when_question_and_model_answer_are_image_only(self):
        resource = self.env['aps.resources'].create({
            'name': 'Image-only marking context',
            'ai_action': 'mark_submission_use_answer',
            'question': '<p><img src="/web/image/101/question.png"></p>',
            'ai_use_question': True,
            'answer': (
                '<p>Do not penalise the answer for spelling and grammar mistakes as long as '
                'the meaning can still be understood.</p>'
                '<p><img src="/web/image/102/model-answer.png"></p>'
            ),
        })
        resource.write({'has_question': 'yes'})
        student = self.env['res.partner'].create({
            'name': 'Image Context Student',
            'is_student': True,
        })
        task = self.env['aps.resource.task'].create({
            'resource_id': resource.id,
            'student_id': student.id,
        })
        submission = self.env['aps.resource.submission'].create({
            'task_id': task.id,
            'answer': '<p>Student response text.</p>',
            'question': '<p><img src="/web/image/101/question.png"></p>',
            'state': 'submitted',
        })
        run = self.env['aps.ai.run'].create({
            'submission_id': submission.id,
            'requested_by_id': self.env.user.id,
        })

        run._on_ai_queue_run_start()

        self.assertEqual(run.state, 'failed')
        self.assertIn('Student Answer: provided', run.error_message)
        self.assertIn(
            'Model Answer: Content absent [Image only present; image inclusion prompt inactive]',
            run.error_message,
        )

    def test_submission_ocr_pending_blocks_automatic_marking_queue(self):
        ocr_tag = self.env['aps.resource.tags'].create({'name': 'OCR Required'})
        resource = self.env['aps.resources'].create({
            'name': 'OCR-gated automatic marking',
            'ai_action': 'mark_submission',
            'tag_ids': [(6, 0, [ocr_tag.id])],
        })
        student = self.env['res.partner'].create({
            'name': 'OCR-gated AI Queue Student',
            'is_student': True,
        })
        task = self.env['aps.resource.task'].create({
            'resource_id': resource.id,
            'student_id': student.id,
        })
        submission = self.env['aps.resource.submission'].create({
            'task_id': task.id,
            'answer': '<p><img src="/web/image/201/answer.png"></p>',
            'state': 'submitted',
        })

        submission.cron_process_auto_ai_marking()

        ocr_runs = self.env['aps.ai.run'].search([
            ('submission_id', '=', submission.id),
            ('processor_key', '=', 'submission_ocr'),
        ])
        marking_runs = self.env['aps.ai.run'].search([
            ('submission_id', '=', submission.id),
            ('processor_key', '=', 'standard'),
        ])
        self.assertEqual(len(ocr_runs), 1)
        self.assertFalse(marking_runs)
        self.assertEqual(submission.submission_ocr_state, 'pending')

    def test_already_queued_marking_run_stops_while_submission_ocr_pending(self):
        ocr_tag = self.env['aps.resource.tags'].create({'name': 'OCR Required'})
        resource = self.env['aps.resources'].create({
            'name': 'Pending OCR marking guard',
            'ai_action': 'mark_submission',
            'tag_ids': [(6, 0, [ocr_tag.id])],
        })
        student = self.env['res.partner'].create({
            'name': 'Pending OCR Run Student',
            'is_student': True,
        })
        task = self.env['aps.resource.task'].create({
            'resource_id': resource.id,
            'student_id': student.id,
        })
        submission = self.env['aps.resource.submission'].create({
            'task_id': task.id,
            'answer': '<p><img src="/web/image/202/answer.png"></p>',
            'state': 'submitted',
        })
        run = self.env['aps.ai.run'].create({
            'submission_id': submission.id,
            'requested_by_id': self.env.user.id,
            'request_origin': 'automatic',
            'attempt_number': 1,
            'state': 'queued',
        })

        run._on_ai_queue_run_start()

        self.assertEqual(run.state, 'failed')
        self.assertEqual(submission.ai_auto_mark_state, 'pending')
        self.assertIn(
            'Question: Content absent [Image only present; image inclusion prompt inactive]',
            run.error_message,
        )
        self.assertIn('AI marking was not sent', submission.feedback)

    def test_text_in_either_marking_context_field_allows_preflight(self):
        resource = self.env['aps.resources'].create({
            'name': 'Text marking context',
            'ai_action': 'mark_submission',
            'question': '<p><img src="/web/image/101/question.png"></p>',
            'answer': '<p>Use the marking rubric below.</p>',
            'ai_use_question': True,
            'ai_use_model_answer': True,
        })
        resource.write({'has_question': 'yes'})
        student = self.env['res.partner'].create({
            'name': 'Text Context Student',
            'is_student': True,
        })
        task = self.env['aps.resource.task'].create({
            'resource_id': resource.id,
            'student_id': student.id,
        })
        submission = self.env['aps.resource.submission'].create({
            'task_id': task.id,
            'answer': '<p>Student response text.</p>',
            'question': '<p><img src="/web/image/101/question.png"></p>',
            'state': 'submitted',
        })

        self.assertFalse(submission._get_ai_marking_content_preflight())

    def test_model_answer_image_is_usable_when_image_prompt_is_active(self):
        include_model_answer_images = self.env['ai_prompts'].create({
            'prompt_name': 'Include Model Answer Images',
            'prompt': 'Include model answer images.',
            'enabled': True,
            'always_include': True,
        })
        resource = self.env['aps.resources'].create({
            'name': 'Image rubric with image prompt',
            'ai_action': 'mark_submission_use_answer',
            'answer': (
                '<p>Do not penalise the answer for spelling and grammar mistakes as long as '
                'the meaning can still be understood.</p>'
                '<p><img src="/web/image/102/model-answer.png"></p>'
            ),
            'ai_prompt_ids': [(6, 0, [include_model_answer_images.id])],
        })
        student = self.env['res.partner'].create({
            'name': 'Image Rubric Student',
            'is_student': True,
        })
        task = self.env['aps.resource.task'].create({
            'resource_id': resource.id,
            'student_id': student.id,
        })
        submission = self.env['aps.resource.submission'].create({
            'task_id': task.id,
            'answer': '<p>Student response text.</p>',
            'state': 'submitted',
        })

        self.assertIn(
            include_model_answer_images,
            resource.ai_active_prompts,
        )
        self.assertFalse(submission._get_ai_marking_content_preflight())
        context = submission._build_ai_feedback_ctx()
        self.assertIn('Include Model Answer Images', context['image_prompt_names'])
        self.assertEqual(context['image_sources']['model_answer'], resource.answer)
        self.assertTrue(self.env['aps.ai.model']._feedback_context_requires_vision(context))

    def test_prompt_preview_redacts_image_bytes_and_shows_their_size(self):
        image_bytes = b'\x89PNG\r\nimage-content'
        image_url = 'data:image/png;base64,%s' % base64.b64encode(image_bytes).decode('ascii')

        preview = self.env['aps.resources']._format_ai_image_preview({
            'type': 'image_url',
            'image_url': {'url': image_url},
        })

        self.assertEqual(preview, '[Image include-%s bytes]' % format(len(image_bytes), ','))
        self.assertNotIn(image_url, preview)

    def test_model_answer_image_without_image_prompt_still_fails_preflight(self):
        resource = self.env['aps.resources'].create({
            'name': 'Image rubric without image prompt',
            'ai_action': 'mark_submission_use_answer',
            'answer': (
                '<p>Do not penalise the answer for spelling and grammar mistakes as long as '
                'the meaning can still be understood.</p>'
                '<p><img src="/web/image/102/model-answer.png"></p>'
            ),
        })
        student = self.env['res.partner'].create({
            'name': 'Image Rubric No Prompt Student',
            'is_student': True,
        })
        task = self.env['aps.resource.task'].create({
            'resource_id': resource.id,
            'student_id': student.id,
        })
        submission = self.env['aps.resource.submission'].create({
            'task_id': task.id,
            'answer': '<p>Student response text.</p>',
            'state': 'submitted',
        })

        preflight = submission._get_ai_marking_content_preflight()

        self.assertTrue(preflight)
        self.assertIn('Model Answer: Content absent [Image only present; image inclusion prompt inactive]', preflight['error_text'])

    def test_generic_spelling_reminder_does_not_count_as_model_answer(self):
        self.assertEqual(
            self.env['aps.resource.submission']._get_ai_context_content_status(
                '<p>* Do not penalise the answer for spelling and grammar mistakes as long as '
                'the meaning can still be understood.</p><img src="/web/image/102/model-answer.png">'
            ),
            'image_only',
        )