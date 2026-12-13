import { expect, test } from "@odoo/hoot";
import { loadAssets } from "@web/core/assets";
import {
    SubmissionFeedbackViewer,
    SubmissionModelAnswerDialog,
} from "@aps_sis/js/submission_feedback_viewer";

function makeViewer(feedbackHtml, feedbackLinks, recordData = {}) {
    const viewer = Object.create(SubmissionFeedbackViewer.prototype);
    viewer.props = {
        name: "feedback",
        record: {
            resModel: "aps.resource.submission",
            resId: 1,
            data: {
                ai_targeted_feedback: true,
                ai_answer_chunks: [
                    { id: "c1", text: "The answer supports the markpoint." },
                    { id: "c2", text: "The answer attempts another markpoint." },
                ],
                ai_answer_chunked_html: (
                    '<p><span class="aps-ai-answer-chunk" data-chunk-id="c1">'
                    + "The answer supports the markpoint."
                    + '</span> <span class="aps-ai-answer-chunk" data-chunk-id="c2">'
                    + "The answer attempts another markpoint."
                    + "</span></p>"
                ),
                ai_feedback_items: [
                    {
                        id: "f1",
                        text: "Identifies the cause",
                        type: "success",
                        justification: "The answer identifies the cause.",
                    },
                    {
                        id: "f2",
                        text: "Clarify transfer direction",
                        type: "info",
                        justification: "The answer mentions transfer but not its direction.",
                    },
                ],
                ai_feedback_links: feedbackLinks,
                answer: "<p>The answer supports the markpoint.</p>",
                feedback: feedbackHtml,
                ...recordData,
            },
        },
    };
    viewer.state = {
        activeFeedbackId: null,
        hideImages: false,
        questionInfoDialogOpen: false,
    };
    viewer.shouldScrollActiveChunkIntoView = false;
    return viewer;
}

test("awarded and attempted results-table labels activate their linked answer chunks", () => {
    const feedbackHtml = (
        "<table><thead><tr><th>Markpoint</th><th>Marks</th></tr></thead><tbody>"
        + "<tr><td><strong>Identifies the cause</strong></td><td>1</td></tr>"
        + "<tr><td>Mentions transfer but not its direction</td><td>0</td></tr>"
        + "<tr><td>No relevant attempt</td><td>0</td></tr>"
        + "</tbody></table>"
    );
    const viewer = makeViewer(feedbackHtml, [{
        feedback_id: "f1",
        chunk_ids: ["c1"],
        table_row_indices: [1],
    }, {
        feedback_id: "f2",
        chunk_ids: ["c2"],
        table_row_indices: [2],
    }]);
    const feedbackRoot = document.createElement("div");
    feedbackRoot.innerHTML = String(viewer.feedbackMarkup);

    const buttons = feedbackRoot.querySelectorAll("button.aps-ai-feedback-item[data-feedback-id]");
    expect(buttons.length).toBe(2);
    expect(buttons[0].textContent).toBe("Identifies the cause");
    expect(buttons[0].querySelector("strong, b")).toBe(null);
    expect(buttons[1].textContent).toBe("Mentions transfer but not its direction");
    expect(feedbackRoot.querySelector("tbody tr:nth-child(3) button")).toBe(null);

    viewer.onFeedbackTableClick({
        target: buttons[1],
        currentTarget: feedbackRoot,
    });

    expect(viewer.currentFeedbackId).toBe("f2");
    expect(viewer.activeChunkIds).toEqual(["c2"]);
    expect(viewer.shouldScrollActiveChunkIntoView).toBe(true);

    const answerRoot = document.createElement("div");
    answerRoot.innerHTML = String(viewer.answerMarkup);
    expect(answerRoot.querySelector('[data-chunk-id="c2"].is-active')).not.toBe(null);
});

