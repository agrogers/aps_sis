import {
    Component,
    markup,
    onMounted,
    onPatched,
    onWillStart,
    onWillUnmount,
    onWillUpdateProps,
    useRef,
    useState,
} from "@odoo/owl";
import { loadAssets } from "@web/core/assets";
import { registry } from "@web/core/registry";
import { escape } from "@web/core/utils/strings";
import { standardFieldProps } from "@web/views/fields/standard_field_props";

const HIDE_IMAGES_STORAGE_PREFIX = "aps_sis.submission_feedback_viewer.hide_images";
const MODEL_ANSWER_PANEL_STORAGE_KEY = "aps_sis.submission_feedback_viewer.model_answer_panel";
const QUESTION_INFO_SECTION_STORAGE_KEY = "aps_sis.submission_feedback_viewer.question_info_section";
let questionInfoRadioGroupCount = 0;

export class SubmissionModelAnswerDialog extends Component {
    static template = "aps_sis.SubmissionModelAnswerDialog";
    static props = {
        sections: { type: Array },
        onClose: { type: Function },
    };

    setup() {
        this.answerRef = useRef("answer");
        this.dialogRef = useRef("dialog");
        this.radioGroupName = `aps-question-info-${questionInfoRadioGroupCount++}`;
        this.dragState = null;
        this.resizeState = null;
        this.expandedHeight = null;
        this.resizeObserver = null;
        this.layoutSaveFrame = null;
        this.savedLayoutStyle = this._getSavedLayoutStyle();
        this.state = useState({
            isCollapsed: false,
            selectedSectionId: this._loadSavedSectionId(),
        });
        onMounted(() => {
            if (window.ResizeObserver) {
                this.resizeObserver = new window.ResizeObserver(() => this._scheduleLayoutSave());
                this.resizeObserver.observe(this.dialogRef.el);
            }
        });
        onPatched(() => this._renderMath());
        onWillUnmount(() => {
            this.resizeObserver?.disconnect();
            if (this.layoutSaveFrame !== null) {
                window.cancelAnimationFrame(this.layoutSaveFrame);
                this.layoutSaveFrame = null;
            }
            this._saveLayout();
        });
    }

    get activeSectionId() {
        return this.props.sections.some((section) => section.id === this.state.selectedSectionId)
            ? this.state.selectedSectionId
            : this.props.sections[0]?.id || "";
    }

    get activeSectionMarkup() {
        const section = this.props.sections.find((item) => item.id === this.activeSectionId);
        return markup(section?.content || "");
    }

    onSectionChange(ev) {
        const sectionId = ev.currentTarget.value;
        if (!this.props.sections.some((section) => section.id === sectionId)) {
            return;
        }
        if (this.state.isCollapsed) {
            this.onToggleCollapse();
        }
        this.state.selectedSectionId = sectionId;
        try {
            window.localStorage.setItem(QUESTION_INFO_SECTION_STORAGE_KEY, sectionId);
        } catch {
            // Keep the selected section usable when browser storage is unavailable.
        }
    }

    _loadSavedSectionId() {
        try {
            return window.localStorage.getItem(QUESTION_INFO_SECTION_STORAGE_KEY) || "";
        } catch {
            return "";
        }
    }

    onDragStart(ev) {
        if (ev.button !== 0 || ev.target?.closest?.("button, input, label")) {
            return;
        }
        ev.preventDefault();
        const rect = this.dialogRef.el.getBoundingClientRect();
        this.dragState = {
            pointerId: ev.pointerId,
            startX: ev.clientX,
            startY: ev.clientY,
            left: rect.left,
            top: rect.top,
        };
        ev.currentTarget.setPointerCapture?.(ev.pointerId);
    }

    onDragMove(ev) {
        if (!this.dragState || ev.pointerId !== this.dragState.pointerId) {
            return;
        }
        const rect = this.dialogRef.el.getBoundingClientRect();
        const visibleWidth = Math.min(96, rect.width);
        const visibleHeaderHeight = Math.min(56, rect.height);
        const minLeft = visibleWidth - rect.width;
        const maxLeft = Math.max(0, window.innerWidth - visibleWidth);
        const maxTop = Math.max(0, window.innerHeight - visibleHeaderHeight);
        const left = this.dragState.left + ev.clientX - this.dragState.startX;
        const top = this.dragState.top + ev.clientY - this.dragState.startY;
        this.dialogRef.el.style.left = `${Math.min(maxLeft, Math.max(minLeft, left))}px`;
        this.dialogRef.el.style.top = `${Math.min(maxTop, Math.max(0, top))}px`;
        this.dialogRef.el.style.right = "auto";
    }

