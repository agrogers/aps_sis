import { expect, test } from "@odoo/hoot";
import {
    CourseExplorer,
    CourseExplorerAssessmentPreviewDialog,
} from "@aps_sis/components/course_explorer/course_explorer";

const ALL_TERMS = ["1", "2", "3", "4", "5", "6", "7", "8"];

function makeExplorer(tree) {
    const explorer = Object.create(CourseExplorer.prototype);
    explorer.state = {
        tree,
        selectedTermNumbers: [...ALL_TERMS],
    };
    return explorer;
}

test("term filtering keeps matching entries and their ancestors only", () => {
    const tree = [{
        id: 1,
        termBadges: [],
        has_children: true,
        children: [
            { id: 2, termBadges: [{ number: "1" }], has_children: false, children: [] },
            { id: 3, termBadges: [{ number: "2" }], has_children: false, children: [] },
        ],
    }];
    const explorer = makeExplorer(tree);
    explorer.state.selectedTermNumbers = ["2"];

    const visible = explorer.visibleTree;

    expect(visible.map((node) => [node.id, node.children.map((child) => child.id)])).toEqual([
        [1, [3]],
    ]);
    expect(visible[0].has_children).toBe(true);
    expect(tree[0].children).toHaveLength(2);
});

test("all Terms start selected and deselecting one activates the filter", () => {
    const explorer = makeExplorer([]);

    expect(explorer.hasActiveTermFilters).toBe(false);
    explorer.toggleTermFilter("1");
    expect(explorer.hasActiveTermFilters).toBe(true);
    expect(explorer.state.selectedTermNumbers).toEqual(ALL_TERMS.slice(1));
    explorer.toggleTermFilter("1");
    expect(explorer.hasActiveTermFilters).toBe(false);
});

test("saved Term selections are restored and invalid values are ignored", () => {
    const explorer = Object.create(CourseExplorer.prototype);

    expect(explorer._restoreSelectedTermNumbers(["2", "4", "4", "9"])).toEqual([
        "2",
        "4",
    ]);
    expect(explorer._restoreSelectedTermNumbers([])).toEqual([]);
    expect(explorer._restoreSelectedTermNumbers(undefined)).toEqual(ALL_TERMS);
});

test("changing Term filters saves the selected buttons", () => {
    const storageKey = "aps_course_explorer";
    const previousValue = localStorage.getItem(storageKey);
    const explorer = Object.create(CourseExplorer.prototype);
    explorer.state = {
        selectedTermNumbers: [...ALL_TERMS],
        selectedSubjectId: false,
        activeSectionId: 0,
        sidebarCollapsed: false,
        resourceTocCollapsed: false,
        showTerms: true,
    };
    explorer._expandedIds = new Set();
    explorer._expandedBySubject = {};
    explorer.contentRef = { el: null };

    try {
        explorer.toggleTermFilter("1");

        expect(JSON.parse(localStorage.getItem(storageKey)).selectedTermNumbers).toEqual(
            ALL_TERMS.slice(1),
        );
    } finally {
        if (previousValue === null) {
            localStorage.removeItem(storageKey);
        } else {
            localStorage.setItem(storageKey, previousValue);
        }
    }
});

test("cohort choices use the shared method for the selected subject", async () => {
    const calls = [];
    const explorer = Object.create(CourseExplorer.prototype);
    explorer.state = {
        selectedSubjectId: 42,
        selectedCohortId: "10:20",
        cohorts: [],
    };
    explorer._loadCohortsRequestId = 0;
    explorer.orm = {
        async call(model, method, args) {
            calls.push([model, method, args]);
            return [{
                id: "10:20",
                level_id: 10,
                academic_year_id: 20,
                name: "Y10 - 26/27",
            }];
        },
    };

    await explorer._loadCohorts();

    expect(calls).toEqual([["aps.resources", "get_hierarchy_cohorts", [42]]]);
    expect(explorer.state.cohorts).toHaveLength(1);
    expect(explorer.state.selectedCohortId).toBe("10:20");
});

test("changing Show Terms saves the visibility preference", () => {
    const explorer = makeExplorer([]);
    explorer.state.showTerms = true;
    let saveCount = 0;
    explorer._saveStorage = () => {
        saveCount++;
    };

    explorer.onShowTermsChange({ target: { checked: false } });

    expect(explorer.state.showTerms).toBe(false);
    expect(saveCount).toBe(1);
});

function makePreviewDialogProps() {
    const calls = [];
    const actions = [];
    let dialogProps;
    const explorer = Object.create(CourseExplorer.prototype);
    explorer._saveStorage = () => {};
    explorer.dialog = {
        add(component, props) {
            expect(component).toBe(CourseExplorerAssessmentPreviewDialog);
            dialogProps = props;
        },
    };
    explorer.orm = {
        async call(_model, method, args) {
            calls.push([method, args]);
            if (method === "action_get_or_create_submission") {
                return { type: "ir.actions.act_window", res_id: args[0] };
            }
            throw new Error(`Unexpected RPC: ${method}`);
        },
    };
    explorer.action = {
        doAction(action) {
            actions.push(action);
        },
    };
    explorer.openAssessmentPreview(
        { preventDefault() {}, stopPropagation() {} },
        { id: 17, name: "Assessment", displayName: "Assessment 1" },
    );
    return { actions, calls, dialogProps };
}

