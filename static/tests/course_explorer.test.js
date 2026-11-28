import { expect, test } from "@odoo/hoot";
import { CourseExplorer } from "@aps_sis/components/course_explorer/course_explorer";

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
