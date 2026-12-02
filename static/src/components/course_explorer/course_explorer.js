import { Component, useState, onWillStart, onMounted, onPatched, onWillUnmount, useRef, markup } from "@odoo/owl";
import { useService } from "@web/core/utils/hooks";
import { Dialog } from "@web/core/dialog/dialog";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { ImageViewerDialog } from "@aui_enhancements/js/image_viewer_dialog";
import { getColorForPercent } from "@aps_sis/js/utils/color_utils";
import { PercentPie } from "@aps_sis/components/percent_pie/percent_pie";
import { QuizProgressBar } from "@aps_sis/components/quiz_progress_bar/quiz_progress_bar";
import { ResourceLinkButtons } from "@aps_sis/components/resource_link_buttons/resource_link_buttons";

const STORAGE_KEY = "aps_course_explorer";
const TABLE_PREVIEW_LIMIT = 5;
const TERM_FILTER_NUMBERS = Array.from({ length: 8 }, (_, index) => String(index + 1));
const DEFAULT_TERM_FILTER_COLOR = "#6c757d";

export class CourseExplorerAssessmentPreviewDialog extends Component {
    static template = "aps_sis.CourseExplorerAssessmentPreviewDialog";
    static components = { Dialog };
    static props = {
        resourceId: { type: Number },
        assessmentName: { type: String },
        onContinue: { type: Function },
        onOpen: { type: Function },
        close: { type: Function },
    };

    setup() {
        this.orm = useService("orm");
        this.state = useState({
            loading: true,
            question: "",
            error: "",
            continuing: false,
        });

        onMounted(() => this.loadQuestionPreview());
    }

    async loadQuestionPreview() {
        try {
            const preview = await this.orm.call(
                "aps.resources",
                "get_course_explorer_assessment_preview",
                [this.props.resourceId],
            );
            if (preview.action) {
                this.props.close();
                await this.props.onOpen(preview.action);
                return;
            }
            this.state.question = preview.question || "";
        } catch (error) {
            console.error("CourseExplorer: failed to load assessment preview", error);
            this.state.error = error.message || "Unable to load the question preview.";
        } finally {
            this.state.loading = false;
        }
    }

    get questionMarkup() {
        return this.state.question ? markup(this.state.question) : "";
    }

    onCancel() {
        this.props.close();
    }

    async onContinue() {
        if (this.state.continuing) {
            return;
        }
        this.state.continuing = true;
        this.props.close();
        await this.props.onContinue();
    }
}

// ─── Recursive tree node sub-component ────────────────────────────────

export class CourseExplorerTreeNode extends Component {
    static template = "aps_sis.CourseExplorerTreeNode";
    static props = {
        node: { type: Object },
        showTerms: { type: Boolean },
        activeSectionId: { type: Number, optional: true },
        depth: { type: Number },
        expandedIds: { type: Object },
        onToggle: { type: Function },
        onNavigate: { type: Function },
        onQuizNavigate: { type: Function, optional: true },
    };
    static components = {}; // self-referential; set after class def

    get isExpanded() {
        // expandedIds may be an array (reactive) or a Set
        const ids = this.props.expandedIds;
        return ids.has
            ? ids.has(this.props.node.id)
            : ids.includes(this.props.node.id);
    }

    get isActive() {
        // Highlight this node if the active section belongs to it
        // (i.e., the active section is in this node's subtree)
        const highlightIds = this.props.node.highlightIds;
        if (highlightIds && this.props.activeSectionId) {
            // highlightIds may be a Set or an array (JSON-serialized)
            const check = highlightIds.has
                ? highlightIds.has(this.props.activeSectionId)
                : highlightIds.includes(this.props.activeSectionId);
            if (check) return true;
        }
        const sectionId = this.props.node.sectionId || this.props.node.id;
        return sectionId === this.props.activeSectionId;
    }

    get hasChildren() {
        return this.props.node.has_children;
    }

    get indentStyle() {
        return `padding-left: ${this.props.depth * 20}px`;
    }

    get scorePercent() {
        return Math.round(this.props.node.avgWeightedResult || 0);
    }

    get quizScorePercent() {
        return Math.round(this.props.node.quizAvgWeightedResult || 0);
    }

    get otherScorePercent() {
        return Math.round(this.props.node.otherAvgWeightedResult || 0);
    }

    get quizScoreColor() {
        return this.props.node.hasQuizScore
            ? getColorForPercent(this.props.node.quizAvgWeightedResult)
            : '#d3d3d3';
    }

    get otherScoreColor() {
        return this.props.node.hasOtherScore
            ? getColorForPercent(this.props.node.otherAvgWeightedResult)
            : '#d3d3d3';
    }

    get progressPercent() {
        return Math.round(this.props.node.progress || 0);
    }

    get resourceProgressPercent() {
        const manualProgress = this.props.node.manualProgress || 0;
        const manualProgressMax = this.props.node.manualProgressMax ?? 100;
        return manualProgressMax > 0
            ? Math.round((manualProgress / manualProgressMax) * 100)
            : 0;
    }

    get quizProgressPercent() {
        return Math.round(this.props.node.quizCompletionPercent || 0);
    }

    get hasQuizProgress() {
        return (this.props.node.quizQuestionCount || 0) > 0;
    }

    onToggleClick(ev) {
        ev.stopPropagation();
        this.props.onToggle(this.props.node.id);
    }

    onNodeClick(ev) {
        ev.preventDefault();
        const sectionId = this.props.node.sectionId || this.props.node.id;
        this.props.onNavigate(sectionId);
    }

    onQuizClick(ev) {
        if (!this.props.node.hasQuizzes) {
            return;
        }
        ev.preventDefault();
        ev.stopPropagation();
        const sectionId = this.props.node.sectionId || this.props.node.id;
        if (this.props.onQuizNavigate) {
            this.props.onQuizNavigate(sectionId);
        }
    }
}
CourseExplorerTreeNode.components = { CourseExplorerTreeNode, PercentPie };

// ─── Main course explorer client-action component ─────────────────────

export class CourseExplorer extends Component {
    static template = "aps_sis.CourseExplorer";
    static components = { CourseExplorerTreeNode, PercentPie, QuizProgressBar, ResourceLinkButtons };
    static props = {
        action: { type: Object, optional: true },
        actionId: { type: Number, optional: true },
        className: { type: String, optional: true },
        updateActionState: { type: Function, optional: true },
        globalState: { type: Object, optional: true },
    };

