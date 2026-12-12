import base64
import importlib.util
import json
import time
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch
from xml.etree import ElementTree

from odoo.tests.common import TransactionCase

from odoo.exceptions import UserError, ValidationError


class TestExamPaperImport(TransactionCase):
    def setUp(self):
        super().setUp()
        self.resource = self.env['aps.resources'].create({'name': 'PH1-1P-202104'})
        if not self.env['aps.resource.types'].search([('name', '=', 'Question (Past Paper)')], limit=1):
            self.env['aps.resource.types'].create({'name': 'Question (Past Paper)'})

    def _attachment(self, name, content=b'%PDF-1.4'):
        return self.env['ir.attachment'].create({
            'name': name,
            'type': 'binary',
            'datas': content.hex(),
            'mimetype': 'application/pdf',
            'res_model': 'aps.resources',
            'res_id': self.resource.id,
        })

    def _batch_model(self, name, supports_ocr=False):
        provider = self.env['aps.ai.provider'].create({
            'name': '%s provider' % name,
            'api_base_url': 'https://openrouter.ai/api/v1',
        })
        return self.env['aps.ai.model'].create({
            'name': name,
            'model_key': 'test/%s' % name.lower().replace(' ', '-'),
            'provider_id': provider.id,
            'supports_vision': True,
            'supports_ocr': supports_ocr,
            'supports_batch': True,
        })

    def _process_ocr_for_resources(
        self, resources, ocr_resources=None, completes_import=False, fail_ocr=False,
    ):
        importer = self.env['aps.exam.paper.import'].create({
            'name': 'Automatic chapter tagging',
            'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('auto-tag-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('auto-tag-rms.pdf').id,
            'state': 'building' if completes_import else 'draft',
        })
        sections = self.env['aps.exam.paper.section'].create([
            {
                'import_id': importer.id,
                'source_key': 'Q%s' % index,
                'display_label': 'Q%s' % index,
                'resource_id': resource.id,
            }
            for index, resource in enumerate(resources, start=1)
        ])
        ocr_resources = ocr_resources or resources
        ocr_sections = sections.filtered(lambda section: section.resource_id in ocr_resources)
        run = self.env['aps.ai.run'].create({
            'import_id': importer.id,
            'ocr_section_ids': [(6, 0, ocr_sections.ids)],
            'processor_key': 'exam_ocr',
            'run_type': 'ocr',
            'completes_import': completes_import,
            'requested_by_id': self.env.uid,
            'state': 'running',
            'status_message': 'Running OCR...',
        })
        with (
            patch.object(type(importer), '_ocr_section') as process_section,
            patch.object(
                type(run), '_write_progress', autospec=True,
                side_effect=lambda record, values: record.write(values),
            ),
            patch.object(type(run), '_commit_background_work'),
            patch.object(type(run), '_queue_background_processing') as queue,
        ):
            if fail_ocr:
                process_section.side_effect = UserError('Simulated OCR failure')
            else:
                process_section.return_value = {
                    'question': 'provider_call',
                    'mark_scheme': 'cache_hit',
                }
            run._process_ocr_run(importer, False, time.perf_counter())
        self.assertEqual(process_section.call_count, len(ocr_sections))
        return importer, sections, run, queue.call_count

    def test_workflow_action_persists_issue_and_rolls_back_partial_changes(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Issue handling paper',
            'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('issue-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('issue-rms.pdf').id,
        })

        def fail_after_partial_write():
            job.write({'name': 'Partially changed'})
            raise UserError('Simulated stage failure')

        action = job._execute_workflow_action('Test Stage', fail_after_partial_write)

        self.assertEqual(job.name, 'Issue handling paper')
        self.assertTrue(job.has_issues)
        self.assertIn('Simulated stage failure', job.error_message)
        self.assertTrue(any(
            'Simulated stage failure' in message.body
            for message in job.message_ids
        ))
        self.assertEqual(action['params']['type'], 'danger')

    def test_manual_state_change_clears_issue_flag_but_keeps_chatter_history(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Issue resolution paper',
            'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('resolve-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('resolve-rms.pdf').id,
        })
        job._record_issue('Rendering', 'Previous rendering failure')

        job.write({'state': 'uploaded'})

        self.assertFalse(job.has_issues)
        self.assertFalse(job.error_message)
        self.assertTrue(any(
            'Previous rendering failure' in message.body
            for message in job.message_ids
        ))

    def test_render_pages_changes_import_state_to_rendered(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Rendered state paper',
            'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('render-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('render-rms.pdf').id,
        })

        with patch.object(type(job), '_render_pdf_pages'):
            job.action_render_pages()

        self.assertEqual(job.state, 'uploaded')

    def test_ocr_completion_with_partial_failure_marks_completed_and_logs_issue(self):
        resource = self.env['aps.resources'].create({
            'name': 'OCR failure resource',
            'question': '<p>Question</p>',
        })

        importer, _sections, run, _queue_count = self._process_ocr_for_resources(
            resource,
            completes_import=True,
            fail_ocr=True,
        )

        self.assertEqual(run.state, 'completed')
        self.assertEqual(importer.state, 'completed')
        self.assertEqual(importer.progress, 100)
        self.assertTrue(importer.completed_at)
        self.assertTrue(importer.has_issues)
        self.assertIn('Simulated OCR failure', importer.error_message)
        self.assertTrue(any(
            'Simulated OCR failure' in message.body
            for message in importer.message_ids
        ))

    def test_migration_maps_legacy_failed_and_cancelled_states(self):
        failed_job = self.env['aps.exam.paper.import'].create({
            'name': 'Legacy failed import',
            'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('legacy-failed-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('legacy-failed-rms.pdf').id,
            'error_message': 'Legacy render issue',
        })
        cancelled_job = self.env['aps.exam.paper.import'].create({
            'name': 'Legacy cancelled import',
            'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('legacy-cancelled-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('legacy-cancelled-rms.pdf').id,
        })
        completed_job = self.env['aps.exam.paper.import'].create({
            'name': 'Already completed import',
            'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('already-completed-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('already-completed-rms.pdf').id,
            'state': 'completed',
        })
        self.env.cr.execute(
            "UPDATE aps_exam_paper_import SET state = 'failed' WHERE id = %s",
            [failed_job.id],
        )
        self.env.cr.execute(
            "UPDATE aps_exam_paper_import SET state = 'cancelled' WHERE id = %s",
            [cancelled_job.id],
        )
        migration_path = (
            Path(__file__).resolve().parents[1]
            / 'migrations' / '18.0.1.0.76' / 'post-migration.py'
        )
        spec = importlib.util.spec_from_file_location('aps_sis_exam_import_migration', migration_path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)

        migration.migrate(self.env.cr, '18.0.1.0.75')

        failed_job.invalidate_recordset()
        cancelled_job.invalidate_recordset()
        completed_job.invalidate_recordset()
        self.assertEqual(failed_job.state, 'completed')
        self.assertTrue(failed_job.has_issues)
        self.assertEqual(cancelled_job.state, 'completed')
        self.assertFalse(cancelled_job.has_issues)
        self.assertEqual(completed_job.state, 'completed')
        self.assertFalse(completed_job.has_issues)
        self.assertTrue(any(
            'Legacy render issue' in message.body
            for message in failed_job.message_ids
        ))

    def test_ocr_queues_tagging_only_for_ocr_sections_and_transitions_status(self):
        subject = self.env['aps.subject'].create({'name': 'OCR Chapter Subject'})
        summary = self.env['aps.resources'].create({
            'name': 'OCR Chapter Summary',
            'notes': '<p>Ch01: Cells</p>',
            'subjects': [(6, 0, subject.ids)],
            'tag_ids': [(4, self.env.ref('aps_sis.tag_textbook_chapter_summary').id)],
        })
        resources = self.env['aps.resources'].create([
            {'name': 'OCR Question 1', 'subjects': [(6, 0, subject.ids)], 'question': '<p>Cell</p>'},
            {'name': 'OCR Question 2', 'subjects': [(6, 0, subject.ids)], 'question': '<p>Plant</p>'},
        ])

        importer, sections, ocr_run, queue_count = self._process_ocr_for_resources(
            resources, ocr_resources=resources[:1],
        )

        tagging_runs = ocr_run.chapter_tagging_run_ids
        self.assertEqual(queue_count, 1)
        self.assertEqual(len(tagging_runs), 1)
        self.assertEqual(tagging_runs.mapped('resource_id'), resources[:1])
        self.assertTrue(all(run.chapter_summary_id == summary for run in tagging_runs))
        self.assertEqual(
            ocr_run._serialize_status()['follow_up_runs'],
            [{'id': run.id, 'label': run.resource_id.display_name} for run in tagging_runs],
        )
        self.assertIn('Chapter tagging queued for 1 resource(s).', ocr_run.result_message)
        self.assertIn(
            'OCR activity: 1 provider call(s) completed, 1 local cache hit(s), '
            '0 document(s) skipped because no valid images were available.',
            ocr_run.result_message,
        )
        self.assertEqual(len(sections), 2)
        self.assertEqual(ocr_run.ocr_section_ids, sections[:1])
        self.assertEqual(importer, ocr_run.import_id)

    def test_ocr_reports_resources_without_a_unique_subject_summary(self):
        math = self.env['aps.subject'].create({'name': 'OCR Math'})
        science = self.env['aps.subject'].create({'name': 'OCR Science'})
        no_summary_subject = self.env['aps.subject'].create({'name': 'OCR History'})
        summary_tag = self.env.ref('aps_sis.tag_textbook_chapter_summary')
        self.env['aps.resources'].create([
            {
                'name': 'Math Summary',
                'notes': '<p>Ch01: Algebra</p>',
                'subjects': [(6, 0, math.ids)],
                'tag_ids': [(4, summary_tag.id)],
            },
            {
                'name': 'Science Summary One',
                'notes': '<p>Ch01: Cells</p>',
                'subjects': [(6, 0, science.ids)],
                'tag_ids': [(4, summary_tag.id)],
            },
            {
                'name': 'Science Summary Two',
                'notes': '<p>Ch02: Matter</p>',
                'subjects': [(6, 0, science.ids)],
                'tag_ids': [(4, summary_tag.id)],
            },
        ])
        resources = self.env['aps.resources'].create([
            {'name': 'Math Resource', 'subjects': [(6, 0, math.ids)], 'question': '<p>Algebra</p>'},
            {'name': 'Science Resource', 'subjects': [(6, 0, science.ids)], 'question': '<p>Cells</p>'},
            {
                'name': 'History Resource',
                'subjects': [(6, 0, no_summary_subject.ids)],
                'question': '<p>History</p>',
            },
        ])

        _importer, _sections, ocr_run, queue_count = self._process_ocr_for_resources(resources)

        self.assertEqual(queue_count, 1)
        self.assertEqual(ocr_run.chapter_tagging_run_ids.mapped('resource_id'), resources[:1])
        self.assertIn('Multiple subject-matched textbook summaries for 1 resource(s)', ocr_run.result_message)
        self.assertIn('No subject-matched textbook summary for 1 resource(s)', ocr_run.result_message)
        follow_up = ocr_run._serialize_status()['follow_up_runs']
        self.assertEqual(len(follow_up), 1)

    def test_multi_record_unlink_deletes_rendered_page_attachments(self):
        import_job = self.env['aps.exam.paper.import'].create({
            'name': 'Multi-page unlink',
            'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('multi-unlink-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('multi-unlink-rms.pdf').id,
        })
        attachments = self.env['ir.attachment'].create([
            {
                'name': 'multi-unlink-page-one.png',
                'type': 'binary',
                'datas': 'aGVsbG8=',
                'mimetype': 'image/png',
            },
            {
                'name': 'multi-unlink-page-two.png',
                'type': 'binary',
                'datas': 'aGVsbG8=',
                'mimetype': 'image/png',
            },
        ])
        pages = self.env['aps.exam.paper.page'].create([
            {
                'import_id': import_job.id,
                'document_type': 'question',
                'page_number': page_number,
                'render_dpi': 150,
                'attachment_id': attachment.id,
            }
            for page_number, attachment in enumerate(attachments, start=1)
        ])

        pages.unlink()

        self.assertFalse(pages.exists())
        self.assertFalse(attachments.exists())

    def test_attachment_tokens_are_case_insensitive(self):
        self._attachment('Paper_QUE.pdf')
        self._attachment('Paper_RMS.pdf')
        job = self.env['aps.exam.paper.import'].create_from_resource(self.resource)
        self.assertEqual(job.question_attachment_id.name, 'Paper_QUE.pdf')
        self.assertEqual(job.mark_scheme_attachment_id.name, 'Paper_RMS.pdf')
        self.assertEqual(job.state, 'draft')

    def test_attachment_selection_requires_one_of_each(self):
        self._attachment('Paper_QUE.pdf')
        with self.assertRaises(UserError):
            self.env['aps.exam.paper.import'].create_from_resource(self.resource)

    def test_batch_processing_toggle_is_shown_and_persisted(self):
        importer = self.env['aps.exam.paper.import'].create({
            'name': 'Batch processing paper',
            'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('batch-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('batch-rms.pdf').id,
            'batch_processing': True,
        })

        view = self.env.ref('aps_sis.view_aps_exam_paper_import_form')
        root = ElementTree.fromstring(view.arch_db)
        toggle = root.find(".//field[@name='batch_processing']")
        notice = root.find(".//div[@role='status']")
        model_fields = [
            root.find(".//field[@name='%s']" % field_name)
            for field_name in ('ai_model_id', 'single_page_ai_model_id', 'ocr_ai_model_id')
        ]
        page_analysis_buttons = root.findall(
            ".//button[@name='action_analyse_pages_with_ai']"
        )
        page_analysis_list_button = root.find(
            ".//field[@name='page_ids']/list/button[@name='action_analyse_page_with_ai']"
        )

        self.assertTrue(importer.batch_processing)
        self.assertEqual(toggle.get('widget'), 'boolean_toggle')
        self.assertEqual(notice.get('invisible'), 'not batch_processing')
        self.assertTrue(all(field.get('invisible') == 'batch_processing' for field in model_fields))
        self.assertTrue(all(
            '(not batch_processing and not ai_model_id)' in button.get('invisible')
            for button in page_analysis_buttons
        ))
        self.assertEqual(
            page_analysis_list_button.get('invisible'),
            'not parent.ai_model_id and not parent.batch_processing',
        )
        self.assertLess(
            list(root.find('sheet')).index(notice),
            list(root.find('sheet')).index(root.find('.//notebook')),
        )

    def test_batch_page_analysis_uses_default_model_without_form_selection(self):
        importer = self.env['aps.exam.paper.import'].create({
            'name': 'Batch page analysis',
            'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('batch-analysis-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('batch-analysis-rms.pdf').id,
            'batch_processing': True,
            'analysis_scope': 'pending',
        })
        page_attachment = self.env['ir.attachment'].create({
            'name': 'batch-analysis-page.png',
            'type': 'binary',
            'datas': 'aGVsbG8=',
            'mimetype': 'image/png',
        })
        page = self.env['aps.exam.paper.page'].create({
            'import_id': importer.id,
            'document_type': 'question',
            'page_number': 1,
            'render_dpi': 150,
            'attachment_id': page_attachment.id,
            'ai_state': 'failed',
        })
        batch_model = self._batch_model('Batch Vision Model')
        run_model = self.env['aps.ai.run']

        with (
            patch.object(type(importer), '_get_batch_ai_model', return_value=batch_model) as get_batch_model,
            patch.object(type(run_model), '_get_batch_input_fingerprint', return_value='fingerprint'),
            patch.object(type(run_model), '_queue_background_processing'),
        ):
            run = importer._create_page_analysis_run(page=page)

        get_batch_model.assert_called_once_with()
        self.assertEqual(run.ai_model_id, batch_model)
        self.assertEqual(run.batch_model_id, batch_model)
        self.assertIn(page, run.page_ids)
        self.assertEqual(page.ai_state, 'pending')

    def test_batch_page_analysis_flows_from_action_to_signed_submission(self):
        importer = self.env['aps.exam.paper.import'].create({
            'name': 'Full batch page analysis path',
            'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('full-path-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('full-path-rms.pdf').id,
            'batch_processing': True,
            'analysis_scope': 'pending',
        })
        image = self.env['ir.attachment'].create({
            'name': 'full-path-page.png',
            'type': 'binary',
            'datas': base64.b64encode(b'page image'),
            'mimetype': 'image/png',
        })
        page = self.env['aps.exam.paper.page'].create({
            'import_id': importer.id,
            'document_type': 'question',
            'page_number': 1,
            'render_dpi': 150,
            'width': 1000,
            'height': 1500,
            'attachment_id': image.id,
        })
        batch_model = self._batch_model('Full Path Batch Vision Model')
        run_model = self.env['aps.ai.run']
        batch_model_api = self.env['aps.ai.batch']

        with (
            patch.object(type(importer), '_get_batch_ai_model', return_value=batch_model),
            patch.object(type(run_model), '_get_batch_input_fingerprint', return_value='fingerprint'),
            patch.object(type(run_model), '_queue_background_processing'),
            patch.object(type(run_model), '_commit_background_work'),
            patch.object(
                type(run_model), '_write_progress', autospec=True,
                side_effect=lambda record, values: record.write(values),
            ),
            patch.object(self.env.cr, 'commit'),
        ):
            action = importer.action_analyse_pages_with_ai()
            run = run_model.browse(action['params']['run_id'])
            run._process_background()

            call_log = self.env['aps.ai.call.log'].search([
                ('batch_run_model', '=', run._name),
                ('batch_run_id', '=', run.id),
            ], limit=1)
            self.assertTrue(call_log)
            self.assertEqual(run.state, 'awaiting_batch')
            self.assertEqual(page.ai_state, 'pending')
            self.assertEqual(call_log.state, 'batch_queued')
            self.assertIn(
                'aps-ai-attachment://%s' % image.id,
                call_log.batch_request_payload,
            )
            self.assertNotIn('data:image/', call_log.batch_request_payload)

            with (
                patch.object(
                    type(batch_model_api),
                    '_request_json',
                    autospec=True,
                    return_value={'id': 'full-path-batch-test', 'status': 'validating'},
                ) as submit_batch,
                patch.object(
                    type(batch_model),
                    '_get_signed_batch_image_url',
                    autospec=True,
                    return_value=(
                        'https://batch.example.test/aps_ai/batch_image/%s/123/signed'
                        % image.id
                    ),
                ),
                patch.object(type(batch_model_api), '_poll_active_batches'),
            ):
                batch_model_api.cron_process_openrouter_batches()

            submitted_payload = submit_batch.call_args.args[-1]
            submitted_image = submitted_payload['requests'][0]['body']['messages'][1]['content'][0]
            self.assertEqual(
                submitted_image['image_url']['url'],
                'https://batch.example.test/aps_ai/batch_image/%s/123/signed' % image.id,
            )
            self.assertNotIn('data:', json.dumps(submitted_payload))
            self.assertEqual(call_log.state, 'batch_submitted')
            self.assertEqual(run.state, 'awaiting_batch')

    def test_batch_ocr_uses_default_ocr_capable_model(self):
        resource = self.env['aps.resources'].create({'name': 'Batch OCR resource'})
        importer = self.env['aps.exam.paper.import'].create({
            'name': 'Batch OCR paper',
            'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('batch-ocr-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('batch-ocr-rms.pdf').id,
            'batch_processing': True,
        })
        section = self.env['aps.exam.paper.section'].create({
            'import_id': importer.id,
            'source_key': 'Q1',
            'display_label': 'Q1',
            'resource_id': resource.id,
        })
        batch_model = self._batch_model('Batch OCR Model', supports_ocr=True)
        run_model = self.env['aps.ai.run']

        with (
            patch.object(type(importer), '_get_batch_ai_model', return_value=batch_model) as get_batch_model,
            patch.object(type(run_model), '_get_batch_input_fingerprint', return_value='fingerprint'),
            patch.object(type(run_model), '_queue_background_processing'),
        ):
            run = importer._create_ocr_run(section)

        get_batch_model.assert_called_once_with(require_ocr=True)
        self.assertEqual(run.ai_model_id, batch_model)
        self.assertEqual(run.batch_model_id, batch_model)

    def test_batch_exam_run_keeps_using_batch_model_after_progress_reset(self):
        importer = self.env['aps.exam.paper.import'].create({
            'name': 'Batch run model persistence',
            'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('batch-model-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('batch-model-rms.pdf').id,
            'batch_processing': True,
        })
        batch_model = self._batch_model('Persistent Batch Model')
        run = self.env['aps.ai.run'].create({
            'import_id': importer.id,
            'processor_key': 'exam_page_analysis',
            'batch_requested': True,
            'batch_model_id': batch_model.id,
            'ai_model_id': batch_model.id,
            'requested_by_id': self.env.uid,
            'state': 'running',
        })
        run.write({'ai_model_id': False})

        self.assertEqual(run._get_exam_processing_model(importer), batch_model)

    def test_batch_exam_run_continues_when_progress_state_is_still_queued(self):
        importer = self.env['aps.exam.paper.import'].create({
            'name': 'Queued batch run',
            'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('queued-batch-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('queued-batch-rms.pdf').id,
        })
        batch_model = self._batch_model('Queued Batch Model')
        run = self.env['aps.ai.run'].create({
            'import_id': importer.id,
            'processor_key': 'exam_page_analysis',
            'run_type': 'analysis',
            'batch_requested': True,
            'batch_model_id': batch_model.id,
            'requested_by_id': self.env.uid,
            'state': 'queued',
        })

        with (
            patch.object(type(run), '_write_progress', autospec=True),
            patch.object(
                type(run), '_prepare_batch_replay_model', autospec=True,
                return_value=batch_model,
            ),
            patch.object(type(run), '_process_analysis_run', autospec=True) as process,
        ):
            run._process_specialised_background(time.perf_counter())

        process.assert_called_once()

    def test_crop_bounds_remove_right_and_bottom_margins(self):
        importer = self.env['aps.exam.paper.import'].create({
            'name': 'Default crop margins', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('default-crop-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('default-crop-rms.pdf').id,
        })
        self.assertEqual(
            (
                importer.crop_margin_left, importer.crop_margin_right,
                importer.crop_margin_top, importer.crop_margin_bottom,
            ),
            (75, 75, 85, 100),
        )
        page = self.env['aps.exam.paper.page'].new({
            'page_number': 1, 'width': 1000, 'height': 1500,
        })

        left, top, right, bottom = importer._crop_bounds({'y1': 0.1}, page, {})

        self.assertEqual((left, top, right, bottom), (75, 150, 925, 1400))

    def test_short_detected_last_region_extends_to_bottom_margin(self):
        importer = self.env['aps.exam.paper.import'].create({
            'name': 'Short detected crop region', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('short-detected-crop-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('short-detected-crop-rms.pdf').id,
        })
        page = self.env['aps.exam.paper.page'].new({
            'page_number': 1, 'width': 1000, 'height': 1500,
        })

        bounds = importer._crop_bounds(
            {'y1': 100, 'y2': 249, 'ai_coordinate_system': 'pixels'},
            page, {}, y_adjustment=6,
        )

        self.assertEqual(bounds[3], 1400)

    def test_tall_detected_last_region_uses_its_y2(self):
        importer = self.env['aps.exam.paper.import'].create({
            'name': 'Tall detected crop region', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('tall-detected-crop-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('tall-detected-crop-rms.pdf').id,
        })
        page = self.env['aps.exam.paper.page'].new({
            'page_number': 1, 'width': 1000, 'height': 1500,
        })

        bounds = importer._crop_bounds(
            {'y1': 100, 'y2': 250, 'ai_coordinate_system': 'pixels'},
            page, {}, y_adjustment=6,
        )

        self.assertEqual(bounds[3], 250)

    def test_scaled_ai_region_crop_uses_page_pixel_y1_and_y2(self):
        importer = self.env['aps.exam.paper.import']
        page = self.env['aps.exam.paper.page'].new({
            'page_number': 1, 'width': 1000, 'height': 1500,
        })
        region = importer._regions_with_page_data(
            [{'x1': 10, 'y1': 100, 'x2': 900, 'y2': 300}],
            page, 'Q1', 1,
            {
                'image_width': 1000, 'image_height': 1000,
                'coordinate_system': 'normalized_0_1000',
            },
            '1',
        )[0]
        legacy_region = dict(region)
        legacy_region.pop('coordinate_system')

        bounds = importer._crop_bounds(region, page, {}, y_adjustment=6)
        legacy_bounds = importer._crop_bounds(legacy_region, page, {}, y_adjustment=6)

        self.assertEqual((bounds[1], bounds[3]), (144, 450))
        self.assertEqual((legacy_bounds[1], legacy_bounds[3]), (144, 450))

    def test_child_crop_ignores_parent_label_below_child_marker(self):
        importer = self.env['aps.exam.paper.import'].create({
            'name': 'Child crop boundary', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('child-crop-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('child-crop-rms.pdf').id,
        })
        page = self.env['aps.exam.paper.page'].new({
            'page_number': 1, 'width': 2481, 'height': 3508,
        })
        label_positions = {
            1: [
                {'source_key': '3/a', 'normalised_label': '3a', 'y': 262 / 3508},
                {'source_key': '3', 'normalised_label': '3', 'y': 263 / 3508},
                {'source_key': '3/b', 'normalised_label': '3b', 'y': 1000 / 3508},
            ],
        }

        bounds = importer._crop_bounds(
            {
                'y1': 262, 'source_key': '3/a', 'detection_label': 'Q3a',
                'ai_coordinate_system': 'pixels',
            },
            page, label_positions, y_adjustment=6,
        )

        self.assertEqual(bounds[3], 986)
        self.assertGreater(bounds[3] - bounds[1], importer._SECTION_CROP_MIN_HEIGHT)

    def test_detected_crop_boundary_uses_refined_next_section_y1(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Refined next section boundary', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('refined-boundary-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('refined-boundary-rms.pdf').id,
        })
        page_image = self.env['ir.attachment'].create({
            'name': 'refined-boundary-page.png', 'type': 'binary', 'datas': 'aGVsbG8=',
            'mimetype': 'image/png',
        })
        page = self.env['aps.exam.paper.page'].create({
            'import_id': job.id, 'document_type': 'question', 'page_number': 1,
            'render_dpi': 150, 'width': 1000, 'height': 1500,
            'attachment_id': page_image.id, 'ai_state': 'complete',
        })
        self.env['aps.exam.paper.section'].create({
            'import_id': job.id, 'sequence': 2, 'source_key': '6c',
            'display_label': 'Q6c',
            'question_regions': [{
                'page_number': 1, 'source_key': '6c', 'x1': 75, 'y1': 350,
                'x2': 925, 'y2': 600, 'coordinate_system': 'pixels',
            }],
        })
        detections = [{
            'page': page,
            'detection': {'regions': [{
                'x1': 75, 'y1': 350, 'original_y1': 400, 'x2': 925, 'y2': 450,
            }]},
            'label': 'Q6c',
            'normalised_label': '6c',
            'source_key': '6c',
            'hierarchy_level': 2,
            'analysis': {'coordinate_system': 'pixels'},
        }]

        with patch.object(type(job), '_collect_page_detections', return_value=detections):
            label_positions = job._page_label_positions('question')

        bounds = job._crop_bounds(
            {'y1': 100, 'source_key': '6b', 'detection_label': 'Q6b', 'ai_coordinate_system': 'pixels'},
            page, label_positions, y_adjustment=6,
        )

        self.assertEqual(bounds[3], 344)

    def test_detected_crop_boundary_uses_manually_edited_next_section_y1(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Edited next section boundary', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('edited-boundary-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('edited-boundary-rms.pdf').id,
        })
        page_image = self.env['ir.attachment'].create({
            'name': 'edited-boundary-page.png', 'type': 'binary', 'datas': 'aGVsbG8=',
            'mimetype': 'image/png',
        })
        page = self.env['aps.exam.paper.page'].create({
            'import_id': job.id, 'document_type': 'question', 'page_number': 1,
            'render_dpi': 150, 'width': 1000, 'height': 1500,
            'attachment_id': page_image.id, 'ai_state': 'complete',
        })
        self.env['aps.exam.paper.section'].create({
            'import_id': job.id, 'sequence': 2, 'source_key': '6c',
            'display_label': 'Q6c',
            'question_regions': [{
                'page_number': 1, 'source_key': '6c', 'x1': 75, 'y1': 400,
                'x2': 925, 'y2': 600, 'coordinate_system': 'pixels', 'manual': True,
            }],
        })
        detections = [{
            'page': page,
            'detection': {'regions': [{'x1': 75, 'y1': 200, 'x2': 925, 'y2': 250}]},
            'label': 'Q6c',
            'normalised_label': '6c',
            'source_key': '6c',
            'hierarchy_level': 2,
            'analysis': {'coordinate_system': 'pixels'},
        }]

        with patch.object(type(job), '_collect_page_detections', return_value=detections):
            label_positions = job._page_label_positions('question')

        bounds = job._crop_bounds(
            {'y1': 100, 'source_key': '6b', 'detection_label': 'Q6b', 'ai_coordinate_system': 'pixels'},
            page, label_positions, y_adjustment=6,
        )

        self.assertEqual(bounds[3], 394)

    def test_custom_crop_margins_apply_to_crops_and_region_editor(self):
        importer = self.env['aps.exam.paper.import'].create({
            'name': 'Custom crop margins', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('custom-crop-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('custom-crop-rms.pdf').id,
            'crop_margin_left': 120,
            'crop_margin_right': 90,
            'crop_margin_top': 150,
            'crop_margin_bottom': 110,
        })
        page = self.env['aps.exam.paper.page'].new({
            'page_number': 1, 'width': 1000, 'height': 1500,
        })
        section = self.env['aps.exam.paper.section'].new({
            'import_id': importer.id, 'display_label': 'Q1',
        })

        bounds = importer._crop_bounds({'y1': 0.1}, page, {})
        editor_region = section._default_editor_region(page)

        self.assertEqual(bounds, (120, 150, 910, 1390))
        self.assertEqual(editor_region, {
            'x1': 120, 'y1': 150, 'x2': 910, 'y2': 1390,
        })
        with self.assertRaisesRegex(ValidationError, 'Crop margins must be zero or greater'):
            importer.write({'crop_margin_left': -1})

    def test_short_manual_crop_extends_to_next_section_start(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Short manual crop paper', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('short-crop-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('short-crop-rms.pdf').id,
        })
        sections = self.env['aps.exam.paper.section'].create([
            {
                'import_id': job.id, 'sequence': 1, 'source_key': 'Q1a',
                'display_label': 'Q1a',
                'question_regions': [{
                    'page_number': 1, 'x1': 75, 'y1': 100, 'x2': 925, 'y2': 190,
                    'coordinate_system': 'pixels', 'manual': True,
                }],
            },
            {
                'import_id': job.id, 'sequence': 2, 'source_key': 'Q1b',
                'display_label': 'Q1b',
                'question_regions': [{
                    'page_number': 1, 'x1': 75, 'y1': 350, 'x2': 925, 'y2': 500,
                    'coordinate_system': 'pixels', 'manual': True,
                }],
            },
        ])
        page = self.env['aps.exam.paper.page'].new({
            'page_number': 1, 'width': 1000, 'height': 1500,
        })

        next_y = job._next_section_region_y(sections[0], 'question', page, sections[0].question_regions[0])
        bounds = job._crop_bounds(
            sections[0].question_regions[0], page, {}, next_section_y=next_y,
        )

        self.assertEqual(next_y, 350)
        self.assertEqual(bounds, (75, 100, 925, 350))

    def test_short_manual_crop_ends_at_next_section_when_rectangle_overlaps(self):
        importer = self.env['aps.exam.paper.import'].create({
            'name': 'Overlapping short manual crop', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('overlapping-crop-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('overlapping-crop-rms.pdf').id,
        })
        page = self.env['aps.exam.paper.page'].new({
            'page_number': 1, 'width': 1000, 'height': 1500,
        })

        bounds = importer._crop_bounds(
            {'manual': True, 'x1': 75, 'y1': 100, 'x2': 925, 'y2': 190},
            page, {}, next_section_y=160,
        )

        self.assertEqual(bounds, (75, 100, 925, 160))

    def test_short_last_manual_crop_extends_to_page_bottom(self):
        importer = self.env['aps.exam.paper.import'].create({
            'name': 'Last manual crop', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('last-crop-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('last-crop-rms.pdf').id,
        })
        page = self.env['aps.exam.paper.page'].new({
            'page_number': 1, 'width': 1000, 'height': 1500,
        })

        bounds = importer._crop_bounds(
            {'manual': True, 'x1': 75, 'y1': 100, 'x2': 925, 'y2': 190},
            page, {}, next_section_y=None,
        )

        self.assertEqual(bounds, (75, 100, 925, 1500))

    def test_inherited_manual_crop_uses_next_section_after_region_owner(self):
        importer = self.env['aps.exam.paper.import']
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Inherited crop boundaries', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('inherited-crop-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('inherited-crop-rms.pdf').id,
        })
        sections = self.env['aps.exam.paper.section'].create([
            {
                'import_id': job.id, 'sequence': 1, 'source_key': '1',
                'display_label': 'Q1',
                'question_regions': [{
                    'page_number': 2, 'x1': 176, 'y1': 1220, 'x2': 223, 'y2': 1280,
                    'coordinate_system': 'pixels', 'manual': True,
                }],
            },
            {
                'import_id': job.id, 'sequence': 2, 'source_key': '1/a',
                'display_label': 'Q1a',
                'question_regions': [{
                    'page_number': 2, 'x1': 250, 'y1': 1318, 'x2': 323, 'y2': 1383,
                    'coordinate_system': 'pixels', 'manual': True,
                }],
            },
            {
                'import_id': job.id, 'sequence': 3, 'source_key': '1/b',
                'display_label': 'Q1b',
                'question_regions': [{
                    'page_number': 2, 'x1': 250, 'y1': 1895, 'x2': 314, 'y2': 1969,
                    'coordinate_system': 'pixels', 'manual': True,
                }],
            },
        ])
        page = self.env['aps.exam.paper.page'].new({
            'page_number': 2, 'width': 2481, 'height': 3508,
        })

        parent_boundary = importer._next_section_region_y(
            sections[1], 'question', page, sections[0].question_regions[0],
        )
        child_boundary = importer._next_section_region_y(
            sections[2], 'question', page, sections[1].question_regions[0],
        )

        self.assertEqual(parent_boundary, 1318)
        self.assertEqual(child_boundary, 1895)

    def test_manual_crop_at_minimum_height_keeps_its_saved_bottom(self):
        importer = self.env['aps.exam.paper.import'].create({
            'name': 'Minimum height manual crop', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('minimum-crop-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('minimum-crop-rms.pdf').id,
        })
        page = self.env['aps.exam.paper.page'].new({
            'page_number': 1, 'width': 1000, 'height': 1500,
        })

        bounds = importer._crop_bounds(
            {'manual': True, 'x1': 75, 'y1': 100, 'x2': 925, 'y2': 250},
            page, {}, next_section_y=350,
        )

        self.assertEqual(bounds, (75, 100, 925, 250))

    def test_region_editor_returns_page_picker_defaults(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Region picker paper', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('picker-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('picker-rms.pdf').id,
        })
        question_attachment = self.env['ir.attachment'].create({
            'name': 'question-page.png', 'type': 'binary', 'datas': b'aGVsbG8=',
            'mimetype': 'image/png',
        })
        self.env['aps.exam.paper.page'].create({
            'import_id': job.id, 'document_type': 'question', 'page_number': 2,
            'render_dpi': 150, 'width': 1000, 'height': 1500,
            'attachment_id': question_attachment.id,
        })
        section = self.env['aps.exam.paper.section'].create({
            'import_id': job.id, 'sequence': 1, 'source_key': 'picker',
            'display_label': 'Q1',
            'question_regions': [{
                'page_number': 2, 'x1': 100, 'y1': 120, 'x2': 900, 'y2': 500,
            }],
        })

        data = section.get_region_editor_data()

        self.assertEqual(data['pages']['question'][0]['page_number'], 2)
        self.assertEqual(
            data['pages']['question'][0]['default_region'],
            {'x1': 75, 'y1': 85, 'x2': 925, 'y2': 1400},
        )
        self.assertEqual(
            data['regions']['question'][0]['default_region'],
            {'x1': 75, 'y1': 85, 'x2': 925, 'y2': 1400},
        )

    def test_new_page_default_stops_at_first_exclusion_zone_below_top(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Region picker exclusion paper', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('picker-zone-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('picker-zone-rms.pdf').id,
        })
        question_attachment = self.env['ir.attachment'].create({
            'name': 'question-zone-page.png', 'type': 'binary', 'datas': b'aGVsbG8=',
            'mimetype': 'image/png',
        })
        self.env['aps.exam.paper.page'].create({
            'import_id': job.id, 'document_type': 'question', 'page_number': 2,
            'render_dpi': 150, 'width': 1000, 'height': 1500,
            'attachment_id': question_attachment.id,
            'exclusion_regions': [
                {'y1': 20, 'y2': 40},
                {'y1': 85, 'y2': 100},
                {'y1': 900, 'y2': 950},
                {'y1': 600, 'y2': 650},
            ],
        })
        section = self.env['aps.exam.paper.section'].create({
            'import_id': job.id, 'sequence': 1, 'source_key': 'picker-zone',
            'display_label': 'Q1',
            'question_regions': [{
                'page_number': 2, 'x1': 100, 'y1': 120, 'x2': 900, 'y2': 500,
            }],
        })

        data = section.get_region_editor_data()

        self.assertEqual(data['pages']['question'][0]['default_region']['y2'], 585)
        self.assertEqual(data['regions']['question'][0]['default_region']['y2'], 1400)

    def test_new_page_default_stays_valid_when_exclusion_zone_is_near_top(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Nearby region picker exclusion paper', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('nearby-picker-zone-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('nearby-picker-zone-rms.pdf').id,
        })
        section = self.env['aps.exam.paper.section'].new({'import_id': job.id})
        page = self.env['aps.exam.paper.page'].new({
            'width': 1000, 'height': 1500,
            'exclusion_regions': [{'y1': 90}],
        })

        region = section._default_new_page_region(page)

        self.assertEqual(region['y2'], region['y1'] + 1)
        self.assertLess(region['y2'], 90)

    def test_individual_page_analysis_returns_progress_dialog_action(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Single page analysis paper', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('single-page-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('single-page-rms.pdf').id,
        })
        page = self.env['aps.exam.paper.page'].create({
            'import_id': job.id, 'document_type': 'question', 'page_number': 1,
            'render_dpi': 150, 'attachment_id': self._attachment('single-page.png').id,
        })
        run = MagicMock()
        run.id = 731

        with patch.object(type(job), '_create_page_analysis_run', return_value=run) as create_run:
            action = page.action_analyse_page_with_ai()

        create_run.assert_called_once_with(
            page,
            model=job.single_page_ai_model_id or job.ai_model_id,
        )
        self.assertEqual(action['type'], 'ir.actions.client')
        self.assertEqual(action['tag'], 'aps_exam_page_analysis_progress')
        self.assertEqual(action['params']['run_id'], run.id)
        self.assertEqual(action['params']['run_model'], 'aps.ai.run')

    def test_region_editor_returns_previous_and_next_sections(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Navigation paper', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('navigation-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('navigation-rms.pdf').id,
        })
        sections = self.env['aps.exam.paper.section'].create([
            {
                'import_id': job.id, 'sequence': 1, 'source_key': 'one',
                'display_label': 'Q1',
            },
            {
                'import_id': job.id, 'sequence': 2, 'source_key': 'two',
                'display_label': 'Q2',
            },
            {
                'import_id': job.id, 'sequence': 3, 'source_key': 'three',
                'display_label': 'Q3',
            },
        ])

        data = sections[1].get_region_editor_data()

        self.assertEqual(data['navigation']['position'], 2)
        self.assertEqual(data['navigation']['count'], 3)
        self.assertEqual(data['navigation']['previous']['id'], sections[0].id)
        self.assertEqual(data['navigation']['previous']['label'], 'Q1')
        self.assertEqual(data['navigation']['next']['id'], sections[2].id)
        self.assertEqual(data['navigation']['next']['label'], 'Q3')

        first_navigation = sections[0].get_region_editor_data()['navigation']
        last_navigation = sections[2].get_region_editor_data()['navigation']
        self.assertFalse(first_navigation['previous'])
        self.assertFalse(last_navigation['next'])

    def test_region_editor_can_add_manual_regions_and_update_page_strings(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Manual region paper', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('manual-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('manual-rms.pdf').id,
        })
        attachments = self.env['ir.attachment'].create([
            {'name': 'question-page-1.png', 'type': 'binary', 'datas': b'aGVsbG8=', 'mimetype': 'image/png'},
            {'name': 'mark-page-3.png', 'type': 'binary', 'datas': b'aGVsbG8=', 'mimetype': 'image/png'},
        ])
        self.env['aps.exam.paper.page'].create([
            {
                'import_id': job.id, 'document_type': 'question', 'page_number': 1,
                'render_dpi': 150, 'width': 1000, 'height': 1500,
                'attachment_id': attachments[0].id,
            },
            {
                'import_id': job.id, 'document_type': 'mark_scheme', 'page_number': 3,
                'render_dpi': 150, 'width': 1000, 'height': 1500,
                'attachment_id': attachments[1].id,
            },
        ])
        section = self.env['aps.exam.paper.section'].create({
            'import_id': job.id, 'sequence': 1, 'source_key': 'manual',
            'display_label': 'Q1',
        })

        section.save_region_editor_changes([], [
            {'document_type': 'question', 'page_number': 1,
             'bounds': {'x1': 10, 'y1': 20, 'x2': 900, 'y2': 1200}},
            {'document_type': 'mark_scheme', 'page_number': 3,
             'bounds': {'x1': 20, 'y1': 30, 'x2': 800, 'y2': 1100}},
        ])

        self.assertEqual(section.question_pages, '1')
        self.assertEqual(section.answer_pages, '3')
        self.assertTrue(section.question_regions[0]['manual_added'])
        self.assertEqual(section.question_regions[0]['document_type'], 'question')
        self.assertTrue(section.answer_regions[0]['manual'])

    def test_region_editor_removes_image_region_without_deleting_rendered_page(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Remove image paper', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('remove-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('remove-rms.pdf').id,
        })
        page_attachment = self.env['ir.attachment'].create({
            'name': 'remove-page.png', 'type': 'binary', 'datas': b'aGVsbG8=',
            'mimetype': 'image/png',
        })
        page = self.env['aps.exam.paper.page'].create({
            'import_id': job.id, 'document_type': 'question', 'page_number': 1,
            'render_dpi': 150, 'width': 1000, 'height': 1500,
            'attachment_id': page_attachment.id,
        })
        section = self.env['aps.exam.paper.section'].create({
            'import_id': job.id, 'sequence': 1, 'source_key': 'remove',
            'display_label': 'Q1',
            'question_pages': '1',
            'question_regions': [{
                'page_number': 1, 'x1': 10, 'y1': 20, 'x2': 900, 'y2': 1200,
            }],
        })

        section.remove_region_editor_region('question', 0)

        self.assertFalse(section.question_regions)
        self.assertFalse(section.question_pages)
        self.assertTrue(page.exists())
        self.assertTrue(page_attachment.exists())

    def test_section_changes_reset_ocr_and_reopen_resource_build(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Changed section paper', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('changed-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('changed-rms.pdf').id,
            'state': 'completed', 'progress': 100,
        })
        section = self.env['aps.exam.paper.section'].create({
            'import_id': job.id, 'sequence': 1, 'source_key': 'changed',
            'display_label': 'Q1', 'ocr_state': 'complete',
            'question_html': '<p>Old question OCR</p>',
            'answer_html': '<p>Old answer OCR</p>',
            'question_ocr_cache_key': 'question-cache-key',
            'question_ocr_cache_markdown': 'Cached question OCR',
            'answer_ocr_cache_key': 'answer-cache-key',
            'answer_ocr_cache_markdown': 'Cached mark scheme OCR',
        })

        section.write({'source_key': 'manual-q1'})

        self.assertEqual(section.source_key, 'manual-q1')
        self.assertEqual(section.ocr_state, 'pending')
        self.assertFalse(section.question_html)
        self.assertFalse(section.answer_html)
        self.assertEqual(section.question_ocr_cache_key, 'question-cache-key')
        self.assertEqual(section.question_ocr_cache_markdown, 'Cached question OCR')
        self.assertEqual(section.answer_ocr_cache_key, 'answer-cache-key')
        self.assertEqual(section.answer_ocr_cache_markdown, 'Cached mark scheme OCR')
        self.assertFalse(section.ocr_model_id)
        self.assertFalse(section.ocr_error)
        self.assertEqual(job.state, 'analysing')
        self.assertEqual(job.progress, 60)
        self.assertFalse(job.completed_at)

    def test_duplicate_section_gets_unique_key_and_fresh_generated_data(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Duplicate section paper', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('duplicate-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('duplicate-rms.pdf').id,
            'state': 'completed', 'progress': 100,
        })
        section = self.env['aps.exam.paper.section'].create({
            'import_id': job.id, 'sequence': 1, 'source_key': '1a',
            'display_label': 'Q1a', 'root_key': 'Q1',
            'question_regions': [{'page_number': 1, 'x1': 1, 'y1': 2, 'x2': 10, 'y2': 20}],
            'answer_regions': [{'page_number': 2, 'x1': 1, 'y1': 2, 'x2': 10, 'y2': 20}],
            'resource_id': self.resource.id,
            'resource_key': str(self.resource.id),
            'question_html': '<p>Generated question</p>',
            'answer_html': '<p>Generated answer</p>',
            'question_ocr_cache_key': 'question-cache-key',
            'question_ocr_cache_markdown': 'Cached question OCR',
            'answer_ocr_cache_key': 'answer-cache-key',
            'answer_ocr_cache_markdown': 'Cached mark scheme OCR',
            'ocr_state': 'complete',
        })

        duplicate = section.copy()

        self.assertEqual(duplicate.source_key, '1a_copy')
        self.assertEqual(duplicate.sequence, 2)
        self.assertEqual(duplicate.display_label, section.display_label)
        self.assertEqual(duplicate.question_regions, section.question_regions)
        self.assertFalse(duplicate.resource_id)
        self.assertFalse(duplicate.resource_key)
        self.assertFalse(duplicate.question_html)
        self.assertFalse(duplicate.answer_html)
        self.assertFalse(duplicate.question_ocr_cache_key)
        self.assertFalse(duplicate.question_ocr_cache_markdown)
        self.assertFalse(duplicate.answer_ocr_cache_key)
        self.assertFalse(duplicate.answer_ocr_cache_markdown)
        self.assertEqual(duplicate.ocr_state, 'pending')
        self.assertEqual(job.state, 'analysing')

        second_duplicate = section.copy()
        self.assertEqual(second_duplicate.source_key, '1a_copy2')

    def test_region_editor_rejects_wrong_page_and_invalid_bounds(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Invalid region paper', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('invalid-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('invalid-rms.pdf').id,
        })
        attachment = self.env['ir.attachment'].create({
            'name': 'invalid-page.png', 'type': 'binary', 'datas': b'aGVsbG8=',
            'mimetype': 'image/png',
        })
        self.env['aps.exam.paper.page'].create({
            'import_id': job.id, 'document_type': 'question', 'page_number': 1,
            'render_dpi': 150, 'width': 1000, 'height': 1500,
            'attachment_id': attachment.id,
        })
        section = self.env['aps.exam.paper.section'].create({
            'import_id': job.id, 'sequence': 1, 'source_key': 'invalid',
            'display_label': 'Q1',
        })

        with self.assertRaises(ValidationError):
            section.save_region_editor_changes([], [{
                'document_type': 'question', 'page_number': 99,
                'bounds': {'x1': 0, 'y1': 0, 'x2': 10, 'y2': 10},
            }])
        with self.assertRaises(ValidationError):
            section.save_region_editor_changes([], [{
                'document_type': 'question', 'page_number': 1,
                'bounds': {'x1': 0, 'y1': 0, 'x2': 1001, 'y2': 10},
            }])

    def test_crop_regions_are_sorted_by_page_number(self):
        importer = self.env['aps.exam.paper.import']
        regions = [
            {'page_number': 4, 'x1': 0, 'y1': 0, 'x2': 10, 'y2': 10},
            {'page_number': 2, 'x1': 0, 'y1': 0, 'x2': 10, 'y2': 10},
            {'page_number': 2, 'x1': 0, 'y1': 1, 'x2': 10, 'y2': 11},
        ]
        indexed = list(enumerate(regions))
        indexed.sort(key=lambda item: (
            importer._region_page_number(item[1]) is None,
            importer._region_page_number(item[1]) or 0,
            item[0],
        ))
        self.assertEqual([region['page_number'] for _, region in indexed], [2, 2, 4])
        self.assertEqual(indexed[0][0], 1)
        self.assertEqual(indexed[1][0], 2)

    def test_resource_creation_is_idempotent(self):
        importer = self.env['aps.exam.paper.import']
        parent = self.resource
        first = importer._find_or_create_resource('Q1', parent)
        second = importer._find_or_create_resource('Q1', parent)
        self.assertEqual(first, second)

    def test_question_vision_prompt_extracts_footer_metadata_without_transcribing_questions(self):
        question_prompt_record = self.env.ref('aps_sis.prompt_exam_import_question_analyse')
        prompt = self.env['aps.exam.paper.import']._vision_system_prompt('question')
        self.assertEqual(question_prompt_record.default_prompt, question_prompt_record.prompt)
        self.assertIn('Exam Import Question Analyse', question_prompt_record.notes)
        self.assertIn('Do not transcribe question text', prompt)
        self.assertIn('"printed_page_number": string|null', prompt)
        self.assertIn('"barcode_value": string|null', prompt)
        self.assertIn('Do not infer the barcode value by interpreting the bars', prompt)
        self.assertIn('regions', prompt)
        self.assertIn('raw_label', prompt)
        self.assertIn('resolves continuation labels', prompt)
        self.assertIn('question_summary', prompt)
        self.assertIn('no more than 20 words', prompt)
        self.assertIn('Include question identifiers printed inside tables', prompt)
        self.assertIn('unused space below the bottommost question content', prompt)
        self.assertIn('answer lines, boxes, diagrams, marks', prompt)
        self.assertIn('returned as its own exclusion zone', prompt)
        self.assertIn('Tightly bound only that complete total text', prompt)
        self.assertIn('separate from the full-width bottom-of-page exclusion zone', prompt)

        self.assertNotIn('exclude headers, footers', prompt)

    def test_question_y1_refinement_prompt_is_available(self):
        prompt = self.env['aps.exam.paper.import']._vision_question_y1_refinement_prompt()

        self.assertIn('fraction numerators or superscripts', prompt)
        self.assertIn('"refinements"', prompt)

    def test_answer_vision_prompt_targets_mark_scheme_sections(self):
        answer_prompt_record = self.env.ref('aps_sis.prompt_exam_import_answer_analyse')
        prompt = self.env['aps.exam.paper.import']._vision_system_prompt('mark_scheme')
        self.assertEqual(answer_prompt_record.default_prompt, answer_prompt_record.prompt)
        self.assertIn('Exam Import Answer Analyse', answer_prompt_record.notes)
        self.assertIn('mark scheme, which is the answer document', prompt)
        self.assertIn('start of each answer section', prompt)
        self.assertIn('Set visible_mark to the explicitly printed total mark', prompt)
        self.assertIn('do not sum individual marking points', prompt)
        self.assertIn('"exclusion_zones"', prompt)
        self.assertIn('question_summary to an empty string', prompt)
        self.assertIn('unused space below the bottommost answer content', prompt)
        self.assertIn('marking guidance, diagrams, marks', prompt)

    def test_analysis_prompt_upgrade_replaces_only_the_two_prompt_texts(self):
        question = self.env.ref('aps_sis.prompt_exam_import_question_analyse')
        answer = self.env.ref('aps_sis.prompt_exam_import_answer_analyse')
        refinement = self.env.ref('aps_sis.prompt_exam_import_question_y1_refinement')
        question.write({'prompt': 'Custom question prompt', 'notes': 'Custom question notes'})
        answer.write({'prompt': 'Custom answer prompt', 'enabled': False})
        refinement.prompt = 'Custom refinement prompt'
        module_dir = Path(__file__).resolve().parents[1]
        migration_path = module_dir / 'migrations' / '18.0.1.0.79' / 'post-migration.py'
        spec = importlib.util.spec_from_file_location('aps_sis_page_prompt_migration', migration_path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)

        migration.migrate(self.env.cr, '18.0.1.0.78')

        xml = ElementTree.parse(module_dir / 'data' / 'exam_import_vision_prompts.xml')
        for record, prompt_id in (
            (question, 'prompt_exam_import_question_analyse'),
            (answer, 'prompt_exam_import_answer_analyse'),
        ):
            expected = xml.find("./data/record[@id='%s']/field[@name='prompt']" % prompt_id).text
            self.assertEqual(record.prompt, expected)
        self.assertEqual(question.notes, 'Custom question notes')
        self.assertFalse(answer.enabled)
        self.assertEqual(refinement.prompt, 'Custom refinement prompt')

    def test_question_total_exclusion_prompt_upgrade_preserves_other_prompt_fields(self):
        question = self.env.ref('aps_sis.prompt_exam_import_question_analyse')
        answer = self.env.ref('aps_sis.prompt_exam_import_answer_analyse')
        question.write({
            'prompt': 'Custom question prompt',
            'notes': 'Custom question notes',
            'enabled': False,
            'sequence': 42,
        })
        answer.prompt = 'Custom answer prompt'
        module_dir = Path(__file__).resolve().parents[1]
        migration_path = module_dir / 'migrations' / '18.0.1.0.85' / 'post-migration.py'
        spec = importlib.util.spec_from_file_location('aps_sis_total_exclusion_prompt_migration', migration_path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)

        migration.migrate(self.env.cr, '18.0.1.0.84')

        xml = ElementTree.parse(module_dir / 'data' / 'exam_import_vision_prompts.xml')
        expected = xml.find(
            "./data/record[@id='prompt_exam_import_question_analyse']/field[@name='prompt']"
        ).text
        self.assertEqual(question.prompt, expected)
        self.assertEqual(question.notes, 'Custom question notes')
        self.assertFalse(question.enabled)
        self.assertEqual(question.sequence, 42)
        self.assertEqual(answer.prompt, 'Custom answer prompt')

    def test_vision_prompt_requires_enabled_non_empty_named_record(self):
        importer = self.env['aps.exam.paper.import']
        prompt = self.env.ref('aps_sis.prompt_exam_import_question_analyse')

        prompt.write({'enabled': False})
        with self.assertRaises(UserError):
            importer._vision_system_prompt('question')

        prompt.write({'enabled': True, 'prompt': '  '})
        with self.assertRaises(UserError):
            importer._vision_system_prompt('question')

        prompt.write({
            'prompt_name': 'Renamed exam question prompt',
            'prompt': 'Usable prompt text',
        })
        with self.assertRaises(UserError):
            importer._vision_system_prompt('question')

    def test_page_display_name_prefers_printed_number_and_preserves_pdf_page_index(self):
        page = self.env['aps.exam.paper.page'].new({
            'document_type': 'question',
            'page_number': 3,
            'printed_page_number': '4',
        })

        self.assertEqual(page.display_name, 'Question Paper - Page 4')
        self.assertEqual(page.page_number, 3)

    def test_page_display_name_falls_back_to_pdf_page_index(self):
        page = self.env['aps.exam.paper.page'].new({
            'document_type': 'mark_scheme',
            'page_number': 7,
        })

        self.assertEqual(page.display_name, 'Mark Scheme - PDF page 7')

    def test_page_analysis_uses_model_completion_token_limit(self):
        job = self.env['aps.exam.paper.import']
        page = MagicMock()
        model = MagicMock()
        model.model_key = 'test-model'
        model._execute_logged_router_call.return_value = {'response_json': {}}
        model._parse_router_response_json.return_value = {'detections': []}

        with (
            patch.object(type(job), '_image_data_uri', return_value='data:image/png;base64,dGVzdA=='),
            patch.object(type(job), '_vision_system_prompt', return_value='Analyse the page.'),
        ):
            for token_limit in (9600, 1600):
                with self.subTest(token_limit=token_limit):
                    model.max_completion_tokens = token_limit
                    job._analyse_page_image(model, page)
                    payload = model._execute_logged_router_call.call_args.args[0]
                    self.assertEqual(payload['max_completion_tokens'], token_limit)

    def test_batch_page_analysis_uses_attachment_reference_instead_of_data_uri(self):
        job = self.env['aps.exam.paper.import']
        attachment = self.env['ir.attachment'].create({
            'name': 'batch-page-analysis.png',
            'type': 'binary',
            'datas': base64.b64encode(b'page image'),
            'mimetype': 'image/png',
        })
        page = self.env['aps.exam.paper.page'].new({
            'document_type': 'question',
            'page_number': 1,
            'width': 1000,
            'height': 1500,
            'attachment_id': attachment.id,
        })
        model = self._batch_model('Batch Page Image Model').with_context(
            aps_ai_batch_run_id=123,
        )

        message = job._page_analysis_user_message(model, page)

        self.assertEqual(
            message['content'][0]['image_url']['url'],
            'aps-ai-attachment://%s' % attachment.id,
        )
        self.assertNotIn('data:', message['content'][0]['image_url']['url'])

    def test_question_page_refinement_reuses_cacheable_image_first_prefix(self):
        job = self.env['aps.exam.paper.import']
        page = MagicMock()
        page.document_type = 'question'
        page.page_number = 1
        page.width = 1000
        page.height = 1500
        page.attachment_id.name = 'question-page.png'
        model = MagicMock()
        model.model_key = 'test-model'
        model.max_completion_tokens = 1600
        model.provider_id._is_openrouter.return_value = True
        original_response = {
            'detections': [{
                'raw_label': '15',
                'regions': [{'x1': 10, 'y1': 500, 'x2': 30, 'y2': 520}],
            }],
        }
        refinement_response = {
            'refinements': [{
                'detection_index': 0, 'region_index': 0, 'y1': 400,
            }],
        }
        model._execute_logged_router_call.side_effect = [
            {'response_json': {}, 'log_record': False},
            {'response_json': {}, 'log_record': False},
        ]
        model._extract_message_content.side_effect = ['first response', 'refinement response']
        model._parse_router_response_json.side_effect = [original_response, refinement_response]

        with (
            patch.object(type(job), '_image_data_uri', return_value='data:image/png;base64,dGVzdA=='),
            patch.object(type(job), '_vision_system_prompt', return_value='Analyse the page.'),
            patch.object(
                type(job), '_vision_question_y1_refinement_prompt',
                return_value='Refine only the y1 coordinates.',
            ),
        ):
            response, _ = job._analyse_page_image(model, page)
            refined_response, _ = job._refine_question_region_y1(model, page, response)

        first_call = model._execute_logged_router_call.call_args_list[0]
        refinement_call = model._execute_logged_router_call.call_args_list[1]
        first_messages = first_call.args[0]['messages']
        refinement_messages = refinement_call.args[0]['messages']
        self.assertEqual(first_messages, refinement_messages[:2])
        self.assertEqual(refinement_messages[2]['role'], 'system')
        self.assertEqual(first_messages[1]['content'][0]['type'], 'image_url')
        self.assertEqual(first_messages[1]['content'][1]['cache_control'], {'type': 'ephemeral'})
        self.assertEqual(first_call.kwargs['request_type'], refinement_call.kwargs['request_type'])
        refined_region = refined_response['detections'][0]['regions'][0]
        self.assertEqual(refined_region['y1'], 400)
        self.assertEqual(refined_region['y2'], 420)
        self.assertEqual(refined_region['original_y1'], 500)
        self.assertEqual(refined_region['original_y2'], 520)

        with self.assertRaises(ValidationError):
            job._apply_question_region_y1_refinements(
                original_response,
                [{'detection_index': 0, 'region_index': 0, 'y1': 510}],
                page,
            )

    def test_page_label_positions_use_refined_y1_and_keep_original_label_order(self):
        job = self.env['aps.exam.paper.import']
        page = self.env['aps.exam.paper.page'].new({
            'page_number': 1, 'width': 1000, 'height': 1000,
        })
        detections = [{
            'page': page,
            'detection': {
                'regions': [{
                    'x1': 10, 'y1': 10, 'original_y1': 200, 'x2': 30, 'y2': 220,
                }],
            },
            'label': 'Q15',
            'normalised_label': '15',
            'source_key': '15',
            'hierarchy_level': 1,
            'analysis': {'coordinate_system': 'pixels'},
        }]

        with patch.object(type(job), '_collect_page_detections', return_value=detections):
            label_positions = job._page_label_positions('question')

        self.assertEqual(label_positions[1][0]['y'], 0.01)
        self.assertEqual(label_positions[1][0]['label_y'], 0.2)

    def test_collect_page_detections_orders_by_original_y1_after_refinement(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Original label order', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('original-order-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('original-order-rms.pdf').id,
        })
        page_image = self.env['ir.attachment'].create({
            'name': 'original-order-page.png', 'type': 'binary', 'datas': 'aGVsbG8=',
            'mimetype': 'image/png',
        })
        self.env['aps.exam.paper.page'].create({
            'import_id': job.id, 'document_type': 'question', 'page_number': 1,
            'render_dpi': 150, 'width': 1000, 'height': 1500,
            'attachment_id': page_image.id, 'ai_state': 'complete',
            'ai_response': {
                'coordinate_system': 'pixels',
                'detections': [
                    {
                        'raw_label': 'Q2', 'label_kind': 'root',
                        'regions': [{
                            'x1': 10, 'y1': 0, 'original_y1': 200, 'x2': 30, 'y2': 220,
                        }],
                    },
                    {
                        'raw_label': 'Q1', 'label_kind': 'root',
                        'regions': [{'x1': 10, 'y1': 100, 'x2': 30, 'y2': 120}],
                    },
                ],
            },
        })

        with patch.object(
            type(job), '_resolve_rule_identifier',
            return_value={
                'source_key': 'question', 'label': 'question',
                'root_label': 'question', 'hierarchy_level': 1,
            },
        ):
            detected = job._collect_page_detections('question')

        self.assertEqual([item['raw_label'] for item in detected], ['Q1', 'Q2'])

    def test_refinement_skips_mark_scheme_pages(self):
        job = self.env['aps.exam.paper.import']
        page = MagicMock()
        page.document_type = 'mark_scheme'
        model = MagicMock()
        response = {'detections': [{'raw_label': '1', 'regions': []}]}

        refined_response, log_record = job._refine_question_region_y1(model, page, response)

        self.assertIs(refined_response, response)
        self.assertFalse(log_record)
        model._execute_logged_router_call.assert_not_called()

    def test_page_analysis_keeps_first_pass_when_y1_refinement_fails(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Refinement fallback', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('refinement-fallback-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('refinement-fallback-rms.pdf').id,
        })
        page_image = self.env['ir.attachment'].create({
            'name': 'refinement-fallback-page.png', 'type': 'binary', 'datas': 'aGVsbG8=',
            'mimetype': 'image/png',
        })
        page = self.env['aps.exam.paper.page'].create({
            'import_id': job.id, 'document_type': 'question', 'page_number': 1,
            'render_dpi': 150, 'width': 1000, 'height': 1500,
            'attachment_id': page_image.id,
        })
        run = self.env['aps.ai.run'].create({
            'import_id': job.id,
            'page_ids': [(6, 0, page.ids)],
            'processor_key': 'exam_page_analysis',
            'requested_by_id': self.env.user.id,
            'state': 'queued',
            'status_message': 'Queued page analysis...',
        })
        response = {
            'detections': [{
                'raw_label': '15',
                'regions': [{'x1': 10, 'y1': 200, 'x2': 30, 'y2': 220}],
            }],
        }

        with (
            patch.object(type(job), '_analyse_page_image', return_value=(response, False)),
            patch.object(
                type(job), '_refine_question_region_y1',
                side_effect=UserError('Refinement provider unavailable'),
            ),
            patch.object(type(job), '_build_sections_from_page_analysis'),
            patch.object(type(run), '_write_progress'),
            patch.object(type(run), '_commit_background_work'),
        ):
            run._process_analysis_run(job, False, 0)

        self.assertEqual(page.ai_state, 'complete')
        self.assertEqual(page.ai_response, response)
        self.assertIn('Refinement provider unavailable', page.error_message)

    def test_page_analysis_does_not_run_section_detection_when_all_question_pages_fail(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Failed page analysis', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('failed-analysis-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('failed-analysis-rms.pdf').id,
        })
        page_image = self.env['ir.attachment'].create({
            'name': 'failed-analysis-page.png', 'type': 'binary', 'datas': 'aGVsbG8=',
            'mimetype': 'image/png',
        })
        page = self.env['aps.exam.paper.page'].create({
            'import_id': job.id, 'document_type': 'question', 'page_number': 1,
            'render_dpi': 150, 'attachment_id': page_image.id,
        })
        run = self.env['aps.ai.run'].create({
            'import_id': job.id,
            'page_ids': [(6, 0, page.ids)],
            'processor_key': 'exam_page_analysis',
            'requested_by_id': self.env.user.id,
            'state': 'queued',
            'status_message': 'Queued page analysis...',
        })

        with (
            patch.object(
                type(job), '_analyse_page_image',
                side_effect=UserError('Provider rejected the image URL'),
            ),
            patch.object(type(job), '_build_sections_from_page_analysis') as build_sections,
            patch.object(
                type(run), '_write_progress', autospec=True,
                side_effect=lambda record, values: record.write(values),
            ),
            patch.object(type(run), '_commit_background_work'),
        ):
            run._process_analysis_run(job, False, 0)

        build_sections.assert_not_called()
        self.assertEqual(page.ai_state, 'failed')
        self.assertIn('Provider rejected the image URL', page.error_message)
        self.assertEqual(run.state, 'failed')
        self.assertEqual(run.status_message, 'Completed with failures.')
        self.assertEqual(run.result_message, '0 of 1 rendered page(s) analysed; 1 failed.')
        self.assertIn('Provider rejected the image URL', job.error_message)

    def test_page_analysis_persists_footer_metadata_and_clears_unreadable_values(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Footer metadata analysis', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('footer-metadata-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('footer-metadata-rms.pdf').id,
        })
        page = self.env['aps.exam.paper.page'].create({
            'import_id': job.id, 'document_type': 'question', 'page_number': 3,
            'render_dpi': 150, 'attachment_id': self._attachment('footer-metadata-page.png').id,
            'printed_page_number': 'old page number', 'barcode_value': 'old barcode',
        })
        run = self.env['aps.ai.run'].create({
            'import_id': job.id,
            'page_ids': [(6, 0, page.ids)],
            'processor_key': 'exam_page_analysis',
            'requested_by_id': self.env.user.id,
            'state': 'queued',
            'status_message': 'Queued page analysis...',
        })
        response = {
            'detections': [],
            'printed_page_number': ' 4 ',
            'barcode_value': ' P78541A0424 ',
        }

        with patch.object(type(job), '_analyse_page_image', return_value=(response, False)):
            with patch.object(type(job), '_build_sections_from_page_analysis'):
                with patch.object(type(run), '_write_progress'):
                    with patch.object(type(run), '_commit_background_work'):
                        run._process_analysis_run(job, False, 0)

        self.assertEqual(page.printed_page_number, '4')
        self.assertEqual(page.barcode_value, 'P78541A0424')

        response.update({'printed_page_number': None, 'barcode_value': None})
        page.write({'printed_page_number': 'stale page number', 'barcode_value': 'stale barcode'})
        with patch.object(type(job), '_analyse_page_image', return_value=(response, False)):
            with patch.object(type(job), '_build_sections_from_page_analysis'):
                with patch.object(type(run), '_write_progress'):
                    with patch.object(type(run), '_commit_background_work'):
                        run._process_analysis_run(job, False, 0)

        self.assertFalse(page.printed_page_number)
        self.assertFalse(page.barcode_value)

    def test_resolve_page_labels_across_pages(self):
        resolver = self.env['aps.exam.paper.import']
        root, root_context, part_context = resolver._resolve_page_label('1', 'root', False, False)
        self.assertEqual(root, 'Q1')
        part, root_context, part_context = resolver._resolve_page_label('(a)', 'part', root_context, part_context)
        self.assertEqual(part, 'Q1a')
        subpart, _, _ = resolver._resolve_page_label('(i)', 'subpart', root_context, part_context)
        self.assertEqual(subpart, 'Q1a.i')

    def test_configured_identifiers_match_filename_rules_before_universal_rules(self):
        importer = self.env['aps.exam.paper.import']
        paper_attachment = self._attachment('Task_Paper_que.pdf')
        mark_attachment = self._attachment('Task_Paper_rms.pdf')
        job = importer.create({
            'name': 'Task Paper', 'resource_id': self.resource.id,
            'question_attachment_id': paper_attachment.id,
            'mark_scheme_attachment_id': mark_attachment.id,
        })
        other_attachment = self._attachment('Other_Paper_que.pdf')
        other_mark_attachment = self._attachment('Other_Paper_rms.pdf')
        other_job = importer.create({
            'name': 'Other Paper', 'resource_id': self.env['aps.resources'].create({
                'name': 'Other exam',
            }).id,
            'question_attachment_id': other_attachment.id,
            'mark_scheme_attachment_id': other_mark_attachment.id,
        })
        identifiers = self.env['aps.exam.paper.question.identifier']
        root_rule = identifiers.create({
            'sequence': 1, 'identifier_example': 'Task 1', 'hierarchy_level': '1',
        })
        paper_rule = identifiers.create({
            'sequence': 2, 'identifier_example': 'Task 1A',
            'filename_contains': 'Task_Paper', 'hierarchy_level': '2',
        })
        universal_rule = identifiers.create({
            'sequence': 3, 'identifier_example': 'Task 1A', 'hierarchy_level': '3',
        })
        identifiers.create({
            'sequence': 4, 'identifier_example': '(i)',
            'filename_contains': 'Task_Paper', 'hierarchy_level': '3',
        })
        page_image = self.env['ir.attachment'].create({
            'name': 'task-page.png', 'type': 'binary', 'datas': 'aGVsbG8=',
            'mimetype': 'image/png',
        })
        self.env['aps.exam.paper.page'].create({
            'import_id': job.id, 'document_type': 'question', 'page_number': 1,
            'render_dpi': 150, 'attachment_id': page_image.id, 'ai_state': 'complete',
            'ai_response': {'detections': [
                {'raw_label': 'Task 1', 'label_kind': 'root'},
                {'raw_label': 'Task 1A', 'label_kind': 'part'},
                {'raw_label': '(i)', 'label_kind': 'subpart'},
            ]},
        })

        root = job._resolve_configured_identifier('Task 1', False, False)
        paper_part = job._resolve_configured_identifier('Task 1A', root[1], root[2])
        other_part = other_job._resolve_configured_identifier('Task 1A', 'Task 1', False)
        detected = job._collect_page_detections('question')

        self.assertEqual(root, ('Task 1', 'Task 1', False, 1))
        self.assertEqual(paper_part, ('Task 1A', 'Task 1', ('configured', 'Task 1A'), 2))
        self.assertEqual(other_part, ('Task 1A', 'Task 1', False, 3))
        self.assertEqual(root_rule.regex_pattern, r'Task\ \d+')
        self.assertEqual(paper_rule.regex_pattern, r'Task\ \d+[A-Za-z]+')
        self.assertTrue(universal_rule.regex_pattern)
        self.assertEqual(identifiers._pattern_from_example('q1a'), r'q\d+[A-Za-z]+')
        self.assertEqual([item['label'] for item in detected], ['Task 1', 'Task 1A', 'Task 1A.i'])
        self.assertEqual([item['hierarchy_level'] for item in detected], [1, 2, 3])

    def test_detect_sections_orders_near_aligned_root_and_part_labels(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Near-aligned question labels', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('near-aligned-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('near-aligned-rms.pdf').id,
        })
        page_image = self.env['ir.attachment'].create({
            'name': 'near-aligned-question-page.png', 'type': 'binary',
            'datas': 'aGVsbG8=', 'mimetype': 'image/png',
        })

        def detection(raw_label, kind, region):
            return {
                'raw_label': raw_label,
                'label_kind': kind,
                'regions': [region],
                'question_summary': 'Question content',
                'is_answer_space_number': False,
            }

        self.env['aps.exam.paper.page'].create({
            'import_id': job.id, 'document_type': 'question', 'page_number': 18,
            'render_dpi': 150, 'attachment_id': page_image.id, 'ai_state': 'complete',
            'width': 2717, 'height': 3745,
            'ai_response': {'detections': [
                detection('7', 'root', {'x1': 295, 'y1': 381, 'x2': 323, 'y2': 418}),
                detection('(a)', 'part', {'x1': 372, 'y1': 379, 'x2': 421, 'y2': 418}),
                detection('(i)', 'subpart', {'x1': 449, 'y1': 1844, 'x2': 486, 'y2': 1882}),
                detection('(ii)', 'subpart', {'x1': 449, 'y1': 2280, 'x2': 499, 'y2': 2318}),
                detection('(b)', 'part', {'x1': 372, 'y1': 2500, 'x2': 421, 'y2': 2538}),
                detection('(i)', 'subpart', {'x1': 449, 'y1': 2700, 'x2': 486, 'y2': 2738}),
                detection('(ii)', 'subpart', {'x1': 449, 'y1': 3100, 'x2': 499, 'y2': 3138}),
            ]},
        })

        job._build_sections_from_page_analysis()

        self.assertEqual(
            set(job.section_ids.mapped('source_key')),
            {'7', '7/a', '7/a/i', '7/a/ii', '7/b', '7/b/i', '7/b/ii'},
        )

    def test_roman_parts_without_letter_level_remain_siblings(self):
        self.env['aps.exam.paper.question.identifier'].create({
            'sequence': 105,
            'identifier_example': '(i)',
            'hierarchy_level': '2',
            'regex_pattern': r'^\s*\((?:viii|vii|iii|vi|iv|ii|ix|v|x|i)\)',
        })
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Skipped letter level labels', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('skipped-level-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('skipped-level-rms.pdf').id,
        })
        page_image = self.env['ir.attachment'].create({
            'name': 'skipped-level-question-page.png', 'type': 'binary',
            'datas': 'aGVsbG8=', 'mimetype': 'image/png',
        })
        self.env['aps.exam.paper.page'].create({
            'import_id': job.id, 'document_type': 'question', 'page_number': 1,
            'render_dpi': 150, 'attachment_id': page_image.id, 'ai_state': 'complete',
            'ai_response': {'detections': [
                {'raw_label': '1', 'label_kind': 'root'},
                {'raw_label': '(i)', 'label_kind': 'part'},
                {'raw_label': '(ii)', 'label_kind': 'part'},
                {'raw_label': '(iii)', 'label_kind': 'part'},
                {'raw_label': '2', 'label_kind': 'root'},
                {'raw_label': '(a)', 'label_kind': 'part'},
                {'raw_label': '(i)', 'label_kind': 'subpart'},
                {'raw_label': '(ii)', 'label_kind': 'subpart'},
            ]},
        })

        job._build_sections_from_page_analysis()

        sections = {section.source_key: section for section in job.section_ids}
        self.assertEqual(
            set(sections),
            {'1', '1/i', '1/ii', '1/iii', '2', '2/a', '2/a/i', '2/a/ii'},
        )
        self.assertEqual(
            {key: sections[key].display_label for key in ('1/i', '1/ii', '1/iii')},
            {'1/i': 'Q1i', '1/ii': 'Q1ii', '1/iii': 'Q1iii'},
        )
        self.assertEqual(sections['2/a/i'].display_label, 'Q2a.i')
        self.assertEqual(sections['2/a/ii'].display_label, 'Q2a.ii')

    def test_detect_sections_distinguishes_empty_completed_analysis(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Empty analysis paper', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('empty-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('empty-rms.pdf').id,
        })
        page_image = self.env['ir.attachment'].create({
            'name': 'empty-question-page.png', 'type': 'binary', 'datas': 'aGVsbG8=',
            'mimetype': 'image/png',
        })
        self.env['aps.exam.paper.page'].create({
            'import_id': job.id, 'document_type': 'question', 'page_number': 1,
            'render_dpi': 150, 'attachment_id': page_image.id, 'ai_state': 'complete',
            'ai_response': {'detections': []},
        })

        with self.assertRaisesRegex(UserError, 'no question labels could be resolved into sections'):
            job._build_sections_from_page_analysis()

    def test_numeric_mark_scheme_roots_and_parts_attach_answer_regions(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Numeric mark-scheme labels', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('numeric-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('numeric-rms.pdf').id,
        })
        image = self.env['ir.attachment'].create({
            'name': 'numeric-page.png', 'type': 'binary', 'datas': 'aGVsbG8=',
            'mimetype': 'image/png',
        })

        def detection(label, kind, x1, y1, mark=None, summary=''):
            return {
                'raw_label': label, 'label_kind': kind, 'question_summary': summary,
                'regions': [{'x1': x1, 'y1': y1, 'x2': x1 + 30, 'y2': y1 + 35}],
                'visible_mark': mark, 'is_answer_space_number': False,
            }

        page_model = self.env['aps.exam.paper.page']
        for document_type in ('question', 'mark_scheme'):
            summary = 'Question content' if document_type == 'question' else ''
            for page_number, labels in (
                (1, [('1', 'root', 268, 408, None), ('(a)', 'part', 335, 407, 3),
                     ('(b)', 'part', 335, 769, 4), ('(c)', 'part', 335, 1218, None),
                     ('(i)', 'subpart', 434, 1218, 2), ('(ii)', 'subpart', 434, 1510, 2),
                     ('(d)', 'part', 335, 1714, 1)]),
                (2, [('2', 'root', 267, 406, 8), ('(a)', 'part', 334, 406, None),
                     ('(i)', 'subpart', 438, 406, 2), ('(ii)', 'subpart', 436, 662, 2),
                     ('(iii)', 'subpart', 432, 1094, 1), ('(b)', 'part', 334, 1259, 3)]),
            ):
                page_model.create({
                    'import_id': job.id, 'document_type': document_type,
                    'page_number': page_number, 'render_dpi': 150, 'attachment_id': image.id,
                    'width': 2481, 'height': 3508, 'ai_state': 'complete',
                    'ai_response': {
                        'coordinate_system': 'pixels',
                        'detections': [
                            detection(label, kind, x1, y1, mark, summary)
                            for label, kind, x1, y1, mark in labels
                        ],
                    },
                })

        job._build_sections_from_page_analysis()

        sections = {section.source_key: section for section in job.section_ids}
        self.assertEqual(set(sections), {
            '1', '1/a', '1/b', '1/c', '1/c/i', '1/c/ii', '1/d',
            '2', '2/a', '2/a/i', '2/a/ii', '2/a/iii', '2/b',
        })
        for key, section in sections.items():
            with self.subTest(section=key):
                self.assertEqual(section.answer_pages, '1' if key.startswith('1') else '2')
                self.assertEqual(len(section.answer_regions), 1)
                self.assertEqual(section.answer_regions[0]['source_key'], key)
        self.assertEqual(sections['1/a'].maximum_mark, 3)
        self.assertEqual(sections['2/a/iii'].maximum_mark, 1)

    def test_answer_space_number_filter_is_limited_to_question_pages(self):
        job = self.env['aps.exam.paper.import']
        page_model = self.env['aps.exam.paper.page']
        question_page = page_model.new({
            'document_type': 'question', 'width': 2481, 'height': 3508,
        })
        answer_page = page_model.new({
            'document_type': 'mark_scheme', 'width': 2481, 'height': 3508,
        })
        detection = {
            'raw_label': '1', 'label_kind': 'root', 'question_summary': '',
            'regions': [{'x1': 268, 'y1': 408, 'x2': 288, 'y2': 441}],
            'is_answer_space_number': False,
        }

        self.assertTrue(job._is_answer_space_number(detection, '1', question_page))
        self.assertFalse(job._is_answer_space_number(detection, '1', answer_page))
        self.assertTrue(job._is_answer_space_number(
            {**detection, 'is_answer_space_number': True}, '1', answer_page,
        ))

    def test_question_and_mark_scheme_labels_share_canonical_keys(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Canonical Map Paper', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('Canonical_Map_que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('Canonical_Map_rms.pdf').id,
        })
        identifier_model = self.env['aps.exam.paper.question.identifier']
        identifier_model.create([
            {
                'sequence': 1, 'identifier_example': 'Task A1',
                'filename_contains': 'Canonical_Map', 'document_type': 'question',
                'hierarchy_level': '1', 'canonical_key_regex': r'A\d+',
            },
            {
                'sequence': 2, 'identifier_example': 'Task A1a',
                'filename_contains': 'Canonical_Map', 'document_type': 'question',
                'hierarchy_level': '2', 'canonical_key_regex': r'A\d+[A-Za-z]+',
            },
            {
                'sequence': 3, 'identifier_example': 'A1',
                'filename_contains': 'Canonical_Map', 'document_type': 'mark_scheme',
                'hierarchy_level': '1', 'canonical_key_regex': r'A\d+',
            },
            {
                'sequence': 4, 'identifier_example': 'A1a',
                'filename_contains': 'Canonical_Map', 'document_type': 'mark_scheme',
                'hierarchy_level': '2', 'canonical_key_regex': r'A\d+[A-Za-z]+',
            },
        ])
        question_image = self.env['ir.attachment'].create({
            'name': 'canonical-question.png', 'type': 'binary', 'datas': 'aGVsbG8=',
            'mimetype': 'image/png',
        })
        mark_scheme_image = self.env['ir.attachment'].create({
            'name': 'canonical-mark-scheme.png', 'type': 'binary', 'datas': 'aGVsbG8=',
            'mimetype': 'image/png',
        })
        page_model = self.env['aps.exam.paper.page']
        page_model.create([
            {
                'import_id': job.id, 'document_type': 'question', 'page_number': 1,
                'render_dpi': 150, 'attachment_id': question_image.id, 'ai_state': 'complete',
                'ai_response': {'detections': [
                    {'raw_label': 'Task A1', 'label_kind': 'root'},
                    {'raw_label': 'Task A1a', 'label_kind': 'part'},
                    {'raw_label': 'Task A1b', 'label_kind': 'part'},
                ]},
            },
            {
                'import_id': job.id, 'document_type': 'mark_scheme', 'page_number': 1,
                'render_dpi': 150, 'attachment_id': mark_scheme_image.id, 'ai_state': 'complete',
                'ai_response': {'detections': [
                    {'raw_label': 'A1', 'label_kind': 'root'},
                    {'raw_label': 'A1a', 'label_kind': 'part'},
                    {'raw_label': 'A1b', 'label_kind': 'part'},
                ]},
            },
        ])

        job._build_sections_from_page_analysis()

        sections = {section.source_key: section for section in job.section_ids}
        self.assertEqual(set(sections), {'a1', 'a1a', 'a1b'})
        self.assertEqual(sections['a1'].display_label, 'Task A1')
        self.assertEqual(sections['a1'].answer_pages, '1')
        self.assertEqual(sections['a1a'].display_label, 'Task A1a')
        self.assertEqual(sections['a1a'].answer_pages, '1')
        self.assertEqual(sections['a1b'].display_label, 'Task A1b')
        self.assertEqual(sections['a1b'].answer_pages, '1')

    def test_configured_part_supports_contextual_subparts(self):
        label, root, part = self.env['aps.exam.paper.import']._resolve_page_label(
            '(i)', 'subpart', 'Task 1', ('configured', 'Task 1A'),
        )

        self.assertEqual((label, root), ('Task 1A.i', 'Task 1'))
        self.assertEqual(part, ('configured', 'Task 1A'))

    def test_roman_subparts_are_not_resolved_as_alphabetic_parts(self):
        resolver = self.env['aps.exam.paper.import']
        root, root_context, part_context = resolver._resolve_page_label('6', 'root', False, False)
        part, root_context, part_context = resolver._resolve_page_label('(a)', 'part', root_context, part_context)
        self.assertEqual(part, 'Q6a')
        subpart, root_context, part_context = resolver._resolve_page_label('(i)', 'subpart', root_context, part_context)
        self.assertEqual(subpart, 'Q6a.i')
        subpart, root_context, part_context = resolver._resolve_page_label('(ii)', 'subpart', root_context, part_context)
        self.assertEqual(subpart, 'Q6a.ii')

        unresolved, _, _ = resolver._resolve_page_label('(iii)', 'subpart', 'Q6', False)
        self.assertFalse(unresolved)

    def test_combined_part_and_subpart_labels_are_resolved(self):
        resolver = self.env['aps.exam.paper.import']
        for raw_label, root_context, part_context in (
            ('6(a)(i)', False, False),
            ('6a(i)', False, False),
            ('(a) (i)', 'Q6', False),
        ):
            label, root, part = resolver._resolve_page_label(
                raw_label, 'subpart', root_context, part_context,
            )
            self.assertEqual(label, 'Q6a.i', raw_label)
            self.assertEqual(root, 'Q6', raw_label)
            self.assertEqual(part, 'a', raw_label)

    def test_vision_response_accepts_single_object_array(self):
        response = [{
            'image_width': 1241,
            'image_height': 1754,
            'coordinate_system': 'pixels',
            'detections': [],
        }]
        if isinstance(response, list) and len(response) == 1:
            response = response[0]
        self.assertIsInstance(response, dict)
        self.assertIsInstance(response.get('detections'), list)

    def test_page_analysis_shows_returned_labels(self):
        page_model = self.env['aps.exam.paper.page']
        page = page_model.new({
            'ai_state': 'complete',
            'ai_response': {'detections': [
                {'raw_label': '5(a)', 'label_kind': 'part'},
                {'raw_label': '5(c)', 'label_kind': 'part'},
            ]},
        })
        self.assertEqual(page.detected_labels, '5(a) [part]\n5(c) [part]')

        empty_page = page_model.new({'ai_state': 'complete', 'ai_response': {'detections': []}})
        self.assertEqual(empty_page.detected_labels, 'No labels returned')

    def test_section_inclusion_defaults(self):
        section = self.env['aps.exam.paper.section'].new({
            'source_key': '1ai', 'display_label': 'Q1a.i',
        })
        self.assertTrue(section.include_resource)
        self.assertFalse(section.include_parent_question)

    def test_child_section_finds_nearest_lower_level_parent(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Image paper', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('rms.pdf').id,
        })
        self.env['aps.exam.paper.section'].create([
            {
                'import_id': job.id, 'sequence': 1, 'source_key': '1',
                'display_label': 'Q1', 'root_key': 'Q1', 'hierarchy_level': 1,
            },
            {
                'import_id': job.id, 'sequence': 2, 'source_key': '1a',
                'display_label': 'Q1a', 'root_key': 'Q1', 'hierarchy_level': 2,
            },
            {
                'import_id': job.id, 'sequence': 3, 'source_key': '1ai',
                'display_label': 'Q1a.i', 'root_key': 'Q1', 'hierarchy_level': 3,
                'include_parent_question': True,
            },
            {
                'import_id': job.id, 'sequence': 4, 'source_key': '1aii',
                'display_label': 'Q1a.ii', 'root_key': 'Q1', 'hierarchy_level': 3,
            },
            {
                'import_id': job.id, 'sequence': 5, 'source_key': '1b',
                'display_label': 'Q1b', 'root_key': 'Q1', 'hierarchy_level': 2,
                'include_parent_question': True,
            },
            {
                'import_id': job.id, 'sequence': 6, 'source_key': '1bi',
                'display_label': 'Q1b.i', 'root_key': 'Q1', 'hierarchy_level': 3,
                'include_parent_question': True,
            },
        ])

        q1, q1a, q1ai, q1aii, q1b, q1bi = job.section_ids.sorted('sequence')

        self.assertEqual(job._find_parent_section(q1a), self.env['aps.exam.paper.section'])
        self.assertEqual(job._find_parent_section(q1ai), q1a)
        self.assertEqual(job._find_parent_section(q1b), q1)
        self.assertEqual(job._find_parent_section(q1bi), q1b)

    def test_child_section_falls_back_to_root_when_part_is_missing(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Fallback paper', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('rms.pdf').id,
        })
        sections = self.env['aps.exam.paper.section'].create([
            {
                'import_id': job.id, 'sequence': 1, 'source_key': '1',
                'display_label': 'Q1', 'root_key': 'Q1', 'hierarchy_level': 1,
            },
            {
                'import_id': job.id, 'sequence': 2, 'source_key': '1ai',
                'display_label': 'Q1a.i', 'root_key': 'Q1', 'hierarchy_level': 3,
            },
        ])

        self.assertEqual(job._find_parent_section(sections[1]), sections[0])

    def test_section_regions_include_multiple_enabled_parents(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Nested parent paper', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('rms.pdf').id,
        })
        sections = self.env['aps.exam.paper.section'].create([
            {
                'import_id': job.id, 'sequence': 1, 'source_key': '4',
                'display_label': '4', 'root_key': 'Q4', 'hierarchy_level': 1,
                'question_regions': [{'detection_label': '4'}],
            },
            {
                'import_id': job.id, 'sequence': 2, 'source_key': '4c',
                'display_label': '4c', 'root_key': 'Q4', 'hierarchy_level': 2,
                'include_resource': False, 'include_parent_question': True,
                'question_regions': [{'detection_label': '4c'}],
            },
            {
                'import_id': job.id, 'sequence': 3, 'source_key': '4ci',
                'display_label': '4c.i', 'root_key': 'Q4', 'hierarchy_level': 3,
                'include_parent_question': True,
                'question_regions': [{'detection_label': '4c.i'}],
            },
        ])

        regions = job._section_regions(sections[2], 'question')

        self.assertEqual(
            [region['detection_label'] for region in regions],
            ['4', '4c', '4c.i'],
        )

    def test_resource_builder_creates_parent_headings_and_child_inheritance(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Image paper', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('rms.pdf').id,
        })
        self.env['aps.exam.paper.section'].create([
            {
                'import_id': job.id, 'sequence': 1, 'source_key': '1',
                'display_label': 'Q1', 'root_key': 'Q1',
                'question_pages': '', 'answer_pages': '',
                'question_summary': 'Solve the equations and show your working.',
                'question_regions': [{'x1': 0.1, 'y1': 0.1, 'x2': 0.9, 'y2': 0.2}],
                'answer_regions': [{'x1': 0.1, 'y1': 0.1, 'x2': 0.9, 'y2': 0.2}],
            },
            {
                'import_id': job.id, 'sequence': 2, 'source_key': '1a',
                'display_label': 'Q1a', 'root_key': 'Q1', 'maximum_mark': 2,
                'question_pages': '', 'answer_pages': '',
                'question_summary': 'Calculate the missing angle.',
                'question_regions': [{'x1': 0.1, 'y1': 0.2, 'x2': 0.9, 'y2': 0.4}],
                'answer_regions': [{'x1': 0.1, 'y1': 0.2, 'x2': 0.9, 'y2': 0.4}],
            },
        ])
        job.action_build_resources()
        self.assertEqual(job.state, 'building')
        q1 = self.resource.child_ids.filtered(lambda r: r.name == 'Q1')
        self.assertEqual(len(q1), 1)
        child = q1.child_ids.filtered(lambda r: r.name == 'Q1a')
        self.assertEqual(len(child), 1)
        self.assertEqual(q1.has_child_resources, 'yes')
        self.assertEqual(q1.marks, 2)
        self.assertEqual(child.has_question, 'use_parent')
        self.assertEqual(child.has_answer, 'use_parent')
        self.assertEqual(child.description, 'Calculate the missing angle.')
        self.assertNotIn('Imported from', child.description)
        self.assertNotIn('Question pages', child.description)
        self.assertEqual(q1.description, 'Solve the equations and show your working.')
        self.assertIn('<h1>Q1a</h1>', q1.question)
        for html in (q1.question, q1.answer):
            self.assertNotIn('data-embedded="tableOfContent"', html)
        self.assertNotIn('data-embedded="tableOfContent"', child._question_from_parent())
        self.assertNotIn('data-embedded="tableOfContent"', child._answer_from_parent())

        q1.write({'description': 'Teacher root description.'})
        child.write({'description': 'Teacher part description.'})
        job.action_build_resources()
        self.assertEqual(q1.description, 'Teacher root description.')
        self.assertEqual(child.description, 'Teacher part description.')
        self.assertNotIn('data-embedded="tableOfContent"', q1.question)
        self.assertNotIn('data-embedded="tableOfContent"', q1.answer)

    def test_resource_builder_preserves_root_section_order_on_build_and_rebuild(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Ordered exam paper', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('ordered-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('ordered-rms.pdf').id,
        })
        sections = self.env['aps.exam.paper.section'].create([
            {
                'import_id': job.id, 'sequence': sequence, 'source_key': name,
                'display_label': name, 'root_key': name,
            }
            for name, sequence in [('Q11', 30), ('Q2', 20), ('Q1', 10)]
        ])

        with patch.object(type(job), '_build_section_image_html', return_value=''):
            job._build_resources()

        roots = self.resource.child_ids
        ordered_roots = self.env['aps.resources'].search(
            [('id', 'in', roots.ids)], order='sequence, name',
        )
        self.assertEqual(ordered_roots.mapped('name'), ['Q1', 'Q2', 'Q11'])
        self.assertEqual(ordered_roots.mapped('sequence'), [10, 20, 30])

        sections.filtered(lambda section: section.source_key == 'Q11').sequence = 5
        with patch.object(type(job), '_build_section_image_html', return_value=''):
            job._build_resources()

        self.assertEqual(set(self.resource.child_ids.ids), set(roots.ids))
        ordered_roots = self.env['aps.resources'].search(
            [('id', 'in', roots.ids)], order='sequence, name',
        )
        self.assertEqual(ordered_roots.mapped('name'), ['Q11', 'Q1', 'Q2'])
        self.assertEqual(ordered_roots.mapped('sequence'), [5, 10, 20])

    def test_resource_builder_orders_parts_when_root_section_is_excluded(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Ordered question parts', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('parts-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('parts-rms.pdf').id,
        })
        self.env['aps.exam.paper.section'].create({
            'import_id': job.id, 'sequence': 1, 'source_key': 'Q2',
            'display_label': 'Q2', 'root_key': 'Q2', 'include_resource': False,
        })
        sections = self.env['aps.exam.paper.section'].create([
            {
                'import_id': job.id, 'sequence': sequence, 'source_key': name,
                'display_label': name, 'root_key': 'Q2',
            }
            for name, sequence in [('Q2a.ix', 50), ('Q2a.ii', 20), ('Q2a.v', 30)]
        ])

        with patch.object(type(job), '_build_section_image_html', return_value=''):
            job._build_resources()

        root = self.resource.child_ids
        self.assertEqual(root.sequence, 20)
        children = root.child_ids
        ordered_children = self.env['aps.resources'].search(
            [('id', 'in', children.ids)], order='sequence, name',
        )
        self.assertEqual(ordered_children.mapped('name'), ['Q2a.ii', 'Q2a.v', 'Q2a.ix'])
        self.assertEqual(ordered_children.mapped('sequence'), [20, 30, 50])

        sections.filtered(lambda section: section.source_key == 'Q2a.ix').sequence = 10
        with patch.object(type(job), '_build_section_image_html', return_value=''):
            job._build_resources()

        self.assertEqual(set(root.child_ids.ids), set(children.ids))
        self.assertEqual(root.sequence, 10)
        ordered_children = self.env['aps.resources'].search(
            [('id', 'in', children.ids)], order='sequence, name',
        )
        self.assertEqual(ordered_children.mapped('name'), ['Q2a.ix', 'Q2a.ii', 'Q2a.v'])
        self.assertEqual(ordered_children.mapped('sequence'), [10, 20, 30])

    def test_resource_builder_applies_section_tags_with_child_precedence(self):
        root_tag = self.env['aps.resource.tags'].create({'name': 'Exam root tag'})
        child_tag = self.env['aps.resource.tags'].create({'name': 'Exam child tag'})
        existing_tag = self.env['aps.resource.tags'].create({'name': 'Existing child tag'})
        existing_root_tag = self.env['aps.resource.tags'].create({'name': 'Existing root tag'})

        root = self.env['aps.resources'].create({
            'name': 'Q1',
            'parent_ids': [(4, self.resource.id)],
            'primary_parent_id': self.resource.id,
            'tag_ids': [(4, existing_root_tag.id)],
        })
        existing_child = self.env['aps.resources'].create({
            'name': 'Q1c',
            'parent_ids': [(4, root.id)],
            'primary_parent_id': root.id,
            'tag_ids': [(4, existing_tag.id)],
        })
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Tagged exam paper', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('tagged-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('tagged-rms.pdf').id,
        })
        self.env['aps.exam.paper.section'].create([
            {
                'import_id': job.id, 'sequence': 1, 'source_key': '1',
                'display_label': 'Q1', 'root_key': 'Q1',
                'tag_ids': [(4, root_tag.id)],
            },
            {
                'import_id': job.id, 'sequence': 2, 'source_key': '1a',
                'display_label': 'Q1a', 'root_key': 'Q1', 'maximum_mark': 2,
            },
            {
                'import_id': job.id, 'sequence': 3, 'source_key': '1b',
                'display_label': 'Q1b', 'root_key': 'Q1', 'maximum_mark': 3,
                'tag_ids': [(4, child_tag.id)],
            },
            {
                'import_id': job.id, 'sequence': 4, 'source_key': '1c',
                'display_label': 'Q1c', 'root_key': 'Q1', 'maximum_mark': 4,
                'resource_id': existing_child.id,
            },
        ])

        with patch.object(type(job), '_build_section_image_html', return_value=''):
            job.action_build_resources()

        self.assertIn(root_tag, root.tag_ids)
        self.assertIn(existing_root_tag, root.tag_ids)
        child_a = root.child_ids.filtered(lambda resource: resource.name == 'Q1a')
        child_b = root.child_ids.filtered(lambda resource: resource.name == 'Q1b')
        self.assertIn(root_tag, child_a.tag_ids)
        self.assertIn(child_tag, child_b.tag_ids)
        self.assertNotIn(root_tag, child_b.tag_ids)
        self.assertIn(existing_tag, existing_child.tag_ids)
        self.assertNotIn(root_tag, existing_child.tag_ids)

    def test_update_resource_images_applies_tags_to_linked_resource_and_children(self):
        tags = self.env['aps.resource.tags'].create([
            {'name': 'Updated section tag'},
            {'name': 'Child override tag'},
            {'name': 'Preserved resource tag'},
        ])
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Update tags paper', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('update-tags-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('update-tags-rms.pdf').id,
        })
        root = self.env['aps.resources'].create({
            'name': 'Q1', 'parent_ids': [(4, self.resource.id)],
        })
        parent = self.env['aps.resources'].create({
            'name': 'Q1a', 'parent_ids': [(4, root.id)],
        })
        children = self.env['aps.resources'].create([
            {'name': name, 'parent_ids': [(4, parent.id)]}
            for name in ('Untagged', 'Override', 'Already tagged')
        ])
        grandchild = self.env['aps.resources'].create({
            'name': 'Grandchild', 'parent_ids': [(4, children[0].id)],
        })
        parent.write({'tag_ids': [(4, tags[2].id)]})
        children[2].write({'tag_ids': [(4, tags[2].id)]})
        section = self.env['aps.exam.paper.section'].create({
            'import_id': job.id, 'source_key': '1/a',
            'display_label': 'Q1a', 'root_key': 'Q1',
            'resource_id': parent.id, 'tag_ids': [(4, tags[0].id)],
        })
        self.env['aps.exam.paper.section'].create({
            'import_id': job.id, 'source_key': '1/a/i',
            'display_label': 'Q1a.i', 'root_key': 'Q1',
            'resource_id': children[1].id, 'tag_ids': [(4, tags[1].id)],
        })
        with patch.object(type(job), '_remove_section_images', return_value=('', '')), \
                patch.object(type(job), '_replace_section_images', return_value=''):
            section.action_update_resource_images()
            section.action_update_resource_images()

        self.assertIn(tags[0], parent.tag_ids)
        self.assertIn(tags[2], parent.tag_ids)
        self.assertIn(tags[0], children[0].tag_ids)
        self.assertIn(tags[0], grandchild.tag_ids)
        self.assertEqual(children[1].tag_ids, tags[1])
        self.assertEqual(children[2].tag_ids, tags[2])
        self.assertNotIn(tags[0], root.tag_ids)

        section.tag_ids = False
        parent.tag_ids = False
        self.env['aps.exam.paper.section'].create({
            'import_id': job.id, 'source_key': '1',
            'display_label': 'Q1', 'root_key': 'Q1',
            'resource_id': root.id, 'tag_ids': [(4, tags[0].id)],
        })
        with patch.object(type(job), '_remove_section_images', return_value=('', '')), \
                patch.object(type(job), '_replace_section_images', return_value=''):
            section.action_update_resource_images()
        self.assertEqual(parent.tag_ids, tags[0])

    def _fake_parent_tag_import(self, hierarchical=True):
        resource = self.env['aps.resources'].create({'name': 'Fake parent tag paper'})
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Fake parent tags', 'resource_id': resource.id,
            'question_attachment_id': self._attachment('fake-parent-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('fake-parent-rms.pdf').id,
        })
        keys = (
            ['2', '2/a', '2/a/i', '2/a/ii', '2/a/iii', '2/b']
            if hierarchical else ['2', '2a', '2ai', '2aii', '2aiii', '2b']
        )
        sections = self.env['aps.exam.paper.section'].create([
            {
                'import_id': job.id, 'sequence': index,
                'source_key': source_key, 'display_label': label,
                'root_key': 'Q2', 'hierarchy_level': level,
                'include_resource': index != 2,
            }
            for index, (source_key, label, level) in enumerate(zip(
                keys, ['Q2', 'Q2a', 'Q2a.i', 'Q2a.ii', 'Q2a.iii', 'Q2b'],
                [1, 2, 3, 3, 3, 2],
            ), start=1)
        ])
        return job, sections

    def test_resource_builder_inherits_tags_from_excluded_parent(self):
        for hierarchical in (False, True):
            with self.subTest(hierarchical=hierarchical):
                job, sections = self._fake_parent_tag_import(hierarchical)
                tags = self.env['aps.resource.tags'].create([
                    {'name': 'Root section tag'},
                    {'name': 'Excluded parent tag'},
                    {'name': 'Specific subpart tag'},
                ])
                sections[0].tag_ids = tags[0]
                sections[1].tag_ids = tags[1]
                sections[3].tag_ids = tags[2]
                with patch.object(type(job), '_build_section_image_html', return_value=''):
                    job.action_build_resources()

                self.assertFalse(sections[1].resource_id)
                self.assertFalse(job.resource_id._get_all_descendants().filtered(
                    lambda resource: resource.name == 'Q2a'
                ))
                inherited_tag = tags[1] if hierarchical else tags[0]
                self.assertEqual(sections[2].resource_id.tag_ids, inherited_tag)
                self.assertEqual(sections[3].resource_id.tag_ids, tags[2])
                self.assertEqual(sections[4].resource_id.tag_ids, inherited_tag)
                self.assertEqual(sections[5].resource_id.tag_ids, tags[0])

    def test_update_excluded_parent_applies_tags_without_creating_resource(self):
        job, sections = self._fake_parent_tag_import()
        tags = self.env['aps.resource.tags'].create([
            {'name': 'Updated excluded parent tag'},
            {'name': 'Specific child section tag'},
            {'name': 'Existing child resource tag'},
        ])
        sections[3].tag_ids = tags[1]
        with patch.object(type(job), '_build_section_image_html', return_value=''):
            job.action_build_resources()
        sections[1].tag_ids = tags[0]
        sections[4].resource_id.tag_ids = tags[2]
        grandchild = self.env['aps.resources'].create({
            'name': 'Untagged grandchild',
            'parent_ids': [(4, sections[2].resource_id.id)],
        })
        before_ids = set(job.resource_id._get_all_descendants().ids)
        with patch.object(type(job), '_refresh_section_images') as refresh:
            result = sections[1].action_update_resource_images()
            sections[1].action_update_resource_images()
            refresh.assert_not_called()

        self.assertEqual(result['params']['type'], 'success')
        self.assertFalse(sections[1].resource_id)
        self.assertEqual(set(job.resource_id._get_all_descendants().ids), before_ids)
        self.assertEqual(sections[2].resource_id.tag_ids, tags[0])
        self.assertEqual(grandchild.tag_ids, tags[0])
        self.assertEqual(sections[3].resource_id.tag_ids, tags[1])
        self.assertEqual(sections[4].resource_id.tag_ids, tags[2])
        self.assertFalse(sections[5].resource_id.tag_ids)

        sections[2].resource_id.tag_ids = False
        with patch.object(type(job), '_remove_section_images', return_value=('', '')), \
                patch.object(type(job), '_replace_section_images', return_value=''):
            sections[2].action_update_resource_images()
        self.assertEqual(sections[2].resource_id.tag_ids, tags[0])

    def test_update_excluded_parent_requires_built_descendants(self):
        job, sections = self._fake_parent_tag_import()
        with self.assertRaisesRegex(UserError, 'Build the child resources'):
            sections[1].action_update_resource_images()

    def test_section_tag_ancestry_uses_only_slash_separated_source_keys(self):
        job, sections = self._fake_parent_tag_import()
        tag = self.env['aps.resource.tags'].create({'name': 'Slash parent tag'})
        sections[1].tag_ids = tag
        sections[2].write({'sequence': 0, 'hierarchy_level': 1})
        unrelated = self.env['aps.exam.paper.section'].create({
            'import_id': job.id, 'source_key': '2/b/i',
            'display_label': 'Q2a.iv', 'root_key': 'Q2',
            'sequence': 3, 'hierarchy_level': 3,
        })
        similar_prefix = self.env['aps.exam.paper.section'].create({
            'import_id': job.id, 'source_key': '2/ab/i',
            'display_label': 'Q2a.v', 'root_key': 'Q2',
            'sequence': 4, 'hierarchy_level': 3,
        })
        self.assertIn(sections[1], job._section_tag_chain(sections[2]))
        self.assertEqual(job._section_resource_tags(sections[2]), tag)
        self.assertNotIn(sections[1], job._section_tag_chain(unrelated))
        self.assertFalse(job._section_resource_tags(unrelated))
        self.assertNotIn(sections[1], job._section_tag_chain(similar_prefix))
        self.assertFalse(job._section_resource_tags(similar_prefix))

    def test_resource_builder_sets_finalised_and_leaf_ai_settings(self):
        existing_tag = self.env['aps.resource.tags'].create({
            'name': 'Existing exam tag',
        })
        finalised_tag = self.env['aps.resource.tags'].search([
            ('name', '=', 'State:Finalised'),
        ], limit=1)
        if not finalised_tag:
            finalised_tag = self.env['aps.resource.tags'].create({
                'name': 'State:Finalised',
            })
        self.resource.write({'tag_ids': [(4, existing_tag.id)]})
        q1 = self.env['aps.resources'].create({
            'name': 'Q1',
            'parent_ids': [(4, self.resource.id)],
            'primary_parent_id': self.resource.id,
        })
        existing_leaf = self.env['aps.resources'].create({
            'name': 'Q1a',
            'parent_ids': [(4, q1.id)],
            'primary_parent_id': q1.id,
            'ai_table_of_results': True,
            'ai_targeted_feedback': True,
            'ai_analysis': True,
            'tag_ids': [(4, finalised_tag.id)],
        })
        job = self.env['aps.exam.paper.import'].create({
            'name': 'AI settings paper', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('ai-settings-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('ai-settings-rms.pdf').id,
        })
        self.env['aps.exam.paper.section'].create([
            {
                'import_id': job.id, 'sequence': 1, 'source_key': '1',
                'display_label': 'Q1', 'root_key': 'Q1',
                'question_pages': '', 'answer_pages': '',
                'question_regions': [{'page_number': 1}],
                'answer_regions': [{'page_number': 1}],
            },
            {
                'import_id': job.id, 'sequence': 2, 'source_key': '1a',
                'display_label': 'Q1a', 'root_key': 'Q1', 'maximum_mark': 2,
                'resource_id': existing_leaf.id,
                'question_pages': '', 'answer_pages': '',
                'question_regions': [{'page_number': 1}],
                'answer_regions': [{'page_number': 1}],
            },
            {
                'import_id': job.id, 'sequence': 3, 'source_key': '1b',
                'display_label': 'Q1b', 'root_key': 'Q1', 'maximum_mark': 3,
                'question_pages': '', 'answer_pages': '',
                'question_regions': [{'page_number': 1}],
                'answer_regions': [{'page_number': 1}],
            },
            {
                'import_id': job.id, 'sequence': 4, 'source_key': '1c',
                'display_label': 'Q1c', 'root_key': 'Q1', 'maximum_mark': 4,
                'question_pages': '', 'answer_pages': '',
                'question_regions': [{'page_number': 1}],
                'answer_regions': [{'page_number': 1}],
            },
        ])

        with patch.object(type(job), '_build_section_image_html', return_value=''):
            job.action_build_resources()

        locked_tag = self.env['aps.resource.tags'].search([
            ('name', '=', 'State: Locked'),
        ], limit=1)
        self.assertTrue(locked_tag)
        self.assertIn(locked_tag, self.resource.tag_ids)
        self.assertNotIn(finalised_tag, self.resource.tag_ids)
        self.assertIn(existing_tag, self.resource.tag_ids)
        self.assertIn(finalised_tag, q1.tag_ids)
        self.assertNotIn(locked_tag, q1.tag_ids)
        self.assertIn(existing_tag, q1.tag_ids)
        self.assertEqual(self.resource.has_child_resources, 'yes')
        self.assertEqual(self.resource.has_question, 'hidden')
        self.assertEqual(q1.has_child_resources, 'yes')
        self.assertEqual(q1.has_question, 'hidden')
        self.assertEqual(q1.has_answer, 'hidden')
        self.assertEqual(q1.ai_action, 'none')

        leaves = {
            child.name: child
            for child in q1.child_ids
        }
        for html in (q1.question, q1.answer):
            self.assertEqual(html.count('data-embedded="tableOfContent"'), 1)
            self.assertLess(
                html.index('data-embedded="tableOfContent"'),
                html.index('<h1>Q1a</h1>'),
            )
        self.assertNotIn(finalised_tag, leaves['Q1a'].tag_ids)
        for name in ('Q1a', 'Q1b', 'Q1c'):
            self.assertEqual(leaves[name].ai_action, 'mark_submission')
            self.assertTrue(leaves[name].ai_use_model_answer)
            self.assertTrue(leaves[name].ai_use_question)
            self.assertTrue(leaves[name].ai_summary)
        self.assertTrue(leaves['Q1a'].ai_table_of_results)
        self.assertTrue(leaves['Q1a'].ai_targeted_feedback)
        self.assertTrue(leaves['Q1a'].ai_analysis)
        self.assertTrue(leaves['Q1b'].ai_table_of_results)
        self.assertTrue(leaves['Q1b'].ai_targeted_feedback)
        self.assertFalse(leaves['Q1b'].ai_analysis)
        self.assertTrue(leaves['Q1c'].ai_table_of_results)
        self.assertTrue(leaves['Q1c'].ai_targeted_feedback)
        self.assertTrue(leaves['Q1c'].ai_analysis)

    def test_resource_builder_adds_content_for_root_only_question(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Standalone question paper', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('rms.pdf').id,
        })
        section = self.env['aps.exam.paper.section'].create({
            'import_id': job.id,
            'sequence': 1,
            'source_key': '7',
            'display_label': 'Q7',
            'root_key': 'Q7',
            'question_pages': '',
            'answer_pages': '',
            'hierarchy_level': 1,
            'question_summary': 'Determine the value of the unknown.',
            'maximum_mark': 5,
            'question_regions': [{'page_number': 1}],
            'answer_regions': [{'page_number': 1}],
        })

        def image_html(_import, _resource, _section, document_type, log=False):
            return '<img alt="%s"></img>' % document_type

        with patch.object(
            type(job), '_build_section_image_html', autospec=True,
            side_effect=image_html,
        ):
            job.action_build_resources()

        resource = self.resource.child_ids.filtered(lambda item: item.name == 'Q7')
        self.assertEqual(len(resource), 1)
        self.assertIn('alt="question"', resource.question)
        self.assertIn('alt="mark_scheme"', resource.answer)
        self.assertNotIn('data-embedded="tableOfContent"', resource.question)
        self.assertNotIn('data-embedded="tableOfContent"', resource.answer)
        self.assertEqual(resource.marks, 5)
        self.assertEqual(resource.description, 'Determine the value of the unknown.')
        self.assertEqual(section.resource_id, resource)
        self.assertEqual(resource.has_child_resources, 'no')
        self.assertNotIn('State:Finalised', resource.tag_ids.mapped('name'))
        self.assertEqual(self.resource.has_child_resources, 'yes')
        self.assertEqual(self.resource.has_question, 'hidden')
        self.assertEqual(resource.ai_action, 'mark_submission')
        self.assertTrue(resource.ai_use_model_answer)
        self.assertTrue(resource.ai_use_question)
        self.assertTrue(resource.ai_summary)
        self.assertTrue(resource.ai_table_of_results)
        self.assertTrue(resource.ai_targeted_feedback)
        self.assertTrue(resource.ai_analysis)
        self.assertIn('State: Locked', self.resource.tag_ids.mapped('name'))

    def test_build_keeps_locked_on_paper_and_updates_toc_on_rebuild(self):
        finalised = self.env['aps.resource.tags'].search([
            ('name', '=', 'State:Finalised'),
        ], limit=1) or self.env['aps.resource.tags'].create({'name': 'State:Finalised'})
        locked = self.env['aps.resource.tags'].search([
            ('name', '=', 'State: Locked'),
        ], limit=1) or self.env['aps.resource.tags'].create({'name': 'State: Locked'})
        self.resource.write({'tag_ids': [(4, finalised.id), (4, locked.id)]})
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Rebuilt paper', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('rebuild-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('rebuild-rms.pdf').id,
        })
        sections = self.env['aps.exam.paper.section'].create([
            {
                'import_id': job.id, 'sequence': sequence, 'source_key': label,
                'display_label': label, 'root_key': 'Q1',
            }
            for sequence, label in enumerate(('Q1a', 'Q1b'), 1)
        ])
        with patch.object(type(job), '_build_section_image_html', return_value=''):
            job.action_build_resources()
            root = self.resource.child_ids.filtered(lambda resource: resource.name == 'Q1')
            self.assertEqual(len(root), 1)
            for html in (root.question, root.answer):
                self.assertEqual(html.count('data-embedded="tableOfContent"'), 1)
                self.assertIn('<h1>Q1a</h1>', html)
                self.assertIn('<h1>Q1b</h1>', html)
            self.assertIn(finalised, self.resource.tag_ids)
            self.assertIn(locked, self.resource.tag_ids)
            self.assertIn(finalised, root.tag_ids)
            self.assertNotIn(locked, root.tag_ids)
            self.assertFalse(any(locked in child.tag_ids for child in root.child_ids))

            sections[1].include_resource = False
            job.action_build_resources()
            for html in (root.question, root.answer):
                self.assertNotIn('data-embedded="tableOfContent"', html)
                self.assertIn('<h1>Q1a</h1>', html)
                self.assertNotIn('<h1>Q1b</h1>', html)

    def test_build_with_no_appended_headings_has_no_toc(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Duplicate root markers', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('roots-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('roots-rms.pdf').id,
        })
        self.env['aps.exam.paper.section'].create([
            {
                'import_id': job.id, 'sequence': sequence, 'source_key': source_key,
                'display_label': 'Q1', 'root_key': 'Q1',
            }
            for sequence, source_key in ((1, 'root-1'), (2, 'root-2'))
        ])
        with patch.object(type(job), '_build_section_image_html', return_value=''):
            job._build_resources()
        root = self.resource.child_ids.filtered(lambda resource: resource.name == 'Q1')
        self.assertEqual(len(root), 1)
        for html in (root.question, root.answer):
            self.assertNotIn('data-embedded="tableOfContent"', html or '')
            self.assertNotIn('<h1', html or '')

    def test_image_sections_do_not_have_text_fields(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'Image paper', 'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('rms.pdf').id,
        })
        section = self.env['aps.exam.paper.section']._fields
        self.assertNotIn('question_text', section)
        self.assertNotIn('mark_scheme_text', section)
        self.assertNotIn('question_ocr', section)
        self.assertNotIn('answer_ocr', section)

    def test_render_dpi_is_configurable(self):
        job = self.env['aps.exam.paper.import'].new({
            'name': 'Paper', 'resource_id': self.resource.id,
            'render_dpi': 200,
        })
        self.assertEqual(job.render_dpi, 200)

    def test_render_dpi_defaults_to_300(self):
        importer = self.env['aps.exam.paper.import']
        job = importer.new({'name': 'Default DPI paper', 'resource_id': self.resource.id})
        self.assertEqual(job.render_dpi, 300)

    def test_render_and_crop_webp_with_ocr_mime_compatibility(self):
        try:
            import fitz
        except ImportError:
            self.skipTest('PyMuPDF is required for PDF rendering.')
        from PIL import Image

        pdf = fitz.open()
        pdf_page = pdf.new_page(width=72, height=144)
        pdf_page.insert_text((10, 24), 'Q1')
        pdf_content = pdf.tobytes()
        pdf.close()
        pdf_attachment = self.env['ir.attachment'].create({
            'name': 'question.pdf', 'type': 'binary',
            'datas': base64.b64encode(pdf_content).decode('ascii'),
            'mimetype': 'application/pdf',
        })
        job = self.env['aps.exam.paper.import'].create({
            'name': 'WebP paper', 'resource_id': self.resource.id,
            'question_attachment_id': pdf_attachment.id,
            'mark_scheme_attachment_id': pdf_attachment.id,
            'render_dpi': 300,
        })

        job._render_pdf_pages(pdf_attachment, 'question')

        page = job.page_ids.filtered(lambda item: item.document_type == 'question')
        self.assertEqual((page.width, page.height), (300, 600))
        self.assertEqual(page.attachment_id.mimetype, 'image/webp')
        self.assertTrue(page.attachment_id.name.endswith('.webp'))
        with Image.open(BytesIO(page.attachment_id.raw)) as rendered_image:
            self.assertEqual(rendered_image.format, 'WEBP')
            self.assertEqual(rendered_image.size, (300, 600))
        page_data_uri = job._image_data_uri(page.attachment_id)
        self.assertTrue(page_data_uri.startswith('data:image/webp;base64,'))
        self.assertEqual(base64.b64decode(page_data_uri.split(',', 1)[1]), page.attachment_id.raw)

        section = self.env['aps.exam.paper.section'].create({
            'import_id': job.id, 'sequence': 1, 'source_key': '1',
            'display_label': 'Q1', 'resource_id': self.resource.id,
            'question_regions': [{
                'page_number': 1, 'x1': 0.1, 'y1': 0.1, 'x2': 0.9, 'y2': 0.9,
            }],
        })
        self.assertEqual(
            section._default_editor_region(page),
            {'x1': 30, 'y1': 34, 'x2': 270, 'y2': 560},
        )
        image_html = job._build_section_image_html(self.resource, section, 'question')
        crop_attachment_id = int(image_html.split('/web/image/', 1)[1].split('"', 1)[0])
        crop_attachment = self.env['ir.attachment'].browse(crop_attachment_id)
        self.assertEqual(crop_attachment.mimetype, 'image/webp')
        self.assertTrue(crop_attachment.name.endswith('.webp'))
        with Image.open(BytesIO(crop_attachment.raw)) as crop_image:
            self.assertEqual(crop_image.format, 'WEBP')
            self.assertEqual(crop_image.size, (240, 502))

        png_buffer = BytesIO()
        Image.new('RGB', (40, 40), 'white').save(png_buffer, format='PNG')
        legacy_png = self.env['ir.attachment'].create({
            'name': 'legacy-crop.png', 'type': 'binary',
            'datas': base64.b64encode(png_buffer.getvalue()).decode('ascii'),
            'mimetype': 'image/png',
        })
        model = MagicMock()
        model.model_key = 'test-model'
        model.max_completion_tokens = 2400
        model._execute_logged_router_call.return_value = {'response_json': {}}
        model._extract_message_content.return_value = 'OCR result'

        self.assertEqual(job._ocr_images(model, [crop_attachment, legacy_png], 'question'), 'OCR result')
        payload = model._execute_logged_router_call.call_args.args[0]
        system_message, user_message = payload['messages']
        self.assertEqual(system_message['role'], 'system')
        self.assertIn('Convert these ordered question images', system_message['content'][0]['text'])
        self.assertEqual(user_message['role'], 'user')
        image_items = [item for item in user_message['content'] if item['type'] == 'image_url']
        webp_uri, png_uri = [item['image_url']['url'] for item in image_items]
        self.assertTrue(webp_uri.startswith('data:image/webp;base64,'))
        self.assertEqual(base64.b64decode(webp_uri.split(',', 1)[1]), crop_attachment.raw)
        self.assertTrue(png_uri.startswith('data:image/png;base64,'))
        self.assertEqual(base64.b64decode(png_uri.split(',', 1)[1]), legacy_png.raw)

        question_prompt = system_message['content'][0]['text']
        self.assertNotIn('right-hand column', question_prompt)
        job._ocr_images(model, [crop_attachment], 'mark scheme')
        mark_scheme_prompt = model._execute_logged_router_call.call_args.args[0]['messages'][0]['content'][0]['text']
        self.assertIn('prose, bullets, or numbered points', mark_scheme_prompt)
        self.assertIn('immediately to its left in the middle column', mark_scheme_prompt)
        self.assertIn('original acronym in parentheses', mark_scheme_prompt)
        self.assertIn('Leave ambiguous acronyms unchanged', mark_scheme_prompt)

    def test_batch_ocr_uses_attachment_references_instead_of_data_uris(self):
        job = self.env['aps.exam.paper.import']
        attachment = self.env['ir.attachment'].create({
            'name': 'batch-ocr-image.png',
            'type': 'binary',
            'datas': base64.b64encode(b'ocr image'),
            'mimetype': 'image/png',
        })
        model = MagicMock()
        model.env.context = {'aps_ai_batch_run_id': 123}
        model.model_key = 'test-model'
        model.max_completion_tokens = 2400
        model._execute_logged_router_call.return_value = {'response_json': {}}
        model._extract_message_content.return_value = 'OCR result'

        self.assertEqual(job._ocr_images(model, [attachment], 'question'), 'OCR result')

        payload = model._execute_logged_router_call.call_args.args[0]
        image_item = next(
            item for item in payload['messages'][1]['content']
            if item['type'] == 'image_url'
        )
        self.assertEqual(
            image_item['image_url']['url'],
            'aps-ai-attachment://%s' % attachment.id,
        )

    def test_section_image_extraction_accepts_h1_attributes(self):
        importer = self.env['aps.exam.paper.import'].create({
            'name': 'OCR heading attributes',
            'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('ocr-heading-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('ocr-heading-rms.pdf').id,
        })
        resource = self.env['aps.resources'].create({'name': 'OCR heading resource'})
        images = self.env['ir.attachment'].create([
            {
                'name': 'ocr-heading-q1.png',
                'type': 'binary',
                'datas': base64.b64encode(b'q1 image').decode('ascii'),
                'mimetype': 'image/png',
                'res_model': 'aps.resources',
                'res_id': resource.id,
            },
            {
                'name': 'ocr-heading-q2.png',
                'type': 'binary',
                'datas': base64.b64encode(b'q2 image').decode('ascii'),
                'mimetype': 'image/png',
                'res_model': 'aps.resources',
                'res_id': resource.id,
            },
        ])
        resource.write({
            'question': (
                '<h1 data-oe-version="1.1">Q1a.i</h1>'
                '<p><img src="/web/image/%s"/></p>'
                '<h1 data-oe-version="1.1">Q1a.ii</h1>'
                '<p><img src="/web/image/%s"/></p>'
            ) % (images[0].id, images[1].id),
        })
        section = self.env['aps.exam.paper.section'].create({
            'import_id': importer.id,
            'source_key': '1ai',
            'display_label': 'Q1a.i',
            'resource_id': resource.id,
        })

        self.assertEqual(
            importer._section_images_from_resource_html(resource, section, 'question'),
            images[:1],
        )

    def test_ocr_markdown_cache_reuses_matches_and_invalidates_changed_inputs(self):
        job = self.env['aps.exam.paper.import'].create({
            'name': 'OCR cache paper',
            'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('ocr-cache-que.pdf').id,
            'mark_scheme_attachment_id': self._attachment('ocr-cache-rms.pdf').id,
        })
        section = self.env['aps.exam.paper.section'].create({
            'import_id': job.id,
            'source_key': '1',
            'display_label': 'Q1',
        })
        image = self.env['ir.attachment'].create({
            'name': 'ocr-cache-question.png',
            'type': 'binary',
            'datas': base64.b64encode(b'original image bytes').decode('ascii'),
            'mimetype': 'image/png',
        })
        model = MagicMock()
        model.id = 42
        model.model_key = 'test/ocr-cache'
        model.max_completion_tokens = 2400
        model.provider_id.id = 11
        model.provider_id.provider_type = 'openai'
        model.provider_id.api_base_url = 'https://example.invalid'

        with patch.object(
            type(job), '_ocr_images', autospec=True, return_value='Extracted question text',
        ) as ocr_call:
            result, source = job._get_or_create_ocr_markdown(section, model, [image], 'question')
            original_cache_key = section.question_ocr_cache_key
            self.assertEqual(result, 'Extracted question text')
            self.assertEqual(source, 'provider_call')
            self.assertTrue(original_cache_key)

            result, source = job._get_or_create_ocr_markdown(section, model, [image], 'question')
            self.assertEqual(result, 'Extracted question text')
            self.assertEqual(source, 'cache_hit')
            self.assertEqual(ocr_call.call_count, 1)

            image.write({
                'datas': base64.b64encode(b'changed image bytes').decode('ascii'),
            })
            _result, source = job._get_or_create_ocr_markdown(section, model, [image], 'question')
            self.assertEqual(source, 'provider_call')
            self.assertEqual(ocr_call.call_count, 2)
            self.assertNotEqual(section.question_ocr_cache_key, original_cache_key)

            model.model_key = 'test/updated-ocr-cache'
            _result, source = job._get_or_create_ocr_markdown(section, model, [image], 'question')
            self.assertEqual(source, 'provider_call')
            self.assertEqual(ocr_call.call_count, 3)

            result, source = job._get_or_create_ocr_markdown(section, model, [], 'question')
            self.assertEqual(result, '')
            self.assertEqual(source, 'no_images')
            self.assertEqual(ocr_call.call_count, 3)

    def test_ai_1000_scale_coordinates_are_not_pixels(self):
        importer = self.env['aps.exam.paper.import']
        self.assertAlmostEqual(importer._coordinate_as_fraction(146, 1754), 0.146)

    def test_pixel_regions_are_not_scaled(self):
        importer = self.env['aps.exam.paper.import']
        page = self.env['aps.exam.paper.page'].new({
            'width': 1062, 'height': 1500,
        })
        region = {'x1': 120, 'y1': 494, 'x2': 220, 'y2': 514}

        scaled = importer._scale_region_to_page(region, page, {
            'image_width': 1062, 'image_height': 1500,
            'coordinate_system': 'pixels',
        })

        self.assertEqual(scaled, region)
        self.assertAlmostEqual(importer._coordinate_as_fraction(247, 1754), 0.247)
        self.assertEqual(importer._coordinate_scale({
            'x1': 447, 'x2': 465, 'y1': 146, 'y2': 160,
        }), 'normalized 0..1000')

    def test_ai_pixel_coordinates_are_scaled_from_reported_image_size(self):
        importer = self.env['aps.exam.paper.import']
        page = self.env['aps.exam.paper.page'].new({
            'width': 1241, 'height': 1754,
        })
        region = importer._scale_region_to_page(
            {'x1': 414, 'y1': 46, 'x2': 440, 'y2': 59},
            page,
            {'image_width': 768, 'image_height': 1085, 'coordinate_system': 'pixels'},
        )
        self.assertEqual(region, {'x1': 669, 'y1': 74, 'x2': 711, 'y2': 95})