test("table-only feedback links work without showing targeted-feedback chips", () => {
    const feedbackHtml = (
        "<table><tbody><tr><td>Identifies water uptake</td><td>1</td></tr></tbody></table>"
    );
    const viewer = makeViewer(feedbackHtml, [{
        feedback_id: "f1",
        chunk_ids: ["c1"],
        table_row_indices: [1],
    }], {
        ai_targeted_feedback: false,
    });
    const feedbackRoot = document.createElement("div");
    feedbackRoot.innerHTML = String(viewer.feedbackMarkup);

    const button = feedbackRoot.querySelector("button.aps-ai-feedback-item[data-feedback-id]");
    expect(viewer.hasStructuredItems).toBe(false);
    expect(button).not.toBe(null);

    viewer.onFeedbackTableClick({
        target: button,
        currentTarget: feedbackRoot,
    });

    expect(viewer.currentFeedbackId).toBe("f1");
    expect(viewer.activeChunkIds).toEqual(["c1"]);
    const answerRoot = document.createElement("div");
    answerRoot.innerHTML = String(viewer.answerMarkup);
    expect(answerRoot.querySelector('[data-chunk-id="c1"].is-active')).not.toBe(null);
});

test("feedback tables render inline LaTeX with KaTeX", async () => {
    await loadAssets({
        jsLibs: [
            "/aps_sis/static/src/lib/katex/katex.min.js",
            "/aps_sis/static/src/lib/katex/auto-render.min.js",
        ],
    });
    const feedbackHtml = (
        "<table><tbody><tr>"
        + "<td>Calculation: $19.3+13=32.3\\ \\Omega$</td>"
        + "<td>Accepted: $R_B=12.6\\ \\Omega$</td>"
        + "</tr></tbody></table>"
    );
    const viewer = makeViewer(feedbackHtml, []);
    const feedbackRoot = document.createElement("div");
    feedbackRoot.innerHTML = String(viewer.feedbackMarkup);
    viewer.viewerRef = { el: feedbackRoot };
    viewer.mathAssetsLoaded = true;

    viewer._renderMath();

    expect(feedbackRoot.querySelectorAll("td .katex").length).toBe(2);
    expect(feedbackRoot.querySelector("td").textContent).not.toContain("$");
});

test("question-info button toggles the floating panel", () => {
    const modelAnswer = "<p>The reference answer.</p>";
    const viewer = makeViewer("", [], {
        model_answer: modelAnswer,
        model_answer_is_notes: false,
        state: "complete",
        has_answer: "yes",
        is_current_user_faculty: false,
        is_exam_condition_active: false,
    });

    expect(viewer.canShowQuestionInfo).toBe(true);
    viewer.onQuestionInfoClick();
    expect(viewer.state.questionInfoDialogOpen).toBe(true);
    viewer.onQuestionInfoClick();
    expect(viewer.state.questionInfoDialogOpen).toBe(false);
    viewer.onQuestionInfoClick();
    expect(viewer.state.questionInfoDialogOpen).toBe(true);
    viewer.onQuestionInfoDialogClose();
    expect(viewer.state.questionInfoDialogOpen).toBe(false);
});

test("question-info panel follows the active submission and its access rules", () => {
    const firstAnswer = "<p>First reference answer.</p>";
    const viewer = makeViewer("", [], {
        question: "<p>What is the question?</p>",
        has_question: "yes",
        model_answer: firstAnswer,
        model_answer_is_notes: false,
        state: "complete",
        has_answer: "yes",
        is_current_user_faculty: false,
        is_exam_condition_active: false,
    });

    viewer.onQuestionInfoClick();
    expect(viewer.questionInfoSections.map((section) => section.id))
        .toEqual(["question", "model_answer"]);
    expect(viewer.questionInfoSections[1].content).toBe(firstAnswer);

    const nextRecord = {
        ...viewer.props.record,
        resId: 2,
        data: {
            ...viewer.props.record.data,
            model_answer: "<p>Second reference answer.</p>",
        },
    };
    viewer._onRecordPropsChange({ record: nextRecord });
    viewer.props.record = nextRecord;

    expect(viewer.state.questionInfoDialogOpen).toBe(true);
    expect(viewer.questionInfoSections[1].content).toBe("<p>Second reference answer.</p>");

    const restrictedRecord = {
        ...nextRecord,
        resId: 3,
        data: {
            ...nextRecord.data,
            state: "assigned",
        },
    };
    viewer._onRecordPropsChange({ record: restrictedRecord });
    viewer.props.record = restrictedRecord;

    expect(viewer.state.questionInfoDialogOpen).toBe(true);
    expect(viewer.questionInfoSections.map((section) => section.id)).toEqual(["question"]);
});

