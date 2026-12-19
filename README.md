# APEX — Academic Progress and Excellence (`aps_sis`)

**Version:** 18.0.1.0.42  
**License:** LGPL-3  
**Author:** APS  
**Odoo:** Community Edition 18.0  
**Depends on:** `base`, `openeducat_core`, `web`, `mail`, `portal`, `hr`

---

## Table of Contents

1. [Overview](#overview)
2. [Architecture](#architecture)
3. [Models](#models)
   - [APSResource](#apsresource)
   - [APSResourceTask](#apsresourcetask)
   - [APSResourceSubmission](#apsresourcesubmission)
   - [Supporting Models](#supporting-models)
4. [Security & Access Control](#security--access-control)
5. [Key Workflows](#key-workflows)
   - [Freeform Scanned-Exam Marking](#freeform-scanned-exam-marking)
   - [OpenRouter Batch Marking](#openrouter-batch-marking)
6. [Dashboard & Analytics](#dashboard--analytics)
7. [Progress Prediction Algorithm](#progress-prediction-algorithm)
8. [Leaderboards](#leaderboards)
9. [Frontend Components](#frontend-components)
10. [Controllers](#controllers)
11. [Gamification](#gamification)
12. [Developer Notes](#developer-notes)
    - [SlickGrid Gradebook Grid](#slickgrid-gradebook-grid)
    - [Adding a new Progress resource](#adding-a-new-progress-resource)

---

## Overview

### Exam Builder

Teachers can open **APEX LMS > Exam Builder**, or use **Exam Builder** on a
resource whose type is **Exam**. Select an existing exam, then filter available
resources by tags and types using the same searchable multiselect as Markbook
and Matrix, and filter by subject. Filters match any selected tag, type, or
subject; the selected dimensions combine with AND. The **Linked Resources**
filter shows all resources, only resources with linked children, or only
resources without linked children. Empty tag, type, and subject selections are
unrestricted. Filter choices are remembered in the browser. Selected filter
tags are highlighted. Selected Tags and Subjects move to the top two seconds
after the latest click; Resource Types retain their original ordering.

Select available resources on the right and click **Add Selected**. Their
linked children are included automatically on the left, and included resources
are removed from the available list. Overlapping trees are allowed; repeated
resources are marked **Duplicate**. Supporting resources are not included.
The left pane shows **Total Out Of**, summed from leaf resources only so a
parent's marks are not counted again when they duplicate its children's marks.
All additions, removals, and order changes save immediately.

Drag handles apply **only to first-level resources on the left**. Children
must be reordered in their own resource form. There is no dragging on the
right or between lists. Ordering changes the resource's global sequence, so
other trees using that resource can also change order.

Removing a child offers **Cancel**, **Remove Whole Tree**, or **Remove Just
This Child**. The last option removes the containing first-level parent from
the exam, expands ancestors on the excluded child's paths, and links retained
branches individually. Unrelated subtrees keep their children. Original source
trees are unchanged and no resources are deleted. A shared child can remain
included through another first-level tree; the dialog warns about this.
Exam marks are not automatically recalculated.

Resource links open the full resource form in a dialog; browser **Open Link
in New Tab** opens a full-page form. **Print Exam** opens the existing
**Print Resource Question Tree** wizard with its usual options. Upgrade
`aps_sis` and reload web assets after deployment.

### Subject Overview cohort Term highlights

Enable **Show in Subject Overview and Course Explorer** on a resource to show
its **Subject Overview Terms** tab. Add one row per **Year Level + Academic
Year** and select any number of existing resource tags whose names start with
`Term `. The academic year defaults to the current year. An empty Term Tags
selection deliberately suppresses Term highlighting for that cohort.

Teachers use the **Cohort** dropdown to choose an active level/year pair
configured by a Term Override on a hierarchy-visible resource in the current
view. Overrides inherited through **Display Parent** also contribute choices.
Subject Overview scopes choices to its selected subject/category (or all
visible subjects when none is selected); Course Explorer scopes them to its
selected subject. Current-year cohorts appear first. **Default Terms** displays
the original resource tags.

Students do not choose a cohort. Their subject list is limited to subjects in
their active enrolments, and Term overrides are resolved automatically using
their current student level and the current academic year.

A resource's own cohort override wins; otherwise the nearest override along
**Display Parent** applies, including to children with their own default Term
tags. If no override exists, the resource's defaults apply. Delete an override
row to restore inheritance/defaults. Other tag highlights and all stored
resource tags remain unchanged. Course Explorer starts with default Term tags;
teachers can use its cohort filter to apply the same overrides as Subject
Overview. Both views use the same cohort choices for the resources in their
current scope. The embedded Subject Overview has been
removed from Teacher Dashboard. Course Explorer's eight Term buttons filter
the sidebar tree; selected Terms are filled with their configured tag colors,
and matching ancestors remain visible to preserve the hierarchy. The **Show
Terms** checkbox hides only sidebar badges, not the term filter, and its
preference is remembered in the browser.

Upgrade `aps_sis` after deployment to create the override model and reload
views/security, then reload web assets. Existing resource tags need no migration.

### Certificate PDF page sizing

A4 certificate paper formats explicitly use 96 DPI, matching Odoo's effective
Windows setting. Leaving the default of 90 DPI can apply a different zoom on
Linux and push a full-page certificate onto a second, mostly blank page.
Certificate reports also remove the standard report container padding so the
frame starts at the paper edge.

After deploying changes to certificate paper formats, upgrade `aps_sis` on the
target database to apply the XML records. Keep A4 certificate paper formats at
96 DPI with zero margins; no changes to the certificate email body are needed.

### Textbook chapter tagging

1. Put a chapter-by-chapter textbook summary in a resource's **Note**, with labels
   such as `Ch01`, `Ch23`, or `Chapter 1`, assign its subject, and apply the
   **Textbook Chapter Summary** tag.
2. Select resources in the resource list and choose **Action → Tag Textbook Chapters with AI**.
   The summary selector shows only tagged summaries sharing a subject with every
   selected resource. It defaults only when there is one matching summary.
3. Each resource gets an independent background AI run using its configured AI models
   (or the default enabled model). Only text from **Question**, **Model Answer**, and
   **Note** is sent, regardless of marking field switches. Rich-text structure such as
   headings, lists, and tables is converted to Markdown; images and non-text embeds are
   excluded.
   Up to three matching chapter tags are appended, leaving existing tags unchanged.
4. The shared AI progress dialog lists every selected resource and shows live
   details for the resource currently being processed. It can be closed without
   stopping the queue. Review individual runs under **AI → Runs**, or the resource's AI run history:
   the chapter audit contains the exact text and field names, the summary, the AI
   response, and added/already-present tags or the reason for skipping/failure.
   Image-only/empty resources are skipped; a failure does not stop other resources.
5. Exam-import OCR automatically queues chapter tagging after OCR finishes, only for
   resources linked to sections included in that OCR run. It uses a uniquely
   subject-matched summary and continues in the same progress dialog. Resources with
   no matching summary or multiple matches are skipped and reported in the OCR result.
   The OCR run summary distinguishes provider calls, local cache hits, and documents
   skipped because no valid images were available.

### Printing a resource Question tree

On a resource form, choose **Action > Print Resource Question Tree...**.
The wizard prints Question HTML from the root and descendants reached through
**Linked Resources** only, using A4 portrait pages. Depth defaults to one child
level; zero prints only the root. The leaf-only option includes only resources
with no Linked Resources, within the selected depth. **Include root node
Question** independently includes the selected resource's Question, even when
that resource has Linked Resources and **Print only Leaf nodes** is enabled.

Each printed resource starts with its title in larger, bold text (not an HTML
heading tag), kept together with the first visible Question block. The remaining
Question content can continue across pages.

Parent-specific **Custom Name** mappings apply to the selected resource and
cascade through its linked descendants. For example, custom-naming `Q2` as `Q9`
prints `Q9`, `Q9a.i`, and `Q9a.ii` for the root and its original `Q2` children.
For a resource with multiple parents, the mapping for its **Main Parent** is
used for the selected root.

Enable **Show root question heading only** to show the `Q#` prefix whenever it
changes in the printed question sequence. For example, `Q1a`, `Q2a.i`,
`Q2a.ii`, `Q2b`, `Q5c.i`, and `Q5a` show headings **Q1**, **Q2**, **Q5**;
repeated prefixes have no heading. The sequence is determined after depth,
root/leaf filtering, and empty-content removal. An unrecognized first label
keeps its full name. Disable **Include resource name** to omit all generated
resource-name headings, including these root-question headings; Question HTML
and optional ID markers remain. **Include ID#** still shows each resource's ID
independently. The heading-only option defaults off, resource names default on,
and both are remembered with the other wizard settings.

Question images are embedded in the PDF; imported WebP images are converted to
PNG for PDF compatibility. Identical image data is printed only at its first
occurrence in the document, even when referenced through different attachments
or URLs. Other Question text is retained; resources left with only empty
formatting are skipped, but their descendants are still considered.
Existing HTML heading elements (`h1` through `h6`) are removed from the printed
Question content, and collapsible text blocks, including **Question Text** OCR
disclosures, are excluded even when expanded. Stored resource content is not
changed. The wizard also controls root inclusion, page breaks, and footer page
numbers. **Include ID#** prints the resource's database ID at the right
of its heading in the exact format **[ID# 12345]**, giving later LLM-assisted
student-result processing a resource reference. It is omitted when disabled.
Clicking **Print** saves all wizard options for the current user, including
disabled toggles. They are restored the next time that user opens the wizard,
even for another resource; the selected resource itself is not saved.

Restart Odoo and upgrade `aps_sis` after deploying report layout changes to reload
the QWeb template. The upgrade also loads the action, wizard, and access rights
when installing this feature for the first time.

### Exam-import resource ordering

**Build Resources** copies the reviewed section sequence to question resources and
their child resources, rather than relying on alphabetical question labels.
A root question uses the sequence of its first included section. Rebuilding also
updates reused resources, so section-order changes apply without creating duplicates.

### Importing scanned answers for Exam resources

The **Import Student Answers** action uses the existing exam-import mapping when
the Exam resource has an **Import Exam Paper** record. For an Exam resource with
no such record, the separate resource-ID workflow reads printed markers in the
format **[ID# 1234]** and matches each answer crop to the existing submission for
that resource and student. The latest marker carries forward across scanned
images when a later image has no marker. Invalid IDs and missing or ambiguous
student submissions are logged and skipped; the importer does not create submissions.
Targets must match the resource ID, student, and exact **Submission Label** of
the source paper (including any date in the label). Parent-submission links do
not override that match. Multiple attempts with the same label are reported as
ambiguous; a different label is never used as a fallback. The source exam
resource itself is always skipped, including other attempts for that resource,
so a cover-page ID cannot write crops into an exam paper submission.

APEX is a comprehensive **student progress tracking and academic management system** built as a custom Odoo 18 addon. It extends the [OpenEducat](https://www.openeducat.org/) SIS (Student Information System) with:

- Assignment creation and distribution to students
- Submission tracking with grading and feedback
- Real-time analytics dashboards with KPI cards and charts
- Predictive completion estimates based on historical pace
- Progress and completion leaderboards
- Gamification (avatars, badges, confetti rewards)
- Optional student study-time tracking
- Public portal sharing of resources via tokenized URLs

---

## Architecture

```
aps_sis/
├── models/                     # Odoo ORM models (Python)
│   ├── aps_resources/          # Resource (assignment) definition
│   ├── aps_resource_task.py    # Resource → Student assignment link
│   ├── aps_resource_submission.py  # Student submission records + analytics
│   ├── aps_resource_types.py   # Resource categorisation
│   ├── aps_resource_tags.py    # Resource tagging
│   ├── aps_time_tracking.py    # Study-time logging
│   ├── aps_dashboard.py        # Transient model for dashboard stats
│   ├── aps_avatar.py           # Gamification avatar store
│   └── extensions/             # Overrides for op.student, op.faculty, etc.
├── views/                      # XML views, menus, and actions
├── security/                   # Groups, ACLs, record rules
├── data/                       # Cron jobs, email templates, seed data
├── controllers/                # Portal HTTP controllers
├── wizard/                     # Transient wizard models
└── static/src/
    ├── components/             # OWL dashboard components
    └── js/                     # Standalone widgets and utilities
```

---

## Models

### APSResource

**File:** `models/aps_resources/model.py`  
**Technical Name:** `aps.resources`

The central content object — a piece of academic work (homework, quiz, exam, practice sheet, progress tracker, etc.).

| Field | Type | Description |
|-------|------|-------------|
| `name` | Char | Resource name (displayed in lists and titles) |
| `question` | Html | The question/task content, supports rich text |
| `answer` | Html | Model answer (teacher-visible only) |
| `notes` | Html | Additional notes; `exclude:` directives here control leaderboard filtering |
| `type_id` | Many2one → `aps.resource.type` | Resource category (Homework, Quiz, Exam, etc.) |
| `subjects` | Many2many → `op.subject` | Subjects this resource belongs to |
| `marks` | Float | Total marks available |
| `points_scale` | Integer | Gamification points awarded on completion |
| `task_ids` | One2many → `aps.resource.task` | Per-student assignment records |

**Key method:**
- `get_pace_dates()` — Returns `{start_date, end_date}` for resources used as progress trackers (pace schedule).

---

### APSResourceTask

**File:** `models/aps_resource_task.py`  
**Technical Name:** `aps.resource.task`

A **1-to-1 link** between a resource and a specific student — represents the assignment of a resource to a student.

| Field | Type | Description |
|-------|------|-------------|
| `resource_id` | Many2one → `aps.resources` | The assigned resource |
| `student_id` | Many2one → `res.partner` | The student partner |
| `state` | Selection | `draft / assigned / complete` |
| `submission_count` | Integer (computed) | Number of attempts submitted |
| `best_result` | Float (computed) | Highest `result_percent` across submissions |
| `weighted_result` | Float (computed) | Weighted score based on resource configuration |
| `avg_result` | Float (computed) | Average across all submissions |

---

### APSResourceSubmission

**File:** `models/aps_resource_submission.py`  
**Technical Name:** `aps.resource.submission`

Records a **single student attempt** at a resource. This is the primary data source for all analytics.

| Field | Type | Description |
|-------|------|-------------|
| `task_id` | Many2one → `aps.resource.task` | Parent task |
| `resource_id` | Many2one → `aps.resources` | Related resource (convenience) |
| `student_id` | Many2one → `res.partner` | Submitting student |
| `state` | Selection | `draft / submitted / complete` |
| `score` | Float | Raw score awarded |
| `result_percent` | Float (computed) | `score / resource.marks × 100` |
| `date_submitted` | Datetime | When the student submitted |
| `date_completed` | Datetime | When the teacher marked complete |
| `date_due` | Date | Submission deadline |
| `answer` | Html | Student's submitted answer |
| `feedback` | Html | Teacher feedback |
| `subjects` | Many2many → `op.subject` | Subjects this submission counts toward |
| `submission_active` | Boolean | Whether this submission counts in analytics |

**Key analytics methods:**

| Method | Returns | Used by |
|--------|---------|---------|
| `get_progress_leaderboard_data(limit)` | Ranked list by current average progress % | Dashboard progress leaderboard |
| `get_completion_leaderboard_data(limit)` | Ranked list by predicted completion % at deadline | Dashboard completion leaderboard |
| `get_progress_data_for_dashboard()` | Time-series data per subject | Progress line + bar charts |
| `get_student_comparison_data()` | Current student vs. peer averages | Dashboard comparison chart |
| `get_leaderboard_data(domain, limit)` | Generic points-based leaderboard | Points leaderboard |

---

### Supporting Models

| Model | Technical Name | Purpose |
|-------|---------------|---------|
| Resource Type | `aps.resource.type` | Categorises resources (Homework, Quiz, etc.) |
| Resource Tag | `aps.resource.tag` | Freeform tags for filtering |
| Avatar | `aps.avatar` | Gamification avatars linked to students |
| Avatar Category | `aps.avatar.category` | Groups avatars into themed sets |
| Time Tracking | `aps.time.tracking` | Per-subject study-time log entries |
| Reusable Learning Asset | `aps.learning.asset` | Links shared or private images to their existing attachment/field storage, tracks per-user ratings and an average, and records AI Tutor image provenance |
| Learning Asset Rating | `aps.learning.asset.rating` | Stores each user's selected image rating and score; unrated users have no rating row |
| Dashboard (transient) | `aps.dashboard` | Aggregated KPI values for UI rendering |
| Assign Wizard (transient) | `aps.assign.students.wizard` | Bulk resource → student assignment |
| Submission Mass Update Wizard | `aps.submission.mass.update.wizard` | Batch grade/update submissions |

**OpenEducat model extensions** (via inheritance):

| Extended Model | Additions |
|----------------|-----------|
| `op.student` | Avatar field, subject enrollment helpers |
| `op.faculty` | Permission helpers (`_get_current_faculty()`) |
| `op.subject` | Icon, category, subject colour for charts |
| `op.student.course.detail` | Enrolled subjects (M2M) for progress filtering |

---

## Security & Access Control

### Groups (`security/groups.xml`)

| Group | XML ID | Description |
|-------|--------|-------------|
| Student | `group_aps_student` | View assigned resources, submit attempts, view own dashboard |
| Teacher | `group_aps_teacher` | Manage resources, grade submissions, view all dashboards |
| Manager | `group_aps_manager` | Full admin access (implies Teacher) |

### ACL rules (`security/ir.model.access.csv`)

| Model | Students | Teachers |
|-------|----------|---------|
| Resources | Read | Full CRUD |
| Tasks | Read + Create/Write | Full CRUD |
| Submissions | Read + Create/Write (own) | Full CRUD |
| Avatars | Read | Full CRUD |
| Tags / Types | Read | Full CRUD |

Record-level rules enforce that students can only access their own task and submission records.
Images in resource and submission HTML are linked to learning assets. Existing
`/web/image` and `/web/content` references are preserved; inline data images are
stored in an attachment and rewritten to reference it. Assets point to that
attachment or image field rather than copying the bytes. AI Tutor-generated
assets remain private to their tutor owner; their `context_model` and
`context_res_id` fields record the initiating business record, while
`origin_model` and `origin_res_id` identify the generating tutor message.

---

## Key Workflows

### 1. Resource Assignment

```
Teacher creates APSResource
        ↓
Run "Assign Students" wizard (APSAssignStudentsWizard)
        ↓
One APSResourceTask record created per student
        ↓
Student sees task on their dashboard
```

The optional **Due Status** defaults the initial status for every resource row,
including the root and its descendants. Each row in **Affected Resources** can
override this status for that resource's submissions to all selected students.
Changing the form's Due Status resets all row statuses to the new default.
Choose **Automatic** on any row for the usual date- and tag-based calculation,
even when the form default is set. Later changes to submission dates, state,
or resource tags can recalculate the status.

Affected Resources shows each resource's short **Name**, rather than its full
hierarchy path. **URL** and **Resource Links** are hidden by default and can be
enabled from the optional-column menu.

When the initiating resource is selected, all other submissions created by
that assignment link directly to its newly created submission for the same
student, including Finalised question groups and nested question parts.
Resource Main Parent links and earlier attempts do not determine these links.
If the initiating resource is not selected, the existing nearest-ancestor
linking behavior is retained; no additional submission is created for it.
This applies to new assignments only and does not repair existing parent links.

### 2. Submission Lifecycle

```
APSResourceTask (state: assigned)
        ↓  Student submits answer
APSResourceSubmission (state: submitted)
        ↓  Teacher reviews and grades
APSResourceSubmission (state: complete)  +  score stored
        ↓
result_percent computed → feeds analytics
```

### 3. Adhoc and Structured Exam Processing

#### Mark Adhoc Exam

To mark a paper from scans without a resource-level question, model answer, rubric, or maximum mark:

1. Set the resource's **AI Action** to **Mark Adhoc Exam**.
2. Optionally attach enabled AI prompts whose names contain **Freeform Assessment** to add resource-specific instructions. The module seeds **Freeform Assessment - General Guidance**; its instructions and any other matching prompts are combined in sequence.
3. Configure an enabled vision-capable AI model for the resource and paste every scanned page into the student's answer in page order.

The system analyzes one image at a time, identifies questions and student answers, appends question-level feedback, and uses an Odoo table of contents with Q1/Q2 as H1, lettered parts as H2, and roman-numeral subparts as H3. A final pass summarizes performance and question-group marks. The saved score and maximum are calculated from the validated question marks and printed mark allocations. Processing starts automatically on submission; a teacher can also mark it immediately.

An unclear question or missing/unreadable maximum mark does not stop analysis of the remaining questions or pages. The answer is assessed qualitatively where possible, flagged for teacher review, and shown in the feedback. Known-mark subtotals exclude unscored items; no complete paper score is saved when any item or page remains unassessed. The OCR Required resource tag does not trigger transcription for this action. Separate submission and exam-import OCR flows require a model marked **Supports OCR**; vision models must also have **Supports Vision** enabled. Because no official marking scheme is supplied, AI marks are indicative and should be reviewed by a teacher.

#### Mark Structured Exam

Set **AI Action** to **Mark Structured Exam** when the submitted paper has a matching question resource and student submission for each answer. On submission, the existing **Import Student Answers** processor detects answer regions, crops them, and appends the crops to the matching submissions. The existing exam-import mapping is used when configured; Exam resources without an import mapping use the printed resource-ID workflow. Missing or ambiguous target submissions are skipped and reported.

#### AI Mode

For either exam action, **AI Mode** is configured on the resource and defaults to **Immediate**. Select **Batch** to submit image analysis through the AI batch workflow; this requires an enabled OpenRouter batch model with vision support. Immediate marking or answer-import actions cancel requests not yet dispatched and prevent results from already-submitted batches from being applied.

The submission form shows the current processing state, including queued work,
active marking/import, and batch requests waiting for provider results.

### 4. OpenRouter Batch Marking

Teachers can use **Batch Queue** below **Requeue AI** on a submitted marking
submission. This creates a normal APS AI Run, then queues its single-model
request for the next APS AI batch dispatch. Text and image inputs are supported;
image requests require a batch model configured with **Supports Vision**. The dispatcher groups
requests by OpenRouter provider, model, and endpoint and orders them by resource
ID to keep related marking requests together. A 30-minute scheduled job both
submits eligible queued requests and polls active batches; the actual provider
completion time is controlled by OpenRouter.

Configure the OpenRouter provider and model in **AI > Models**. Enable
**Supports Batch** only for models listed in OpenRouter's batch model catalog.
For submissions whose prompt includes images, also enable **Supports Vision**.
The first enabled compatible model by model priority, provider priority, and
record ID is selected. If the configured model identifier includes a `:batch`
suffix, APS AI removes that suffix for the request sent to OpenRouter.

When a response arrives, APS SIS resumes the original AI Run and applies the
mark only if the submission and marking configuration are unchanged and the run
has not been superseded. Call logs retain provider results and usage even when
the result is stale, cancelled, or superseded. Review run progress under
**AI > Runs**, provider batches under **AI > Batches**, and per-request details
under **AI > Call Logs**.

For a batch that OpenRouter definitely rejected before creating a remote batch
(for example, a guardrail-related HTTP 403), a system administrator can use
**Retry Batch** on the failed batch after resolving the provider configuration.
This creates a fresh run and call logs only if the original submission inputs
are still current; the failed batch and its error logs remain available for
audit. Batches with an unknown submission outcome or an existing remote batch
cannot be retried this way.

Batch requests are processed on OpenRouter's US-based infrastructure, and
OpenRouter retains batch artifacts for up to 30 days. Batch Queue is not
available for scanned-exam marking, OCR, multi-model marking, or sample
comparison/scaling. Normal **Mark AI** and **Requeue AI** continue to use the
existing non-batch marking path.

### 5. Progress Tracking

Resources whose `name` contains **" Progress"** (space + "Progress") are treated as **progress tracker resources**. Their submissions form the historical data series used for:
- The progress line chart (trend over time)
- The progress bar chart (current snapshot per subject)
- The completion prediction (extrapolation to deadline)

---

## Dashboard & Analytics

The main dashboard is an **OWL 2 client action** (`apex_dashboard.Dashboard`) loaded as a backend view.

### Teacher Dashboard paper filters

With **Past Paper** enabled, question cards remain nested under their paper,
including questions whose own type filter is hidden. Disabling **Past Paper**
hides the paper cards and shows matching questions at the root level, regardless
of whether their paper was expanded. In this mode, the **Question (Past Paper)**
and submission-state filters control which questions appear. Re-enabling
**Past Paper** restores the saved paper expansion state. Exam grouping is unchanged.

### KPI Cards

Each card shows a current value and a comparison against a previous period (configurable: 7 / 14 / 30 / 90 / 180 / 365 days):

| KPI | Description |
|-----|-------------|
| Total Submissions | Number of submission records in the period |
| Tasks Assigned | Number of resource tasks created |
| Overdue Tasks | Tasks past `date_due` and not complete |
| Points Earned | Sum of gamification points |
| Student Rank | Position in the progress leaderboard |

### Charts

| Chart | Component | Description |
|-------|-----------|-------------|
| Progress Line Chart | `progress_charts.js` | Time-series result_percent per subject |
| Progress Bar Chart | `progress_charts.js` | Current % + predicted remaining % stacked |
| Progress Leaderboard | `leaderboard.js` | Students ranked by average current progress |
| Completion Prediction Leaderboard | `leaderboard.js` | Students ranked by predicted % at deadline |
| Student Comparison | `progress_charts.js` | Current student vs. class percentiles |
| Time Tracking | `time_tracking_dashboard.js` | Cumulative study time per subject |

---

## Progress Prediction Algorithm

The prediction is calculated identically in two places — the frontend (for the progress **bar chart**) and the backend (for the **completion leaderboard**) — to keep both in sync.

### Goal

> "If this student continues working at their recent pace, what % of the course will they have completed by the deadline?"

### Step-by-step

#### Step 1 — Determine the deadline

The **latest `end_date`** across all Progress resources is used as the single course deadline.

```
deadline = max(resource.get_pace_dates()['end_date']
               for resource in progress_resources)
```

If no deadline exists, or it has already passed, **no prediction is shown**.

#### Step 2 — Days remaining

```
days_remaining = deadline − today   (in fractional days, JS; integer days, Python)
```

#### Step 3 — Calculate the daily rate (per subject)

For each subject, the historical submission data points are sorted ascending by date. Only data points from the **last 4 months (120 days)** are used to calculate the rate. This makes the prediction reflect recent pace rather than the student's pace at the very beginning of the course.

```
four_months_ago = today − 120 days

recent_points = [p for p in sorted_points if p.date >= four_months_ago]

# Fall back to all data if fewer than 2 recent points exist
first_point = recent_points[0]  if len(recent_points) >= 2
              else sorted_points[0]

last_point  = sorted_points[-1]   # Most recent submission

days_between = last_point.date − first_point.date

daily_rate = (last_point.progress − first_point.progress) / days_between
```

If `daily_rate ≤ 0` (no forward progress in the window), **no prediction is added** for that subject.

#### Step 4 — Project to deadline

```
predicted_total = min(current_progress + daily_rate × days_remaining, 100%)
```

The result is capped at 100% — a student cannot be predicted to exceed full completion.

#### Step 5 — Predicted segment (bar chart only)

The bar chart stacks two segments per subject:

```
bar_segment_1 = current_progress          (solid colour)
bar_segment_2 = predicted_total − current_progress  (light grey, dashed border)
```

`bar_segment_2` is what `_calculatePredictionData()` returns.

#### Step 6 — Average across subjects (completion leaderboard only)

```
avg_predicted = mean(predicted_total for each enrolled, non-excluded subject)
```

Students are then ranked by `avg_predicted` descending.

### Where it lives

| Location | File | Method |
|----------|------|--------|
| Frontend (bar chart) | `static/src/components/progress_charts.js` | `_calculatePredictionData()` |
| Backend (leaderboard) | `models/aps_resource_submission.py` | `get_completion_leaderboard_data()` |

### Edge cases

| Condition | Behaviour |
|-----------|-----------|
| Deadline has passed | No prediction shown anywhere |
| Subject already at 100% | Predicted segment = 0; counted as 100 in leaderboard avg |
| Fewer than 2 data points | No prediction for that subject |
| Negative daily rate | No prediction for that subject |
| Fewer than 2 points in 4-month window | Falls back to using the full history |

---

## Leaderboards

### Progress Leaderboard

**Source:** `get_progress_leaderboard_data()`  
**Metric:** Average **current** `result_percent` across enrolled, non-excluded subjects.  
**Track mode:** `'progress'` — 3-zone gradient:
- Red zone: below the pace redline
- Yellow zone: between redline and expected pace
- Light grey: at or ahead of pace

### Completion Prediction Leaderboard

**Source:** `get_completion_leaderboard_data()`  
**Metric:** Average **predicted** `result_percent` at the course deadline.  
**Track mode:** `'completion'` — full gradient from red → orange → yellow → green anchored to absolute progress % thresholds:

| Threshold | Colour |
|-----------|--------|
| 0–50% | Red |
| 70% | Orange |
| 90% | Yellow |
| 100% | Green |

The gradient is mapped relative to the visible range of students on the leaderboard so the colour signal is always meaningful regardless of the actual spread of values.

---

## Frontend Components

All components use **OWL 2** (Odoo Web Library) and ES modules. No legacy `odoo.define` or `require` patterns.

### Dashboard (`components/dashboard.js`)

Main entry point. Manages:
- Global period filter (7 / 14 / 30 / 90 / 180 / 270 / 365 days)
- Student selector (teacher mode: filter to one student)
- All async data fetches (ORM calls via `this.orm.call(...)`)
- Loading states for progressive rendering
- Local storage of user preferences (period, student)
- Confetti reward animation on high-score events

### Progress Charts (`components/progress_charts.js`)

Renders:
- **Progress line chart** — Chart.js time-series, one dataset per subject showing `result_percent` over time, with a separate "pace" dataset
- **Progress bar chart** — Horizontal Chart.js stacked bar; current progress (colour-coded by subject) + predicted segment (grey, dashed border via custom plugin)
- **Student comparison chart** — Line/bar comparing current student to class percentiles

Key method: `_calculatePredictionData()` (see [Progress Prediction Algorithm](#progress-prediction-algorithm)).

### Leaderboard (`components/leaderboard/leaderboard.js`)

Reusable ranked display. Props:

| Prop | Type | Description |
|------|------|-------------|
| `entries` | Array | Leaderboard rows |
| `displayLimit` | Number | Maximum entries shown (default 15) |
| `valueSuffix` | String | Unit appended to values (e.g. `'%'`) |
| `isFaculty` | Boolean | Switches image source (partner photo vs. avatar) |
| `currentUserPartnerId` | Number | Highlights the logged-in user's entry |
| `trackMode` | String | `'default'` / `'progress'` / `'completion'` |
| `redlinePercent` | Number | Redline threshold (progress mode only) |
| `pacePercent` | Number | Pace threshold (progress mode only) |

Entries are displayed **left (worst) → right (best)**. Spacers between entries have proportional `flex-grow` values based on the point gap between adjacent students, so the horizontal positions reflect relative rank distance.

### Other Widgets

| Widget | File | Description |
|--------|------|-------------|
| KPI Card | `components/kpi_card/` | Value + period-over-period % change |
| KPI Gauge | `components/kpi_gauge/` | Circular tier/rank indicator |
| Chart Renderer | `components/chart_renderer/` | Generic Chart.js wrapper |
| Past Paper Progress | `components/past_paper_progress/` | Student/teacher paper progress with per-question attempt heatmap |
| Timer Systray | `components/timer_systray/` | System tray time-entry start/stop |
| Time Tracking Dashboard | `components/time_tracking_dashboard/` | Study-time summary by subject |
| Percent Pie Ranged | `static/src/js/percentpie_ranged_widget.js` | Partial pie progress indicator |
| Math Formula Renderer | `static/src/js/math_formula_renderer.js` | LaTeX/MathML rendering |
| Share URL Widget | `static/src/js/share_url_widget.js` | Portal share-link generator |
| Avatar Selector | `aui_enhancements/static/src/js/avatar_selector.js` | Profile avatar selection from APS or purchased Class Economy avatars |
| Badge Decorator | `static/src/js/badge_decorator_widget.js` | Achievement badges on records |

---

## Controllers

### Portal Controller (`controllers/portal.py`)

Handles HTTP routes for public/portal resource sharing:

- **`_slugify_heading(text)`** — Converts heading text to URL-safe anchor IDs.
- **`_process_notes_html(notes_html)`** — Parses resource notes HTML and injects an auto-generated Table of Contents before the first heading.

Portal URLs use tokenized parameters to grant read-only access to specific resources without requiring an Odoo login.

---

## Gamification

| Feature | Model/File | Description |
|---------|-----------|-------------|
| Avatars | `aps.avatar`, `aps.avatar.category` | Custom images students can select as their leaderboard avatar |
| Points | `aps.resources.points_scale` field | Each resource awards a configurable number of points on completion |
| Confetti | `static/src/js/confetti.browser.min.js` | Animated celebration on dashboard KPI milestones |
| Leaderboard rings | `leaderboard.js → getRingColor()` | 🥇 Blue / 🥈 Red / 🥉 Gold for podium positions |

---

## Developer Notes

### SlickGrid Gradebook Grid

The **Gradebook Grid** (`aps_sis.GradebookGrid`) is an OWL 2 client action that renders a spreadsheet-like data-entry matrix using **[Slickgrid-Universal v10.7.1](https://github.com/ghiscoding/slickgrid-universal)** (`@slickgrid-universal/vanilla-bundle`).

**Library file** is a self-contained IIFE bundle at `static/src/lib/slickgrid/universal/slickgrid-universal-bundle.js`, built with esbuild and loaded via `__manifest__.py` assets.

#### Migration from 6pac/SlickGrid

This component was migrated from **6pac/SlickGrid v5.18.6** to **Slickgrid-Universal v10.7.1**. The key changes:

| Feature | Old (6pac) | New (Slickgrid-Universal) |
|---------|-----------|--------------------------|
| Global | `window.Slick` | `window.Slicker` |
| Grid creation | `new Slick.Grid(container, dataView, columns, options)` | `new Slicker.GridBundle(container, columns, options, data)` |
| DataView | `new Slick.Data.DataView()` (separate) | Managed internally by `GridBundle` |
| Filtering | Manual header row inputs + `dataView.setFilter()` | Built-in via `enableFiltering: true` |
| Sorting | Manual `dataView.sort()` + `grid.onSort` subscriber | Built-in via `sortable: true` on column defs |
| Cell selection | `new Slick.CellSelectionModel()` | Built-in via `enableCellNavigation: true` |
| Dependency loading | 9 separate JS files with strict load order | Single IIFE bundle with all deps inlined |
| Bundle size | ~440 KB (9 files) | ~1.6 MB (all deps inlined including Bootstrap theme) |
| Dispose | `grid.destroy()` + `dataView = null` | `gridBundle.dispose()` |

#### SlickGrid ↔ Odoo Integration Notes

- **IIFE Bundle**: The entire Slickgrid-Universal library is bundled as a single IIFE with `--global-name=Slicker`, exposing `window.Slicker`. This avoids Odoo's module-scoping problem — only one file needs to load.
- **No jQuery required** — Slickgrid-Universal is a pure JS library.
- **CSS Theme**: The Bootstrap theme (`slickgrid-theme-bootstrap.css`) uses a `.slickgrid-container` CSS class prefix on all rules. Custom overrides in `gradebook_grid.scss` cascade correctly through this wrapper.
- **Asset declaration**: Only 1 JS + 1 CSS file declared in `__manifest__.py`:
  ```python
  'aps_sis/static/src/lib/slickgrid/universal/slickgrid-universal-bundle.js',
  'aps_sis/static/src/lib/slickgrid/universal/slickgrid-theme-bootstrap.css',
  ```

#### SlickVanillaGridBundle API

The `Slicker.GridBundle` constructor accepts:

```js
const gridBundle = new Slicker.GridBundle(container, columns, options, data);
```

Key properties on the returned bundle:

| Property | Type | Description |
|----------|------|-------------|
| `slickGrid` | `Slick.Grid` | The underlying grid instance |
| `dataView` | `Slick.Data.DataView` | The underlying data view |
| `columnDefinitions` | `Column[]` | Array of column definitions |
| `dataset` | `any[]` | The row data array |
| `dispose()` | `void` | Cleanup method (called in `onWillUnmount`) |

#### Rebuilding the Bundle

If you need to rebuild or update the Slickgrid-Universal bundle:

```powershell
# In the temp build directory (C:\temp\slickgrid-build)
npm install @slickgrid-universal/vanilla-bundle@10.7.1
npx esbuild build.js --bundle --format=iife --global-name=Slicker --platform=browser --outfile=slickgrid-universal-bundle.js
```

Where `build.js` contains:
```js
import { SlickVanillaGridBundle } from '@slickgrid-universal/vanilla-bundle';
window.Slicker = { GridBundle: SlickVanillaGridBundle };
```

### Adding a new Progress resource

Any resource with **` Progress`** (a space followed by the word "Progress") in its `name` field is automatically treated as a progress tracker and included in all analytics calculations.

### Excluding subjects from leaderboards

Add a line in the resource's `notes` field:

```
exclude: Subject Name 1, Subject Name 2
```

These subjects are stripped from both leaderboard calculations. A second directive `exclude_from_avg:` removes subjects from the average without hiding them entirely.

### Upgrading the module

```powershell
python odoo-bin -c odoo.conf -d <database> -u aps_sis --stop-after-init
```

### Running with debug mode

Add `dev_mode = all` to `odoo.conf` to enable the developer menu, which is useful for inspecting computed fields and triggering manual recomputation.

### Asset changes

JavaScript and CSS changes to `static/src/` are picked up without a server restart in debug mode. Clear browser cache if changes are not reflected.
