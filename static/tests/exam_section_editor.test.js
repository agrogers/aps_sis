import { expect, test } from "@odoo/hoot";
import { ExamSectionRegionEditor } from "@aps_sis/components/exam_section_editor/exam_section_editor";

const STORAGE_PREFIX = "aps_exam_section_editor_page_cards_scroll";

function makeEditor(importId, sectionId, scrollTop = 0) {
    const editor = Object.create(ExamSectionRegionEditor.prototype);
    editor.state = { data: { id: sectionId, import_id: importId } };
    editor.pageCards = { el: { scrollTop } };
    return editor;
}

test("page-card scroll position is restored across sections in the same import", () => {
    const importId = 8123401;
    const storageKey = `${STORAGE_PREFIX}:${importId}`;
    const previousValue = localStorage.getItem(storageKey);

    try {
        const firstSection = makeEditor(importId, 17);
        firstSection.onCardsScroll({ currentTarget: { scrollTop: 640 } });

        const nextSection = makeEditor(importId, 18);
        nextSection._restorePageCardsScroll();

        expect(nextSection.pageCards.el.scrollTop).toBe(640);
    } finally {
        if (previousValue === null) {
            localStorage.removeItem(storageKey);
        } else {
            localStorage.setItem(storageKey, previousValue);
        }
    }
});

test("page-card scroll positions are isolated between imports", () => {
    const firstImportKey = `${STORAGE_PREFIX}:8123402`;
    const secondImportKey = `${STORAGE_PREFIX}:8123403`;
    const previousValues = [
        localStorage.getItem(firstImportKey),
        localStorage.getItem(secondImportKey),
    ];

    try {
        makeEditor(8123402, 19).onCardsScroll({ currentTarget: { scrollTop: 320 } });
        makeEditor(8123403, 20).onCardsScroll({ currentTarget: { scrollTop: 910 } });

        const firstImport = makeEditor(8123402, 21);
        const secondImport = makeEditor(8123403, 22);
        firstImport._restorePageCardsScroll();
        secondImport._restorePageCardsScroll();

        expect(firstImport.pageCards.el.scrollTop).toBe(320);
        expect(secondImport.pageCards.el.scrollTop).toBe(910);
    } finally {
        for (const [index, storageKey] of [firstImportKey, secondImportKey].entries()) {
            const previousValue = previousValues[index];
            if (previousValue === null) {
                localStorage.removeItem(storageKey);
            } else {
                localStorage.setItem(storageKey, previousValue);
            }
        }
    }
});