    setup() {
        this.orm = useService("orm");
        this.dialog = useService("dialog");
        this.action = useService("action");
        this.contentRef = useRef("contentPane");

        this._boundOnScroll = this._onScroll.bind(this);
        this._boundOnScrollDetect = this._onScrollDetect.bind(this);
        this._boundOnContentClick = this._onContentClick.bind(this);
        this._mathRenderVersion = 0;
        this._lastRenderedMathVersion = -1;
        this._renderMathRaf = 0;
        this._loadDataRequestId = 0;
        this._loadCohortsRequestId = 0;
        this._loadTermBadgesRequestId = 0;
        this._contentObserver = null;
        this._contentObserverRoot = null;
        this._scrollAnchorCleanup = null;
        this._tooltipCells = new WeakSet();
        this._programmaticSectionId = 0;
        this._programmaticSectionTimer = null;
        this._urlStateTimer = null;
        this._urlStateUpdateDelay = 180;
        this._pendingUrlTarget = this._readUrlTarget();
        this._bookmarkScrollTarget = null;
        this._bookmarkScrollRetryPending = false;
        this._bookmarkScrollRetryCount = 0;
        this._hasUrlSectionTarget = Boolean(this._pendingUrlTarget.sectionId);

        const saved = this._loadStorage();
        this._assessmentTargetSectionId = this._pendingUrlTarget.assessmentSectionId;
        const savedSubjectId = this._toPositiveId(saved.selectedSubjectId);
        const urlSubjectId = this._pendingUrlTarget.subjectId;
        const subjectChanged = Boolean(
            urlSubjectId && urlSubjectId !== savedSubjectId,
        );

        this.state = useState({
            loading: false,
            subjects: [],
            cohorts: [],
            selectedSubjectId: urlSubjectId || savedSubjectId || false,
            selectedCohortId: "",
            filterExpanded: false,
            termFilters: TERM_FILTER_NUMBERS.map((number) => ({
                number,
                name: `Term ${number}`,
                color: DEFAULT_TERM_FILTER_COLOR,
            })),
            selectedTermNumbers: this._restoreSelectedTermNumbers(
                saved.selectedTermNumbers,
            ),
            showTerms: saved.showTerms !== false,
            tree: [],
            contentSections: [],
            resourceToc: [],
            activeHeadingId: "",
            resourceTocCollapsed: saved.resourceTocCollapsed === true,
            contentVersion: 0,
            expandedQuizSections: [],
            expandedAssessmentSections: [],
            activeSectionId: this._pendingUrlTarget.sectionId
                || (subjectChanged ? 0 : saved.activeSectionId || 0),
            sidebarCollapsed: saved.sidebarCollapsed || false,
            isManager: false,
        });

        // Expanded node IDs tracked reactively as an array (for OWL reactivity)
        // Per-subject expanded state: { [subjectId]: [nodeId, ...] }
        this._expandedBySubject = saved.expandedBySubject || {};
        const subjectExpanded = this.state.selectedSubjectId
            ? this._expandedBySubject[this.state.selectedSubjectId] || []
            : [];
        this.state.expandedNodeIds = subjectExpanded;
        this._expandedIds = new Set(subjectExpanded);
        // Debounce timer for scroll persistence
        this._scrollTimer = null;
        // IntersectionObserver reference
        this._observer = null;

        onWillStart(async () => {
            const startedAt = performance.now();
            this.state.isManager = await user.hasGroup("aps_sis.group_aps_manager");
            console.info(
                "Course Explorer: group check completed in %dms",
                Math.round(performance.now() - startedAt),
            );
            const subjectsStartedAt = performance.now();
            await this._loadSubjects();
            await Promise.all([this._loadCohorts(), this._loadTermFilters()]);
            console.info(
                "Course Explorer: subjects loaded in %dms (%d subjects)",
                Math.round(performance.now() - subjectsStartedAt),
                this.state.subjects.length,
            );
            await this._loadData();
            console.info(
                "Course Explorer: initial load completed in %dms",
                Math.round(performance.now() - startedAt),
            );
        });

        onMounted(() => {
            const startedAt = performance.now();
            if (!this._hasUrlSectionTarget) {
                this._restoreScroll();
            }
            this._setupScrollObserver();
            this._setupContentObserver();
            this._setupScrollListener();
            this._setupImageClickHandler();
            this._renderEmbeddedVideos();
            this._scanResourceToc();
            this._renderMathIfNeeded();
            this._setupTooltips();
            console.info(
                "Course Explorer: mounted DOM enhancements in %dms",
                Math.round(performance.now() - startedAt),
            );
        });

        onPatched(() => {
            this._renderMathIfNeeded();
            this._setupTooltipsIfNeeded();
            this._setupScrollObserver();
            this._setupContentObserver();
            this._setupScrollListener();
            this._setupImageClickHandler();
            this._renderEmbeddedVideos();
            this._scanResourceToc();
        });

        onWillUnmount(() => {
            if (this._programmaticSectionTimer) {
                clearTimeout(this._programmaticSectionTimer);
            }
            if (this._scrollTimer) {
                clearTimeout(this._scrollTimer);
            }
            if (this._urlStateTimer) {
                clearTimeout(this._urlStateTimer);
            }
            if (this._renderMathRaf) {
                cancelAnimationFrame(this._renderMathRaf);
                this._renderMathRaf = 0;
            }
            this._cancelBookmarkScroll("component unmounted");
            const el = this.contentRef.el;
            if (el) {
                el.removeEventListener("scroll", this._boundOnScroll);
                el.removeEventListener("scroll", this._boundOnScrollDetect);
                el.removeEventListener("click", this._boundOnContentClick);
            }
            this._contentObserver?.disconnect();
            this._contentObserver = null;
            this._contentObserverRoot = null;
        });
    }

    // ── LocalStorage helpers ─────────────────────────────────────────

    _loadStorage() {
        try {
            const raw = localStorage.getItem(STORAGE_KEY);
            return raw ? JSON.parse(raw) : {};
        } catch {
            return {};
        }
    }

    _restoreSelectedTermNumbers(savedTermNumbers) {
        if (!Array.isArray(savedTermNumbers)) {
            return [...TERM_FILTER_NUMBERS];
        }
        return TERM_FILTER_NUMBERS.filter((number) => savedTermNumbers.includes(number));
    }

    _toPositiveId(value) {
        const id = Number(value);
        return Number.isSafeInteger(id) && id > 0 ? id : 0;
    }

    _readUrlTarget() {
        const actionParams = this.props.action?.params || {};
        const queryParams = new URLSearchParams(window.location.search);
        const target = {
            subjectId: this._toPositiveId(queryParams.get("ce_subject"))
                || this._toPositiveId(actionParams.ce_subject),
            sectionId: this._toPositiveId(queryParams.get("ce_section"))
                || this._toPositiveId(actionParams.ce_section),
            assessmentSectionId: this._toPositiveId(queryParams.get("ce_assessment"))
                || this._toPositiveId(actionParams.ce_assessment),
            headingId: queryParams.get("ce_heading")?.trim()
                || (typeof actionParams.ce_heading === "string"
                    ? actionParams.ce_heading.trim()
                    : ""),
        };
        console.info("Course Explorer: URL target parsed", target);
        return target;
    }

    _updateUrlState({ immediate = false } = {}) {
        if (
            !this.props.updateActionState
            || this._pendingUrlTarget?.sectionId
            || this._programmaticSectionId
        ) {
            return;
        }
        if (this._urlStateTimer) {
            clearTimeout(this._urlStateTimer);
            this._urlStateTimer = null;
        }
        const update = () => {
            this._urlStateTimer = null;
            if (this._pendingUrlTarget?.sectionId || this._programmaticSectionId) return;
            const state = {
                ce_subject: this.state.selectedSubjectId || false,
                ce_section: this.state.activeSectionId || false,
                ce_assessment: this._assessmentTargetSectionId || false,
                ce_heading: this.state.resourceToc.some(
                    (entry) => entry.id === this.state.activeHeadingId
                        && entry.sectionId === this.state.activeSectionId,
                ) ? this.state.activeHeadingId : false,
            };
            const previous = this._lastUrlState || {};
            if (Object.keys(state).every((key) => state[key] === previous[key])) {
                return;
            }
            this._lastUrlState = state;
            this.props.updateActionState(state);
        };
        if (immediate) {
            update();
        } else {
            this._urlStateTimer = setTimeout(update, this._urlStateUpdateDelay);
        }
    }