    onDragEnd(ev) {
        if (!this.dragState || ev.pointerId !== this.dragState.pointerId) {
            return;
        }
        if (ev.currentTarget.hasPointerCapture?.(ev.pointerId)) {
            ev.currentTarget.releasePointerCapture(ev.pointerId);
        }
        this.dragState = null;
        this._saveLayout();
    }

    onResizeStart(ev) {
        if (ev.button !== 0) {
            return;
        }
        const rect = this.dialogRef.el.getBoundingClientRect();
        this.resizeState = {
            pointerId: ev.pointerId,
            startX: ev.clientX,
            startY: ev.clientY,
            right: rect.right,
            top: rect.top,
            width: rect.width,
            height: rect.height,
        };
        ev.currentTarget.setPointerCapture?.(ev.pointerId);
    }

    onResizeMove(ev) {
        if (!this.resizeState || ev.pointerId !== this.resizeState.pointerId) {
            return;
        }
        this._applyBottomLeftResize(
            this.resizeState.right,
            this.resizeState.top,
            this.resizeState.width + this.resizeState.startX - ev.clientX,
            this.resizeState.height + ev.clientY - this.resizeState.startY
        );
    }

    onResizeEnd(ev) {
        if (!this.resizeState || ev.pointerId !== this.resizeState.pointerId) {
            return;
        }
        if (ev.currentTarget.hasPointerCapture?.(ev.pointerId)) {
            ev.currentTarget.releasePointerCapture(ev.pointerId);
        }
        this.resizeState = null;
        this._saveLayout();
    }

    onResizeKeydown(ev) {
        const step = ev.shiftKey ? 40 : 10;
        const rect = this.dialogRef.el.getBoundingClientRect();
        let width = rect.width;
        let height = rect.height;
        if (ev.key === "ArrowLeft") {
            width += step;
        } else if (ev.key === "ArrowRight") {
            width -= step;
        } else if (ev.key === "ArrowDown") {
            height += step;
        } else if (ev.key === "ArrowUp") {
            height -= step;
        } else {
            return;
        }
        ev.preventDefault();
        this._applyBottomLeftResize(rect.right, rect.top, width, height);
        this._saveLayout();
    }

    onClose() {
        this.props.onClose();
    }

    onDialogDoubleClick(ev) {
        if (ev.target?.closest?.("button, input, label, select, textarea, a")) {
            return;
        }
        this.onToggleCollapse();
    }

    onToggleCollapse() {
        const panel = this.dialogRef.el;
        if (this.state.isCollapsed) {
            panel.style.height = `${this.expandedHeight}px`;
            this.state.isCollapsed = false;
            this._scheduleLayoutSave();
            this.expandedHeight = null;
            return;
        }
        this._saveLayout();
        this.expandedHeight = panel.getBoundingClientRect().height;
        this.state.isCollapsed = true;
    }

    _applyBottomLeftResize(right, top, width, height) {
        const limits = this._getPanelSizeLimits();
        const boundedWidth = Math.min(limits.maxWidth, Math.max(limits.minWidth, width));
        const boundedHeight = Math.min(limits.maxHeight, Math.max(limits.minHeight, height));
        const visibleWidth = Math.min(96, boundedWidth);
        const minLeft = visibleWidth - boundedWidth;
        const maxLeft = Math.max(0, window.innerWidth - visibleWidth);
        const left = Math.min(maxLeft, Math.max(minLeft, right - boundedWidth));
        this.dialogRef.el.style.left = `${left}px`;
        this.dialogRef.el.style.top = `${top}px`;
        this.dialogRef.el.style.right = "auto";
        this.dialogRef.el.style.width = `${boundedWidth}px`;
        this.dialogRef.el.style.height = `${boundedHeight}px`;
    }

    _getPanelSizeLimits() {
        const isNarrowScreen = window.matchMedia("(max-width: 767.98px)").matches;
        const maxWidth = isNarrowScreen
            ? Math.max(1, window.innerWidth - 16)
            : window.innerWidth * 0.75;
        const maxHeight = Math.max(1, window.innerHeight * (isNarrowScreen ? 0.75 : 0.8));
        return {
            minWidth: Math.min(320, maxWidth),
            maxWidth,
            minHeight: Math.min(192, maxHeight),
            maxHeight,
        };
    }

