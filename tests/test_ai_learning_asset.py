from odoo.exceptions import AccessError, ValidationError
from odoo.tests.common import TransactionCase


class TestAPSLearningAsset(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.image = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4//8/AAX+Av4N70a4AAAAAElFTkSuQmCC'
        cls.subject = cls.env['aps.subject'].create({
            'name': 'AI Asset Test Subject',
        })

    def _create_user(self, name, group_xmlid):
        group_ids = [self.env.ref('base.group_user').id]
        if group_xmlid != 'base.group_user':
            group_ids.append(self.env.ref(group_xmlid).id)
        return self.env['res.users'].with_context(no_reset_password=True).create({
            'name': name,
            'login': f'ai_learning_asset_{name.lower().replace(" ", "_")}',
            'groups_id': [(6, 0, group_ids)],
        })

    def test_asset_image_metadata_and_origin_are_stored(self):
        asset = self.env['aps.learning.asset'].create({
            'name': 'Plant Cell Diagram',
            'image': self.image,
            'description': 'A diagram showing the main parts of a plant cell.',
            'alt_text': 'Plant cell with labelled organelles.',
            'topic': 'Plant cells',
            'subject_ids': [(6, 0, self.subject.ids)],
            'creation_method': 'ai_tutor',
            'generated_at': '2026-12-03 12:00:00',
            'generation_model': 'test-image-model',
            'origin_model': 'aps.resources',
            'origin_res_id': 42,
            'context_model': 'quiz.quiz',
            'context_res_id': 123,
        })

        self.assertTrue(asset.image)
        self.assertEqual(asset.name, 'Plant Cell Diagram')
        self.assertEqual(asset.subject_ids, self.subject)
        self.assertEqual(asset.creation_method, 'ai_tutor')
        self.assertEqual(asset.origin_model, 'aps.resources')
        self.assertEqual(asset.origin_res_id, 42)
        self.assertEqual(asset.context_model, 'quiz.quiz')
        self.assertEqual(asset.context_res_id, 123)

    def test_origin_and_context_model_and_record_id_must_be_valid_pairs(self):
        invalid_values = (
            {'origin_model': 'aps.resources'},
            {'origin_model': 'aps.resources', 'origin_res_id': 0},
            {'origin_res_id': 42},
            {'context_model': 'learning.objective'},
            {'context_model': 'learning.objective', 'context_res_id': 0},
            {'context_res_id': 42},
        )
        for index, values in enumerate(invalid_values):
            with self.subTest(values=values), self.assertRaises(ValidationError):
                self.env['aps.learning.asset'].create({
                    'name': f'Invalid Reference {index}',
                    'image': self.image,
                    **values,
                })

    def test_context_reference_is_model_agnostic(self):
        for model_name in ('aps.resources', 'quiz.quiz', 'learning.objective'):
            with self.subTest(model=model_name):
                asset = self.env['aps.learning.asset'].create({
                    'name': f'Asset for {model_name}',
                    'image': self.image,
                    'context_model': model_name,
                    'context_res_id': 42,
                })
                self.assertEqual(asset.context_model, model_name)
                self.assertEqual(asset.context_res_id, 42)

    def test_students_can_read_shared_assets_but_not_create_or_edit(self):
        asset = self.env['aps.learning.asset'].create({
            'name': 'Shared Cell Diagram',
            'image': self.image,
        })
        student = self._create_user('Asset Student', 'aps_sis.group_aps_student')
        student_asset = asset.with_user(student)

        self.assertEqual(student_asset.name, 'Shared Cell Diagram')
        self.assertTrue(student_asset.image)
        with self.assertRaises(AccessError):
            student_asset.write({'name': 'Changed by Student'})
        with self.assertRaises(AccessError):
            student_asset.read(['origin_model'])
        with self.assertRaises(AccessError):
            self.env['aps.learning.asset'].with_user(student).create({
                'name': 'Student Created Asset',
                'image': self.image,
            })

    def test_internal_users_can_read_shared_assets(self):
        asset = self.env['aps.learning.asset'].create({
            'name': 'Staff Shared Diagram',
            'image': self.image,
        })
        staff_user = self._create_user('Asset Staff', 'base.group_user')
        staff_asset = asset.with_user(staff_user)

        self.assertEqual(staff_asset.name, 'Staff Shared Diagram')
        with self.assertRaises(AccessError):
            staff_asset.write({'name': 'Changed by Staff'})

    def test_teachers_can_create_and_manage_assets(self):
        teacher = self._create_user('Asset Teacher', 'aps_sis.group_aps_teacher')
        assets = self.env['aps.learning.asset'].with_user(teacher)
        asset = assets.create({
            'name': 'Teacher Managed Diagram',
            'image': self.image,
        })
        asset.write({'topic': 'Biology'})

        self.assertEqual(asset.topic, 'Biology')