    _restorePendingUrlTarget() {
        const pendingTarget = this._pendingUrlTarget;
        const retry = !pendingTarget
            && this._bookmarkScrollRetryPending
            && this._bookmarkScrollTarget;
        const requested = pendingTarget || (retry ? this._bookmarkScrollTarget : null);
        if (!requested || !requested.sectionId || this.state.loading) return;
        if (!this.state.contentVersion) return;
        const section = this.visibleContentSections.find(
            (candidate) => candidate.id === requested.sectionId,
        );
        if (!section) {
            if (pendingTarget) {
                this._pendingUrlTarget = null;
                this._updateUrlState({ immediate: true });
            } else {
                this._cancelBookmarkScroll("bookmark section not found");
            }
            return;
        }
        if (!section.htmlLoaded && (pendingTarget || requested.headingId)) {
            if (pendingTarget) {
                this._loadSectionContent([section.id]);
            }
            return;
        }

        const root = this.contentRef.el;
        const tocEntry = requested.headingId
            ? this.state.resourceToc.find(
                (entry) => entry.id === requested.headingId
                    && entry.sectionId === requested.sectionId,
            )
            : null;
        const assessmentTarget = requested.assessmentSectionId === requested.sectionId
            ? root?.querySelector(`#ce-assessment-${requested.sectionId}`)
            : null;
        const target = assessmentTarget || (tocEntry
            ? root?.querySelector(`#${CSS.escape(tocEntry.id)}`)
            : root?.querySelector(`#ce-section-${requested.sectionId}`));
        const sectionTarget = root?.querySelector(`#ce-section-${requested.sectionId}`);
        if (!target && !sectionTarget) return;

        if (pendingTarget) {
            this._pendingUrlTarget = null;
            this._bookmarkScrollTarget = {
                sectionId: requested.sectionId,
                headingId: requested.headingId,
                assessmentSectionId: assessmentTarget
                    ? requested.assessmentSectionId
                    : 0,
            };
            this._bookmarkScrollRetryCount = 0;
            this.state.activeSectionId = requested.sectionId;
            this.state.activeHeadingId = tocEntry && target && !assessmentTarget
                ? tocEntry.id
                : "";
            this._assessmentTargetSectionId = assessmentTarget
                ? requested.assessmentSectionId
                : 0;
            this._updateUrlState({ immediate: true });
        }
        this._bookmarkScrollRetryPending = false;
        this._holdProgrammaticSection(requested.sectionId);
        if (retry) {
            this._bookmarkScrollRetryCount++;
        }
        this._scrollToTarget(target || sectionTarget, {
            retry: Boolean(retry),
            retryCount: this._bookmarkScrollRetryCount,
            navigation: !requested.headingId,
        });
        if (pendingTarget) {
            this._saveStorage();
        }
    }

    _saveStorage() {
        try {
            if (this.state.selectedSubjectId) {
                this._expandedBySubject[this.state.selectedSubjectId] = [...this._expandedIds];
            }
            const data = {
                expandedBySubject: this._expandedBySubject,
                expandedNodeIds: [...this._expandedIds],
                selectedSubjectId: this.state.selectedSubjectId,
                activeSectionId: this.state.activeSectionId,
                sidebarCollapsed: this.state.sidebarCollapsed,
                resourceTocCollapsed: this.state.resourceTocCollapsed,
                showTerms: this.state.showTerms,
                selectedTermNumbers: this.state.selectedTermNumbers,
                scrollPosition: this.contentRef.el
                    ? this.contentRef.el.scrollTop
                    : 0,
            };
            localStorage.setItem(STORAGE_KEY, JSON.stringify(data));
        } catch {
            /* quota exceeded */
        }
    }

    _restoreScroll() {
        const el = this.contentRef.el;
        if (!el) return;
        const saved = this._loadStorage();
        if (saved.scrollPosition) {
            // Use rAF to ensure DOM is ready
            requestAnimationFrame(() => {
                el.scrollTop = saved.scrollPosition;
            });
        }
    }

    _renderMath() {
        const el = this.contentRef.el;
        if (!el || !window.renderMathInElement) return;
        try {
            const bodies = Array.from(el.querySelectorAll(".ce_section_body"));
            const options = {
                delimiters: [
                    { left: "$$", right: "$$", display: true },
                    { left: "$", right: "$", display: false },
                    { left: "\\(", right: "\\)", display: false },
                    { left: "\\[", right: "\\]", display: true },
                ],
                throwOnError: false,
                ignoredTags: ["script", "noscript", "style", "textarea", "pre", "code", "option"],
                ignoredClasses: ["katex", "katex-html"],
            };
            bodies.forEach((body) => {
                window.renderMathInElement(body, options);
            });
        } catch {
            // Ignore math rendering failures and keep content visible.
        }
    }

    _renderEmbeddedVideos() {
        const root = this.contentRef.el;
        if (!root) return;
        for (const placeholder of root.querySelectorAll(
            '.ce_section_body [data-embedded="video"]'
        )) {
            // Keep the editor's wrapper in place.  It is important for videos
            // inside Bootstrap columns/tables because the wrapper carries the
            // width of the column and prevents the iframe from being laid out
            // against the full content pane.
            if (placeholder.querySelector('iframe')) continue;
            let props;
            try {
                props = JSON.parse(placeholder.dataset.embeddedProps || '{}');
            } catch {
                continue;
            }
            if (props.platform !== 'youtube' || !props.videoId) continue;

            const iframe = document.createElement('iframe');
            const params = new URLSearchParams({
                rel: props.params?.rel ? '1' : '0',
                autoplay: props.params?.autoplay ? '1' : '0',
            });
            iframe.src = `https://www.youtube.com/embed/${encodeURIComponent(props.videoId)}?${params}`;
            iframe.title = 'YouTube video';
            iframe.setAttribute('allow', 'accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share');
            iframe.setAttribute('allowfullscreen', '');
            placeholder.classList.add('ce_embedded_video');
            placeholder.replaceChildren(iframe);
        }
    }

    _scanResourceToc() {
        const root = this.contentRef.el;
        if (!root) return;
        const entries = [];
        const usedIds = new Set(
            Array.from(root.querySelectorAll("[id]"), (element) => element.id),
        );
        for (const section of root.querySelectorAll('.ce_content_section')) {
            const sectionId = Number(section.dataset.resourceId);
            const duplicateCounts = new Map();
            for (const heading of section.querySelectorAll(
                '.ce_section_body h1, .ce_section_body h2, .ce_section_body h3, .ce_section_body h4, .ce_section_body h5, .ce_section_body h6'
            )) {
                const text = heading.textContent.trim();
                const tocText = text.replace(
                    /\s*(?:\(\s*p\d+(?:(?:\s*,\s*p|\s*[-\u2013\u2014]\s*p)\d+)*\s*\)|\[\s*p\d+(?:(?:\s*,\s*p|\s*[-\u2013\u2014]\s*p)\d+)*\s*\])\s*$/i,
                    "",
                ).trim();
                if (!text) continue;
                if (!heading.id) {
                    const slug = text.normalize("NFKD")
                        .replace(/[\u0300-\u036f]/g, "")
                        .toLowerCase()
                        .replace(/[^a-z0-9]+/g, "-")
                        .replace(/^-|-$/g, "") || "heading";
                    const count = (duplicateCounts.get(slug) || 0) + 1;
                    duplicateCounts.set(slug, count);
                    const baseId = `ce-heading-${sectionId}-${slug}`;
                    let generatedId = count === 1 ? baseId : `${baseId}-${count}`;
                    let collisionIndex = count;
                    while (usedIds.has(generatedId)) {
                        collisionIndex++;
                        generatedId = `${baseId}-${collisionIndex}`;
                    }
                    heading.id = generatedId;
                    usedIds.add(generatedId);
                }
                entries.push({
                    id: heading.id,
                    text: tocText || text,
                    level: Number(heading.tagName.substring(1)),
                    sectionId,
                });
            }
        }
        const unchanged = entries.length === this.state.resourceToc.length
            && entries.every((entry, index) => {
                const previous = this.state.resourceToc[index];
                return previous
                    && previous.id === entry.id
                    && previous.text === entry.text
                    && previous.level === entry.level
                    && previous.sectionId === entry.sectionId;
            });
        if (!unchanged) {
            this.state.resourceToc = entries;
        }
        this._updateActiveHeading();
        this._restorePendingUrlTarget();
    }