test("question-info sections include only available and permitted content", () => {
    const viewer = makeViewer("", [], {
        question: "<p>Question content.</p>",
        has_question: "yes",
        model_answer: "<p>Model answer content.</p>",
        model_answer_is_notes: false,
        state: "complete",
        has_answer: "yes",
        is_current_user_faculty: false,
        is_exam_condition_active: false,
        resource_notes: "<p>Notes content.</p>",
        resource_has_notes: "yes",
    });

    expect(viewer.questionInfoSections.map((section) => section.id))
        .toEqual(["question", "model_answer", "notes"]);
    viewer.props.record.data.has_question = "hidden";
    expect(viewer.questionInfoSections.map((section) => section.id))
        .toEqual(["model_answer", "notes"]);
    viewer.props.record.data.state = "assigned";
    expect(viewer.questionInfoSections.map((section) => section.id)).toEqual(["notes"]);
    viewer.props.record.data.resource_has_notes = "no";
    expect(viewer.canShowQuestionInfo).toBe(false);
});

test("faculty notes use the model-answer field when marked as notes", () => {
    const notes = "<p>Teacher notes.</p>";
    const viewer = makeViewer("", [], {
        model_answer: notes,
        model_answer_is_notes: true,
        is_current_user_faculty: true,
    });

    expect(viewer.questionInfoSections).toEqual([
        { id: "notes", label: "Notes", content: notes },
    ]);
});

test("question-info radio selection is remembered in browser storage", () => {
    const storageKey = "aps_sis.submission_feedback_viewer.question_info_section";
    const previousSelection = window.localStorage.getItem(storageKey);
    const dialog = Object.create(SubmissionModelAnswerDialog.prototype);
    dialog.props = {
        sections: [
            { id: "question", label: "Question", content: "<p>Question</p>" },
            { id: "model_answer", label: "Model Answer", content: "<p>Answer</p>" },
        ],
    };

    try {
        window.localStorage.setItem(storageKey, "model_answer");
        dialog.state = { selectedSectionId: dialog._loadSavedSectionId() };
        expect(dialog.activeSectionId).toBe("model_answer");

        dialog.props.sections = [dialog.props.sections[0]];
        expect(dialog.activeSectionId).toBe("question");
        dialog.props.sections = [
            ...dialog.props.sections,
            { id: "model_answer", label: "Model Answer", content: "<p>Answer</p>" },
        ];
        expect(dialog.activeSectionId).toBe("model_answer");

        dialog.onSectionChange({ currentTarget: { value: "question" } });
        expect(window.localStorage.getItem(storageKey)).toBe("question");
    } finally {
        if (previousSelection === null) {
            window.localStorage.removeItem(storageKey);
        } else {
            window.localStorage.setItem(storageKey, previousSelection);
        }
    }
});