    _loadSavedLayout() {
        try {
            const layout = JSON.parse(window.localStorage.getItem(MODEL_ANSWER_PANEL_STORAGE_KEY) || "null");
            if (
                !layout
                || ![layout.left, layout.top, layout.width, layout.height]
                    .every((value) => typeof value === "number" && Number.isFinite(value))
            ) {
                return null;
            }
            const limits = this._getPanelSizeLimits();
            const width = Math.min(limits.maxWidth, Math.max(limits.minWidth, layout.width));
            const height = Math.min(limits.maxHeight, Math.max(limits.minHeight, layout.height));
            const visibleWidth = Math.min(96, width);
            const maxLeft = Math.max(0, window.innerWidth - visibleWidth);
            const maxTop = Math.max(0, window.innerHeight - Math.min(56, height));
            return {
                left: Math.min(maxLeft, Math.max(visibleWidth - width, layout.left)),
                top: Math.min(maxTop, Math.max(0, layout.top)),
                width,
                height,
            };
        } catch {
            return null;
        }
    }

    _getSavedLayoutStyle() {
        const layout = this._loadSavedLayout();
        if (!layout) {
            return "";
        }
        return (
            `left: ${layout.left}px; top: ${layout.top}px; right: auto; `
            + `width: ${layout.width}px; height: ${layout.height}px;`
        );
    }

    _scheduleLayoutSave() {
        if (this.layoutSaveFrame !== null) {
            return;
        }
        this.layoutSaveFrame = window.requestAnimationFrame(() => {
            this.layoutSaveFrame = null;
            this._saveLayout();
        });
    }

    _saveLayout() {
        const panel = this.dialogRef.el;
        if (!panel) {
            return;
        }
        const rect = panel.getBoundingClientRect();
        const height = this.state?.isCollapsed && this.expandedHeight !== null
            ? this.expandedHeight
            : rect.height;
        try {
            window.localStorage.setItem(MODEL_ANSWER_PANEL_STORAGE_KEY, JSON.stringify({
                left: Math.round(rect.left),
                top: Math.round(rect.top),
                width: Math.round(rect.width),
                height: Math.round(height),
            }));
        } catch {
            // Keep the panel usable when browser storage is unavailable.
        }
    }

    _renderMath() {
        const answer = this.answerRef.el;
        if (!answer || !window.renderMathInElement) {
            return;
        }
        try {
            window.renderMathInElement(answer, {
                delimiters: [
                    { left: "$$", right: "$$", display: true },
                    { left: "$", right: "$", display: false },
                    { left: "\\(", right: "\\)", display: false },
                    { left: "\\[", right: "\\]", display: true },
                ],
                throwOnError: false,
                ignoredTags: ["script", "noscript", "style", "textarea", "pre", "code", "option"],
                ignoredClasses: ["katex", "katex-html"],
            });
        } catch {
            // Preserve the model answer if math rendering fails.
        }
    }
}

export class SubmissionFeedbackViewer extends Component {
    static template = "aps_sis.SubmissionFeedbackViewer";
    static components = { SubmissionModelAnswerDialog };
    static props = {
        ...standardFieldProps,
        answerField: { type: String, optional: true },
        showAnswer: { type: Boolean, optional: true },
    };

    setup() {
        this.viewerRef = useRef("viewer");
        this.mathAssetsLoaded = false;
        this.shouldScrollActiveChunkIntoView = false;
        this.state = useState({
            activeFeedbackId: undefined,
            hideImages: this._loadHideImagesPreference(),
            questionInfoDialogOpen: false,
        });
        onWillUpdateProps((nextProps) => this._onRecordPropsChange(nextProps));
        onWillStart(async () => {
            try {
                await loadAssets({
                    jsLibs: [
                        "/aps_sis/static/src/lib/katex/katex.min.js",
                        "/aps_sis/static/src/lib/katex/auto-render.min.js",
                    ],
                });
                this.mathAssetsLoaded = true;
            } catch {
                // Feedback remains readable without math rendering if assets fail.
            }
        });
        onMounted(() => this._renderMath());
        onPatched(() => {
            this._renderMath();
            if (this.shouldScrollActiveChunkIntoView) {
                this.shouldScrollActiveChunkIntoView = false;
                this._scrollActiveChunkIntoView();
            }
        });
    }