    _updateActiveHeading() {
        const root = this.contentRef.el;
        if (
            !root
            || !this.state.resourceToc.length
            || this._programmaticSectionId
            || this._bookmarkScrollTarget
        ) {
            return;
        }
        const threshold = root.getBoundingClientRect().top + 48;
        let active = this.state.resourceToc[0].id;
        for (const entry of this.state.resourceToc) {
            const heading = root.querySelector(`#${CSS.escape(entry.id)}`);
            if (heading && heading.getBoundingClientRect().top <= threshold) {
                active = entry.id;
            }
        }
        if (active !== this.state.activeHeadingId) {
            this.state.activeHeadingId = active;
            this._updateUrlState();
        }
    }

    onResourceTocClick(ev, entry) {
        ev.preventDefault();
        const root = this.contentRef.el;
        const heading = root?.querySelector(`#${CSS.escape(entry.id)}`);
        if (!heading) return;
        this._cancelBookmarkScroll("resource contents navigation");
        this._assessmentTargetSectionId = 0;
        this.state.activeHeadingId = entry.id;
        this.state.activeSectionId = entry.sectionId;
        this._updateUrlState({ immediate: true });
        this._holdProgrammaticSection(entry.sectionId);
        heading.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }

    toggleResourceToc() {
        this.state.resourceTocCollapsed = !this.state.resourceTocCollapsed;
        this._saveStorage();
    }

    _renderMathIfNeeded() {
        if (this._lastRenderedMathVersion === this._mathRenderVersion) {
            return;
        }
        if (this._renderMathRaf) {
            cancelAnimationFrame(this._renderMathRaf);
            this._renderMathRaf = 0;
        }
        const targetVersion = this._mathRenderVersion;
        this._renderMathRaf = requestAnimationFrame(() => {
            this._renderMathRaf = 0;
            if (this._lastRenderedMathVersion === targetVersion) {
                return;
            }
            this._lastRenderedMathVersion = targetVersion;
            this._renderMath();
        });
    }

    // ── Data loading ─────────────────────────────────────────────────

    isAssessmentRowsExpanded(sectionId) {
        return this.state.expandedAssessmentSections.includes(sectionId);
    }

    isQuizRowsExpanded(sectionId) {
        return this.state.expandedQuizSections.includes(sectionId);
    }

    getVisibleQuizRows(section) {
        return this.isQuizRowsExpanded(section.id)
            ? section.quizMasteryRows
            : section.quizMasteryRows.slice(0, TABLE_PREVIEW_LIMIT);
    }

    toggleQuizRows(sectionId) {
        const expandedSections = this.state.expandedQuizSections;
        this.state.expandedQuizSections = this.isQuizRowsExpanded(sectionId)
            ? expandedSections.filter((id) => id !== sectionId)
            : [...expandedSections, sectionId];
    }

    getVisibleAssessmentRows(section) {
        return this.isAssessmentRowsExpanded(section.id)
            ? section.assessmentRows
            : section.assessmentRows.slice(0, TABLE_PREVIEW_LIMIT);
    }

    toggleAssessmentRows(sectionId) {
        const expandedSections = this.state.expandedAssessmentSections;
        this.state.expandedAssessmentSections = this.isAssessmentRowsExpanded(sectionId)
            ? expandedSections.filter((id) => id !== sectionId)
            : [...expandedSections, sectionId];
    }

    async _loadSubjects() {
        this.state.subjects = await this.orm.call(
            "aps.resources",
            "get_course_explorer_subjects",
            [],
        );
        const availableSubjectIds = new Set(
            this.state.subjects.map((subject) => subject.id),
        );
        if (
            this._pendingUrlTarget?.subjectId
            && !availableSubjectIds.has(this._pendingUrlTarget.subjectId)
        ) {
            this._pendingUrlTarget.subjectId = 0;
        }
        if (
            this.state.selectedSubjectId
            && !availableSubjectIds.has(this.state.selectedSubjectId)
        ) {
            const savedSubjectId = this._toPositiveId(
                this._loadStorage().selectedSubjectId,
            );
            this.state.selectedSubjectId = availableSubjectIds.has(savedSubjectId)
                ? savedSubjectId
                : false;
        }
        if (!this.state.selectedSubjectId && this.state.sidebarCollapsed) {
            this.state.sidebarCollapsed = false;
            this._saveStorage();
        }
    }

    async _loadCohorts() {
        const requestId = ++this._loadCohortsRequestId;
        const subjectId = this.state.selectedSubjectId;
        if (!subjectId) {
            this.state.cohorts = [];
            this.state.selectedCohortId = "";
            return;
        }
        const cohorts = await this.orm.call(
            "aps.resources",
            "get_hierarchy_cohorts",
            [subjectId],
        );
        if (
            requestId !== this._loadCohortsRequestId
            || subjectId !== this.state.selectedSubjectId
        ) {
            return;
        }
        this.state.cohorts = cohorts || [];
        if (!this.state.cohorts.some(
            (cohort) => cohort.id === this.state.selectedCohortId,
        )) {
            this.state.selectedCohortId = "";
        }
    }

    async _loadTermFilters() {
        const tags = await this.orm.call(
            "aps.resources",
            "get_hierarchy_tags",
            [],
        );
        const colorsByTerm = new Map();
        for (const tag of tags || []) {
            const match = (tag.name || "").trim().match(/^Term\s+([1-8])$/);
            if (match && !colorsByTerm.has(match[1])) {
                colorsByTerm.set(match[1], tag.color_hex || DEFAULT_TERM_FILTER_COLOR);
            }
        }
        this.state.termFilters = TERM_FILTER_NUMBERS.map((number) => ({
            number,
            name: `Term ${number}`,
            color: colorsByTerm.get(number) || DEFAULT_TERM_FILTER_COLOR,
        }));
    }

    termFilterStyle(term) {
        if (this.state.selectedTermNumbers.includes(term.number)) {
            return `background-color: ${term.color}; border-color: ${term.color}; color: #fff;`;
        }
        return `background-color: transparent; border-color: ${term.color}; color: ${term.color};`;
    }

    toggleTermFilter(termNumber) {
        const selected = new Set(this.state.selectedTermNumbers);
        if (selected.has(termNumber)) {
            selected.delete(termNumber);
        } else {
            selected.add(termNumber);
        }
        this.state.selectedTermNumbers = TERM_FILTER_NUMBERS.filter(
            (number) => selected.has(number),
        );
        this._saveStorage();
    }

    onShowTermsChange(ev) {
        this.state.showTerms = ev.target.checked;
        this._saveStorage();
    }