function makePreviewDialog(props) {
    const dialog = Object.create(CourseExplorerAssessmentPreviewDialog.prototype);
    dialog.props = {
        resourceId: 17,
        close() {},
        onContinue: async () => {},
        ...props,
    };
    dialog.state = {
        loading: true,
        question: "",
        error: "",
        continuing: false,
    };
    return dialog;
}

test("canceling an assessment preview does not open or create a submission", async () => {
    const { actions, calls, dialogProps } = makePreviewDialogProps();
    let closeCount = 0;
    const dialog = makePreviewDialog({
        ...dialogProps,
        close: () => closeCount++,
    });
    dialog.orm = {
        async call(_model, method, args) {
            calls.push([method, args]);
            if (method === "get_course_explorer_assessment_preview") {
                return { question: "<p>Preview question</p>" };
            }
            throw new Error(`Unexpected RPC: ${method}`);
        },
    };
    await dialog.loadQuestionPreview();

    expect(dialog.state.question).toBe("<p>Preview question</p>");
    expect(calls).toEqual([["get_course_explorer_assessment_preview", [17]]]);

    dialog.onCancel();
    expect(closeCount).toBe(1);
    expect(actions).toEqual([]);
    expect(calls).toEqual([["get_course_explorer_assessment_preview", [17]]]);
});

test("continuing from an assessment preview opens the existing submission flow", async () => {
    const { actions, calls, dialogProps } = makePreviewDialogProps();
    const dialog = makePreviewDialog({ ...dialogProps, close() {} });
    dialog.orm = {
        async call(_model, method, args) {
            calls.push([method, args]);
            if (method === "get_course_explorer_assessment_preview") {
                return { question: "<p>Preview question</p>" };
            }
            throw new Error(`Unexpected RPC: ${method}`);
        },
    };
    await dialog.loadQuestionPreview();

    expect(calls).toEqual([["get_course_explorer_assessment_preview", [17]]]);
    await dialog.onContinue();

    expect(calls).toEqual([
        ["get_course_explorer_assessment_preview", [17]],
        ["action_get_or_create_submission", [17]],
    ]);
    expect(actions).toEqual([{ type: "ir.actions.act_window", res_id: 17 }]);
});

test("available assessments open directly without showing a question", async () => {
    const { actions, calls, dialogProps } = makePreviewDialogProps();
    const action = { type: "ir.actions.act_window", res_id: 17 };
    let closeCount = 0;
    const orm = {
        async call(_model, method, args) {
            calls.push([method, args]);
            expect(method).toBe("get_course_explorer_assessment_preview");
            return { action };
        },
    };
    await mountWithCleanup(CourseExplorerAssessmentPreviewDialog, {
        props: {
            ...dialogProps,
            close: () => closeCount++,
        },
        env: { services: { orm } },
        noMainContainer: true,
        translateFn: (text) => text,
    });
    await animationFrame();

    expect(closeCount).toBe(1);
    expect(calls).toEqual([["get_course_explorer_assessment_preview", [17]]]);
    expect(actions).toEqual([action]);
});

test("an empty question preview still allows continuing", async () => {
    let continueCount = 0;
    const dialog = makePreviewDialog({
        onContinue: async () => {
            continueCount++;
        },
    });
    dialog.orm = {
        async call() {
            return { question: false };
        },
    };

    await dialog.loadQuestionPreview();

    expect(dialog.questionMarkup).toBe("");
    expect(dialog.state.loading).toBe(false);
    await dialog.onContinue();
    expect(continueCount).toBe(1);
});

test("assessment descriptions stay with their item while keeping item separators", () => {
    const table = document.createElement("table");
    table.className = "ce_quiz_table ce_assessment_table";
    table.innerHTML = `
        <tbody>
            <tr class="ce_quiz_row"><td>Assessment with description</td></tr>
            <tr class="ce_quiz_row ce_assessment_description_row"><td>Description</td></tr>
            <tr class="ce_quiz_row"><td>Assessment without description</td></tr>
        </tbody>
    `;
    document.body.appendChild(table);

    try {
        const rows = table.querySelectorAll("tr");
        expect(getComputedStyle(rows[0].cells[0]).borderBottomWidth).toBe("0px");
        expect(getComputedStyle(rows[1].cells[0]).borderBottomWidth).toBe("1px");
        expect(getComputedStyle(rows[2].cells[0]).borderBottomWidth).toBe("1px");
    } finally {
        table.remove();
    }
});