    get isTargeted() {
        return !!this.props.record.data.ai_targeted_feedback;
    }

    get showAnswer() {
        return this.props.showAnswer !== false;
    }

    get answerChunks() {
        const chunks = this.props.record.data.ai_answer_chunks;
        return Array.isArray(chunks) ? chunks : [];
    }

    get answerChunkedHtml() {
        return this.props.record.data.ai_answer_chunked_html || "";
    }

    get shouldRenderChunkedAnswer() {
        return this.isTargeted || Object.keys(this.tableFeedbackIdByRow).length > 0;
    }

    get answerHasImages() {
        const answerField = this.props.answerField || "answer";
        return /<img\b/i.test(this.props.record.data[answerField] || "");
    }

    get hideImages() {
        return this.state.hideImages;
    }

    get feedbackItems() {
        const items = this.props.record.data.ai_feedback_items;
        return Array.isArray(items) ? items : [];
    }

    get chunkOrderById() {
        const orderMap = {};
        this.answerChunks.forEach((chunk, index) => {
            if (chunk?.id) {
                orderMap[chunk.id] = index;
            }
        });
        return orderMap;
    }

    get feedbackLinksById() {
        const links = this.props.record.data.ai_feedback_links;
        const map = {};
        for (const link of Array.isArray(links) ? links : []) {
            if (!link?.feedback_id) {
                continue;
            }
            const existing = map[link.feedback_id] || [];
            const seen = new Set(existing);
            for (const chunkId of Array.isArray(link.chunk_ids) ? link.chunk_ids : []) {
                if (!seen.has(chunkId)) {
                    existing.push(chunkId);
                    seen.add(chunkId);
                }
            }
            map[link.feedback_id] = existing;
        }
        return map;
    }

    get tableFeedbackIdByRow() {
        const feedbackItemsById = new Map(this.feedbackItems.map((item) => [item.id, item]));
        const links = this.props.record.data.ai_feedback_links;
        const map = {};
        for (const link of Array.isArray(links) ? links : []) {
            const feedbackItem = feedbackItemsById.get(link?.feedback_id);
            const consolidatedItem = feedbackItem && this.consolidatedFeedbackItems.find(
                (item) => (
                    String(item.text || "").trim() === String(feedbackItem.text || "").trim()
                    && String(item.justification || "").trim() === String(feedbackItem.justification || "").trim()
                )
            );
            if (
                !consolidatedItem
                || !Array.isArray(link.chunk_ids)
                || !link.chunk_ids.some((chunkId) => Number.isInteger(this.chunkOrderById[chunkId]))
            ) {
                continue;
            }
            for (const rowIndex of Array.isArray(link.table_row_indices) ? link.table_row_indices : []) {
                if (!Number.isInteger(rowIndex) || rowIndex < 1 || map[rowIndex]) {
                    continue;
                }
                map[rowIndex] = consolidatedItem.id;
            }
        }
        return map;
    }

    get consolidatedFeedbackItems() {
        const seen = new Map();
        for (const item of this.orderedFeedbackItems) {
            const key = `${String(item.text || "").trim()}\0${String(item.justification || "").trim()}`;
            const chunkIds = this.feedbackLinksById[item.id] || [];
            if (seen.has(key)) {
                const existing = seen.get(key);
                for (const cid of chunkIds) {
                    if (!existing.chunkIds.includes(cid)) {
                        existing.chunkIds.push(cid);
                    }
                }
            } else {
                seen.set(key, { ...item, chunkIds: [...chunkIds] });
            }
        }
        return [...seen.values()];
    }

    get currentFeedbackId() {
        if (this.state.activeFeedbackId !== undefined) {
            return this.state.activeFeedbackId;
        }
        const firstLinked = this.consolidatedFeedbackItems.find((item) => item.chunkIds.length > 0);
        return firstLinked?.id || this.consolidatedFeedbackItems[0]?.id || null;
    }

    get activeChunkIds() {
        const feedbackId = this.currentFeedbackId;
        if (!feedbackId) return [];
        const item = this.consolidatedFeedbackItems.find((i) => i.id === feedbackId);
        return item?.chunkIds || [];
    }

    get activeFeedbackItem() {
        const feedbackId = this.currentFeedbackId;
        return this.consolidatedFeedbackItems.find((item) => item.id === feedbackId) || null;
    }

