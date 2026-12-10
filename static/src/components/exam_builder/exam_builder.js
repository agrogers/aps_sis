import { Component, onWillStart, onWillUnmount, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { Dialog } from "@web/core/dialog/dialog";
import { useService } from "@web/core/utils/hooks";
import { useSortable } from "@web/core/utils/sortable_owl";
import { FormViewDialog } from "@web/views/view_dialogs/form_view_dialog";
import { _t } from "@web/core/l10n/translation";
import { SearchableSelect } from "@aps_sis/components/searchable_select/searchable_select";

const FILTER_STORAGE_KEY = "aps_exam_builder_filter_state";
const CHILD_FILTER_OPTIONS = [
    { value: "all", label: _t("All resources") },
    { value: "has_children", label: _t("Has linked children") },
    { value: "without_children", label: _t("Has no linked children") },
];

export class ExamBuilderRemovalDialog extends Component {
    static template = "aps_sis.ExamBuilderRemovalDialog";
    static components = { Dialog };
    static props = {
        close: Function,
        node: Object,
        root: Object,
        remainsElsewhere: Boolean,
        onConfirm: Function,
    };

    setup() {
        this.state = useState({ busy: false });
        this.confirm = this.confirm.bind(this);
    }

    async confirm(mode) {
        if (this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            if (await this.props.onConfirm(mode)) {
                this.props.close();
            }
        } finally {
            this.state.busy = false;
        }
    }
}

export class ExamBuilder extends Component {
    static template = "aps_sis.ExamBuilder";
    static components = { SearchableSelect };
    static props = {
        action: { type: Object, optional: true },
        actionId: { type: Number, optional: true },
        updateActionState: { type: Function, optional: true },
        className: { type: String, optional: true },
        globalState: { type: Object, optional: true },
    };

    setup() {
        this.orm = useService("orm");
        this.actionService = useService("action");
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        this.leftRef = useRef("leftRoots");
        this.requestId = 0;
        this.state = useState({
            options: { exams: [], tags: [], types: [], subjects: [] },
            examId: false,
            tagIds: [],
            typeIds: [],
            subjectIds: [],
            childFilter: "all",
            selectedIds: [],
            offset: 0,
            data: null,
            loading: false,
            busy: false,
            error: false,
        });
        for (const method of [
            "onExamChange", "onTagsChange", "onTypesChange", "onSubjectsChange",
            "onChildFilterChange", "refresh",
            "toggleCandidate", "addSelected", "removeNode", "onDrop",
            "openResource", "printExam", "previousPage", "nextPage",
        ]) {
            this[method] = this[method].bind(this);
        }
        useSortable({
            ref: this.leftRef,
            elements: ".o_exam_builder_root",
            handle: ".o_exam_builder_drag_handle",
            enable: () => !this.disabled && !this.state.error,
            onDrop: this.onDrop,
        });
        onWillUnmount(() => this.requestId++);
        onWillStart(async () => {
            this.state.options = await this.orm.call("aps.resources", "get_exam_builder_options", []);
            this._restoreFilterState();
            await this.load();
        });
    }

    get disabled() {
        return this.state.busy || this.state.loading;
    }

    get canMutate() {
        return Boolean(this.state.data && !this.disabled && !this.state.error);
    }

    get selectedTags() {
        return this.state.options.tags.filter((tag) => this.state.tagIds.includes(tag.value));
    }

    get childFilterOptions() {
        return CHILD_FILTER_OPTIONS;
    }

    _readFilterState() {
        try {
            return JSON.parse(localStorage.getItem(FILTER_STORAGE_KEY) || "{}");
        } catch (error) {
            console.warn("Exam Builder: failed to restore filter selections", error);
            return {};
        }
    }

    _restoreIds(savedIds, options) {
        const availableIds = new Set(options.map((option) => option.value));
        return Array.isArray(savedIds)
            ? [...new Set(savedIds.filter((id) => Number.isInteger(id) && availableIds.has(id)))]
            : [];
    }

    _restoreFilterState() {
        const savedState = this._readFilterState();
        const saved = savedState && typeof savedState === "object" ? savedState : {};
        const contextExamId = this.props.action?.context?.exam_resource_id;
        const examIds = new Set(this.state.options.exams.map((exam) => exam.value));
        this.state.examId = examIds.has(contextExamId)
            ? contextExamId
            : examIds.has(saved.examId) ? saved.examId : false;
        this.state.tagIds = this._restoreIds(saved.tagIds, this.state.options.tags);
        this.state.typeIds = this._restoreIds(saved.typeIds, this.state.options.types);
        this.state.subjectIds = this._restoreIds(saved.subjectIds, this.state.options.subjects);
        this.state.childFilter = CHILD_FILTER_OPTIONS.some((option) => option.value === saved.childFilter)
            ? saved.childFilter
            : "all";
        this._saveFilterState();
    }

    _saveFilterState() {
        try {
            localStorage.setItem(FILTER_STORAGE_KEY, JSON.stringify({
                examId: this.state.examId || false,
                tagIds: this.state.tagIds,
                typeIds: this.state.typeIds,
                subjectIds: this.state.subjectIds,
                childFilter: this.state.childFilter,
            }));
        } catch (error) {
            console.warn("Exam Builder: failed to save filter selections", error);
        }
    }

    get roots() {
        return (this.state.data?.tree || []).map((root) => {
            const rows = [];
            const visit = (node, depth) => {
                rows.push({ ...node, depth, duplicate: this.state.data.occurrences[node.id] > 1 });
                node.children.forEach((child) => visit(child, depth + 1));
            };
            visit(root, 0);
            return { ...root, rows };
        });
    }

    get totalOutOf() {
        const sumLeafMarks = (node) => node.children.length
            ? node.children.reduce((total, child) => total + sumLeafMarks(child), 0)
            : Number(node.marks) || 0;
        return (this.state.data?.tree || []).reduce(
            (total, root) => total + sumLeafMarks(root),
            0,
        );
    }

    reportError(error) {
        console.error("Exam Builder request failed", error);
        this.notification.add(
            error.data?.message || error.message || _t("The Exam Builder request failed."),
            { type: "danger", sticky: true },
        );
    }

    async load() {
        const requestId = ++this.requestId;
        if (!this.state.examId) {
            this.state.data = null;
            this.state.error = false;
            this.state.loading = false;
            return true;
        }
        this.state.loading = true;
        try {
            const data = await this.orm.call("aps.resources", "get_exam_builder_data", [
                [this.state.examId], this.state.tagIds, this.state.typeIds,
                this.state.offset, this.state.subjectIds, this.state.childFilter,
            ]);
            if (requestId !== this.requestId) {
                return false;
            }
            this.state.data = data;
            this.state.error = false;
            return true;
        } catch (error) {
            if (requestId === this.requestId) {
                this.state.error = true;
                this.reportError(error);
            }
            return false;
        } finally {
            if (requestId === this.requestId) {
                this.state.loading = false;
            }
        }
    }

    async onExamChange(examId) {
        this.state.examId = examId;
        this._saveFilterState();
        this.state.data = null;
        this.state.selectedIds = [];
        this.state.offset = 0;
        await this.load();
    }

    async onTagsChange(tagIds) {
        this.state.tagIds = tagIds;
        this._saveFilterState();
        await this.resetCandidates();
    }

    async onTypesChange(typeIds) {
        this.state.typeIds = typeIds;
        this._saveFilterState();
        await this.resetCandidates();
    }

    async onSubjectsChange(subjectIds) {
        this.state.subjectIds = subjectIds;
        this._saveFilterState();
        await this.resetCandidates();
    }

    async onChildFilterChange(childFilter) {
        this.state.childFilter = childFilter;
        this._saveFilterState();
        await this.resetCandidates();
    }

    async resetCandidates() {
        this.state.selectedIds = [];
        this.state.offset = 0;
        await this.load();
    }

    async refresh() {
        this.state.selectedIds = [];
        await this.load();
    }

    toggleCandidate(resourceId) {
        if (!this.canMutate) {
            return;
        }
        this.state.selectedIds = this.state.selectedIds.includes(resourceId)
            ? this.state.selectedIds.filter((id) => id !== resourceId)
            : [...this.state.selectedIds, resourceId];
    }

    async mutate(method, args) {
        if (!this.canMutate) {
            return false;
        }
        this.state.busy = true;
        try {
            await this.orm.call("aps.resources", method, [
                [this.state.examId], ...args, this.state.data.root_ids,
            ]);
            this.state.selectedIds = [];
            this.state.offset = 0;
            return await this.load();
        } catch (error) {
            this.state.error = true;
            this.reportError(error);
            return false;
        } finally {
            this.state.busy = false;
        }
    }

    async addSelected() {
        if (this.state.selectedIds.length) {
            await this.mutate("exam_builder_add", [this.state.selectedIds]);
        }
    }

    async removeNode(node, root) {
        if (!this.canMutate) {
            return;
        }
        if (node.depth === 0) {
            await this.mutate("exam_builder_remove", [node.path, "tree"]);
            return;
        }
        const remainsElsewhere = this.roots.some(
            (other) => other.id !== root.id && other.rows.some((row) => row.id === node.id),
        );
        this.dialog.add(ExamBuilderRemovalDialog, {
            node,
            root,
            remainsElsewhere,
            onConfirm: (mode) => this.mutate("exam_builder_remove", [node.path, mode]),
        });
    }

    async onDrop({ element, previous }) {
        const resourceId = Number(element.dataset.rootId);
        const orderedIds = this.state.data.root_ids.filter((id) => id !== resourceId);
        const index = previous ? orderedIds.indexOf(Number(previous.dataset.rootId)) + 1 : 0;
        orderedIds.splice(index, 0, resourceId);
        await this.mutate("exam_builder_reorder", [orderedIds]);
    }

    resourceUrl(resourceId) {
        return `/odoo/action-aps_sis.action_aps_resources/${resourceId}`;
    }

    openResource(resource, event) {
        if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button !== 0) {
            return;
        }
        event.preventDefault();
        this.dialog.add(FormViewDialog, {
            resModel: "aps.resources",
            resId: resource.id,
            viewId: this.state.options.form_view_id,
            title: resource.display_name,
            mode: "edit",
            preventCreate: true,
            onRecordSaved: async () => {
                this.state.selectedIds = [];
                this.state.options = await this.orm.call("aps.resources", "get_exam_builder_options", []);
                if (!this.state.options.exams.some((exam) => exam.value === this.state.examId)) {
                    this.state.examId = false;
                }
                this._saveFilterState();
                await this.load();
            },
        });
    }

    async printExam() {
        if (!this.canMutate) {
            return;
        }
        await this.actionService.doActionButton({
            type: "object",
            resModel: "aps.resources",
            resId: this.state.examId,
            name: "action_print_resource_question_tree",
        });
    }

    async previousPage() {
        this.state.offset = Math.max(0, this.state.offset - 50);
        this.state.selectedIds = [];
        await this.load();
    }

    async nextPage() {
        this.state.offset += 50;
        this.state.selectedIds = [];
        await this.load();
    }
}

registry.category("actions").add("aps_sis.exam_builder", ExamBuilder);