    async _loadTermBadges() {
        const requestId = ++this._loadTermBadgesRequestId;
        const subjectId = this.state.selectedSubjectId;
        if (!subjectId) {
            return;
        }
        const cohort = this.state.cohorts.find(
            (item) => item.id === this.state.selectedCohortId,
        );
        const badges = await this.orm.call(
            "aps.resources",
            "get_course_explorer_term_badges",
            [
                subjectId,
                cohort?.level_id || false,
                cohort?.academic_year_id || false,
            ],
        );
        if (
            requestId !== this._loadTermBadgesRequestId
            || subjectId !== this.state.selectedSubjectId
        ) {
            return;
        }
        const badgesByResource = new Map(
            badges.map((resource) => [resource.id, resource.termBadges]),
        );
        this._applyTermBadges(this.state.tree, badgesByResource);
    }

    _applyTermBadges(nodes, badgesByResource) {
        for (const node of nodes) {
            node.termBadges = badgesByResource.get(node.id) || [];
            this._applyTermBadges(node.children || [], badgesByResource);
        }
    }

    async _loadData() {
        this._stopScrollAnchor("course data reloaded");
        const requestId = ++this._loadDataRequestId;
        // Don't load data if no subject is selected
        if (!this.state.selectedSubjectId) {
            this.state.tree = [];
            this.state.contentSections = [];
            this.state.resourceToc = [];
            this.state.activeHeadingId = "";
            this.state.activeSectionId = 0;
            this.state.contentVersion++;
            return;
        }
        this.state.loading = true;
        try {
            const startedAt = performance.now();
            const result = await this.orm.call(
                "aps.resources",
                "get_course_explorer_data",
                [this.state.selectedSubjectId, false],
            );
            console.info(
                "Course Explorer: data RPC completed in %dms",
                Math.round(performance.now() - startedAt),
            );

            const contentSections = result.contentSections || [];
            const quizIds = [...new Set(
                contentSections
                    .flatMap((section) => section.quizzes || [])
                    .map((quiz) => quiz.quizId)
                    .filter((quizId) => Number.isInteger(quizId) && quizId > 0),
            )];
            let progressSummaries = {};
            if (quizIds.length) {
                try {
                    progressSummaries = await this.orm.call(
                        "quiz.quiz",
                        "get_student_progress_summaries",
                        [quizIds],
                    ) || {};
                } catch (err) {
                    console.warn(
                        "Course Explorer: quiz mastery summaries unavailable; using task statistics",
                        err,
                    );
                }
            }
            if (requestId !== this._loadDataRequestId) {
                return;
            }
            this.state.tree = result.tree || [];
            // Wrap HTML content in Markup so t-out renders it as HTML
            this.state.contentSections = contentSections.map((sec) => {
                const quizzes = (sec.quizzes || []).map((quiz) => ({
                    ...quiz,
                    progressSummary: quiz.quizId
                        ? progressSummaries[String(quiz.quizId)] || false
                        : false,
                }));
                const quizMasteryRows = quizzes.filter(
                    (quiz) => quiz.progressSummary?.progress_text,
                );
                const assessmentRows = quizzes
                    .filter((quiz) => !quiz.progressSummary?.progress_text)
                    .sort(
                        (left, right) =>
                            Number(left.outOfMarks || 0) - Number(right.outOfMarks || 0),
                    );
                const scoredAssessmentRows = assessmentRows.filter(
                    (assessment) => Number(assessment.attempts) > 0
                        && assessment.weightedResult !== false
                        && assessment.weightedResult !== null
                        && assessment.weightedResult !== undefined
                        && Number.isFinite(Number(assessment.weightedResult)),
                );
                const assessmentAverageScore = scoredAssessmentRows.length
                    ? Math.round(
                        scoredAssessmentRows.reduce(
                            (total, assessment) => total + Number(assessment.weightedResult),
                            0,
                        ) / scoredAssessmentRows.length * 10,
                    ) / 10
                    : false;

                return {
                    ...sec,
                    html: markup('<span class="d-none"></span>'),
                    htmlLoaded: false,
                    htmlLoading: false,
                    htmlLoadError: false,
                    quizzes,
                    quizMasteryRows,
                    assessmentRows,
                    assessmentCompletedCount: assessmentRows.filter(
                        (assessment) => Number(assessment.attempts) > 0,
                    ).length,
                    assessmentScoredCount: scoredAssessmentRows.length,
                    assessmentAverageScore,
                    hasNewQuizCategories: quizMasteryRows.some(
                        (quiz) => quiz.progressSummary.student_attempt_threshold !== 1,
                    ),
                };
            });
            this.state.resourceToc = [];
            this.state.activeHeadingId = "";
            this.state.contentVersion++;
            this._mathRenderVersion++;
            this.state.activeSectionId = 0;
            // Fetch student progress data
            await this._loadProgressData(requestId);
        } catch (err) {
            console.error("CourseExplorer: failed to load data", err);
            this.state.tree = [];
            this.state.contentSections = [];
            this.state.resourceToc = [];
            this.state.activeHeadingId = "";
        } finally {
            if (requestId === this._loadDataRequestId) {
                this.state.loading = false;
            }
        }
    }

    async _loadSectionContent(sectionIds) {
        const requestId = this._loadDataRequestId;
        const requestedIds = new Set(sectionIds);
        const sections = this.state.contentSections.filter(
            (section) => requestedIds.has(section.id)
                && !section.htmlLoaded
                && !section.htmlLoading,
        );
        if (!sections.length) return;

        const loadingIds = new Set(sections.map((section) => section.id));
        for (const section of sections) {
            section.htmlLoading = true;
            section.htmlLoadError = false;
        }

        try {
            const contentById = await this.orm.call(
                "aps.resources",
                "get_course_explorer_section_content",
                [this.state.selectedSubjectId, [...loadingIds]],
            ) || {};
            if (requestId !== this._loadDataRequestId) return;

            const missingIds = sections
                .filter((section) => !Object.prototype.hasOwnProperty.call(
                    contentById,
                    String(section.id),
                ))
                .map((section) => section.id);
            if (missingIds.length) {
                throw new Error(
                    `Course Explorer content response omitted resource IDs: ${missingIds.join(", ")}`,
                );
            }

            this.state.contentSections = this.state.contentSections.map((section) => {
                if (!loadingIds.has(section.id)) return section;
                const html = contentById[String(section.id)];
                return {
                    ...section,
                    html: html ? markup(html) : "",
                    htmlLoaded: true,
                    htmlLoading: false,
                    htmlLoadError: false,
                };
            });
            if (this._bookmarkScrollTarget) {
                this._bookmarkScrollRetryPending = true;
                console.info("Course Explorer: scroll retry scheduled after content loaded", {
                    targetSectionId: this._bookmarkScrollTarget.sectionId,
                    loadedSectionIds: [...loadingIds],
                });
            }
            this._mathRenderVersion++;
        } catch (err) {
            if (requestId !== this._loadDataRequestId) return;
            console.error("CourseExplorer: failed to load section content", err);
            this.state.contentSections = this.state.contentSections.map((section) => (
                loadingIds.has(section.id)
                    ? { ...section, htmlLoading: false, htmlLoadError: true }
                    : section
            ));
        }
    }

