import base64
import hashlib
import json
import time
from io import BytesIO
from unittest.mock import patch

from lxml import html
from odoo.addons.aps_ai.models.exceptions import APSAIBatchQueued
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase


class TestExamSubmissionAnswerImport(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        provider = cls.env['aps.ai.provider'].create({
            'name': 'Exam answer import test provider',
            'api_base_url': 'https://example.invalid',
        })
        cls.model = cls.env['aps.ai.model'].create({
            'name': 'Exam answer import vision model',
            'model_key': 'test/exam-answer-import',
            'provider_id': provider.id,
            'supports_vision': True,
        })

    def setUp(self):
        super().setUp()
        self.student = self.env['res.partner'].create({
            'name': 'Exam answer import student',
            'is_student': True,
        })
        exam_type = self.env['aps.resource.types'].create({'name': 'Exam'})
        self.parent_resource = self.env['aps.resources'].create({
            'name': 'Exam answer import paper',
            'type_id': exam_type.id,
        })
        task = self.env['aps.resource.task'].create({
            'resource_id': self.parent_resource.id,
            'student_id': self.student.id,
        })
        self.source_submission = self.env['aps.resource.submission'].create({
            'task_id': task.id,
        })
        source_image = self.env['ir.attachment'].create({
            'name': 'source-answer.png',
            'type': 'binary',
            'datas': base64.b64encode(self._png_bytes()).decode('ascii'),
            'mimetype': 'image/png',
            'res_model': 'aps.resource.submission',
            'res_id': self.source_submission.id,
        })
        self.source_submission.write({
            'answer': self._source_image_html(source_image.id),
        })

    @staticmethod
    def _png_bytes(width=100, height=80):
        from PIL import Image

        image = Image.new('RGB', (width, height), 'white')
        try:
            output = BytesIO()
            image.save(output, format='PNG')
            return output.getvalue()
        finally:
            image.close()

    @staticmethod
    def _source_image_html(image_id):
        return '<p><img src="/web/image/%s"></p>' % image_id

    def _create_import(self, with_target=True, nested_parent=False):
        image_bytes = self._png_bytes()
        pdf_attachments = self.env['ir.attachment'].create([
            {
                'name': 'exam-question.pdf',
                'type': 'binary',
                'datas': base64.b64encode(b'%PDF-1.4').decode('ascii'),
                'mimetype': 'application/pdf',
                'res_model': 'aps.resources',
                'res_id': self.parent_resource.id,
            },
            {
                'name': 'exam-mark-scheme.pdf',
                'type': 'binary',
                'datas': base64.b64encode(b'%PDF-1.4').decode('ascii'),
                'mimetype': 'application/pdf',
                'res_model': 'aps.resources',
                'res_id': self.parent_resource.id,
            },
        ])
        importer = self.env['aps.exam.paper.import'].create({
            'name': 'Exam answer import test',
            'resource_id': self.parent_resource.id,
            'question_attachment_id': pdf_attachments[0].id,
            'mark_scheme_attachment_id': pdf_attachments[1].id,
            'state': 'completed',
            'single_page_ai_model_id': self.model.id,
        })
        page_attachment = self.env['ir.attachment'].create({
            'name': 'imported-question-page.png',
            'type': 'binary',
            'datas': base64.b64encode(image_bytes).decode('ascii'),
            'mimetype': 'image/png',
        })
        self.env['aps.exam.paper.page'].create({
            'import_id': importer.id,
            'document_type': 'question',
            'page_number': 1,
            'printed_page_number': '5',
            'render_dpi': 150,
            'width': 100,
            'height': 80,
            'attachment_id': page_attachment.id,
        })
        resource_parent = self.parent_resource
        target_parent_submission = self.source_submission
        if nested_parent:
            resource_parent = self.env['aps.resources'].create({
                'name': 'Q1',
                'parent_ids': [(4, self.parent_resource.id)],
                'primary_parent_id': self.parent_resource.id,
            })
            parent_task = self.env['aps.resource.task'].create({
                'resource_id': resource_parent.id,
                'student_id': self.student.id,
            })
            target_parent_submission = self.env['aps.resource.submission'].create({
                'task_id': parent_task.id,
                'parent_submission_id': self.source_submission.id,
            })
        child_resource = self.env['aps.resources'].create({
            'name': 'Q1v',
            'parent_ids': [(4, resource_parent.id)],
            'primary_parent_id': resource_parent.id,
        })
        section = self.env['aps.exam.paper.section'].create({
            'import_id': importer.id,
            'sequence': 1,
            'source_key': '1/v',
            'display_label': 'Q1v',
            'root_key': 'Q1',
            'hierarchy_level': 2,
            'resource_id': child_resource.id,
            'question_regions': [{
                'page_number': 1,
                'detection_label': '(v)',
                'source_key': '1/v',
                'x1': 10, 'y1': 10, 'x2': 15, 'y2': 15,
            }],
        })
        target = False
        if with_target:
            child_task = self.env['aps.resource.task'].create({
                'resource_id': child_resource.id,
                'student_id': self.student.id,
            })
            target = self.env['aps.resource.submission'].create({
                'task_id': child_task.id,
                'parent_submission_id': target_parent_submission.id,
                'answer': '<p>Existing answer.</p>',
                'state': 'assigned',
            })
        return importer, section, target

    def _create_run(self, importer):
        return self.env['aps.ai.run'].sudo().create({
            'submission_id': self.source_submission.id,
            'import_id': importer.id,
            'requested_by_id': self.env.uid,
            'fingerprint': self.source_submission._get_exam_answer_import_fingerprint(),
            'processor_key': 'exam_submission_answers',
            'ai_model_id': self.model.id,
            'state': 'running',
            'status_message': 'Running...',
        })

    def _queue_auto_structured_import(self, ai_mode):
        importer, _section, _target = self._create_import()
        self.parent_resource.write({
            'ai_action': 'mark_structured_exam',
            'ai_mode': ai_mode,
        })
        self.source_submission.write({'state': 'submitted'})
        run_model = self.env['aps.ai.run']
        if ai_mode == 'batch':
            self.model.supports_batch = True
            with (
                patch.object(type(run_model), '_queue_background_processing', autospec=True),
                patch.object(
                    type(self.env['aps.ai.model']),
                    '_get_batch_generation_candidate',
                    return_value=self.model,
                ),
                patch.object(
                    type(self.source_submission),
                    '_get_exam_answer_import_prompt_text',
                    return_value='Test answer import prompt',
                ),
            ):
                run = self.source_submission._cron_process_one_auto_ai_marking()
        else:
            with patch.object(type(run_model), '_queue_background_processing', autospec=True):
                run = self.source_submission._cron_process_one_auto_ai_marking()
        self.assertEqual(run.import_id, importer)
        return run

    def _create_repeated_i_sections(self, importer, section):
        page = importer.page_ids.filtered(
            lambda record: record.document_type == 'question',
        )[0]
        page.height = 160
        section.write({
            'source_key': '1/e/i',
            'display_label': 'Q1e.i',
            'root_key': 'Q1',
            'hierarchy_level': 3,
            'question_regions': [{
                'page_number': page.page_number,
                'detection_label': '(i)',
                'source_key': '1/e/i',
                'y1': 50,
            }],
        })
        later_resource = self.env['aps.resources'].create({
            'name': 'Q1f.i',
            'parent_ids': [(4, self.parent_resource.id)],
            'primary_parent_id': self.parent_resource.id,
        })
        later_section = self.env['aps.exam.paper.section'].create({
            'import_id': importer.id,
            'sequence': 2,
            'source_key': '1/f/i',
            'display_label': 'Q1f.i',
            'root_key': 'Q1',
            'hierarchy_level': 3,
            'resource_id': later_resource.id,
            'question_regions': [{
                'page_number': page.page_number,
                'detection_label': '(i)',
                'source_key': '1/f/i',
                'y1': 120,
            }],
        })
        return page, later_section

    def _resolve_answer_detection(self, importer, detection):
        identifier_rules = self.env['aps.exam.paper.question.identifier'].search(
            [('active', '=', True)],
            order='sequence, id',
        )
        return self.source_submission._resolve_exam_answer_detection(
            importer,
            {'width': 100, 'height': 80},
            1,
            detection,
            identifier_rules,
        )

    def _create_resource_id_run(self):
        return self.env['aps.ai.run'].sudo().create({
            'submission_id': self.source_submission.id,
            'requested_by_id': self.env.uid,
            'fingerprint': self.source_submission._get_exam_answer_import_fingerprint(),
            'processor_key': 'exam_submission_answers',
            'ai_model_id': self.model.id,
            'state': 'running',
            'status_message': 'Running...',
        })

    def _create_resource_id_target(self, name, with_submission=True):
        resource = self.env['aps.resources'].create({
            'name': name,
            'parent_ids': [(4, self.parent_resource.id)],
            'primary_parent_id': self.parent_resource.id,
        })
        target = False
        if with_submission:
            task = self.env['aps.resource.task'].create({
                'resource_id': resource.id,
                'student_id': self.student.id,
            })
            target = self.env['aps.resource.submission'].create({
                'task_id': task.id,
                'parent_submission_id': self.source_submission.id,
                'submission_label': self.source_submission.submission_label,
                'answer': '<p>Existing answer.</p>',
                'state': 'assigned',
            })
        return resource, target

    @staticmethod
    def _mock_detection(answers=None, pages=None):
        response = {
            'coordinate_system': 'pixels',
            'image_width': 100,
            'image_height': 80,
            'pages_detected': pages if pages is not None else ['5'],
            'answers': answers if answers is not None else [{
                'printed_page_number': '5',
                'question_identifier': '(v)',
                'bbox': {'x1': 10, 'y1': 10, 'x2': 50, 'y2': 50},
            }],
        }
        return response, json.dumps(response), {
            'prompt_tokens': 100,
            'completion_tokens': 50,
            'estimated_cost': 0.001,
        }

    def _process_run(self, run, response=None, responses=None):
        response = response or self._mock_detection()
        with (
            patch.object(
                type(self.source_submission),
                '_detect_exam_answer_regions',
                return_value=response,
                side_effect=responses,
            ),
            patch.object(
                type(run),
                '_write_progress',
                autospec=True,
                side_effect=lambda record, values: record.write(values),
            ),
            patch.object(type(run), '_commit_background_work'),
        ):
            self.source_submission._process_exam_submission_answer_import(
                run,
                time.perf_counter(),
            )

    @staticmethod
    def _mock_resource_id_detection(answers=None, markers=None):
        return {
            'coordinate_system': 'pixels',
            'image_width': 100,
            'image_height': 80,
            'resource_markers': markers or [],
            'answers': answers or [],
        }

    def _process_resource_id_run(self, run, responses):
        with (
            patch.object(
                type(self.source_submission),
                '_detect_exam_answer_regions_by_resource_id',
                side_effect=[
                    response if isinstance(response, Exception) else (
                        response, json.dumps(response), {
                            'prompt_tokens': 100,
                            'completion_tokens': 50,
                            'estimated_cost': 0.001,
                        },
                    )
                    for response in responses
                ],
            ),
            patch.object(
                type(run),
                '_write_progress',
                autospec=True,
                side_effect=lambda record, values: record.write(values),
            ),
            patch.object(type(run), '_commit_background_work'),
        ):
            self.source_submission._process_exam_submission_answer_import(
                run,
                time.perf_counter(),
            )

    def _add_question_page(self, importer, printed_number, physical_number=2):
        source = importer.page_ids.filtered(lambda page: page.document_type == 'question')[0]
        return self.env['aps.exam.paper.page'].create({
            'import_id': importer.id,
            'document_type': 'question',
            'page_number': physical_number,
            'printed_page_number': printed_number,
            'render_dpi': 150,
            'width': 100,
            'height': 80,
            'attachment_id': source.attachment_id.id,
        })

    @staticmethod
    def _continuation(page, **values):
        return {
            'printed_page_number': page,
            'question_identifier': None,
            'is_continuation': True,
            'bbox': {'x1': 10, 'y1': 0, 'x2': 90, 'y2': 30},
            **values,
        }

    def _import_results(self, run):
        return json.loads(run.response_preview)['answer_import_results']

    def _import_crops(self, target):
        return self.env['ir.attachment'].search([
            ('res_model', '=', 'aps.resource.submission'),
            ('res_id', '=', target.id),
            ('description', 'like', 'aps_exam_submission_answer_import:%'),
        ], order='id')

    def _resource_id_import_crops(self, target):
        return self.env['ir.attachment'].search([
            ('res_model', '=', 'aps.resource.submission'),
            ('res_id', '=', target.id),
            ('description', 'like', 'aps_exam_submission_answer_import_resource:%'),
        ], order='id')

    def test_repeated_local_identifier_excludes_question_below_answer(self):
        importer, section, _target = self._create_import()
        _page, later_section = self._create_repeated_i_sections(importer, section)

        result, matched_section = self._resolve_answer_detection(importer, {
            'printed_page_number': '5',
            'question_identifier': '(i)',
            'bbox': {'x1': 10, 'y1': 50, 'x2': 50, 'y2': 70},
        })

        self.assertEqual(result['status'], 'pending')
        self.assertEqual(matched_section, section)
        self.assertNotEqual(matched_section, later_section)

    def test_repeated_local_identifier_uses_visible_parent_context_first(self):
        importer, section, _target = self._create_import()
        _page, later_section = self._create_repeated_i_sections(importer, section)

        result, matched_section = self._resolve_answer_detection(importer, {
            'printed_page_number': '5',
            'question_identifier': '(f)(i)',
            'bbox': {'x1': 10, 'y1': 10, 'x2': 50, 'y2': 30},
        })

        self.assertEqual(result['status'], 'pending')
        self.assertEqual(matched_section, later_section)

    def test_repeated_local_identifier_stays_ambiguous_when_y1_cannot_resolve_it(self):
        importer, section, _target = self._create_import()
        _page, later_section = self._create_repeated_i_sections(importer, section)

        result, matched_section = self._resolve_answer_detection(importer, {
            'printed_page_number': '5',
            'question_identifier': '(i)',
            'bbox': {'x1': 10, 'y1': 70, 'x2': 50, 'y2': 79},
        })

        self.assertEqual(result['status'], 'ambiguous_question')
        self.assertFalse(matched_section)
        self.assertNotEqual(section, later_section)

    def test_answer_and_unlabelled_continuation_append_separate_crops(self):
        from PIL import Image

        importer, section, target = self._create_import()
        importer.page_ids.filtered(lambda page: page.document_type == 'question').printed_page_number = '18'
        run = self._create_run(importer)
        response = self._mock_detection(answers=[{
            'printed_page_number': '18',
            'question_identifier': '(v)',
            'bbox': {'x1': 0, 'y1': 20, 'x2': 50, 'y2': 70},
        }, self._continuation('19', bbox={'x1': 55, 'y1': 0, 'x2': 100, 'y2': 35})],
            pages=['18', '19', '20'])

        self._process_run(run, response)

        crops = self._import_crops(target)
        self.assertEqual(len(crops), 2)
        with Image.open(BytesIO(base64.b64decode(crops[0].datas))) as crop:
            self.assertEqual(crop.size, (50, 50))
        with Image.open(BytesIO(base64.b64decode(crops[1].datas))) as crop:
            self.assertEqual(crop.size, (45, 35))
        applied = [result for result in self._import_results(run) if result['status'] == 'applied']
        self.assertEqual([result['page_number'] for result in applied], ['18', '19'])
        self.assertEqual(applied[1]['section_id'], section.id)
        self.assertEqual(applied[1]['submission_id'], target.id)
        self.assertEqual(applied[1]['anchor_page_number'], '18')
        self.assertEqual(target.state, 'submitted')
        self.assertFalse(any(result['page_number'] == '20' for result in applied))
        self.assertFalse(any(
            result['status'] == 'page_not_found' and result['page_number'] == '19'
            for result in self._import_results(run)
        ))

    def test_deleted_page_gap_and_reversed_images_keep_numeric_page_order(self):
        importer, section, target = self._create_import()
        importer.page_ids.filtered(lambda page: page.document_type == 'question').printed_page_number = '7'
        self.source_submission.answer = self.source_submission.answer * 3
        run = self._create_run(importer)
        labelled = self._mock_detection(answers=[{
            'printed_page_number': '7',
            'question_identifier': '(v)',
            'bbox': {'x1': 10, 'y1': 10, 'x2': 50, 'y2': 50},
        }], pages=['7'])

        self._process_run(run, responses=[
            self._mock_detection(answers=[self._continuation('10')], pages=['10']),
            self._mock_detection(answers=[self._continuation('9')], pages=['9']),
            labelled,
        ])

        crops = self._import_crops(target)
        self.assertEqual(len(crops), 3)
        self.assertEqual([crop.name for crop in crops], [
            'student-answer-%s-3-1.webp' % run.id,
            'student-answer-%s-2-1.webp' % run.id,
            'student-answer-%s-1-1.webp' % run.id,
        ])
        self.assertIn('<p>Existing answer.</p>', target.answer)
        self.assertLess(target.answer.index('Existing answer.'), target.answer.index('/web/image/'))
        self.assertEqual(
            [target.answer.index('/web/image/%s' % crop.id) for crop in crops],
            sorted(target.answer.index('/web/image/%s' % crop.id) for crop in crops),
        )
        results = self._import_results(run)
        self.assertTrue(all(result['status'] == 'applied' for result in results))
        self.assertEqual(results[0]['page_number'], '10')
        self.assertEqual(results[0]['anchor_page_number'], '7')
        self.assertEqual(results[0]['section_id'], section.id)
        self.assertIn('from page 7', run.exam_answer_import_result_log)

    def test_continuation_above_new_question_uses_preceding_page(self):
        importer, section, target = self._create_import()
        page = self._add_question_page(importer, '6')
        self.env['aps.exam.paper.section'].create({
            'import_id': importer.id,
            'sequence': 2,
            'source_key': '2',
            'display_label': 'Q2',
            'question_regions': [{'page_number': page.page_number, 'y1': 50}],
        })
        run = self._create_run(importer)

        self._process_run(run, self._mock_detection(
            answers=[self._continuation('6')], pages=['6'],
        ))

        result = self._import_results(run)[0]
        self.assertEqual(result['section_id'], section.id)
        self.assertEqual(result['anchor_page_number'], '5')
        self.assertEqual(result['status'], 'applied')
        self.assertEqual(len(self._import_crops(target)), 1)

    def test_continuation_uses_last_question_but_rejects_conflicting_section_order(self):
        importer, section, target = self._create_import()
        earlier = self.env['aps.exam.paper.section'].create({
            'import_id': importer.id,
            'sequence': 0,
            'source_key': '1/u',
            'display_label': 'Q1u',
            'question_regions': [{'page_number': 1, 'y1': 0}],
        })
        response = self._mock_detection(answers=[self._continuation('6')], pages=['6'])
        run = self._create_run(importer)

        self._process_run(run, response)

        self.assertEqual(self._import_results(run)[0]['section_id'], section.id)
        self.assertEqual(self._import_results(run)[0]['status'], 'applied')
        earlier.sequence = 2
        importer.state = 'completed'
        conflicting_run = self._create_run(importer)

        self._process_run(conflicting_run, response)

        self.assertEqual(
            self._import_results(conflicting_run)[0]['status'], 'ambiguous_continuation',
        )
        self.assertEqual(len(self._import_crops(target)), 1)

    def test_explicit_continuation_region_takes_priority_over_preceding_page(self):
        importer, section, target = self._create_import()
        self._add_question_page(importer, '6')
        self._add_question_page(importer, '7', physical_number=3)
        section.question_regions = section.question_regions + [{
            'page_number': 3, 'y1': 0, 'manual_added': True,
        }]
        self.env['aps.exam.paper.section'].create({
            'import_id': importer.id,
            'sequence': 2,
            'source_key': '2',
            'display_label': 'Q2',
            'question_regions': [{'page_number': 2, 'y1': 10}],
        })
        importer.state = 'completed'
        run = self._create_run(importer)

        self._process_run(run, self._mock_detection(
            answers=[self._continuation('7')], pages=['7'],
        ))

        result = self._import_results(run)[0]
        self.assertEqual(result['status'], 'applied')
        self.assertEqual(result['section_id'], section.id)
        self.assertEqual(result['mapping_method'], 'section_page')
        self.assertEqual(len(self._import_crops(target)), 1)

    def test_ambiguous_continuation_and_unlinked_last_question_are_not_guessed(self):
        importer, _section, target = self._create_import()
        later = self.env['aps.exam.paper.section'].create({
            'import_id': importer.id,
            'sequence': 2,
            'source_key': '2',
            'display_label': 'Q2',
            'question_regions': [{'page_number': 1, 'y1': 50}],
        })
        run = self._create_run(importer)
        response = self._mock_detection(answers=[self._continuation('6')], pages=['6'])

        self._process_run(run, response)

        self.assertEqual(self._import_results(run)[0]['status'], 'question_resource_not_found')
        later.sequence = 1
        importer.state = 'completed'
        ambiguous_run = self._create_run(importer)

        self._process_run(ambiguous_run, response)

        self.assertEqual(self._import_results(ambiguous_run)[0]['status'], 'ambiguous_continuation')
        self.assertEqual(target.state, 'assigned')
        self.assertFalse(self._import_crops(target))

    def test_unlabelled_detections_require_explicit_continuation_and_anchor(self):
        importer, _section, target = self._create_import()
        response = self._mock_detection(answers=[
            self._continuation('4'),
            self._continuation('vi'),
            self._continuation('6', is_continuation=False),
            self._continuation('6', is_continuation='true'),
            self._continuation('6', is_unanswered='true'),
        ], pages=[])
        run = self._create_run(importer)

        self._process_run(run, response)

        self.assertEqual(
            [result['status'] for result in self._import_results(run)[:5]],
            ['continuation_not_found', 'continuation_not_found', 'answer_invalid', 'answer_invalid', 'answer_invalid'],
        )
        self.assertEqual(target.state, 'assigned')
        self.assertFalse(self._import_crops(target))

    def test_duplicate_anchor_page_is_not_used_for_continuation(self):
        importer, _section, target = self._create_import()
        self._add_question_page(importer, '5')
        run = self._create_run(importer)

        self._process_run(run, self._mock_detection(
            answers=[self._continuation('6')], pages=['6'],
        ))

        self.assertEqual(self._import_results(run)[0]['status'], 'ambiguous_page')
        self.assertEqual(target.state, 'assigned')
        self.assertFalse(self._import_crops(target))

    def test_root_only_identifier_on_missing_page_uses_last_subquestion(self):
        importer, section, target = self._create_import()
        run = self._create_run(importer)
        detection = self._continuation(
            '6', question_identifier='Question 1', is_continuation=False,
        )

        self._process_run(run, self._mock_detection(answers=[detection], pages=['6']))

        result = self._import_results(run)[0]
        self.assertEqual(result['status'], 'applied')
        self.assertEqual(result['section_id'], section.id)
        self.assertEqual(result['mapping_method'], 'preceding_page')
        self.assertEqual(result['anchor_page_number'], '5')
        self.assertFalse(any(
            item['status'] == 'page_not_found' for item in self._import_results(run)
        ))
        self.assertEqual(len(self._import_crops(target)), 1)

    def test_root_only_continuation_is_appended_after_labelled_answer(self):
        importer, section, target = self._create_import()
        self.source_submission.answer = self.source_submission.answer * 2
        run = self._create_run(importer)

        self._process_run(run, responses=[
            self._mock_detection(),
            self._mock_detection(
                answers=[self._continuation('6', question_identifier='Question 1', is_continuation=False)],
                pages=['6'],
            ),
        ])

        results = self._import_results(run)
        self.assertEqual([result['section_id'] for result in results], [section.id, section.id])
        crops = self._import_crops(target)
        self.assertEqual(len(crops), 2)
        self.assertLess(
            target.answer.index('/web/image/%s' % crops[0].id),
            target.answer.index('/web/image/%s' % crops[1].id),
        )

    def test_conflicting_root_identifier_does_not_use_preceding_question(self):
        importer, _section, target = self._create_import()
        run = self._create_run(importer)

        self._process_run(run, self._mock_detection(
            answers=[self._continuation('6', question_identifier='Q2', is_continuation=False)],
            pages=['6'],
        ))

        self.assertEqual(self._import_results(run)[0]['status'], 'page_not_found')
        self.assertFalse(self._import_crops(target))

    def test_root_only_identifier_on_page_without_sections_uses_previous_page(self):
        importer, section, target = self._create_import()
        self._add_question_page(importer, '6')
        run = self._create_run(importer)

        self._process_run(run, self._mock_detection(
            answers=[self._continuation('6', question_identifier='Q1', is_continuation=False)],
            pages=['6'],
        ))

        self.assertEqual(self._import_results(run)[0]['section_id'], section.id)
        self.assertEqual(self._import_results(run)[0]['status'], 'applied')
        self.assertEqual(len(self._import_crops(target)), 1)

    def test_root_only_continuation_does_not_guess_duplicate_anchor(self):
        importer, _section, target = self._create_import()
        self._add_question_page(importer, '5')
        run = self._create_run(importer)

        self._process_run(run, self._mock_detection(
            answers=[self._continuation('6', question_identifier='Q1', is_continuation=False)],
            pages=['6'],
        ))

        self.assertEqual(self._import_results(run)[0]['status'], 'ambiguous_page')
        self.assertFalse(self._import_crops(target))

    def test_unscanned_question_page_can_have_confirmed_blank_answer(self):
        importer, section, target = self._create_import()
        target.answer = False
        run = self._create_run(importer)

        self._process_run(run, self._mock_detection(
            answers=[self._continuation('6', is_unanswered=True)], pages=['6'],
        ))

        result = self._import_results(run)[0]
        self.assertEqual(result['section_id'], section.id)
        self.assertEqual(result['status'], 'blank_applied')
        self.assertIn('No Answer Submitted', target.answer)
        self.assertEqual(target.state, 'submitted')
        self.assertFalse(self._import_crops(target))

        repeat = self._create_run(importer)
        self._process_run(repeat, self._mock_detection(
            answers=[self._continuation('6', is_unanswered=True)], pages=['6'],
        ))
        self.assertEqual(target.answer.count('No Answer Submitted'), 1)
        self.assertEqual(self._import_results(repeat)[0]['status'], 'blank_preserved')

    def test_blank_detection_preserves_existing_answer_and_missing_detection_is_not_blank(self):
        importer, _section, target = self._create_import()
        original_answer = target.answer
        run = self._create_run(importer)

        self._process_run(run, self._mock_detection(
            answers=[self._continuation('6', is_unanswered=True)], pages=['6'],
        ))
        self.assertEqual(target.answer, original_answer)
        self.assertEqual(target.state, 'assigned')
        self.assertEqual(self._import_results(run)[0]['status'], 'blank_preserved')

        target.answer = False
        no_detection = self._create_run(importer)
        self._process_run(no_detection, self._mock_detection(answers=[], pages=['6']))
        self.assertFalse(target.answer)
        self.assertEqual(target.state, 'assigned')

    def test_blank_page_does_not_hide_work_on_another_page(self):
        importer, _section, target = self._create_import()
        target.answer = False
        self.source_submission.answer = self.source_submission.answer * 2
        run = self._create_run(importer)

        self._process_run(run, responses=[
            self._mock_detection(answers=[self._continuation('6', is_unanswered=True)], pages=['6']),
            self._mock_detection(answers=[self._continuation('7')], pages=['7']),
        ])

        self.assertNotIn('No Answer Submitted', target.answer)
        self.assertEqual(len(self._import_crops(target)), 1)
        self.assertEqual(target.state, 'submitted')

    def test_blank_answer_is_not_recorded_if_another_scan_fails(self):
        importer, _section, target = self._create_import()
        target.answer = False
        self.source_submission.answer = self.source_submission.answer * 2
        run = self._create_run(importer)

        self._process_run(run, responses=[
            self._mock_detection(answers=[self._continuation('6', is_unanswered=True)], pages=['6']),
            ValueError('Vision failure'),
        ])

        self.assertFalse(target.answer)
        self.assertEqual(target.state, 'assigned')
        self.assertEqual(self._import_results(run)[0]['status'], 'replacement_blocked')

    def test_reimport_replaces_owned_crops_preserves_manual_answer_and_size(self):
        importer, _section, target = self._create_import()
        manual_image = self.env['ir.attachment'].create({
            'name': 'manual-answer.png',
            'type': 'binary',
            'datas': base64.b64encode(self._png_bytes()).decode('ascii'),
            'mimetype': 'image/png',
            'res_model': 'aps.resource.submission',
            'res_id': target.id,
        })
        target.answer = '%s%s' % (target.answer or '', self._source_image_html(manual_image.id))
        first = self._create_run(importer)
        self._process_run(first)
        first_crop = self._import_crops(target)[0]
        first_image = html.fromstring(target.answer).xpath(
            './/img[@src=$src]', src='/web/image/%s' % first_crop.id,
        )[0]
        self.assertEqual(first_image.get('style'), 'max-width: 100%; height: auto;')
        self.assertNotRegex(first_image.get('style'), r'(?<!-)width\s*:')

        second = self._create_run(importer)
        self._process_run(second)

        crops = self._import_crops(target)
        self.assertEqual(len(crops), 2)
        self.assertNotIn('/web/image/%s' % first_crop.id, target.answer)
        self.assertIn('/web/image/%s' % crops[1].id, target.answer)
        self.assertIn('/web/image/%s' % manual_image.id, target.answer)
        self.assertIn('Existing answer.', target.answer)
        replacement_image = html.fromstring(target.answer).xpath(
            './/img[@src=$src]', src='/web/image/%s' % crops[1].id,
        )[0]
        self.assertEqual(replacement_image.get('style'), 'max-width: 100%; height: auto;')
        self.assertNotRegex(replacement_image.get('style'), r'(?<!-)width\s*:')

    def test_reimport_retains_previous_crop_when_run_ownership_is_unknown(self):
        importer, _section, target = self._create_import()
        first = self._create_run(importer)
        self._process_run(first)
        old_crop = self._import_crops(target)[0]
        first.unlink()

        repeat = self._create_run(importer)
        self._process_run(repeat)

        self.assertIn('/web/image/%s' % old_crop.id, target.answer)
        self.assertIn('unknown ownership was retained', repeat.exam_answer_import_result_log)

    def test_real_answer_replaces_imported_blank_placeholder(self):
        importer, _section, target = self._create_import()
        target.answer = False
        blank = self._create_run(importer)
        self._process_run(blank, self._mock_detection(
            answers=[self._continuation('6', is_unanswered=True)], pages=['6'],
        ))

        written = self._create_run(importer)
        self._process_run(written, self._mock_detection(
            answers=[self._continuation('6')], pages=['6'],
        ))

        self.assertNotIn('No Answer Submitted', target.answer)
        self.assertEqual(len(self._import_crops(target)), 1)

    def test_blank_reimport_preserves_previous_crop(self):
        importer, _section, target = self._create_import()
        first = self._create_run(importer)
        self._process_run(first)
        original_answer = target.answer

        blank = self._create_run(importer)
        self._process_run(blank, self._mock_detection(
            answers=[self._continuation('6', is_unanswered=True)], pages=['6'],
        ))

        self.assertEqual(target.answer, original_answer)
        self.assertEqual(self._import_results(blank)[0]['status'], 'blank_preserved')

    def test_failed_detection_prevents_replacing_previous_import(self):
        importer, _section, target = self._create_import()
        first = self._create_run(importer)
        self._process_run(first)
        original_answer = target.answer
        self.source_submission.answer = self.source_submission.answer * 2
        second = self._create_run(importer)

        self._process_run(second, responses=[
            self._mock_detection(),
            ValueError('Vision failure'),
        ])

        self.assertEqual(target.answer, original_answer)
        self.assertEqual(self._import_results(second)[0]['status'], 'replacement_blocked')
        self.assertEqual(len(self._import_crops(target)), 1)

    def test_crop_failure_on_reimport_leaves_previous_answer_intact(self):
        importer, _section, target = self._create_import()
        first = self._create_run(importer)
        self._process_run(first)
        original_answer = target.answer
        repeat = self._create_run(importer)

        with patch.object(type(importer), '_encode_webp', side_effect=UserError('WebP encoding failed')):
            self._process_run(repeat)

        self.assertEqual(target.answer, original_answer)
        self.assertEqual(len(self._import_crops(target)), 1)
        self.assertEqual(self._import_results(repeat)[0]['status'], 'crop_failed')

    def test_import_button_queues_run_for_embedded_answer_images(self):
        importer, _section, _target = self._create_import()
        with (
            patch.object(type(self.source_submission), '_get_current_faculty', return_value=True),
            patch.object(type(self.env['aps.ai.run']), '_queue_background_processing') as queue,
        ):
            action = self.source_submission.action_import_student_answers()

        run = self.env['aps.ai.run'].search([
            ('submission_id', '=', self.source_submission.id),
            ('import_id', '=', importer.id),
            ('processor_key', '=', 'exam_submission_answers'),
        ], limit=1)
        self.assertEqual(action['tag'], 'aps_ai_run_progress')
        self.assertEqual(run.state, 'queued')
        self.assertEqual(run.ai_model_id, self.model)
        self.assertFalse(run.batch_requested)
        queue.assert_called_once()

    def test_structured_exam_submission_queues_immediate_answer_import(self):
        self.assertEqual(self.parent_resource.ai_mode, 'immediate')

        run = self._queue_auto_structured_import('immediate')

        self.assertEqual(run.processor_key, 'exam_submission_answers')
        self.assertEqual(run.request_origin, 'automatic')
        self.assertFalse(run.batch_requested)
        self.assertEqual(self.source_submission.ai_processing_run_id, run)
        self.assertEqual(self.source_submission.ai_processing_status, run.status_message)

    def test_structured_exam_submission_queues_batch_answer_import(self):
        run = self._queue_auto_structured_import('batch')

        self.assertEqual(run.processor_key, 'exam_submission_answers')
        self.assertEqual(run.request_origin, 'automatic')
        self.assertTrue(run.batch_requested)
        self.assertEqual(run.batch_model_id, self.model)

    def test_immediate_import_cancels_queued_batch_request(self):
        importer, _section, _target = self._create_import()
        self.model.supports_batch = True
        batch_run = self.env['aps.ai.run'].sudo().create({
            'submission_id': self.source_submission.id,
            'import_id': importer.id,
            'requested_by_id': self.env.uid,
            'fingerprint': self.source_submission._get_exam_answer_import_fingerprint(),
            'processor_key': 'exam_submission_answers',
            'state': 'awaiting_batch',
            'batch_requested': True,
            'batch_model_id': self.model.id,
            'batch_input_fingerprint': self.source_submission._get_exam_answer_import_batch_fingerprint(
                self.model,
                importer,
            ),
        })
        call_log = self.model._create_call_log(
            request_type='exam_answer_import',
            endpoint='https://example.invalid/chat/completions',
            request_payload='{}',
            response_text=False,
            prompt_tokens=0,
            completion_tokens=0,
            estimated_cost=0.0,
            duration_ms=0,
            state='success',
        )
        call_log.write({
            'state': 'batch_queued',
            'batch_run_model': 'aps.ai.run',
            'batch_run_id': batch_run.id,
            'batch_request_hash': 'test-answer-import-request',
            'batch_request_payload': '{}',
            'batch_disposition': 'pending',
        })
        batch_run.write({'batch_waiting_log_id': call_log.id})

        with (
            patch.object(type(self.source_submission), '_get_current_faculty', return_value=True),
            patch.object(type(self.env['aps.ai.run']), '_queue_background_processing', autospec=True),
        ):
            self.source_submission.action_import_student_answers()

        self.assertEqual(batch_run.state, 'skipped')
        self.assertEqual(call_log.state, 'cancelled')
        self.assertEqual(call_log.batch_disposition, 'cancelled')
        self.assertFalse(call_log.batch_request_payload)
        self.assertFalse(self.source_submission.ai_processing_run_id.batch_requested)

    def test_import_preflight_error_is_only_stored_as_error_detail(self):
        importer, _section, _target = self._create_import()
        error_message = (
            'The exam import must use an enabled, vision-capable AI model for answer detection.'
        )
        with (
            patch.object(type(self.source_submission), '_get_current_faculty', return_value=True),
            patch.object(
                type(self.source_submission),
                '_get_exam_answer_import_model',
                side_effect=UserError(error_message),
            ),
        ):
            self.source_submission.action_import_student_answers()

        run = self.env['aps.ai.run'].search([
            ('submission_id', '=', self.source_submission.id),
            ('import_id', '=', importer.id),
            ('processor_key', '=', 'exam_submission_answers'),
        ], limit=1)
        self.assertEqual(run.state, 'failed')
        self.assertEqual(run.status_message, 'Import preflight failed.')
        self.assertEqual(run.error_message, error_message)
        self.assertFalse(run.exam_answer_import_result_log)

    def test_batch_import_button_queues_vision_batch_run(self):
        importer, _section, _target = self._create_import()
        self.model.supports_batch = True
        with (
            patch.object(type(self.source_submission), '_get_current_faculty', return_value=True),
            patch.object(
                type(self.source_submission),
                '_get_exam_answer_import_prompt_text',
                return_value='Test answer import prompt',
            ),
            patch.object(
                type(self.env['aps.ai.model']),
                '_get_batch_generation_candidate',
                return_value=self.model,
            ),
            patch.object(type(self.env['aps.ai.run']), '_queue_background_processing') as queue,
        ):
            action = self.source_submission.action_batch_import_student_answers()

        run = self.env['aps.ai.run'].search([
            ('submission_id', '=', self.source_submission.id),
            ('import_id', '=', importer.id),
            ('processor_key', '=', 'exam_submission_answers'),
        ], limit=1)
        self.assertEqual(action['tag'], 'aps_ai_run_progress')
        self.assertEqual(action['params']['title'], 'Batch Import Answers')
        self.assertEqual(run.state, 'queued')
        self.assertTrue(run.batch_requested)
        self.assertEqual(run.batch_model_id, self.model)
        self.assertEqual(run.batch_input_fingerprint, self.source_submission._get_exam_answer_import_batch_fingerprint(
            self.model,
            importer,
        ))
        queue.assert_called_once()

    def test_batch_image_payload_uses_staged_attachment_reference(self):
        importer, _section, _target = self._create_import()
        run = self._create_run(importer)
        self.model.supports_batch = True
        run.write({
            'batch_requested': True,
            'batch_model_id': self.model.id,
            'batch_input_fingerprint': self.source_submission._get_exam_answer_import_batch_fingerprint(
                self.model,
                importer,
            ),
        })
        image_tag = self.source_submission._get_answer_image_tags()[0]
        image = self.source_submission._prepare_exam_answer_image(
            image_tag,
            run=run,
            image_number=1,
        )
        attachment = self.env['ir.attachment'].sudo().search([
            ('res_model', '=', 'aps.ai.run'),
            ('res_id', '=', run.id),
            ('description', 'like', 'aps_exam_submission_answer_import_batch_image:%'),
        ], limit=1)
        self.assertTrue(attachment)
        self.assertEqual(attachment.raw, image['bytes'])
        self.assertEqual(
            image['batch_reference'],
            'aps-ai-attachment://%s' % attachment.id,
        )

        with patch.object(
            type(self.model),
            '_execute_logged_router_call',
            autospec=True,
            side_effect=APSAIBatchQueued(1),
        ) as logged_call:
            with self.assertRaises(APSAIBatchQueued):
                self.source_submission._detect_exam_answer_regions(
                    self.model,
                    'Test prompt',
                    image,
                )
        payload = logged_call.call_args.args[1]
        image_url = payload['messages'][1]['content'][1]['image_url']['url']
        self.assertEqual(image_url, image['batch_reference'])
        self.assertNotIn('data:image', image_url)

        normal_image = self.source_submission._prepare_exam_answer_image(image_tag)
        self.assertFalse(normal_image['batch_reference'])
        self.assertTrue(normal_image['data_uri'].startswith('data:image/png;base64,'))

    def test_batch_import_stales_when_exam_mapping_changes(self):
        importer, section, _target = self._create_import()
        self.model.supports_batch = True
        run = self._create_run(importer)
        run.write({
            'batch_requested': True,
            'batch_model_id': self.model.id,
            'batch_input_fingerprint': self.source_submission._get_exam_answer_import_batch_fingerprint(
                self.model,
                importer,
            ),
        })

        self.assertTrue(run._is_batch_request_current())
        section.question_regions = [{
            'page_number': 1,
            'detection_label': '(v)',
            'source_key': '1/v',
            'x1': 11,
            'y1': 10,
            'x2': 15,
            'y2': 15,
        }]
        self.assertFalse(run._is_batch_request_current())

    def test_batch_answer_application_does_not_queue_standard_auto_marking(self):
        importer, section, target = self._create_import()
        section.resource_id.write({
            'ai_action': 'mark_submission',
            'question': '<p>What is the answer?</p>',
        })
        run = self._create_run(importer)
        run.batch_requested = True
        image_tag = self.source_submission._get_answer_image_tags()[0]
        image = self.source_submission._prepare_exam_answer_image(image_tag)
        result = {
            'status': 'pending',
            'is_unanswered': False,
            'bounds': {'x1': 10, 'y1': 10, 'x2': 50, 'y2': 50},
            'question_identifier': 'Q1v',
            'page_number': '5',
        }
        returned_target = self.source_submission._apply_exam_answer_group(
            run,
            [{
                'result': result,
                'image_number': 1,
                'answer_number': 1,
                'section': section,
            }],
            [image_tag],
            {1: hashlib.sha256(image['bytes']).hexdigest()},
            True,
        )

        self.assertEqual(returned_target, target)
        self.assertEqual(target.state, 'submitted')
        self.assertEqual(target.ai_auto_mark_state, 'idle')
        self.assertFalse(target.ai_auto_mark_run_id)
        self.assertEqual(result['status'], 'applied')

    def test_standard_answer_application_keeps_automatic_marking_behavior(self):
        importer, section, target = self._create_import()
        section.resource_id.write({
            'ai_action': 'mark_submission',
            'question': '<p>What is the answer?</p>',
        })
        run = self._create_run(importer)
        image_tag = self.source_submission._get_answer_image_tags()[0]
        image = self.source_submission._prepare_exam_answer_image(image_tag)
        result = {
            'status': 'pending',
            'is_unanswered': False,
            'bounds': {'x1': 10, 'y1': 10, 'x2': 50, 'y2': 50},
            'question_identifier': 'Q1v',
            'page_number': '5',
        }

        returned_target = self.source_submission._apply_exam_answer_group(
            run,
            [{
                'result': result,
                'image_number': 1,
                'answer_number': 1,
                'section': section,
            }],
            [image_tag],
            {1: hashlib.sha256(image['bytes']).hexdigest()},
            True,
        )

        self.assertFalse(returned_target)
        self.assertEqual(target.state, 'submitted')
        self.assertEqual(target.ai_auto_mark_state, 'pending')

    def test_imported_submission_marking_is_queued_as_an_automatic_batch_run(self):
        _importer, section, target = self._create_import()
        section.resource_id.write({
            'ai_action': 'mark_submission',
            'question': '<p>What is the answer?</p>',
        })
        target.write({
            'answer': '<p>Student answer.</p>',
            'question': '<p>What is the answer?</p>',
            'state': 'submitted',
        })
        self.model.supports_batch = True

        with patch.object(type(self.model.provider_id), '_is_openrouter', return_value=True):
            run, error_text = target._queue_imported_submission_for_batch_marking(self.model)

        self.assertFalse(error_text)
        self.assertTrue(run)
        self.assertTrue(run.batch_requested)
        self.assertEqual(run.batch_model_id, self.model)
        self.assertEqual(run.request_origin, 'automatic')
        self.assertEqual(run.state, 'queued')
        self.assertEqual(target.ai_auto_mark_state, 'pending')
        self.assertEqual(target.ai_auto_mark_run_id, run)
        self.assertEqual(target.ai_auto_mark_attempt_count, 1)
        run.write({'state': 'awaiting_batch'})
        target.sudo().write({'ai_auto_mark_state': 'awaiting_batch'})
        with patch.object(
            type(target),
            '_start_automatic_ai_marking',
        ) as start_marking:
            active_run = target._cron_process_one_auto_ai_marking()
        self.assertEqual(active_run, run)
        self.assertEqual(target.ai_auto_mark_state, 'awaiting_batch')
        start_marking.assert_not_called()

    def test_import_button_queues_resource_id_run_for_exam_without_import_record(self):
        self.assertTrue(self.source_submission.can_import_student_answers)
        with (
            patch.object(type(self.source_submission), '_get_current_faculty', return_value=True),
            patch.object(
                type(self.source_submission),
                '_get_exam_answer_import_model',
                return_value=self.model,
            ),
            patch.object(type(self.env['aps.ai.run']), '_queue_background_processing') as queue,
        ):
            action = self.source_submission.action_import_student_answers()

        run = self.env['aps.ai.run'].search([
            ('submission_id', '=', self.source_submission.id),
            ('import_id', '=', False),
            ('processor_key', '=', 'exam_submission_answers'),
        ], limit=1)
        self.assertEqual(action['tag'], 'aps_ai_run_progress')
        self.assertEqual(run.state, 'queued')
        self.assertEqual(run.ai_model_id, self.model)
        queue.assert_called_once()

    def test_incomplete_import_record_does_not_use_resource_id_path(self):
        importer, _section, _target = self._create_import()
        importer.state = 'running'
        with patch.object(type(self.source_submission), '_get_current_faculty', return_value=True):
            action = self.source_submission.action_import_student_answers()

        run = self.env['aps.ai.run'].search([
            ('submission_id', '=', self.source_submission.id),
            ('processor_key', '=', 'exam_submission_answers'),
        ], limit=1)
        self.assertEqual(action['tag'], 'aps_ai_run_progress')
        self.assertEqual(run.state, 'failed')
        self.assertIn('Expected one completed exam import', run.status_message)

    def test_resource_id_answer_is_cropped_into_matching_student_submission(self):
        resource, target = self._create_resource_id_target('ID-matched resource')
        run = self._create_resource_id_run()
        self._process_resource_id_run(run, [self._mock_resource_id_detection(
            markers=[{'resource_id': resource.id, 'printed_page_number': '1'}],
            answers=[{
                'printed_page_number': '1',
                'resource_id': resource.id,
                'is_unanswered': False,
                'bbox': {'x1': 10, 'y1': 10, 'x2': 50, 'y2': 50},
            }],
        )])

        self.assertEqual(run.state, 'completed')
        self.assertEqual(target.state, 'submitted')
        self.assertEqual(len(self._resource_id_import_crops(target)), 1)
        self.assertIn('Existing answer.', target.answer)
        self.assertIn('Imported', run.exam_answer_import_result_log)
        result = self._import_results(run)[0]
        self.assertEqual(result['resource_id'], resource.id)
        self.assertEqual(result['submission_id'], target.id)
        self.assertEqual(result['status'], 'applied')

    def test_resource_id_import_requires_source_label_not_parent_link(self):
        self.source_submission.submission_label = 'Current exam (2026-12-08)'
        resource, target = self._create_resource_id_target('Question reused across exams')
        old_exam = self.env['aps.resource.submission'].create({
            'task_id': self.source_submission.task_id.id,
            'submission_label': 'Previous exam (2026-11-04)',
        })
        target.parent_submission_id = old_exam
        old_target = self.env['aps.resource.submission'].create({
            'task_id': target.task_id.id,
            'submission_label': old_exam.submission_label,
            'parent_submission_id': self.source_submission.id,
            'answer': '<p>Previous exam answer.</p>',
        })
        old_answer = old_target.answer
        run = self._create_resource_id_run()
        self._process_resource_id_run(run, [self._mock_resource_id_detection(answers=[{
            'printed_page_number': '2',
            'resource_id': resource.id,
            'is_unanswered': False,
            'bbox': {'x1': 0, 'y1': 0, 'x2': 40, 'y2': 40},
        }])])

        self.assertEqual(self._import_results(run)[0]['submission_id'], target.id)
        self.assertEqual(target.state, 'submitted')
        self.assertEqual(len(self._resource_id_import_crops(target)), 1)
        self.assertEqual(old_target.answer, old_answer)
        self.assertFalse(self._resource_id_import_crops(old_target))

    def test_resource_id_import_never_falls_back_to_other_exam_label(self):
        self.source_submission.submission_label = 'Current exam (2026-12-08)'
        resource, target = self._create_resource_id_target('Question with old attempt only')
        target.write({
            'submission_label': 'Previous exam (2026-11-04)',
            'parent_submission_id': False,
        })
        original_answer = target.answer
        run = self._create_resource_id_run()
        self._process_resource_id_run(run, [self._mock_resource_id_detection(answers=[{
            'printed_page_number': '2',
            'resource_id': resource.id,
            'is_unanswered': False,
            'bbox': {'x1': 0, 'y1': 0, 'x2': 40, 'y2': 40},
        }])])

        self.assertEqual(self._import_results(run)[0]['status'], 'submission_not_found')
        self.assertIn(self.source_submission.submission_label, run.exam_answer_import_result_log)
        self.assertEqual(target.answer, original_answer)
        self.assertEqual(target.state, 'assigned')
        self.assertFalse(self._resource_id_import_crops(target))

    def test_resource_id_matching_label_duplicates_are_ambiguous_even_with_parent_link(self):
        self.source_submission.submission_label = 'Current exam (2026-12-08)'
        resource, target = self._create_resource_id_target('Question with duplicate attempts')
        duplicate = self.env['aps.resource.submission'].create({
            'task_id': target.task_id.id,
            'submission_label': self.source_submission.submission_label,
        })
        matches, error = self.source_submission._find_exam_resource_submission(resource)

        self.assertEqual(error, 'ambiguous_submission')
        self.assertEqual(set(matches.ids), {target.id, duplicate.id})

    def test_source_exam_resource_is_skipped_and_does_not_block_question_reimport(self):
        self.source_submission.submission_label = 'Current exam (2026-12-08)'
        resource, target = self._create_resource_id_target('Question after cover page')
        other_paper_attempt = self.env['aps.resource.submission'].create({
            'task_id': self.source_submission.task_id.id,
            'submission_label': self.source_submission.submission_label,
            'answer': '<p>Do not modify the paper.</p>',
        })
        source_answer = self.source_submission.answer
        paper_answer = other_paper_attempt.answer
        response = self._mock_resource_id_detection(
            markers=[
                {'resource_id': self.parent_resource.id, 'printed_page_number': '1'},
                {'resource_id': resource.id, 'printed_page_number': '2'},
            ],
            answers=[
                {
                    'printed_page_number': '1',
                    'resource_id': self.parent_resource.id,
                    'is_unanswered': False,
                    'bbox': {'x1': 0, 'y1': 0, 'x2': 40, 'y2': 40},
                },
                {
                    'printed_page_number': '1',
                    'resource_id': self.parent_resource.id,
                    'is_unanswered': True,
                },
                {
                    'printed_page_number': '2',
                    'resource_id': resource.id,
                    'is_unanswered': False,
                    'bbox': {'x1': 0, 'y1': 40, 'x2': 100, 'y2': 80},
                },
            ],
        )
        first_run = self._create_resource_id_run()
        self._process_resource_id_run(first_run, [response])
        first_crop = self._resource_id_import_crops(target)[0]
        second_run = self._create_resource_id_run()
        self._process_resource_id_run(second_run, [response])

        self.assertEqual(
            [result['status'] for result in self._import_results(second_run)],
            ['source_resource_skipped', 'source_resource_skipped', 'applied'],
        )
        self.assertEqual(self.source_submission.answer, source_answer)
        self.assertEqual(other_paper_attempt.answer, paper_answer)
        self.assertFalse(self._resource_id_import_crops(other_paper_attempt))
        self.assertNotIn('/web/image/%s' % first_crop.id, target.answer)
        replacement_crop = self._resource_id_import_crops(target)[-1]
        replacement_image = html.fromstring(target.answer).xpath(
            './/img[@src=$src]', src='/web/image/%s' % replacement_crop.id,
        )[0]
        self.assertEqual(replacement_image.get('style'), 'max-width: 100%; height: auto;')
        self.assertNotRegex(replacement_image.get('style'), r'(?<!-)width\s*:')
        self.assertIn('0 result(s) need review', second_run.result_message)

    def test_resource_id_carries_forward_from_previous_scanned_image(self):
        resource, target = self._create_resource_id_target('Continued resource')
        self.source_submission.answer = self.source_submission.answer * 2
        run = self._create_resource_id_run()
        self._process_resource_id_run(run, [
            self._mock_resource_id_detection(
                markers=[{'resource_id': resource.id, 'printed_page_number': '1'}],
            ),
            self._mock_resource_id_detection(answers=[{
                'printed_page_number': '2',
                'resource_id': None,
                'is_unanswered': False,
                'bbox': {'x1': 10, 'y1': 10, 'x2': 50, 'y2': 50},
            }]),
        ])

        crops = self._resource_id_import_crops(target)
        self.assertEqual(len(crops), 1)
        self.assertIn('-2-1.webp', crops[0].name)
        result = self._import_results(run)[0]
        self.assertEqual(result['resource_id'], resource.id)
        self.assertEqual(result['status'], 'applied')

    def test_failed_scan_does_not_carry_forward_a_stale_resource_id(self):
        resource, target = self._create_resource_id_target('Interrupted resource')
        self.source_submission.answer = self.source_submission.answer * 3
        run = self._create_resource_id_run()
        self._process_resource_id_run(run, [
            self._mock_resource_id_detection(
                markers=[{'resource_id': resource.id, 'printed_page_number': '1'}],
            ),
            ValueError('Vision failure'),
            self._mock_resource_id_detection(answers=[{
                'printed_page_number': '3',
                'resource_id': None,
                'is_unanswered': False,
                'bbox': {'x1': 10, 'y1': 10, 'x2': 50, 'y2': 50},
            }]),
        ])

        results = self._import_results(run)
        self.assertEqual(results[0]['status'], 'image_failed')
        self.assertEqual(results[1]['status'], 'resource_id_not_found')
        self.assertFalse(self._resource_id_import_crops(target))
        self.assertEqual(target.state, 'assigned')

    def test_resource_id_switches_between_answers_on_same_scan(self):
        first_resource, first_target = self._create_resource_id_target('First ID resource')
        second_resource, second_target = self._create_resource_id_target('Second ID resource')
        run = self._create_resource_id_run()
        self._process_resource_id_run(run, [self._mock_resource_id_detection(
            markers=[
                {'resource_id': first_resource.id, 'printed_page_number': '1'},
                {'resource_id': second_resource.id, 'printed_page_number': '1'},
            ],
            answers=[
                {
                    'printed_page_number': '1',
                    'resource_id': first_resource.id,
                    'is_unanswered': False,
                    'bbox': {'x1': 0, 'y1': 0, 'x2': 40, 'y2': 40},
                },
                {
                    'printed_page_number': '1',
                    'resource_id': second_resource.id,
                    'is_unanswered': False,
                    'bbox': {'x1': 50, 'y1': 40, 'x2': 100, 'y2': 80},
                },
            ],
        )])

        self.assertEqual(len(self._resource_id_import_crops(first_target)), 1)
        self.assertEqual(len(self._resource_id_import_crops(second_target)), 1)
        self.assertEqual(
            [result['resource_id'] for result in self._import_results(run)],
            [first_resource.id, second_resource.id],
        )

    def test_resource_id_import_skips_invalid_missing_and_ambiguous_matches(self):
        missing_resource, _unused = self._create_resource_id_target(
            'Resource without student submission',
            with_submission=False,
        )
        ambiguous_resource, ambiguous_target = self._create_resource_id_target(
            'Resource with ambiguous submissions',
        )
        duplicate = self.env['aps.resource.submission'].create({
            'task_id': ambiguous_target.task_id.id,
            'parent_submission_id': self.source_submission.id,
        })
        run = self._create_resource_id_run()
        self._process_resource_id_run(run, [self._mock_resource_id_detection(
            answers=[
                {
                    'printed_page_number': '1',
                    'resource_id': 99999999,
                    'is_unanswered': False,
                    'bbox': {'x1': 0, 'y1': 0, 'x2': 40, 'y2': 40},
                },
                {
                    'printed_page_number': '1',
                    'resource_id': missing_resource.id,
                    'is_unanswered': False,
                    'bbox': {'x1': 0, 'y1': 0, 'x2': 40, 'y2': 40},
                },
                {
                    'printed_page_number': '1',
                    'resource_id': ambiguous_resource.id,
                    'is_unanswered': False,
                    'bbox': {'x1': 50, 'y1': 40, 'x2': 100, 'y2': 80},
                },
            ],
        )])

        statuses = [result['status'] for result in self._import_results(run)]
        self.assertEqual(statuses, [
            'resource_not_found',
            'submission_not_found',
            'ambiguous_submission',
        ])
        self.assertFalse(self._resource_id_import_crops(ambiguous_target))
        self.assertFalse(self._resource_id_import_crops(duplicate))
        self.assertEqual(ambiguous_target.state, 'assigned')

    def test_image_answer_is_matched_cropped_appended_and_submitted(self):
        from PIL import Image

        importer, _section, target = self._create_import()
        run = self._create_run(importer)

        self._process_run(run)

        self.assertEqual(run.state, 'completed')
        self.assertEqual(target.state, 'submitted')
        self.assertIn('<p>Existing answer.</p>', target.answer)
        self.assertIn('/web/image/', target.answer)
        self.assertTrue(target.auto_score)
        self.assertIn('Imported', run.exam_answer_import_result_log)
        self.assertIn('vision_responses', run.response_preview)
        crop = self.env['ir.attachment'].search([
            ('res_model', '=', 'aps.resource.submission'),
            ('res_id', '=', target.id),
            ('description', 'like', 'aps_exam_submission_answer_import:%'),
        ], limit=1)
        self.assertTrue(crop)
        self.assertEqual(crop.mimetype, 'image/webp')
        self.assertTrue(crop.name.endswith('.webp'))
        with Image.open(BytesIO(crop.raw)) as image:
            self.assertEqual(image.format, 'WEBP')
            self.assertEqual(image.size, (40, 40))

    def test_webp_source_is_cropped_without_changing_existing_png(self):
        from PIL import Image

        importer, _section, target = self._create_import()
        original_png = self.env['ir.attachment'].create({
            'name': 'existing-answer.png',
            'type': 'binary',
            'datas': base64.b64encode(self._png_bytes()).decode('ascii'),
            'mimetype': 'image/png',
            'res_model': 'aps.resource.submission',
            'res_id': target.id,
        })
        target.write({
            'answer': self._source_image_html(original_png.id),
            'auto_score': target.auto_score,
        })
        source_bytes = BytesIO()
        with Image.new('RGB', (100, 80), 'white') as image:
            image.save(source_bytes, format='WEBP')
        source = self.env['ir.attachment'].create({
            'name': 'source-answer.webp',
            'type': 'binary',
            'datas': base64.b64encode(source_bytes.getvalue()).decode('ascii'),
            'mimetype': 'image/webp',
            'res_model': 'aps.resource.submission',
            'res_id': self.source_submission.id,
        })
        self.source_submission.answer = self._source_image_html(source.id)
        run = self._create_run(importer)

        self._process_run(run)

        crops = self._import_crops(target)
        self.assertEqual(run.state, 'completed')
        self.assertEqual(len(crops), 1)
        self.assertEqual(crops.mimetype, 'image/webp')
        with Image.open(BytesIO(crops.raw)) as image:
            self.assertEqual(image.format, 'WEBP')
            self.assertEqual(image.size, (40, 40))
        self.assertEqual(original_png.mimetype, 'image/png')
        self.assertEqual(original_png.raw, self._png_bytes())
        self.assertIn('/web/image/%s' % original_png.id, target.answer)
        self.assertIn('/web/image/%s' % crops.id, target.answer)

    def test_webp_encoding_failure_is_reported_without_changing_submission(self):
        importer, _section, target = self._create_import()
        run = self._create_run(importer)

        with patch.object(
            type(importer), '_encode_webp', side_effect=UserError('WebP encoding failed'),
        ):
            self._process_run(run)

        self.assertIn('Crop could not be added', run.exam_answer_import_result_log)
        self.assertIn('WebP encoding failed', run.exam_answer_import_result_log)
        self.assertEqual(target.answer, '<p>Existing answer.</p>')
        self.assertEqual(target.state, 'assigned')
        self.assertFalse(self._import_crops(target))

    def test_nested_question_submission_matches_exam_submission(self):
        importer, _section, target = self._create_import(nested_parent=True)
        run = self._create_run(importer)

        self._process_run(run)

        self.assertEqual(run.state, 'completed')
        self.assertEqual(target.state, 'submitted')
        self.assertIn('Imported', run.exam_answer_import_result_log)

    def test_auto_scored_source_keeps_images_and_imports_all_crops(self):
        importer, _section, target = self._create_import()
        self.source_submission.write({'auto_score': True})
        original_images = self.source_submission._get_answer_image_tags()
        run = self._create_run(importer)
        response = self._mock_detection(answers=[
            self._mock_detection()[0]['answers'][0],
            self._continuation('6'),
        ], pages=['5', '6'])

        self._process_run(run, response)

        self.assertEqual(run.state, 'completed')
        self.assertEqual(len(self._import_crops(target)), 2)
        self.assertEqual(self.source_submission._get_answer_image_tags(), original_images)
        self.assertIn('TOTAL:', self.source_submission.answer)

    def test_import_still_skips_when_source_images_are_removed(self):
        importer, _section, target = self._create_import()
        run = self._create_run(importer)
        self.source_submission.answer = '<p>The source scan was removed.</p>'

        self._process_run(run)

        self.assertEqual(run.state, 'skipped')
        self.assertIn('images changed', run.status_message)
        self.assertEqual(target.state, 'assigned')
        self.assertFalse(self._import_crops(target))

    def test_missing_target_submission_is_logged_without_creating_one(self):
        importer, _section, _target = self._create_import(with_target=False)
        run = self._create_run(importer)

        self._process_run(run)

        self.assertEqual(run.state, 'completed')
        self.assertIn('Student submission was not found', run.exam_answer_import_result_log)
        self.assertEqual(
            self.env['aps.resource.submission'].search_count([
                ('task_id.resource_id', '!=', self.parent_resource.id),
                ('task_id.student_id', '=', self.student.id),
            ]),
            0,
        )

    def test_progress_status_includes_import_result_details(self):
        importer, _section, _target = self._create_import()
        run = self._create_run(importer)
        result_log = 'Image 1 - page 5 - (v): Student submission was not found'
        run.write({'exam_answer_import_result_log': result_log})

        status = self.env['aps.ai.run'].action_get_run_status(run.id)

        self.assertEqual(status['result_details'], result_log)

    def test_invalid_bounds_and_questions_without_detected_answers_are_logged(self):
        importer, target_section, target = self._create_import()
        run = self._create_run(importer)
        response = self._mock_detection(answers=[{
            'printed_page_number': '5',
            'question_identifier': '(v)',
            'bbox': {'x1': -1, 'y1': 10, 'x2': 50, 'y2': 50},
        }])

        self._process_run(run, response)

        self.assertEqual(run.state, 'completed')
        self.assertEqual(target.state, 'assigned')
        self.assertIn('Bounding rectangle is invalid', run.exam_answer_import_result_log)
        self.assertFalse(self.env['ir.attachment'].search([
            ('res_model', '=', 'aps.resource.submission'),
            ('res_id', '=', target.id),
            ('description', 'like', 'aps_exam_submission_answer_import:%'),
        ]))

    def test_page_with_no_detected_answers_reports_unmatched_question(self):
        importer, section, target = self._create_import()
        run = self._create_run(importer)

        self._process_run(run, self._mock_detection(answers=[], pages=['5']))

        self.assertEqual(run.state, 'completed')
        self.assertEqual(target.state, 'assigned')
        self.assertIn(section.display_label, run.exam_answer_import_result_log)
        self.assertIn('No answer region was detected', run.exam_answer_import_result_log)

    def test_button_is_hidden_for_other_resource_types_and_server_guarded(self):
        worksheet_type = self.env['aps.resource.types'].create({'name': 'Worksheet'})
        worksheet = self.env['aps.resources'].create({
            'name': 'Worksheet resource',
            'type_id': worksheet_type.id,
        })
        task = self.env['aps.resource.task'].create({
            'resource_id': worksheet.id,
            'student_id': self.student.id,
        })
        submission = self.env['aps.resource.submission'].create({'task_id': task.id})

        self.assertFalse(submission.can_import_student_answers)
        with (
            patch.object(type(submission), '_get_current_faculty', return_value=True),
            self.assertRaises(UserError),
        ):
            submission.action_import_student_answers()