    get orderedFeedbackItems() {
        return this.feedbackItems
            .map((item, index) => ({ item, index }))
            .sort((left, right) => {
                const leftOrder = this._getFeedbackSortKey(left.item);
                const rightOrder = this._getFeedbackSortKey(right.item);
                if (leftOrder !== rightOrder) {
                    return leftOrder - rightOrder;
                }
                return left.index - right.index;
            })
            .map(({ item }) => item);
    }

    get linkedFeedbackItems() {
        return this.orderedFeedbackItems.filter((item) => (this.feedbackLinksById[item.id] || []).length > 0);
    }

    get renderedFeedbackItems() {
        return this.consolidatedFeedbackItems.map((item, index) => ({
            ...item,
            key: JSON.stringify([
                this.props.record.resModel,
                this.props.record.resId,
                item.id,
                index,
            ]),
            chunkIds: this.feedbackLinksById[item.id] || [],
            isActive: this.currentFeedbackId === item.id,
            toneClass: this._getToneClass(item),
            itemClass: this._buildItemClass(item),
        }));
    }

    get activeJustification() {
        return this.activeFeedbackItem?.justification || "";
    }

    get activeToneClass() {
        return this.activeFeedbackItem ? this._getToneClass(this.activeFeedbackItem) : "";
    }

    _getFeedbackSortKey(item) {
        const chunkIds = this.feedbackLinksById[item.id] || [];
        if (!chunkIds.length) {
            return Number.POSITIVE_INFINITY;
        }
        const orders = chunkIds
            .map((chunkId) => this.chunkOrderById[chunkId])
            .filter((order) => Number.isInteger(order));
        if (!orders.length) {
            return Number.POSITIVE_INFINITY;
        }
        return Math.min(...orders);
    }

    _buildItemClass(item) {
        const classes = [this._getToneClass(item)];
        if (this.currentFeedbackId === item.id) {
            classes.push("is-active");
        }
        return classes.join(" ");
    }

    _getToneClass(item) {
        const rawType = String(item?.type || "").toLowerCase();
        const rawText = String(item?.text || "").toLowerCase();
        const signal = `${rawType} ${rawText}`;
        if (["success", "positive", "correct", "strength"].some((token) => signal.includes(token))) {
            return "is-success";
        }
        if (["error", "concept_error", "incorrect", "issue", "warning", "spelling", "grammar", "punctuation", "misspell", "wrong"].some((token) => signal.includes(token))) {
            return "is-error";
        }
        if (["info", "hint", "note", "neutral", "observation", "suggestion"].some((token) => signal.includes(token))) {
            return "is-info";
        }
        return "is-info";
    }

    get hasStructuredItems() {
        return this.isTargeted && this.consolidatedFeedbackItems.length > 0;
    }

    get hasFeedback() {
        if (this.hasStructuredItems) return true;
        const raw = this.props.record.data[this.props.name] || "";
        // HTML fields can contain empty tags like <div></div> — strip tags and check for text
        const text = raw.replace(/<[^>]*>/g, "").trim();
        return text.length > 0;
    }

    get hasAIFeedback() {
        return !!this.props.record.data.has_ai_feedback;
    }

    get canShowModelAnswer() {
        const data = this.props.record.data;
        if (!data.model_answer || data.model_answer_is_notes) {
            return false;
        }
        if (data.is_current_user_faculty) {
            return true;
        }
        return (
            data.state !== "assigned"
            && data.has_answer !== "hidden"
            && !data.is_exam_condition_active
        );
    }

    get questionInfoSections() {
        const data = this.props.record.data;
        const sections = [];
        const canShowQuestion = (
            data.question
            && data.has_question !== "no"
            && (data.is_current_user_faculty || data.has_question !== "hidden")
        );
        if (canShowQuestion) {
            sections.push({ id: "question", label: "Question", content: data.question });
        }
        if (this.canShowModelAnswer) {
            sections.push({
                id: "model_answer",
                label: "Model Answer",
                content: data.model_answer,
            });
        }
        const notes = data.is_current_user_faculty
            ? (data.model_answer_is_notes ? data.model_answer : "")
            : (data.resource_has_notes !== "no" ? data.resource_notes : "");
        if (notes) {
            sections.push({ id: "notes", label: "Notes", content: notes });
        }
        return sections;
    }

