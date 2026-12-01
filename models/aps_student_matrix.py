from odoo import _, api, fields, models


class APSStudentMatrix(models.TransientModel):
    _name = 'aps.student.matrix'
    _description = 'Student Subject Matrix'
    _rec_name = 'id'

    @api.model
    def _get_enrollment_states(self, year):
        if year and year.end_date and year.end_date < fields.Date.today():
            return ['enrolled', 'finished']
        return ['enrolled']

    @api.model
    def get_academic_years(self):
        """Return all active academic years for the dropdown."""
        years = self.env['aps.academic.year'].search(
            [('active', '=', True)],
            order='start_date desc',
        )
        return [
            {
                'id': y.id,
                'name': y.short_name or y.name,
                'is_current': y.is_current,
            }
            for y in years
        ]

    @api.model
    def get_home_classes(self, academic_year_id=None):
        """Return all home/pastoral care classes, optionally filtered by academic year."""
        home_class_tag_names = {'Home Class', 'Pastoral Care Subject'}
        if academic_year_id:
            year = self.env['aps.academic.year'].browse(academic_year_id)
        else:
            year = self.env['aps.academic.year'].search(
                [('is_current', '=', True)], limit=1
            )
        domain = [
            ('state', 'in', self._get_enrollment_states(year)),
        ]
        if year:
            domain.append(('class_id.academic_year_id', '=', year.id))

        enrollments = self.env['aps.student.class'].search(domain)
        home_class_ids = enrollments.mapped('class_id')

        result = []
        seen = set()
        for cls in home_class_ids:
            if cls.id in seen:
                continue
            category = cls.subject_id.category_id
            if category and any(t.name in home_class_tag_names for t in category.tag_ids):
                seen.add(cls.id)
                result.append({'id': cls.id, 'name': cls.display_name or cls.name})

        return sorted(result, key=lambda c: c['name'])

    @api.model
    def get_matrix_data(self, class_ids, academic_year_id=None):
        """
        Given a list of class_ids and optional academic_year_id, return the matrix data:
        - students: sorted alphabetically
        - subjects: sorted alphabetically (from classes enrolled by those students)
        - cells: dict mapping "studentId_subjectId" -> True
        - subject_colors: dict mapping subject_id -> hex color
        - student_totals: dict mapping student_id -> count
        - subject_totals: dict mapping subject_id -> count
        """
        if not class_ids:
            return {
                'students': [],
                'subjects': [],
                'cells': {},
                'subject_colors': {},
                'student_totals': {},
                'subject_totals': {},
                'category_totals': {},
            }

        year = (
            self.env['aps.academic.year'].browse(academic_year_id)
            if academic_year_id
            else self.env['aps.academic.year']
        )
        enrollment_states = self._get_enrollment_states(year)

        # Find students enrolled in the selected classes
        enroll_domain = [
            ('class_id', 'in', class_ids),
            ('state', 'in', enrollment_states),
        ]
        enrollments = self.env['aps.student.class'].search(enroll_domain)
        student_ids = enrollments.mapped('student_id')

        if not student_ids:
            return {
                'students': [],
                'subjects': [],
                'cells': {},
                'subject_colors': {},
                'student_totals': {},
                'subject_totals': {},
                'category_totals': {},
            }

        # Find ALL enrollments for these students (optionally filtered by academic year)
        all_enroll_domain = [
            ('student_id', 'in', student_ids.ids),
            ('state', 'in', enrollment_states),
        ]
        if academic_year_id:
            all_enroll_domain.append(
                ('class_id.academic_year_id', '=', academic_year_id)
            )
        all_enrollments = self.env['aps.student.class'].search(all_enroll_domain)

        # Get all unique subjects from those enrollments
        all_classes = all_enrollments.mapped('class_id')
        subject_ids = all_classes.mapped('subject_id')

        # Build subject colors map
        subject_colors = {}
        for subject in subject_ids:
            if subject.category_id and subject.category_id.color_rgb:
                subject_colors[subject.id] = subject.category_id.color_rgb
            else:
                subject_colors[subject.id] = subject._generate_color_from_name(subject.name)

        # Build cells: which student takes which subject
        cells = {}
        student_totals = {s.id: 0 for s in student_ids}
        subject_enrolled_students = {s.id: set() for s in subject_ids}

        for enrollment in all_enrollments:
            student = enrollment.student_id
            subject = enrollment.class_id.subject_id
            if student.id in student_totals and subject.id in subject_enrolled_students:
                key = f"{student.id}_{subject.id}"
                if key not in cells:
                    gcse_val = subject.gcse_certificate or 0.0
                    cells[key] = {'gcse': gcse_val}
                    student_totals[student.id] += gcse_val
                    subject_enrolled_students[subject.id].add(student.id)

        # Subject totals = unique student count per subject
        subject_totals = {}
        for subject in subject_ids:
            subject_totals[subject.id] = len(subject_enrolled_students[subject.id])

        category_totals = {}
        for subject in subject_ids:
            category_key = (
                str(subject.category_id.id)
                if subject.category_id
                else 'uncategorized'
            )
            category_totals[category_key] = (
                category_totals.get(category_key, 0)
                + subject_totals[subject.id]
            )

        # Round student totals to 1 decimal place
        for sid in student_totals:
            student_totals[sid] = round(student_totals[sid], 1)

        # Build output lists
        students = []
        for s in student_ids.sorted(key=lambda r: r.partner_id.name or ''):
            students.append({
                'id': s.id,
                'name': s.partner_id.name or '',
                'roll': s.roll or '',
            })

        subjects = []
        for s in subject_ids.sorted(key=lambda r: r.name or ''):
            category = s.category_id
            category_color = '#888888'
            if category:
                category_color = (
                    category.color_rgb
                    or s._generate_color_from_name(category.name)
                )
            subjects.append({
                'id': s.id,
                'name': s.name or '',
                'code': s.code or '',
                'color': subject_colors.get(s.id, '#888888'),
                'gcse_certificate': s.gcse_certificate or 0.0,
                'category_id': category.id if category else False,
                'category_key': str(category.id) if category else 'uncategorized',
                'category_name': category.name if category else _('Uncategorized'),
                'category_color': category_color,
                'level_id': s.level_id.id if s.level_id else False,
                'level_name': (
                    s.level_id.display_name or s.level_id.name
                    if s.level_id
                    else _('Unassigned')
                ),
                'level_sequence': s.level_id.sequence if s.level_id else 999999,
                'department_id': (
                    s.level_id.department_id.id
                    if s.level_id and s.level_id.department_id
                    else False
                ),
                'department_name': (
                    s.level_id.department_id.display_name
                    if s.level_id and s.level_id.department_id
                    else False
                ),
                'icon_url': (
                    f'/web/image/aps.subject/{s.id}/icon'
                    if s.icon
                    else (
                        f'/web/image/aps.subject.category/{category.id}/icon'
                        if category and category.icon
                        else False
                    )
                ),
            })

        return {
            'students': students,
            'subjects': subjects,
            'cells': cells,
            'subject_colors': subject_colors,
            'student_totals': student_totals,
            'subject_totals': subject_totals,
            'category_totals': category_totals,
        }