    async _loadProgressData(requestId = this._loadDataRequestId) {
        try {
            const startedAt = performance.now();
            // Current user's partner ID is available directly from the user service
            const partnerId = user.partnerId;
            if (!partnerId) {
                console.info("Course Explorer: progress skipped; no partner ID");
                return;
            }
            const progressData = await this.orm.call(
                "aps.resources",
                "get_course_explorer_progress",
                [partnerId],
            );
            console.info(
                "Course Explorer: progress RPC completed in %dms (%d resources)",
                Math.round(performance.now() - startedAt),
                Object.keys(progressData || {}).length,
            );
            if (requestId !== this._loadDataRequestId) {
                return;
            }
            const applyStartedAt = performance.now();
            // Apply progress to tree nodes
            this._applyProgressToTree(this.state.tree, progressData);
            // Apply progress to content sections (hasCheckbox for visible sections)
            this.state.contentSections = this.state.contentSections.map((sec) => {
                const pd = progressData[sec.id];
                return {
                    ...sec,
                    hasCheckbox: !sec.headingOnly && sec.visible && !!pd,
                    checked: pd ? pd.submissionState === "submitted" : false,
                    progress: pd ? pd.progress : 0,
                    manualProgress: pd ? (pd.manualProgress || 0) : 0,
                    manualProgressMax: pd ? (pd.manualProgressMax ?? 100) : 100,
                    quizProgress: pd ? (pd.quizProgress || 0) : 0,
                    quizQuestionCount: pd ? (pd.quizQuestionCount || 0) : 0,
                    quizAnsweredQuestionCount: pd ? (pd.quizAnsweredQuestionCount || 0) : 0,
                    quizCompletionPercent: pd ? (pd.quizCompletionPercent || 0) : 0,
                };
            });
            this._forceTreeUpdate();
            console.info(
                "Course Explorer: applied progress and updated state in %dms",
                Math.round(performance.now() - applyStartedAt),
            );
        } catch (err) {
            console.error("CourseExplorer: failed to load progress", err);
        }
    }

    _applyProgressToTree(nodes, progressData) {
        for (const node of nodes) {
            const pd = progressData[node.id];
            if (pd) {
                node.progress = pd.progress || 0;
                node.manualProgress = pd.manualProgress || 0;
                node.manualProgressMax = pd.manualProgressMax ?? 100;
                node.quizProgress = pd.quizProgress || 0;
                node.quizQuestionCount = pd.quizQuestionCount || 0;
                node.quizAnsweredQuestionCount = pd.quizAnsweredQuestionCount || 0;
                node.quizCompletionPercent = pd.quizCompletionPercent || 0;
                node.submissionState = pd.submissionState || null;
            } else {
                node.progress = 0;
                node.manualProgress = 0;
                node.quizProgress = 0;
                node.quizQuestionCount = 0;
                node.quizAnsweredQuestionCount = 0;
                node.quizCompletionPercent = 0;
                node.submissionState = null;
            }
            if (node.children) {
                this._applyProgressToTree(node.children, progressData);
            }
        }
    }

    async onToggleCompletion(resourceId) {
        try {
            const result = await this.orm.call(
                "aps.resources",
                "toggle_resource_completion",
                [resourceId],
            );
            if (result.error) {
                console.error("CourseExplorer: toggle failed", result.error);
                return;
            }
            // Update the content section
            this.state.contentSections = this.state.contentSections.map((sec) => {
                if (sec.id === resourceId) {
                    return {
                        ...sec,
                        checked: result.newState === "submitted",
                        progress: result.newProgress,
                        manualProgress: result.manualProgress || 0,
                        manualProgressMax: result.manualProgressMax ?? 100,
                        quizProgress: result.quizProgress || 0,
                    };
                }
                return sec;
            });
            // Update tree node progress
            this._updateTreeNodeProgress(this.state.tree, resourceId, result.newProgress, result.newState, result);
            // Update parent progress
            if (result.parentUpdates) {
                for (const [parentId, update] of Object.entries(result.parentUpdates)) {
                    this._updateTreeNodeProgress(
                        this.state.tree,
                        parseInt(parentId),
                        update.progress,
                        null,
                        update,
                    );
                }
            }
            this._forceTreeUpdate();
        } catch (err) {
            console.error("CourseExplorer: toggle completion failed", err);
        }
    }

    _updateTreeNodeProgress(nodes, resourceId, progress, state, details = {}) {
        for (const node of nodes) {
            if (node.id === resourceId) {
                node.progress = progress;
                if (details.manualProgress !== undefined) {
                    node.manualProgress = details.manualProgress;
                }
                if (details.manualProgressMax !== undefined) {
                    node.manualProgressMax = details.manualProgressMax;
                }
                if (details.quizProgress !== undefined) {
                    node.quizProgress = details.quizProgress;
                }
                if (state !== null) node.submissionState = state;
                return true;
            }
            if (node.children && this._updateTreeNodeProgress(
                node.children,
                resourceId,
                progress,
                state,
                details,
            )) {
                return true;
            }
        }
        return false;
    }

    // ── User actions ─────────────────────────────────────────────────

    async onSubjectChange(ev) {
        this._cancelBookmarkScroll("subject changed");
        this._loadTermBadgesRequestId++;
        this._assessmentTargetSectionId = 0;
        // Save current subject's expanded state before switching
        if (this.state.selectedSubjectId) {
            this._expandedBySubject[this.state.selectedSubjectId] = [...this._expandedIds];
        }
        const val = ev.target.value;
        const newSubjectId = val ? parseInt(val, 10) : false;
        this.state.selectedSubjectId = newSubjectId;
        // Restore expanded state for the newly selected subject
        const restored = newSubjectId
            ? (this._expandedBySubject[newSubjectId] || [])
            : [];
        this._expandedIds = new Set(restored);
        this.state.expandedNodeIds = [...this._expandedIds];
        this._saveStorage();
        await this._loadCohorts();
        await this._loadData();
        if (this.state.selectedCohortId) {
            await this._loadTermBadges();
        }
        this._restoreScroll();
        this._updateUrlState({ immediate: true });
    }

    async onCohortChange(ev) {
        this.state.selectedCohortId = ev.target.value;
        await this._loadTermBadges();
    }

    toggleCohortFilter() {
        this.state.filterExpanded = !this.state.filterExpanded;
    }

    toggleSidebar() {
        this.state.sidebarCollapsed = !this.state.sidebarCollapsed;
        this._saveStorage();
    }

    toggleNode(nodeId) {
        if (this._expandedIds.has(nodeId)) {
            this._expandedIds.delete(nodeId);
        } else {
            this._expandedIds.add(nodeId);
        }
        // Sync reactive state with the Set
        this.state.expandedNodeIds = [...this._expandedIds];
        this._saveStorage();
    }

    expandAll() {
        this._collectAllIds(this.state.tree);
        this.state.expandedNodeIds = [...this._expandedIds];
        this._saveStorage();
    }

    collapseAll() {
        this._expandedIds.clear();
        this.state.expandedNodeIds = [];
        this._saveStorage();
    }

    _collectAllIds(nodes) {
        for (const n of nodes) {
            if (n.has_children) {
                this._expandedIds.add(n.id);
                this._collectAllIds(n.children);
            }
        }
    }

    /** Force tree re-render by toggling a dummy flag. */
    _forceTreeUpdate() {
        this.state._treeVersion = (this.state._treeVersion || 0) + 1;
    }

    scrollToSection(sectionId) {
        if (!sectionId) return;
        const el = this.contentRef.el;
        if (!el) return;
        const target = el.querySelector(`#ce-section-${sectionId}`);
        if (!target) return;
        this._cancelBookmarkScroll("section navigation");
        this._assessmentTargetSectionId = 0;
        this.state.activeSectionId = sectionId;
        this.state.activeHeadingId = "";
        this._updateUrlState({ immediate: true });
        this._bookmarkScrollTarget = { sectionId, headingId: "" };
        this._bookmarkScrollRetryPending = false;
        this._bookmarkScrollRetryCount = 0;
        this._holdProgrammaticSection(sectionId);
        this._scrollToTarget(target, { navigation: true });
        this._saveStorage();
        this._updateUrlState({ immediate: true });
    }