    get canShowQuestionInfo() {
        return this.questionInfoSections.length > 0;
    }

    _onRecordPropsChange(nextProps) {
        if (
            nextProps.record.resModel !== this.props.record.resModel
            || nextProps.record.resId !== this.props.record.resId
        ) {
            this.state.activeFeedbackId = undefined;
        }
        if (
            this._getHideImagesStorageKey(nextProps.record)
            !== this._getHideImagesStorageKey(this.props.record)
        ) {
            this.state.hideImages = this._loadHideImagesPreference(nextProps.record);
        }
    }

    get answerMarkup() {
        if (this.shouldRenderChunkedAnswer && this.answerChunkedHtml) {
            const answerField = this.props.answerField || "answer";
            const originalAnswer = this.props.record.data[answerField] || "";
            const parser = new DOMParser();
            const chunkedDoc = parser.parseFromString(`<div>${this.answerChunkedHtml}</div>`, "text/html");
            const answerRoot = chunkedDoc.body.firstElementChild;
            const originalDoc = parser.parseFromString(`<div>${originalAnswer}</div>`, "text/html");
            const originalImages = Array.from(
                originalDoc.body.firstElementChild?.querySelectorAll("img") || []
            );
            const originalText = originalDoc.body.firstElementChild?.textContent || "";
            if (originalImages.length && !/\[image\]/i.test(originalText)) {
                for (const node of Array.from(answerRoot.querySelectorAll("[data-chunk-id]"))) {
                    if (!/\[image\]/i.test(node.textContent || "")) {
                        continue;
                    }
                    const walker = node.ownerDocument.createTreeWalker(node, NodeFilter.SHOW_TEXT);
                    let textNode = walker.nextNode();
                    while (textNode) {
                        textNode.textContent = textNode.textContent.replace(/\[image\]/gi, "");
                        textNode = walker.nextNode();
                    }
                    if (!node.textContent.trim()) {
                        node.remove();
                    }
                }
            }
            for (const image of answerRoot.querySelectorAll("img")) {
                image.remove();
            }
            if (originalImages.length) {
                const imagesContainer = answerRoot.ownerDocument.createElement("div");
                imagesContainer.className = "aps-ai-feedback-answer-images";
                for (const image of originalImages) {
                    const paragraph = answerRoot.ownerDocument.createElement("p");
                    paragraph.appendChild(image.cloneNode(true));
                    imagesContainer.appendChild(paragraph);
                }
                answerRoot.appendChild(imagesContainer);
            }
            const activeChunkIds = new Set(this.activeChunkIds);
            const toneClass = this.activeFeedbackItem ? this._getToneClass(this.activeFeedbackItem) : "is-info";
            this._openOcrTextSections(answerRoot);
            for (const node of answerRoot.querySelectorAll("[data-chunk-id]")) {
                node.classList.add("aps-ai-answer-chunk");
                node.classList.remove("is-success", "is-error", "is-info");
                if (activeChunkIds.has(node.dataset.chunkId)) {
                    node.classList.add("is-active", toneClass);
                } else {
                    node.classList.remove("is-active");
                }
            }
            return markup(answerRoot?.innerHTML || this.answerChunkedHtml);
        }
        const answerField = this.props.answerField || "answer";
        return markup(this.props.record.data[answerField] || '<p class="text-muted mb-0">No answer supplied.</p>');
    }

    _getHideImagesStorageKey(record) {
        const recordId = record?.resId;
        if (
            !record?.resModel
            || recordId === undefined
            || recordId === null
            || recordId === false
        ) {
            return null;
        }
        return `${HIDE_IMAGES_STORAGE_PREFIX}:${record.resModel}:${recordId}`;
    }

    _loadHideImagesPreference(record = this.props.record) {
        const key = this._getHideImagesStorageKey(record);
        if (!key) {
            return false;
        }
        try {
            return window.localStorage.getItem(key) === "true";
        } catch {
            return false;
        }
    }

    onHideImagesChange(ev) {
        const hideImages = ev.currentTarget.checked;
        this.state.hideImages = hideImages;
        const key = this._getHideImagesStorageKey(this.props.record);
        if (!key) {
            return;
        }
        try {
            window.localStorage.setItem(key, String(hideImages));
        } catch {
            // Keep the current viewer state when browser storage is unavailable.
        }
    }

