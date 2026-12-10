import { beforeEach, expect, test } from "@odoo/hoot";
import { advanceTime, animationFrame } from "@odoo/hoot-mock";
import { queryFirst } from "@odoo/hoot-dom";
import { Component, useState, xml } from "@odoo/owl";
import {
    contains, defineModels, makeDialogMockEnv, mockService, models, mountWithCleanup, onRpc,
} from "@web/../tests/web_test_helpers";
import { defineMailModels } from "@mail/../tests/mail_test_helpers";
import {
    ExamBuilder, ExamBuilderRemovalDialog,
} from "@aps_sis/components/exam_builder/exam_builder";
import { SearchableSelect } from "@aps_sis/components/searchable_select/searchable_select";

class Resources extends models.Model {
    _name = "aps.resources";
}
defineModels([Resources]);
defineMailModels();

beforeEach(() => {
    localStorage.removeItem("aps_exam_builder_filter_state");
    for (const service of [
        "aui_media_wallpaper", "aps_media_wallpaper", "aui_screensaver",
        "aui_stickers", "aps_math_renderer_loader",
    ]) {
        mockService(service, () => ({}));
    }
});

test("subject filter is restored, saved, and included in resource searches", async () => {
    const previousValue = localStorage.getItem("aps_exam_builder_filter_state");
    const component = builder();
    component.props = { action: { context: { exam_resource_id: 100 } } };
    component.state.options = {
        exams: [{ value: 100, label: "Exam" }, { value: 101, label: "Other Exam" }],
        tags: [{ value: 10, label: "Algebra" }],
        types: [{ value: 20, label: "Question" }],
        subjects: [{ value: 30, label: "Math" }, { value: 31, label: "Science" }],
    };
    try {
        localStorage.setItem("aps_exam_builder_filter_state", JSON.stringify({
            examId: 101, tagIds: [10, 999], typeIds: [20], subjectIds: [30, 30, 999],
        }));
        component._restoreFilterState();
        expect(component.state.examId).toBe(100);
        expect(component.state.tagIds).toEqual([10]);
        expect(component.state.typeIds).toEqual([20]);
        expect(component.state.subjectIds).toEqual([30]);
        expect(JSON.parse(localStorage.getItem("aps_exam_builder_filter_state"))).toEqual({
            examId: 100, tagIds: [10], typeIds: [20], subjectIds: [30], childFilter: "all",
        });
        component.state.data = data();
        const calls = [];
        component.orm = {
            call: async (...args) => {
                calls.push(args);
                return data();
            },
        };
        await component.load();
        expect(calls[0]).toEqual([
            "aps.resources", "get_exam_builder_data", [[100], [10], [20], 0, [30], "all"],
        ]);
        await component.onSubjectsChange([30, 31]);
        expect(JSON.parse(localStorage.getItem("aps_exam_builder_filter_state")).subjectIds)
            .toEqual([30, 31]);
    } finally {
        if (previousValue === null) {
            localStorage.removeItem("aps_exam_builder_filter_state");
        } else {
            localStorage.setItem("aps_exam_builder_filter_state", previousValue);
        }
    }
});

test("linked-resources filter is persisted and passed to candidate searches", async () => {
    const component = builder();
    component.state.childFilter = "has_children";
    const calls = [];
    component.orm = {
        call: async (...args) => {
            calls.push(args);
            return data();
        },
    };
    await component.load();
    expect(calls[0][2]).toEqual([[100], [], [], 0, [], "has_children"]);
    await component.onChildFilterChange("without_children");
    expect(calls[1][2]).toEqual([[100], [], [], 0, [], "without_children"]);
    expect(JSON.parse(localStorage.getItem("aps_exam_builder_filter_state")).childFilter)
        .toBe("without_children");
});

class SearchableSelectHarness extends Component {
    static props = { showSelectedFirst: { type: Boolean, optional: true } };
    static components = { SearchableSelect };
    static template = xml`
        <SearchableSelect options="options"
                          value="state.selectedIds"
                          multiple="true"
                          ariaLabel="'Test resource filter'"
                          showSelectedFirst="props.showSelectedFirst"
                          onSelectionChange.bind="onSelectionChange"/>
    `;

    setup() {
        this.options = [
            { value: 3, label: "Three" },
            { value: 2, label: "Two" },
            { value: 1, label: "One" },
        ];
        this.state = useState({ selectedIds: [] });
    }

    onSelectionChange(selectedIds) {
        this.state.selectedIds = selectedIds;
    }
}

function optionOrder() {
    return [...document.querySelectorAll(
        '.aps-searchable-select__menu button[role="option"]'
    )].map((option) => option.textContent.trim());
}