    scrollToQuiz(ev, sectionId) {
        ev.preventDefault();
        const el = this.contentRef.el;
        if (!el) return;
        const assessmentTarget = el.querySelector(`#ce-assessment-${sectionId}`);
        const target = assessmentTarget || el.querySelector(`#ce-quiz-${sectionId}`);
        if (!target) return;
        this._cancelBookmarkScroll("quiz navigation");
        if (this._programmaticSectionTimer) {
            clearTimeout(this._programmaticSectionTimer);
            this._programmaticSectionTimer = null;
        }
        this._programmaticSectionId = 0;
        this._assessmentTargetSectionId = assessmentTarget ? sectionId : 0;
        this.state.activeSectionId = sectionId;
        this.state.activeHeadingId = "";
        this._updateUrlState({ immediate: true });
        this._holdProgrammaticSection(sectionId);
        this._scrollToTarget(target, { navigation: true });
        this._saveStorage();
    }

    scrollToQuizFromSidebar(sectionId) {
        this.scrollToQuiz({ preventDefault() {} }, sectionId);
    }

    _holdProgrammaticSection(sectionId) {
        this._programmaticSectionId = sectionId;
        if (this._programmaticSectionTimer) {
            clearTimeout(this._programmaticSectionTimer);
        }
        this._programmaticSectionTimer = setTimeout(() => {
            this._programmaticSectionId = 0;
            this._programmaticSectionTimer = null;
            this._onScrollDetect();
        }, 1200);
    }

    _scrollToTarget(target, { retry = false, retryCount = 0, navigation = false } = {}) {
        const root = this.contentRef.el;
        if (!root || !target) return;
        this._stopScrollAnchor("new bookmark target");

        const rootRect = root.getBoundingClientRect();
        const rootStyle = getComputedStyle(root);
        const targetStyle = getComputedStyle(target);
        const scrollPaddingTop = parseFloat(rootStyle.scrollPaddingTop) || 0;
        const scrollMarginTop = parseFloat(targetStyle.scrollMarginTop) || 0;
        const desiredTop = rootRect.top + root.clientTop
            + scrollPaddingTop + scrollMarginTop;
        const scrollTop = root.scrollTop
            + target.getBoundingClientRect().top - desiredTop;
        root.scrollTo({ top: scrollTop, behavior: "instant" });
        const anchorTop = target.getBoundingClientRect().top;

        const sections = [...root.querySelectorAll(".ce_content_section")];
        const targetSectionIndex = sections.indexOf(
            target.closest(".ce_content_section"),
        );
        const sectionsToObserve = targetSectionIndex >= 0
            ? sections.slice(0, targetSectionIndex + 1)
            : [target];
        const targetLabel = target.id || target.tagName.toLowerCase();
        const message = retry
            ? "Course Explorer: scroll repositioned after section load"
            : navigation
                ? "Course Explorer: sidebar target positioned"
                : "Course Explorer: bookmark jump positioned";
        console.info(message, {
            target: targetLabel,
            retryCount,
            observedSections: sectionsToObserve.length,
            scrollTop: Math.round(root.scrollTop),
            targetTop: Math.round(anchorTop),
        });
        let stopAnchor;
        const resizeObserver = new ResizeObserver(() => {
            if (this._scrollAnchorCleanup !== stopAnchor) return;
            if (!root.isConnected || !target.isConnected) {
                this._stopScrollAnchor("bookmark target or pane removed");
                return;
            }
            const offset = target.getBoundingClientRect().top - anchorTop;
            if (Math.abs(offset) > 0.5) {
                root.scrollTo({
                    top: root.scrollTop + offset,
                    behavior: "instant",
                });
                console.info("Course Explorer: corrected bookmark after content resize", {
                    target: targetLabel,
                    offset: Number(offset.toFixed(1)),
                    scrollTop: Math.round(root.scrollTop),
                });
            }
        });
        const onUserScrollIntent = (ev) => {
            if (
                ev.type === "keydown"
                && !["ArrowDown", "ArrowUp", "PageDown", "PageUp", "Home", "End", " "]
                    .includes(ev.key)
            ) {
                return;
            }
            const reason = ev.type === "keydown"
                ? `user key: ${ev.key}`
                : `user ${ev.type}`;
            this._cancelBookmarkScroll(reason);
        };
        const userInputEvents = ["wheel", "touchstart", "pointerdown", "keydown"];
        for (const eventName of userInputEvents) {
            root.addEventListener(eventName, onUserScrollIntent, { passive: true });
        }

        stopAnchor = () => {
            resizeObserver.disconnect();
            for (const eventName of userInputEvents) {
                root.removeEventListener(eventName, onUserScrollIntent);
            }
        };
        this._scrollAnchorCleanup = stopAnchor;
        sectionsToObserve.forEach((section) => resizeObserver.observe(section));
    }

    _stopScrollAnchor(reason) {
        const cleanup = this._scrollAnchorCleanup;
        this._scrollAnchorCleanup = null;
        if (cleanup) {
            cleanup();
            console.info("Course Explorer: bookmark scroll anchoring stopped", reason);
        }
    }

    _cancelBookmarkScroll(reason) {
        this._pendingUrlTarget = null;
        this._bookmarkScrollTarget = null;
        this._bookmarkScrollRetryPending = false;
        this._stopScrollAnchor(reason);
    }

    async openResource(ev, resourceId) {
        ev.preventDefault();
        ev.stopPropagation();
        try {
            const result = await this.orm.call(
                "aps.resources",
                "get_formview_action",
                [resourceId],
            );
            if (result) {
                this.action.doAction(result);
            }
        } catch (err) {
            console.error("CourseExplorer: failed to open resource", err);
        }
    }

    // ── Scroll sync ──────────────────────────────────────────────────

    _setupScrollListener() {
        const el = this.contentRef.el;
        if (!el) return;
        el.removeEventListener("scroll", this._boundOnScroll);
        el.addEventListener("scroll", this._boundOnScroll, { passive: true });
    }

    _onScroll() {
        // Debounce save to localStorage
        if (this._scrollTimer) clearTimeout(this._scrollTimer);
        this._scrollTimer = setTimeout(() => {
            this._saveStorage();
        }, 200);
    }

    _setupScrollObserver() {
        const el = this.contentRef.el;
        if (!el) return;

        // Use a scroll listener to find which section is closest to the
        // top of the viewport. More reliable than IntersectionObserver
        // for large sections.
        el.removeEventListener("scroll", this._boundOnScrollDetect);
        el.addEventListener("scroll", this._boundOnScrollDetect, {
            passive: true,
        });
    }

    _setupContentObserver() {
        const root = this.contentRef.el;
        if (!root || this.state.loading) return;
        if (this._contentObserverRoot !== root) {
            this._contentObserver?.disconnect();
            const observer = new IntersectionObserver((entries) => {
                const resourceIds = [];
                for (const entry of entries) {
                    if (!entry.isIntersecting) continue;
                    const resourceId = Number(entry.target.dataset.resourceId);
                    if (Number.isSafeInteger(resourceId) && resourceId > 0) {
                        observer.unobserve(entry.target);
                        resourceIds.push(resourceId);
                    }
                }
                if (resourceIds.length) {
                    this._loadSectionContent(resourceIds);
                }
            }, {
                root,
                rootMargin: "1200px 0px",
            });
            this._contentObserver = observer;
            this._contentObserverRoot = root;
        }

        const sectionsById = new Map(
            this.state.contentSections.map((section) => [section.id, section]),
        );
        for (const element of root.querySelectorAll(".ce_content_section")) {
            const section = sectionsById.get(Number(element.dataset.resourceId));
            if (
                section
                && !section.htmlLoaded
                && !section.htmlLoading
                && !section.htmlLoadError
            ) {
                this._contentObserver.observe(element);
            }
        }
    }