    get feedbackMarkup() {
        const feedbackHtml = this.props.record.data[this.props.name] || '<p class="text-muted mb-0">No feedback available.</p>';
        if (!this.showAnswer) {
            return markup(feedbackHtml);
        }
        const feedbackByRow = this.tableFeedbackIdByRow;
        if (!Object.keys(feedbackByRow).length) {
            return markup(feedbackHtml);
        }

        const parser = new DOMParser();
        const feedbackDoc = parser.parseFromString(`<div>${feedbackHtml}</div>`, "text/html");
        const feedbackRoot = feedbackDoc.body.firstElementChild;
        const table = feedbackRoot?.querySelector("table");
        const rows = Array.from(table?.rows || []).filter(
            (row) => row.parentElement.tagName !== "THEAD" && row.parentElement.tagName !== "TFOOT"
        );
        for (const [index, row] of rows.entries()) {
            const feedbackId = feedbackByRow[index + 1];
            const item = this.feedbackItems.find((feedbackItem) => feedbackItem.id === feedbackId);
            const firstCell = row.querySelector("th, td");
            if (!item || !firstCell) {
                continue;
            }
            const button = feedbackDoc.createElement("button");
            button.type = "button";
            button.className = `aps-ai-feedback-item ${this._buildItemClass(item)}`;
            button.dataset.feedbackId = feedbackId;
            for (const boldElement of Array.from(firstCell.querySelectorAll("strong, b"))) {
                const parent = boldElement.parentNode;
                while (boldElement.firstChild) {
                    parent.insertBefore(boldElement.firstChild, boldElement);
                }
                boldElement.remove();
            }
            while (firstCell.firstChild) {
                button.appendChild(firstCell.firstChild);
            }
            firstCell.appendChild(button);
        }
        return markup(feedbackRoot?.innerHTML || feedbackHtml);
    }

    _openOcrTextSections(root) {
        for (const details of root?.querySelectorAll("details") || []) {
            const summary = Array.from(details.children).find((child) => child.tagName === "SUMMARY");
            const summaryText = summary?.textContent.replace(/\s+/g, " ").trim().toLowerCase();
            if (summaryText === "ocr text") {
                details.open = true;
            }
        }
    }

    _scrollActiveChunkIntoView() {
        const activeChunk = this.viewerRef.el?.querySelector(".aps-ai-answer-chunk.is-active");
        activeChunk?.scrollIntoView({
            behavior: "smooth",
            block: "nearest",
            inline: "nearest",
        });
    }

    _renderMath() {
        const viewer = this.viewerRef.el;
        if (!this.mathAssetsLoaded || !viewer || !window.renderMathInElement) {
            return;
        }
        try {
            window.renderMathInElement(viewer, {
                delimiters: [
                    { left: "$$", right: "$$", display: true },
                    { left: "$", right: "$", display: false },
                    { left: "\\(", right: "\\)", display: false },
                    { left: "\\[", right: "\\]", display: true },
                ],
                throwOnError: false,
                ignoredTags: ["script", "noscript", "style", "textarea", "pre", "code", "option"],
                ignoredClasses: ["katex", "katex-html"],
            });
        } catch {
            // Preserve the original answer and feedback if math rendering fails.
        }
    }

    onFeedbackClick(ev) {
        const feedbackId = ev.currentTarget.dataset.feedbackId;
        this.shouldScrollActiveChunkIntoView = true;
        this.state.activeFeedbackId = feedbackId === this.currentFeedbackId ? null : feedbackId;
    }

    onFeedbackTableClick(ev) {
        const target = ev.target?.closest ? ev.target : ev.target?.parentElement;
        const button = target?.closest("button.aps-ai-feedback-item[data-feedback-id]");
        if (!button || !ev.currentTarget.contains(button)) {
            return;
        }
        this.onFeedbackClick({ currentTarget: button });
    }

    onQuestionInfoClick() {
        this.state.questionInfoDialogOpen = !this.state.questionInfoDialogOpen;
    }

    onQuestionInfoDialogClose() {
        this.state.questionInfoDialogOpen = false;
    }
}

export const submissionFeedbackViewerField = {
    component: SubmissionFeedbackViewer,
    supportedTypes: ["html"],
    extractProps({ options }) {
        return {
            answerField: options.answer_field || "answer",
            showAnswer: options.show_answer !== false,
        };
    },
};

registry.category("fields").add("submission_feedback_viewer", submissionFeedbackViewerField);