test("selected options move to the top two seconds after the most recent click", async () => {
    const component = await mountWithCleanup(SearchableSelectHarness, {
        props: { showSelectedFirst: true },
    });
    await contains('[aria-label="Test resource filter"]').click();
    const clickIcon = (label) => {
        const option = [...document.querySelectorAll(
            '.aps-searchable-select__menu button[role="option"]'
        )].find((item) => item.textContent.trim() === label);
        option.querySelector("i").click();
    };
    clickIcon("One");
    await advanceTime(1500);
    clickIcon("Two");
    await advanceTime(1999);
    expect(optionOrder()).toEqual(["Three", "Two", "One"]);
    await advanceTime(1);
    expect(optionOrder()).toEqual(["Two", "One", "Three"]);
    expect(component.state.selectedIds).toEqual([1, 2]);
});

test("selected-first can be disabled while selected values remain visible", async () => {
    await mountWithCleanup(SearchableSelectHarness, {
        props: { showSelectedFirst: false },
    });
    await contains('[aria-label="Test resource filter"]').click();
    const option = [...document.querySelectorAll(
        '.aps-searchable-select__menu button[role="option"]'
    )].find((item) => item.textContent.trim() === "One");
    option.querySelector("i").click();
    await advanceTime(2000);
    expect(optionOrder()).toEqual(["Three", "Two", "One"]);
    expect(document.querySelector(
        '.aps-searchable-select__menu button[role="option"] i.fa-check-square-o'
    ) !== null).toBe(true);
});

function node(id, children = [], path = [id]) {
    return {
        id, children, path, key: path.join("-"), display_name: `Resource ${id}`,
        marks: 5, tags: [{ id: 10, name: "Algebra" }], description: "Brief description",
    };
}

function data() {
    return {
        exam: node(100),
        tree: [node(1, [node(2, [], [1, 2])]), node(3, [node(2, [], [3, 2])])],
        occurrences: { 1: 1, 2: 2, 3: 1 },
        root_ids: [1, 3],
        candidates: [node(4)],
        candidate_count: 1,
    };
}

function builder() {
    const component = Object.create(ExamBuilder.prototype);
    component.requestId = 0;
    component.state = {
        examId: 100, tagIds: [], typeIds: [], subjectIds: [], childFilter: "all", selectedIds: [],
        offset: 0, loading: false, busy: false, error: false,
        data: data(), options: { exams: [], tags: [], types: [], subjects: [] },
    };
    return component;
}

test("left roots retain shared occurrences with distinct paths and duplicate badges", () => {
    const component = builder();
    const roots = component.roots;
    expect(roots.map((root) => root.rows.map((row) => [row.key, row.depth, row.duplicate]))).toEqual([
        [["1", 0, false], ["1-2", 1, true]],
        [["3", 0, false], ["3-2", 1, true]],
    ]);
});

test("total Out Of sums leaf marks without double-counting parents", () => {
    const component = builder();
    component.state.data.tree = [
        node(1, [
            node(2, [
                { ...node(4, [], [1, 2, 4]), marks: 6 },
                { ...node(5, [], [1, 2, 5]), marks: 7 },
            ], [1, 2]),
        ]),
        { ...node(3, []), marks: 5 },
    ];
    component.state.data.tree[0].marks = 100;
    component.state.data.tree[0].children[0].marks = 40;
    expect(component.totalOutOf).toBe(18);
});

test("builder renders drag handles only on left first-level resources and highlights filter tags", async () => {
    onRpc("get_exam_builder_options", () => ({
        exams: [{ value: 100, label: "Exam" }],
        tags: [{ value: 10, label: "Algebra" }],
        types: [],
        subjects: [],
        form_view_id: 1,
    }));
    onRpc("get_exam_builder_data", () => data());
    const component = await mountWithCleanup(ExamBuilder, {
        props: { action: { context: { exam_resource_id: 100 } } },
    });
    expect(".o_exam_builder_filter").toHaveCount(5);
    expect('[aria-label="Linked resources filter"]').toHaveCount(1);
    expect(".o_exam_builder_root").toHaveCount(2);
    expect(".o_exam_builder_root .o_exam_builder_drag_handle").toHaveCount(2);
    expect(".o_exam_builder_pane_header [aria-label='Total Out Of']")
        .toHaveText("Total Out Of: 10 marks");
    expect(".o_exam_builder_candidate .o_exam_builder_drag_handle").toHaveCount(0);
    expect(".o_exam_builder_tree_row .bg-warning").toHaveCount(2);
    expect(".o_exam_builder_candidate a").toHaveText("Resource 4");
    expect(".o_exam_builder_candidate .o_exam_builder_tag").toHaveText("Algebra");
    expect(".o_exam_builder_candidate .o_exam_builder_description").toHaveText("Brief description");
    expect(".o_exam_builder_candidate .o_exam_builder_marks").toHaveText("5 marks");
    component.state.tagIds = [10];
    await animationFrame();
    expect(".o_exam_builder_tag_match").toHaveCount(6);
});

