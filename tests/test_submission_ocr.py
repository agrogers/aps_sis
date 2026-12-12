import importlib.util
from pathlib import Path
from unittest.mock import MagicMock, patch

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase


MODULE_DIR = Path(__file__).resolve().parents[1]


def load_ocr_tag_migration():
    path = MODULE_DIR / 'migrations' / '18.0.1.0.87' / 'post-migration.py'
    spec = importlib.util.spec_from_file_location('aps_sis_ocr_tag_migration', path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


class TestSubmissionOcr(TransactionCase):
    def setUp(self):
        super().setUp()
        self.student = self.env['res.partner'].create({
            'name': 'OCR Test Student',
            'is_student': True,
        })
        self.ocr_tag = self.env['aps.resource.tags'].create({
            'name': 'OCR Required',
        })
        self.resource = self.env['aps.resources'].create({
            'name': 'OCR Test Resource',
            'tag_ids': [(6, 0, [self.ocr_tag.id])],
        })
        task = self.env['aps.resource.task'].create({
            'resource_id': self.resource.id,
            'student_id': self.student.id,
        })
        self.submission = self.env['aps.resource.submission'].create({
            'task_id': task.id,
        })

    def test_migration_renames_existing_primary_ocr_tag(self):
        tag = self.env['aps.resource.tags'].create({
            'name': 'OCR Required Primary',
        })
        self.resource.write({'tag_ids': [(4, tag.id)]})
        self.env.flush_all()

        load_ocr_tag_migration().migrate(self.env.cr, '18.0.1.0.86')

        tag.invalidate_recordset(['name'])
        self.assertEqual(tag.name, 'OCR Required Visible')
        self.assertIn(tag, self.resource.tag_ids)

    def test_targeted_feedback_write_adds_primary_ocr_tag_and_preserves_existing_tags(self):
        primary_tag = self.env['aps.resource.tags'].create({
            'name': 'OCR Required Visible',
        })
        existing_tag = self.env['aps.resource.tags'].create({
            'name': 'Existing Resource Tag',
        })
        self.resource.write({'tag_ids': [(4, existing_tag.id)]})

        self.resource.write({'ai_targeted_feedback': True})

        self.assertIn(primary_tag, self.resource.tag_ids)
        self.assertIn(existing_tag, self.resource.tag_ids)

    def test_targeted_feedback_onchange_updates_tags_immediately(self):
        primary_tag = self.env['aps.resource.tags'].create({
            'name': 'OCR Required Visible',
        })
        resource = self.env['aps.resources'].new({'ai_targeted_feedback': True})

        resource._onchange_ai_targeted_feedback_add_ocr_tag()

        self.assertIn('OCR Required Visible', resource.tag_ids.mapped('name'))

    def test_targeted_feedback_create_adds_missing_primary_ocr_tag(self):
        resource = self.env['aps.resources'].create({
            'name': 'Targeted Feedback Resource',
            'ai_targeted_feedback': True,
        })

        primary_tag = self.env['aps.resource.tags'].search([
            ('name', '=ilike', 'OCR Required Visible'),
        ], limit=1)
        self.assertTrue(primary_tag)
        self.assertIn(primary_tag, resource.tag_ids)

    def test_image_only_answer_is_queued_without_running_ocr_in_request(self):
        answer = '<p><img src="/web/image/123/answer.png"></p>'
        with (
            patch.object(
                type(self.submission),
                '_ocr_ai_answer_images',
                autospec=True,
                return_value='A sentence\ncontinued on this line.\n\nA new paragraph.',
            ) as ocr,
        ):
            self.submission.write({'answer': answer})

        ocr.assert_not_called()
        self.assertEqual(self.submission.submission_ocr_state, 'pending')
        self.assertEqual(self.submission.answer, answer)
        run = self.submission.submission_ocr_run_id
        self.assertTrue(run)
        self.assertEqual(run.processor_key, 'submission_ocr')
        self.assertEqual(run.state, 'queued')

    def test_submission_ocr_uses_standard_model_when_resource_selects_batch_only_model(self):
        provider = self.env['aps.ai.provider'].create({
            'name': 'Submission OCR model provider',
            'api_base_url': 'https://example.invalid',
            'enabled': True,
        })
        standard_model = self.env['aps.ai.model'].create({
            'name': 'Standard OCR model',
            'model_key': 'test/standard-ocr',
            'provider_id': provider.id,
            'enabled': True,
            'supports_vision': True,
            'supports_ocr': True,
        })
        batch_model = self.env['aps.ai.model'].create({
            'name': 'Batch-only OCR model',
            'model_key': 'test/batch-ocr:batch',
            'provider_id': provider.id,
            'enabled': True,
            'supports_vision': True,
            'supports_ocr': True,
            'supports_batch': True,
        })
        self.resource.write({'ai_model_id': batch_model.id})

        for field_name in ('ai_model_id', 'ai_model_ids'):
            domain = self.env['aps.resources']._fields[field_name].domain
            selectable_models = self.env['aps.ai.model'].search(domain)
            self.assertIn(standard_model, selectable_models)
            self.assertNotIn(batch_model, selectable_models)

        with (
            patch.object(
                type(self.submission),
                '_get_submission_image_bytes',
                return_value=(b'image-bytes', 'image/png'),
            ),
            patch.object(
                type(batch_model),
                '_execute_logged_router_call',
                autospec=True,
                return_value={'response_json': {}},
            ) as execute_call,
            patch.object(
                type(batch_model),
                '_extract_message_content',
                autospec=True,
                return_value='Transcribed answer.',
            ),
        ):
            result = self.submission._ocr_ai_answer_images(
                ['<img src="/web/image/123/answer.png">'],
                model_id=batch_model.id,
            )

        self.assertEqual(result, 'Transcribed answer.')
        self.assertEqual(execute_call.call_args.args[0], standard_model)
        self.assertEqual(execute_call.call_args.args[1]['model'], standard_model.model_key)

    def test_mark_with_ai_queues_ocr_for_an_existing_tagged_image_answer(self):
        primary_tag = self.env['aps.resource.tags'].create({
            'name': 'OCR Required Visible',
        })
        self.resource.write({
            'ai_action': 'mark_submission',
            'tag_ids': [(5, 0, 0)],
        })
        self.submission.write({
            'answer': '<p><img src="/web/image/123/answer.png"></p>',
        })
        self.assertEqual(self.submission.submission_ocr_state, 'not_required')

        self.resource.write({'tag_ids': [(6, 0, [primary_tag.id])]})
        with patch.object(type(self.submission), '_get_current_faculty', return_value=True):
            result = self.submission.action_start_mark_with_ai()

        self.assertEqual(result['tag'], 'display_notification')
        self.assertEqual(result['params']['title'], 'OCR Queued')
        self.assertEqual(self.submission.submission_ocr_state, 'pending')
        self.assertEqual(self.submission.submission_ocr_run_id.state, 'queued')
        self.assertFalse(self.env['aps.ai.run'].search([
            ('submission_id', '=', self.submission.id),
            ('processor_key', '=', 'standard'),
        ]))

    def test_changed_answer_skips_old_queued_ocr_run(self):
        self.submission.write({
            'answer': '<p><img src="/web/image/123/first-answer.png"></p>',
        })
        old_run = self.submission.submission_ocr_run_id
        self.submission.write({
            'answer': '<p><img src="/web/image/124/updated-answer.png"></p>',
        })
        current_run = self.submission.submission_ocr_run_id

        old_run._on_ai_queue_run_start()

        self.assertNotEqual(old_run, current_run)
        self.assertEqual(old_run.state, 'skipped')
        self.assertEqual(old_run.status_message, 'Skipped because the answer changed.')
        self.assertFalse(old_run.error_message)
        self.assertEqual(current_run.state, 'queued')
        self.assertTrue(old_run._serialize_status()['is_terminal'])

    def test_changed_answer_during_ocr_processing_skips_old_run(self):
        self.submission.write({
            'answer': '<p><img src="/web/image/123/first-answer.png"></p>',
        })
        old_run = self.submission.submission_ocr_run_id

        def change_answer(submission, expected_fingerprint=None):
            submission.write({
                'answer': '<p><img src="/web/image/124/updated-answer.png"></p>',
            })
            return False

        with (
            patch.object(
                type(self.submission),
                '_process_answer_image_ocr',
                autospec=True,
                side_effect=change_answer,
            ) as process_ocr,
            patch.object(
                old_run,
                '_write_progress',
                side_effect=lambda values: old_run.write(values),
            ),
        ):
            old_run._process_submission_ocr_background()

        process_ocr.assert_called_once()
        self.assertEqual(old_run.state, 'skipped')
        self.assertEqual(old_run.status_message, 'Skipped because the answer changed.')
        self.assertFalse(old_run.error_message)
        self.assertEqual(self.submission.submission_ocr_run_id.state, 'queued')

    def test_background_ocr_appends_text_and_notifies(self):
        answer = '<p><img src="/web/image/123/answer.png"></p>'
        self.submission.write({'answer': answer})
        run = self.submission.submission_ocr_run_id
        with (
            patch.object(
                type(self.submission),
                '_ocr_ai_answer_images',
                autospec=True,
                return_value='A sentence\ncontinued on this line.\n\nA new paragraph.',
            ) as ocr,
            patch.object(
                type(self.submission),
                '_send_submission_ocr_dm',
                autospec=True,
            ) as notify,
            patch.object(run, '_write_progress', side_effect=lambda values: run.write(values)),
        ):
            run._process_submission_ocr_background()

        ocr.assert_called_once()
        notify.assert_called_once_with(self.submission)
        self.assertEqual(self.submission.submission_ocr_state, 'succeeded')
        self.assertEqual(run.state, 'completed')
        self.assertIn(
            '<details><summary>OCR Text</summary>',
            self.submission.answer,
        )
        self.assertIn(
            '<p>A sentence continued on this line.</p><p>A new paragraph.</p>',
            self.submission.answer,
        )
        self.assertLess(
            self.submission.answer.index('</p>'),
            self.submission.answer.index('<details><summary>OCR Text</summary>'),
        )

    def test_primary_ocr_inserts_visible_text_at_top_and_tracks_new_images(self):
        primary_tag = self.env['aps.resource.tags'].create({
            'name': 'OCR Required Visible',
        })
        self.resource.write({'tag_ids': [(6, 0, [primary_tag.id])]})
        first_image = '<p><img src="/web/image/123/first.png"></p>'
        second_image = '<p><img src="/web/image/124/second.png"></p>'
        self.submission.write({'answer': first_image + second_image})
        first_run = self.submission.submission_ocr_run_id

        with (
            patch.object(
                type(self.submission),
                '_ocr_ai_answer_images',
                autospec=True,
                side_effect=['First page text.', 'Second page text.'],
            ) as ocr,
            patch.object(type(self.submission), '_send_submission_ocr_dm', autospec=True),
            patch.object(first_run, '_write_progress', side_effect=lambda values: first_run.write(values)),
        ):
            first_run._process_submission_ocr_background()

        self.assertEqual(ocr.call_count, 2)
        first_answer = self.submission.answer
        self.assertTrue(first_answer.startswith(
            '<div class="aps-submission-ocr-primary aps-submission-ocr-image-'
        ))
        self.assertNotIn('<details>', first_answer)
        self.assertIn('First page text.', first_answer)
        self.assertIn('Second page text.', first_answer)
        self.assertIn(first_image, first_answer)
        self.assertIn(second_image, first_answer)
        self.assertEqual(
            self.submission._get_pending_submission_ocr_image_matches(first_answer),
            [],
        )

        third_image = '<p><img src="/web/image/125/third.png"></p>'
        self.submission.write({'answer': first_answer + third_image})
        second_run = self.submission.submission_ocr_run_id
        with (
            patch.object(
                type(self.submission),
                '_ocr_ai_answer_images',
                autospec=True,
                return_value='Third page text.',
            ) as ocr,
            patch.object(type(self.submission), '_send_submission_ocr_dm', autospec=True),
            patch.object(second_run, '_write_progress', side_effect=lambda values: second_run.write(values)),
        ):
            second_run._process_submission_ocr_background()

        ocr.assert_called_once()
        self.assertEqual(ocr.call_args.args[1], ['<img src="/web/image/125/third.png">'])
        self.assertIn('Third page text.', self.submission.answer)
        self.assertIn(first_image, self.submission.answer)
        self.assertIn(second_image, self.submission.answer)
        self.assertIn(third_image, self.submission.answer)
        self.assertLess(
            self.submission.answer.index('First page text.'),
            self.submission.answer.index('Second page text.'),
        )
        self.assertLess(
            self.submission.answer.index('Second page text.'),
            self.submission.answer.index('Third page text.'),
        )
        self.assertEqual(
            self.submission._get_pending_submission_ocr_image_matches(self.submission.answer),
            [],
        )

    def test_primary_ocr_marking_context_uses_text_without_images(self):
        primary_tag = self.env['aps.resource.tags'].create({
            'name': 'OCR Required Visible',
        })
        self.resource.write({'tag_ids': [(6, 0, [primary_tag.id])]})
        image = '<p><img src="/web/image/123/answer.png"></p>'
        self.submission.write({'answer': image})
        run = self.submission.submission_ocr_run_id
        with (
            patch.object(
                type(self.submission),
                '_ocr_ai_answer_images',
                autospec=True,
                return_value='Recognized student answer.',
            ),
            patch.object(type(self.submission), '_send_submission_ocr_dm', autospec=True),
            patch.object(run, '_write_progress', side_effect=lambda values: run.write(values)),
        ):
            run._process_submission_ocr_background()

        with patch.object(
            type(self.resource),
            '_build_ai_feedback_ctx',
            autospec=True,
            return_value={},
        ) as build_context:
            self.submission._build_ai_feedback_ctx()

        marking_answer = build_context.call_args.kwargs['student_answer_html']
        self.assertNotIn('<img', marking_answer)
        self.assertIn('Recognized student answer.', marking_answer)
        self.assertIn(image, self.submission.answer)

    def test_ocr_completion_dm_links_to_submission(self):
        channel = MagicMock()
        record_url = 'https://odoo.example/web#id=123&model=aps.resource.submission'
        with (
            patch.object(type(self.submission), '_get_submission_url', return_value=record_url),
            patch.object(
                type(self.env['discuss.channel']),
                'channel_get',
                return_value=channel,
            ),
        ):
            self.submission._send_submission_ocr_dm()

        body = channel.with_context.return_value.message_post.call_args.kwargs['body']
        self.assertIn('href="https://odoo.example/web#id=123&amp;model=aps.resource.submission"', str(body))
        self.assertIn(str(self.submission.display_name), str(body))

    def test_primary_ocr_completion_dm_points_to_top_of_answer(self):
        primary_tag = self.env['aps.resource.tags'].create({
            'name': 'OCR Required Visible',
        })
        self.resource.write({'tag_ids': [(6, 0, [primary_tag.id])]})
        channel = MagicMock()
        with (
            patch.object(type(self.submission), '_get_submission_url', return_value='https://odoo.example/submission'),
            patch.object(
                type(self.env['discuss.channel']),
                'channel_get',
                return_value=channel,
            ),
        ):
            self.submission._send_submission_ocr_dm()

        body = channel.with_context.return_value.message_post.call_args.kwargs['body']
        self.assertIn('at the top of your answer', str(body))
        self.assertNotIn('under each image', str(body))

    def test_mixed_text_and_images_processes_only_pages_without_ocr_details(self):
        first_image = '<p><img src="/web/content/101?download=false"></p>'
        second_image = '<p><img src="/web/content/102?download=false"></p>'
        self.submission.write({
            'answer': '<p>Typed instructions.</p>%s%s' % (first_image, second_image),
        })
        first_run = self.submission.submission_ocr_run_id
        with (
            patch.object(
                type(self.submission),
                '_ocr_ai_answer_images',
                autospec=True,
                side_effect=['First page text.', 'Second page text.'],
            ) as ocr,
            patch.object(type(self.submission), '_send_submission_ocr_dm', autospec=True),
            patch.object(first_run, '_write_progress', side_effect=lambda values: first_run.write(values)),
        ):
            first_run._process_submission_ocr_background()

        self.assertEqual(ocr.call_count, 2)
        answer_after_first_run = self.submission.answer
        first_details = self.submission._build_submission_text_version_html('First page text.')
        second_details = self.submission._build_submission_text_version_html('Second page text.')
        self.assertIn(first_image + first_details, answer_after_first_run)
        self.assertIn(second_image + second_details, answer_after_first_run)
        self.assertIn('<p>Typed instructions.</p>', answer_after_first_run)

        third_image = '<p><img src="/web/content/103?download=false"></p>'
        self.submission.write({'answer': answer_after_first_run + third_image})
        second_run = self.submission.submission_ocr_run_id
        with (
            patch.object(
                type(self.submission),
                '_ocr_ai_answer_images',
                autospec=True,
                return_value='Third page text.',
            ) as ocr,
            patch.object(type(self.submission), '_send_submission_ocr_dm', autospec=True),
            patch.object(second_run, '_write_progress', side_effect=lambda values: second_run.write(values)),
        ):
            second_run._process_submission_ocr_background()

        ocr.assert_called_once()
        self.assertEqual(ocr.call_args.args[1], ['<img src="/web/content/103?download=false">'])
        self.assertEqual(self.submission.answer.count('<summary>OCR Text</summary>'), 3)

    def test_background_ocr_error_is_recorded_without_crashing(self):
        self.submission.write({
            'answer': '<p><img src="/web/image/123/answer.png"></p>',
        })
        run = self.submission.submission_ocr_run_id
        with (
            patch.object(
                type(self.submission),
                '_ocr_ai_answer_images',
                autospec=True,
                side_effect=UserError('Only Odoo-hosted images can be OCR-transcribed for word counting.'),
            ),
            patch.object(run, '_write_progress', side_effect=lambda values: run.write(values)),
        ):
            run._process_submission_ocr_background()

        self.assertEqual(self.submission.submission_ocr_state, 'failed')
        self.assertEqual(
            self.submission.submission_ocr_error,
            'Only Odoo-hosted images can be OCR-transcribed for word counting.',
        )
        self.assertEqual(run.state, 'failed')

    def test_mixed_text_still_queues_ocr_but_missing_tag_does_not(self):
        with patch.object(
            type(self.submission),
            '_ocr_ai_answer_images',
            autospec=True,
        ) as ocr:
            self.resource.write({'tag_ids': [(5, 0, 0)]})
            self.submission.write({
                'answer': '<p><img src="/web/image/123/answer.png"></p>',
            })
            self.resource.write({'tag_ids': [(6, 0, [self.ocr_tag.id])]})
            self.submission.write({
                'answer': '<p>Typed text.</p><img src="/web/image/123/answer.png">',
            })

        ocr.assert_not_called()
        self.assertEqual(self.submission.submission_ocr_state, 'pending')
        self.assertTrue(self.submission.submission_ocr_run_id)

    def test_completion_and_manual_grade_are_deferred_until_ocr_attempt(self):
        self.submission.write({
            'answer': '<p><img src="/web/image/123/answer.png"></p>',
        })

        self.submission.write({'score': 4, 'feedback': '<p>Teacher feedback</p>', 'state': 'complete'})

        self.assertEqual(self.submission.state, 'submitted')
        self.assertNotEqual(self.submission.score, 4)
        self.assertEqual(self.submission.submission_ocr_deferred_actions['score'], 4)

        run = self.submission.submission_ocr_run_id
        with (
            patch.object(type(self.submission), '_ocr_ai_answer_images', autospec=True, return_value=''),
            patch.object(run, '_write_progress', side_effect=lambda values: run.write(values)),
        ):
            run._process_submission_ocr_background()

        self.assertEqual(self.submission.submission_ocr_state, 'failed')
        self.assertEqual(self.submission.state, 'complete')
        self.assertEqual(self.submission.score, 4)
        self.assertEqual(self.submission.feedback, '<p>Teacher feedback</p>')
        self.assertFalse(self.submission.submission_ocr_deferred_actions)

    def test_create_complete_image_submission_is_deferred(self):
        task = self.env['aps.resource.task'].create({
            'resource_id': self.resource.id,
            'student_id': self.student.id,
        })
        submission = self.env['aps.resource.submission'].create({
            'task_id': task.id,
            'answer': '<p>Typed note.</p><p><img src="/web/image/123/answer.png"></p>',
            'state': 'complete',
            'score': 3,
        })

        self.assertEqual(submission.state, 'submitted')
        self.assertNotEqual(submission.score, 3)
        self.assertEqual(submission.submission_ocr_deferred_actions['state'], 'complete')
        self.assertTrue(submission.submission_ocr_run_id)

    def test_faculty_can_retry_failed_ocr(self):
        self.submission.write({
            'answer': '<p><img src="/web/image/123/answer.png"></p>',
        })
        first_run = self.submission.submission_ocr_run_id
        self.submission.write({
            'submission_ocr_state': 'failed',
            'submission_ocr_error': 'No transcription returned.',
        })

        with patch.object(type(self.submission), '_get_current_faculty', return_value=True):
            result = self.submission.action_retry_submission_ocr()

        retry_run = self.submission.submission_ocr_run_id
        self.assertNotEqual(retry_run, first_run)
        self.assertEqual(retry_run.state, 'queued')
        self.assertEqual(self.submission.submission_ocr_state, 'pending')
        self.assertEqual(result['tag'], 'display_notification')

    def test_legacy_text_version_marks_preceding_images_as_processed(self):
        answer = (
            '<p><img src="/web/image/123/first.png"></p>'
            '<p><img src="/web/image/124/second.png"></p>'
            '<details><summary>Text Version</summary><p>Existing OCR.</p></details>'
        )

        self.assertEqual(
            self.submission._get_pending_submission_ocr_image_matches(answer),
            [],
        )
        pending = self.submission._get_pending_submission_ocr_image_matches(
            answer + '<p><img src="/web/image/125/third.png"></p>'
        )
        self.assertEqual(
            [image.group(0) for image in pending],
            ['<img src="/web/image/125/third.png">'],
        )

    def test_text_version_is_escaped_and_keeps_paragraphs(self):
        text_version = self.submission._build_submission_text_version_html(
            'First <word>\ncontinues here.\n\nSecond paragraph.'
        )

        self.assertEqual(
            text_version,
            '<details><summary>OCR Text</summary>'
            '<p>First &lt;word&gt; continues here.</p>'
            '<p>Second paragraph.</p></details>',
        )
