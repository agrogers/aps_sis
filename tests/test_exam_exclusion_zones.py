from unittest.mock import patch

from odoo.tests.common import TransactionCase


class TestExamExclusionZones(TransactionCase):
    def setUp(self):
        super().setUp()
        self.resource = self.env['aps.resources'].create({'name': 'Exclusion-zone exam'})

    def _attachment(self, name, content=b'%PDF-1.4'):
        return self.env['ir.attachment'].create({
            'name': name,
            'type': 'binary',
            'datas': content.hex(),
            'mimetype': 'application/pdf',
            'res_model': 'aps.resources',
            'res_id': self.resource.id,
        })

    def _import(self, name):
        return self.env['aps.exam.paper.import'].create({
            'name': name,
            'resource_id': self.resource.id,
            'question_attachment_id': self._attachment('%s-que.pdf' % name).id,
            'mark_scheme_attachment_id': self._attachment('%s-rms.pdf' % name).id,
        })

    def test_automatic_crop_ends_at_exclusion_zone(self):
        importer = self._import('automatic-exclusion-crop')
        page = self.env['aps.exam.paper.page'].new({
            'page_number': 1, 'width': 1000, 'height': 1500,
        })
        exclusion_regions = [{
            'x1': 50, 'y1': 600, 'x2': 950, 'y2': 700,
            'coordinate_system': 'pixels',
        }]

        bounds = importer._crop_bounds(
            {'y1': 0.1}, page, {}, exclusion_regions=exclusion_regions,
        )

        self.assertEqual(bounds, (75, 150, 925, 600))

    def test_manual_crop_ends_at_exclusion_zone(self):
        importer = self._import('manual-exclusion-crop')
        page = self.env['aps.exam.paper.page'].new({
            'page_number': 1, 'width': 1000, 'height': 1500,
        })
        exclusion_regions = [{
            'x1': 50, 'y1': 600, 'x2': 950, 'y2': 700,
            'coordinate_system': 'pixels',
        }]

        bounds = importer._crop_bounds(
            {'manual': True, 'x1': 75, 'y1': 100, 'x2': 925, 'y2': 900},
            page, {}, exclusion_regions=exclusion_regions,
        )

        self.assertEqual(bounds, (75, 100, 925, 600))

    def test_automatic_crop_uses_first_identifier_or_exclusion_boundary(self):
        importer = self._import('crop-boundary-priority')
        page = self.env['aps.exam.paper.page'].new({
            'page_number': 1, 'width': 1000, 'height': 1500,
        })
        region = {'y1': 0.1, 'source_key': 'Q1', 'detection_label': 'Q1'}
        label_positions = {1: [{
            'y': 0.3, 'normalised_label': 'q2', 'source_key': 'Q2',
        }]}
        later_zone = [{
            'x1': 50, 'y1': 600, 'x2': 950, 'y2': 700,
            'coordinate_system': 'pixels',
        }]
        earlier_zone = [{
            'x1': 50, 'y1': 300, 'x2': 950, 'y2': 400,
            'coordinate_system': 'pixels',
        }]

        identifier_bounds = importer._crop_bounds(
            region, page, label_positions, 6, exclusion_regions=later_zone,
        )
        nearby_identifier_bounds = importer._crop_bounds(
            region, page, {1: [
                {'y': 0.09, 'normalised_label': 'q0', 'source_key': 'Q0'},
                {'y': 0.11, 'normalised_label': 'qa', 'source_key': 'QA'},
            ]}, 6, exclusion_regions=later_zone,
        )
        exclusion_bounds = importer._crop_bounds(
            region, page, label_positions, 6, exclusion_regions=earlier_zone,
        )

        self.assertEqual(identifier_bounds[3], 444)
        self.assertEqual(nearby_identifier_bounds[3], 159)
        self.assertEqual(exclusion_bounds[3], 294)

    def test_ai_analysis_refreshes_zones_and_preserves_manual_edits(self):
        importer = self._import('ai-zone')
        manual_region = {
            'id': 'manual-1', 'source': 'manual', 'coordinate_system': 'pixels',
            'x1': 40, 'y1': 1200, 'x2': 960, 'y2': 1300,
        }
        page = self.env['aps.exam.paper.page'].new({
            'document_type': 'mark_scheme', 'page_number': 1,
            'width': 1000, 'height': 1500,
            'exclusion_regions': [manual_region],
        })
        first_response = {
            'image_width': 1000, 'image_height': 1500, 'coordinate_system': 'pixels',
            'exclusion_zones': [{
                'x1': 30, 'y1': 300, 'x2': 970, 'y2': 400, 'confidence': 0.9,
            }],
        }

        page.exclusion_regions = importer._merge_page_exclusion_regions(page, first_response)
        refreshed = importer._merge_page_exclusion_regions(page, {
            **first_response,
            'exclusion_zones': [{
                'x1': 25, 'y1': 500, 'x2': 975, 'y2': 600, 'confidence': 0.8,
            }],
        })

        self.assertEqual(refreshed[0], manual_region)
        self.assertEqual(refreshed[1]['source'], 'ai')
        self.assertEqual(refreshed[1]['y1'], 500)
        self.assertIn('"exclusion_zones"', importer._vision_system_prompt('mark_scheme'))

    def test_bottom_zone_offset_uses_rendered_pixels_without_accumulating(self):
        importer = self._import('bottom-zone-offset')
        manual_region = {
            'id': 'manual-1', 'source': 'manual', 'coordinate_system': 'pixels',
            'x1': 0, 'y1': 1000, 'x2': 1000, 'y2': 1500,
        }
        for height in (1500, 3000):
            with self.subTest(page_height=height):
                page = self.env['aps.exam.paper.page'].new({
                    'page_number': 1, 'width': 1000, 'height': height,
                    'exclusion_regions': [manual_region],
                })
                response = {
                    'image_width': 1000, 'image_height': height,
                    'coordinate_system': 'pixels',
                    'exclusion_zones': [
                        {'x1': 0, 'y1': 500, 'x2': 1000, 'y2': height},
                        {'x1': 0, 'y1': 300, 'x2': 1000, 'y2': 400},
                        {'x1': 1, 'y1': 500, 'x2': 1000, 'y2': height},
                        {'x1': 0, 'y1': 500, 'x2': 999, 'y2': height},
                        {'x1': 5, 'y1': 500, 'x2': 995, 'y2': height - 5},
                        {'x1': 6, 'y1': 500, 'x2': 1000, 'y2': height},
                        {'x1': 0, 'y1': 500, 'x2': 994, 'y2': height},
                        {'x1': 0, 'y1': 500, 'x2': 1000, 'y2': height - 6},
                        {'x1': 0, 'y1': height - 10, 'x2': 1000, 'y2': height},
                        {'x1': 0, 'y1': height - 11, 'x2': 1000, 'y2': height},
                    ],
                }
                page.exclusion_regions = importer._merge_page_exclusion_regions(page, response)
                self.assertEqual(page.exclusion_regions[0], manual_region)
                self.assertEqual(
                    [zone['y1'] for zone in page.exclusion_regions[1:]],
                    [510, 300, 510, 510, 510, 500, 500, 500, height - 10, height - 1],
                )
                refreshed = importer._merge_page_exclusion_regions(page, response)
                self.assertEqual(refreshed, page.exclusion_regions)
                self.assertEqual(response['exclusion_zones'][0]['y1'], 500)

    def test_bottom_zone_offset_for_one_pixel_inset(self):
        importer = self._import('one-pixel-inset')
        page = self.env['aps.exam.paper.page'].new({
            'page_number': 1, 'width': 2481, 'height': 3508, 'exclusion_regions': [],
        })
        zones = importer._merge_page_exclusion_regions(page, {
            'coordinate_system': 'pixels',
            'image_width': 2481, 'image_height': 3508,
            'exclusion_zones': [{'x1': 0, 'y1': 2996, 'x2': 2480, 'y2': 3507}],
        })
        self.assertEqual(
            (zones[0]['x1'], zones[0]['y1'], zones[0]['x2'], zones[0]['y2']),
            (0, 3006, 2480, 3507),
        )
        bounds = importer._crop_bounds(
            {'y1': 2431, 'ai_coordinate_system': 'pixels'}, page, {},
            y_adjustment=6, exclusion_regions=zones,
        )
        self.assertEqual(bounds[3], 2992)

    def test_bottom_zone_offset_after_normalized_coordinate_conversion(self):
        importer = self._import('normalized-bottom-zone')
        page = self.env['aps.exam.paper.page'].new({
            'page_number': 1, 'width': 1000, 'height': 1500, 'exclusion_regions': [],
        })
        zones = importer._merge_page_exclusion_regions(page, {
            'coordinate_system': 'normalized',
            'image_width': 1000, 'image_height': 1500,
            'exclusion_zones': [{'x1': 0, 'y1': 0.6, 'x2': 1, 'y2': 1}],
        })
        self.assertEqual((zones[0]['x1'], zones[0]['y1'], zones[0]['x2'], zones[0]['y2']),
                         (0, 910, 1000, 1500))

    def test_section_editor_shows_and_saves_page_exclusion_zones(self):
        importer = self._import('editor-zone')
        page = self.env['aps.exam.paper.page'].create({
            'import_id': importer.id, 'document_type': 'question', 'page_number': 1,
            'render_dpi': 150, 'width': 1000, 'height': 1500,
            'attachment_id': self._attachment('editor-zone-page.png').id,
            'exclusion_regions': [{
                'id': 'ai-1', 'source': 'ai', 'coordinate_system': 'pixels',
                'x1': 20, 'y1': 500, 'x2': 980, 'y2': 600, 'confidence': 0.9,
            }],
        })
        section = self.env['aps.exam.paper.section'].create({
            'import_id': importer.id, 'sequence': 1, 'source_key': 'zone-editor',
            'display_label': 'Q1',
            'question_regions': [{
                'page_number': 1, 'x1': 75, 'y1': 85, 'x2': 925, 'y2': 1400,
            }],
        })

        data = section.get_region_editor_data()
        self.assertEqual(data['regions']['question'][0]['page_id'], page.id)
        self.assertEqual(
            data['regions']['question'][0]['exclusion_regions'], page.exclusion_regions,
        )
        section.save_region_editor_exclusion_zones(page.id, [
            {'id': 'ai-1', 'x1': 20, 'y1': 510, 'x2': 980, 'y2': 610},
            {'id': 'manual-1', 'x1': 25, 'y1': 800, 'x2': 975, 'y2': 900},
        ])

        self.assertEqual(page.exclusion_regions[0]['source'], 'manual')
        self.assertEqual(page.exclusion_regions[0]['y1'], 510)
        self.assertEqual(page.exclusion_regions[1]['source'], 'manual')

        page.exclusion_regions = importer._merge_page_exclusion_regions(page, {
            'image_width': 1000, 'image_height': 1500, 'coordinate_system': 'pixels',
            'exclusion_zones': [{'x1': 0, 'y1': 1000, 'x2': 1000, 'y2': 1500}],
        })
        self.assertEqual(page.exclusion_regions[0]['id'], 'ai-1')
        self.assertEqual(page.exclusion_regions[0]['source'], 'manual')
        self.assertEqual(page.exclusion_regions[2]['id'], 'ai-2')
        section.save_region_editor_exclusion_zones(page.id, page.exclusion_regions)

        section.save_region_editor_exclusion_zones(page.id, [])
        self.assertFalse(page.exclusion_regions)

    def test_analysis_bottom_zone_limits_crop_on_both_document_types(self):
        for document_type in ('question', 'mark_scheme'):
            with self.subTest(document_type=document_type):
                importer = self._import('bottom-zone-%s' % document_type)
                page = self.env['aps.exam.paper.page'].create({
                    'import_id': importer.id, 'document_type': document_type,
                    'page_number': 1, 'render_dpi': 150, 'width': 1000, 'height': 1500,
                    'attachment_id': self._attachment('bottom-zone-page.png').id,
                })
                run = self.env['aps.ai.run'].create({
                    'import_id': importer.id, 'page_ids': [(6, 0, page.ids)],
                    'processor_key': 'exam_page_analysis', 'requested_by_id': self.env.uid,
                    'state': 'queued', 'status_message': 'Queued page analysis...',
                })
                marker = {'x1': 75, 'y1': 150, 'x2': 95, 'y2': 170}
                response = {
                    'image_width': 1000, 'image_height': 1500, 'coordinate_system': 'pixels',
                    'detections': [{'raw_label': '1', 'regions': [marker]}],
                    'exclusion_zones': [{
                        'x1': 0, 'y1': 900, 'x2': 1000, 'y2': 1500, 'confidence': 0.9,
                    }],
                }
                with (
                    patch.object(type(importer), '_analyse_page_image', return_value=(response, False)),
                    patch.object(type(importer), '_refine_question_region_y1', return_value=(response, False)),
                    patch.object(type(importer), '_build_sections_from_page_analysis'),
                    patch.object(type(run), '_write_progress'),
                    patch.object(type(run), '_commit_background_work'),
                ):
                    run._process_analysis_run(importer, False, 0)

                self.assertEqual(page.ai_response['detections'][0]['regions'][0], marker)
                self.assertEqual(page.ai_response['exclusion_zones'][0]['y1'], 900)
                self.assertEqual(page.exclusion_regions[0]['y1'], 910)
                bounds = importer._crop_bounds(
                    {'y1': 150, 'ai_coordinate_system': 'pixels'}, page, {},
                    exclusion_regions=page.exclusion_regions,
                )
                self.assertEqual(bounds[3], 910)
                adjusted_bounds = importer._crop_bounds(
                    {'y1': 150, 'ai_coordinate_system': 'pixels'}, page, {},
                    y_adjustment=6, exclusion_regions=page.exclusion_regions,
                )
                self.assertEqual(adjusted_bounds[3], 904)