test("dragging a left first-level handle persists the complete root order", async () => {
    const current = data();
    onRpc("get_exam_builder_options", () => ({
        exams: [{ value: 100, label: "Exam" }], tags: [], types: [], subjects: [], form_view_id: 1,
    }));
    onRpc("get_exam_builder_data", () => structuredClone(current));
    onRpc("exam_builder_reorder", ({ args }) => {
        expect(args).toEqual([[100], [3, 1], [1, 3]]);
        current.tree.reverse();
        current.root_ids.reverse();
        expect.step("reordered");
        return true;
    });
    await mountWithCleanup(ExamBuilder, {
        props: { action: { context: { exam_resource_id: 100 } } },
    });
    await contains(".o_exam_builder_root:first-child .o_exam_builder_drag_handle")
        .dragAndDrop(".o_exam_builder_root:last-child");
    await animationFrame();
    expect.verifySteps(["reordered"]);
    expect(".o_exam_builder_root:first-child").toHaveAttribute("data-root-id", "3");
    expect(".o_exam_builder_root:first-child .o_exam_builder_tree_row").toHaveCount(2);
});

test("selecting a right resource adds it to the left and removes it from available resources", async () => {
    const current = data();
    onRpc("get_exam_builder_options", () => ({
        exams: [{ value: 100, label: "Exam" }], tags: [], types: [], subjects: [], form_view_id: 1,
    }));
    onRpc("get_exam_builder_data", () => structuredClone(current));
    onRpc("exam_builder_add", ({ args }) => {
        expect(args).toEqual([[100], [4], [1, 3]]);
        current.tree.push(node(4));
        current.root_ids.push(4);
        current.occurrences[4] = 1;
        current.candidates = [];
        current.candidate_count = 0;
        return true;
    });
    await mountWithCleanup(ExamBuilder, {
        props: { action: { context: { exam_resource_id: 100 } } },
    });
    await contains(".o_exam_builder_candidate input").click();
    await contains(".o_exam_builder_pane_header button").click();
    expect(".o_exam_builder_root").toHaveCount(3);
    expect(".o_exam_builder_candidate").toHaveCount(0);
});

test("child removal dialog renders all choices and Cancel leaves the exam untouched", async () => {
    let closed = false;
    const confirmations = [];
    await makeDialogMockEnv();
    await mountWithCleanup(ExamBuilderRemovalDialog, {
        props: {
            node: node(2), root: node(1), remainsElsewhere: true,
            close: () => { closed = true; },
            onConfirm: async (mode) => confirmations.push(mode),
        },
    });
    expect(".modal-footer button").toHaveCount(3);
    expect(queryFirst(".modal-body .alert-warning").textContent.replace(/\s+/g, " ").trim()).toBe(
        "This resource also appears in another first-level tree. These options affect only this tree; the resource will remain included through the other tree.",
    );
    await contains(".modal-footer .btn-secondary").click();
    expect(closed).toBe(true);
    expect(confirmations).toEqual([]);
});

test("long resource lists scroll to their final rows without escaping the action height", async () => {
    const current = data();
    current.tree = Array.from({ length: 40 }, (_, index) => node(index + 1));
    current.root_ids = current.tree.map((resource) => resource.id);
    current.candidates = Array.from({ length: 40 }, (_, index) => node(index + 50));
    current.candidate_count = 40;
    onRpc("get_exam_builder_options", () => ({
        exams: [{ value: 100, label: "Exam" }], tags: [], types: [], subjects: [], form_view_id: 1,
    }));
    onRpc("get_exam_builder_data", () => current);
    await mountWithCleanup(ExamBuilder, {
        props: { action: { context: { exam_resource_id: 100 } } },
    });
    const root = queryFirst(".o_exam_builder");
    root.style.height = "600px";
    root.style.width = "1000px";
    await animationFrame();
    for (const scroll of root.querySelectorAll(".o_exam_builder_scroll")) {
        expect(scroll.clientHeight).toBeGreaterThan(0);
        expect(scroll.scrollHeight).toBeGreaterThan(scroll.clientHeight);
        scroll.scrollTop = scroll.scrollHeight;
        expect(scroll.scrollTop + scroll.clientHeight).toBe(scroll.scrollHeight);
        expect(scroll.lastElementChild.getBoundingClientRect().bottom
            <= scroll.getBoundingClientRect().bottom + 1).toBe(true);
    }
    expect(root.getBoundingClientRect().height).toBe(600);
});