    _onScrollDetect() {
        const el = this.contentRef.el;
        if (!el) return;
        if (this._programmaticSectionId || this._bookmarkScrollTarget) return;
        this._updateActiveHeading();
        const sections = el.querySelectorAll(".ce_content_section");
        if (!sections.length) return;

        // Find the last section whose top is at or above the current
        // scroll position — that's the section whose sticky heading
        // is visible at the top of the viewport.
        // Account for scroll-margin-top (16px) on .ce_content_section:
        // scrollIntoView positions the section at scrollTop = offsetTop - 16,
        // so we need tolerance >= 16 to detect the correctly-scrolled section.
        const scrollTop = el.scrollTop;
        let bestId = null;

        for (const s of sections) {
            if (s.offsetTop <= scrollTop + 20) {
                bestId = parseInt(s.dataset.resourceId, 10);
            }
        }

        if (bestId && bestId !== this.state.activeSectionId) {
            this.state.activeSectionId = bestId;
            this._saveStorage();
            this._updateUrlState();
        }
    }

    /** Find the active tree node without changing either pane's scroll position. */
    _highlightTreeNode(resourceId) {
        const treeEl = document.querySelector(".ce_tree_container");
        if (!treeEl) return;
        return treeEl.querySelector(`[data-node-id="${resourceId}"]`);
    }

    // ── Image viewer ────────────────────────────────────────────────

    _setupImageClickHandler() {
        const el = this.contentRef.el;
        if (!el) return;
        el.removeEventListener("click", this._boundOnContentClick);
        el.addEventListener("click", this._boundOnContentClick);
    }

    _onContentClick(ev) {
        const img = ev.target.closest(".ce_section_body img");
        if (!img) return;
        ev.preventDefault();
        ev.stopPropagation();
        const src = img.getAttribute("src") || img.src;
        if (!src) return;

        // Resolve the clicked image URL to absolute
        let absoluteSrc = src;
        try {
            absoluteSrc = new URL(src, window.location.href).href;
        } catch {
            // Keep original if URL parsing fails.
        }

        // Collect ALL images from the content pane in document order,
        // excluding images inside page-ref links (same logic as the
        // standard image_viewer_button service).
        const embeddedImages = [];
        let clickedIndex = 0;
        const el = this.contentRef.el;
        if (el) {
            const allImgs = Array.from(el.querySelectorAll(".ce_section_body img")).filter(
                (i) => (i.getAttribute("src") || i.src)
            );
            allImgs.forEach((i, idx) => {
                const imgSrc = i.getAttribute("src") || i.src || "";
                let absUrl = imgSrc;
                try {
                    absUrl = new URL(imgSrc, window.location.href).href;
                } catch {
                    // Keep original.
                }
                embeddedImages.push(absUrl);
                if (i === img) {
                    clickedIndex = idx;
                }
            });
        }

        const hasMultiple = embeddedImages.length > 1;
        this.dialog.add(ImageViewerDialog, {
            imageConfig: {
                directUrl: absoluteSrc,
                imageUrl: absoluteSrc,
                embeddedImages: hasMultiple ? embeddedImages : [],
                pageNumber: hasMultiple ? clickedIndex + 1 : 1,
            },
        });
    }

    // ── Quiz submission ─────────────────────────────────────────────

    openAssessmentPreview(ev, assessment) {
        ev.preventDefault();
        ev.stopPropagation();
        this._saveStorage();
        this.dialog.add(CourseExplorerAssessmentPreviewDialog, {
            resourceId: assessment.id,
            assessmentName: assessment.displayName || assessment.name || "",
            onContinue: () => this.openQuizSubmission(assessment.id),
            onOpen: (action) => this.action.doAction(action),
        });
    }

    async openQuizSubmission(quizId) {
        this._saveStorage();
        try {
            const result = await this.orm.call(
                "aps.resources",
                "action_get_or_create_submission",
                [quizId],
            );
            if (result) {
                this.action.doAction(result);
            }
        } catch (err) {
            console.error("CourseExplorer: failed to open quiz submission", err);
        }
    }

    // ── Overall course progress ──────────────────────────────────────

    _collectTreeValues(nodes, field) {
        const values = [];
        for (const node of nodes) {
            const val = node[field];
            if (typeof val === "number") {
                values.push(val);
            }
            if (node.children && node.children.length) {
                values.push(...this._collectTreeValues(node.children, field));
            }
        }
        return values;
    }

    get overallProgress() {
        const values = this._collectTreeValues(this.state.tree, "progress");
        if (!values.length) return 0;
        return Math.round(values.reduce((a, b) => a + b, 0) / values.length);
    }

    get overallAvgScore() {
        const values = this._collectTreeValues(this.state.tree, "avgWeightedResult")
            .filter((v) => v > 0);
        if (!values.length) return 0;
        return Math.round(values.reduce((a, b) => a + b, 0) / values.length);
    }

    get overallColor() {
        return getColorForPercent(this.overallAvgScore);
    }

    get hasActiveTermFilters() {
        return this.state.selectedTermNumbers.length !== TERM_FILTER_NUMBERS.length;
    }

    get visibleTree() {
        if (!this.hasActiveTermFilters) {
            return this.state.tree;
        }
        const selectedTerms = new Set(this.state.selectedTermNumbers);
        const filterNodes = (nodes) => nodes.reduce((visible, node) => {
            const children = filterNodes(node.children || []);
            const hasMatchingTerm = (node.termBadges || []).some(
                (badge) => selectedTerms.has(String(badge.number)),
            );
            if (hasMatchingTerm || children.length) {
                visible.push({
                    ...node,
                    children,
                    has_children: children.length > 0,
                });
            }
            return visible;
        }, []);
        return filterNodes(this.state.tree);
    }

    get visibleContentSections() {
        return this.state.contentSections.filter((section) => section.visible);
    }

    get resourceTocForActiveSection() {
        return this.state.resourceToc.filter(
            (entry) => entry.sectionId === this.state.activeSectionId
        );
    }

    // ── Heading level classes ────────────────────────────────────────

    _setupTooltipsIfNeeded() {
        this._setupTooltips();
    }

    _setupTooltips() {
        const el = this.contentRef.el;
        if (!el) {
            return;
        }
        const treeControls = document.querySelector(".ce_toolbar");
        const treeContainer = document.querySelector(".ce_tree_container");
        const cells = [];
        if (treeControls) {
            cells.push(...treeControls.querySelectorAll(".ce_progress_cell"));
        }
        if (treeContainer) {
            cells.push(...treeContainer.querySelectorAll(".ce_progress_cell"));
        }
        cells.push(...el.querySelectorAll(".ce_progress_cell"));
        cells.forEach((cell) => {
            const tooltip = cell.querySelector(".ce_progress_tooltip");
            if (!tooltip || this._tooltipCells.has(cell)) {
                return;
            }
            this._tooltipCells.add(cell);
            cell.addEventListener("mouseenter", () => {
                const rect = cell.getBoundingClientRect();
                tooltip.style.left = `${rect.right - 180}px`;
                tooltip.style.top = `${rect.top - 8}px`;
            });
        });
    }

    // ── Rendering helpers ────────────────────────────────────────────

    getTreeVersion() {
        return this.state._treeVersion || 0;
    }
}

registry.category("actions").add("course_explorer", CourseExplorer);