test("changing a radio selection expands the minimized dialog", () => {
    const storageKey = "aps_sis.submission_feedback_viewer.question_info_section";
    const previousSelection = window.localStorage.getItem(storageKey);
    const dialog = Object.create(SubmissionModelAnswerDialog.prototype);
    dialog.props = {
        sections: [
            { id: "question", label: "Question", content: "<p>Question</p>" },
            { id: "model_answer", label: "Model Answer", content: "<p>Answer</p>" },
        ],
    };
    dialog.state = { isCollapsed: true, selectedSectionId: "question" };
    dialog.expandedHeight = 420;
    dialog.dialogRef = { el: { style: { height: "" } } };
    dialog._scheduleLayoutSave = () => {};
    dialog._saveLayout = () => {};

    try {
        dialog.onSectionChange({ currentTarget: { value: "model_answer" } });

        expect(dialog.state.isCollapsed).toBe(false);
        expect(dialog.state.selectedSectionId).toBe("model_answer");
        expect(dialog.dialogRef.el.style.height).toBe("420px");
    } finally {
        if (previousSelection === null) {
            window.localStorage.removeItem(storageKey);
        } else {
            window.localStorage.setItem(storageKey, previousSelection);
        }
    }
});

test("floating model-answer panel can be dragged mostly off-screen", () => {
    const panel = Object.create(SubmissionModelAnswerDialog.prototype);
    panel.dialogRef = {
        el: {
            getBoundingClientRect: () => ({ width: 500, height: 300 }),
            style: { left: "", top: "", right: "" },
        },
    };
    panel.dragState = {
        pointerId: 1,
        startX: 0,
        startY: 0,
        left: 50,
        top: 50,
    };

    panel.onDragMove({
        pointerId: 1,
        clientX: -5000,
        clientY: 20,
    });

    expect(panel.dialogRef.el.style.left).toBe("-404px");
    expect(panel.dialogRef.el.style.top).toBe("70px");
    expect(panel.dialogRef.el.style.right).toBe("auto");
});

test("floating model-answer panel minimizes to the header and restores its height", () => {
    const panel = Object.create(SubmissionModelAnswerDialog.prototype);
    panel.state = { isCollapsed: false };
    panel.expandedHeight = null;
    panel.dialogRef = {
        el: {
            getBoundingClientRect: () => ({ height: 420 }),
            style: { height: "" },
        },
    };
    panel._saveLayout = () => {};
    panel._scheduleLayoutSave = () => {};

    panel.onToggleCollapse();

    expect(panel.state.isCollapsed).toBe(true);
    expect(panel.expandedHeight).toBe(420);

    panel.onToggleCollapse();

    expect(panel.state.isCollapsed).toBe(false);
    expect(panel.dialogRef.el.style.height).toBe("420px");
    expect(panel.expandedHeight).toBe(null);
});

test("double-clicking dialog content toggles minimize and restore", () => {
    const panel = Object.create(SubmissionModelAnswerDialog.prototype);
    panel.state = { isCollapsed: false };
    panel.expandedHeight = null;
    panel.dialogRef = {
        el: {
            getBoundingClientRect: () => ({ height: 420 }),
            style: { height: "" },
        },
    };
    panel._saveLayout = () => {};
    panel._scheduleLayoutSave = () => {};

    panel.onDialogDoubleClick({ target: { closest: () => null } });
    expect(panel.state.isCollapsed).toBe(true);

    panel.onDialogDoubleClick({ target: { closest: () => null } });
    expect(panel.state.isCollapsed).toBe(false);
    expect(panel.dialogRef.el.style.height).toBe("420px");

    panel.onDialogDoubleClick({ target: { closest: () => ({}) } });
    expect(panel.state.isCollapsed).toBe(false);
});

test("floating model-answer panel can be resized from the bottom-left corner", () => {
    const panel = Object.create(SubmissionModelAnswerDialog.prototype);
    panel.dialogRef = {
        el: {
            getBoundingClientRect: () => ({ right: 600, top: 50, width: 500, height: 300 }),
            style: { left: "", top: "", right: "", width: "", height: "" },
        },
    };
    panel.resizeState = {
        pointerId: 1,
        startX: 100,
        startY: 100,
        right: 600,
        top: 50,
        width: 500,
        height: 300,
    };

    panel.onResizeMove({
        pointerId: 1,
        clientX: 50,
        clientY: 130,
    });

    expect(panel.dialogRef.el.style.left).toBe("50px");
    expect(panel.dialogRef.el.style.top).toBe("50px");
    expect(panel.dialogRef.el.style.right).toBe("auto");
    expect(panel.dialogRef.el.style.width).toBe("550px");
    expect(panel.dialogRef.el.style.height).toBe("330px");
});