test("adding selected resources sends current root snapshot and refreshes confirmed data", async () => {
    const component = builder();
    component.state.selectedIds = [4];
    const calls = [];
    component.orm = {
        async call(model, method, args) {
            calls.push([model, method, args]);
            return method === "get_exam_builder_data" ? data() : true;
        },
    };
    await component.addSelected();
    expect(calls[0]).toEqual(["aps.resources", "exam_builder_add", [[100], [4], [1, 3]]]);
    expect(calls[1][1]).toBe("get_exam_builder_data");
    expect(component.state.selectedIds).toEqual([]);
    expect(component.state.busy).toBe(false);
});

test("left-only drop reorders roots rather than nested children", async () => {
    const component = builder();
    const calls = [];
    component.mutate = async (method, args) => calls.push([method, args]);
    await component.onDrop({ element: { dataset: { rootId: "3" } }, previous: null });
    expect(calls).toEqual([["exam_builder_reorder", [[3, 1]]]]);
});

test("child removal opens three-choice dialog and warns when another tree includes the child", async () => {
    const component = builder();
    const dialogs = [];
    const mutations = [];
    component.dialog = { add: (dialog, props) => dialogs.push([dialog, props]) };
    component.mutate = async (method, args) => mutations.push([method, args]);
    const root = component.roots[0];
    await component.removeNode(root.rows[1], root);
    expect(mutations).toEqual([]);
    expect(dialogs[0][0]).toBe(ExamBuilderRemovalDialog);
    expect(dialogs[0][1].remainsElsewhere).toBe(true);
    await dialogs[0][1].onConfirm("child");
    expect(mutations).toEqual([["exam_builder_remove", [[1, 2], "child"]]]);
});

test("failed child removal leaves dialog open and resets its pending state", async () => {
    const dialog = Object.create(ExamBuilderRemovalDialog.prototype);
    dialog.state = { busy: false };
    let closed = false;
    dialog.props = { onConfirm: async () => false, close: () => { closed = true; } };
    await dialog.confirm("child");
    expect(closed).toBe(false);
    expect(dialog.state.busy).toBe(false);
});

test("failed mutation does not change confirmed tree and blocks further mutations until refresh", async () => {
    const component = builder();
    const original = component.state.data;
    const errors = [];
    component.reportError = (error) => errors.push(error.message);
    component.orm = { call: async () => { throw new Error("Access denied"); } };
    expect(await component.mutate("exam_builder_add", [[4]])).toBe(false);
    expect(component.state.data).toBe(original);
    expect(component.state.error).toBe(true);
    expect(component.canMutate).toBe(false);
    expect(component.state.busy).toBe(false);
    expect(errors).toEqual(["Access denied"]);
    component.orm.call = async () => data();
    await component.refresh();
    expect(component.canMutate).toBe(true);
});

test("late filter responses cannot overwrite a newer result", async () => {
    const component = builder();
    const pending = [];
    component.orm = { call: () => new Promise((resolve) => pending.push(resolve)) };
    const first = component.load();
    const second = component.load();
    const latest = { ...data(), candidate_count: 9 };
    pending[1](latest);
    await second;
    pending[0]({ ...data(), candidate_count: 1 });
    await first;
    expect(component.state.data).toBe(latest);
    expect(component.state.loading).toBe(false);
});

test("normal resource clicks open full form dialogs and modified clicks keep real navigation", () => {
    const component = builder();
    const dialogs = [];
    component.state.options.form_view_id = 42;
    component.dialog = { add: (dialog, props) => dialogs.push(props) };
    let prevented = false;
    component.openResource(node(4), { button: 0, preventDefault: () => { prevented = true; } });
    expect(prevented).toBe(true);
    expect(dialogs[0].resId).toBe(4);
    expect(dialogs[0].viewId).toBe(42);
    prevented = false;
    component.openResource(node(4), {
        button: 0, ctrlKey: true, preventDefault: () => { prevented = true; },
    });
    expect(prevented).toBe(false);
    expect(dialogs).toHaveLength(1);
    expect(component.resourceUrl(4)).toBe("/odoo/action-aps_sis.action_aps_resources/4");
});

test("Print Exam delegates to the existing print wizard", async () => {
    const component = builder();
    const calls = [];
    component.actionService = { doActionButton: async (value) => calls.push(value) };
    await component.printExam();
    expect(calls).toEqual([{
        type: "object", resModel: "aps.resources", resId: 100,
        name: "action_print_resource_question_tree",
    }]);
});