test("floating model-answer panel can resize to 75% of a desktop viewport", () => {
    const panel = Object.create(SubmissionModelAnswerDialog.prototype);
    const limits = panel._getPanelSizeLimits();
    const isNarrowScreen = window.matchMedia("(max-width: 767.98px)").matches;

    expect(limits.maxWidth).toBe(
        isNarrowScreen ? window.innerWidth - 16 : window.innerWidth * 0.75
    );
});

test("floating model-answer panel remembers its size and position", () => {
    const storageKey = "aps_sis.submission_feedback_viewer.model_answer_panel";
    const previousLayout = window.localStorage.getItem(storageKey);
    const panel = Object.create(SubmissionModelAnswerDialog.prototype);
    const limits = panel._getPanelSizeLimits();
    const width = Math.min(limits.maxWidth, Math.max(limits.minWidth, 420));
    const height = Math.min(limits.maxHeight, Math.max(limits.minHeight, 360));
    const layout = { left: 24, top: 24, width, height };
    panel.dialogRef = {
        el: {
            getBoundingClientRect: () => layout,
        },
    };

    try {
        panel._saveLayout();
        const savedLayout = JSON.parse(window.localStorage.getItem(storageKey));
        expect(savedLayout.left).toBe(24);
        expect(savedLayout.top).toBe(24);
        expect(savedLayout.width).toBe(Math.round(width));
        expect(savedLayout.height).toBe(Math.round(height));

        const restoredLayout = panel._loadSavedLayout();
        expect(restoredLayout.left).toBe(24);
        expect(restoredLayout.top).toBe(24);
        expect(restoredLayout.width).toBeLessThanOrEqual(limits.maxWidth);
        expect(restoredLayout.height).toBeLessThanOrEqual(limits.maxHeight);
    } finally {
        if (previousLayout === null) {
            window.localStorage.removeItem(storageKey);
        } else {
            window.localStorage.setItem(storageKey, previousLayout);
        }
    }
});

test("model-answer button respects student answer reveal restrictions", () => {
    const viewer = makeViewer("", [], {
        model_answer: "<p>The reference answer.</p>",
        model_answer_is_notes: false,
        state: "assigned",
        has_answer: "yes",
        is_current_user_faculty: false,
        is_exam_condition_active: false,
    });

    expect(viewer.canShowModelAnswer).toBe(false);
    viewer.props.record.data.state = "complete";
    viewer.props.record.data.has_answer = "hidden";
    expect(viewer.canShowModelAnswer).toBe(false);
    viewer.props.record.data.has_answer = "yes";
    viewer.props.record.data.is_exam_condition_active = true;
    expect(viewer.canShowModelAnswer).toBe(false);
    viewer.props.record.data.is_exam_condition_active = false;
    viewer.props.record.data.model_answer_is_notes = true;
    expect(viewer.canShowModelAnswer).toBe(false);
});

test("results tables without row links retain their original first-cell content", () => {
    const feedbackHtml = (
        "<table><tbody><tr><td>Identifies the cause</td><td>1</td></tr></tbody></table>"
    );
    const viewer = makeViewer(feedbackHtml, [{
        feedback_id: "f1",
        chunk_ids: ["c1"],
    }]);
    const feedbackRoot = document.createElement("div");
    feedbackRoot.innerHTML = String(viewer.feedbackMarkup);

    expect(feedbackRoot.querySelector("button.aps-ai-feedback-item")).toBe(null);
    expect(feedbackRoot.querySelector("tbody td").textContent).toBe("Identifies the cause");
});
