import { expect, test } from "@odoo/hoot";
import { queryOne, select } from "@odoo/hoot-dom";
import { animationFrame } from "@odoo/hoot-mock";
import { user } from "@web/core/user";
import { mountWithCleanup, patchWithCleanup } from "@web/../tests/web_test_helpers";
import { ResourceHierarchyTable } from "@aps_sis/components/resource_hierarchy_table/resource_hierarchy_table";

const cohort = { id: "10:20", level_id: 10, academic_year_id: 20, name: "Year 10 - 2026/27" };

function makeOverview(call, studentMode = false) {
    const overview = Object.create(ResourceHierarchyTable.prototype);
    overview.props = {};
    overview._hierarchyRequest = 0;
    overview._studentMode = studentMode;
    overview.state = {
        selectedSubjectId: 1,
        selectedCohortId: cohort.id,
        cohorts: [],
        maxVisibleDepth: Infinity,
    };
    overview.orm = { call };
    overview._saveStorage = () => {};
    overview._rebuildRows = () => {};
    return overview;
}

test("cohort changes pass both level and year to Subject Overview", async () => {
    const calls = [];
    const overview = makeOverview(async (_model, method, _args, kwargs) => {
        calls.push([method, kwargs]);
        return method === "get_hierarchy_cohorts" ? [cohort] : [];
    });
    await overview.onCohortChange({ target: { value: cohort.id } });
    expect(calls[1][1]).toEqual({ category_id: false, level_id: 10, academic_year_id: 20 });
    expect(overview.state.selectedCohortId).toBe(cohort.id);
    expect(overview.state.loading).toBe(false);
});

test("student overview skips cohort choices and lets the server resolve the student's cohort", async () => {
    const calls = [];
    const overview = makeOverview(async (_model, method, args, kwargs) => {
        calls.push([method, args, kwargs]);
        return [];
    }, true);

    await overview._loadHierarchy();

    expect(calls).toEqual([
        ["get_hierarchy_table_data", [1], {
            category_id: false,
            level_id: false,
            academic_year_id: false,
        }],
    ]);
    expect(overview.state.cohorts).toEqual([]);
    expect(overview.state.selectedCohortId).toBe("");
});

test("unavailable saved cohorts reset to defaults after a subject change", async () => {
    const calls = [];
    const overview = makeOverview(async (_model, method, args, kwargs) => {
        calls.push([method, args, kwargs]);
        return [];
    });
    await overview.onSubjectChange({ target: { value: "2" } });
    expect(overview.state.selectedCohortId).toBe("");
    expect(calls[1]).toEqual([
        "get_hierarchy_table_data", [2],
        { category_id: false, level_id: false, academic_year_id: false },
    ]);
});

test("a late hierarchy response cannot overwrite a newer cohort selection", async () => {
    let release;
    const pending = new Promise((resolve) => { release = resolve; });
    let dataCalls = 0;
    const overview = makeOverview(async (_model, method) => {
        if (method === "get_hierarchy_cohorts") return [cohort];
        dataCalls++;
        return dataCalls === 1 ? pending : [{ max_depth: 2, marker: "new" }];
    });
    const first = overview._loadHierarchy();
    await Promise.resolve();
    await overview.onCohortChange({ target: { value: "" } });
    release([{ max_depth: 1, marker: "old" }]);
    await first;
    expect(overview._rawData[0].marker).toBe("new");
    expect(overview.state.globalMaxDepth).toBe(2);
    expect(overview.state.loading).toBe(false);
});

test("failed hierarchy loads expose the error and clear the loading state", async () => {
    const failure = new Error("Hierarchy unavailable");
    const overview = makeOverview(async (_model, method) => {
        if (method === "get_hierarchy_cohorts") return [cohort];
        throw failure;
    });
    let error;
    try {
        await overview._loadHierarchy();
    } catch (caught) {
        error = caught;
    }
    expect(error).toBe(failure);
    expect(overview.state.loading).toBe(false);
});

test("the rendered cohort dropdown changes Term highlights and restores defaults", async () => {
    const orm = {
        async call(_model, method, _args, kwargs) {
            if (method === "get_hierarchy_subjects") return [{ id: 1, name: "Test Subject" }];
            if (method === "get_hierarchy_cohorts") return [cohort];
            if (method === "get_hierarchy_tags") {
                return [
                    { id: 1, name: "Term 1", color_hex: "#ff0000", color_applies_to_border: true },
                    { id: 2, name: "Term 2", color_hex: "#0000ff", color_applies_to_border: true },
                ];
            }
            if (method === "get_hierarchy_table_data") {
                return [{
                    subject_id: 1, subject_name: "Test Subject", total_cols: 1, max_depth: 0,
                    roots: [{
                        id: 1, name: "Test Unit", children: [], colspan: 1,
                        tag_ids: [kwargs.level_id ? 2 : 1],
                    }],
                }];
            }
            throw new Error(`Unexpected RPC: ${method}`);
        },
    };
    const overview = await mountWithCleanup(ResourceHierarchyTable, {
        env: { services: { orm, action: {}, dialog: {} } },
        noMainContainer: true,
        translateFn: (text) => text,
    });
    overview.toggleTag(1);
    overview.toggleTag(2);
    await animationFrame();
    expect("#rht_cohort_filter option").toHaveCount(2);
    expect(queryOne(".rht_cell").style.borderColor).toBe("rgb(255, 0, 0)");
    await select(cohort.id, { target: "#rht_cohort_filter" });
    await animationFrame();
    expect(queryOne(".rht_cell").style.borderColor).toBe("rgb(0, 0, 255)");
    await select("", { target: "#rht_cohort_filter" });
    await animationFrame();
    expect(queryOne(".rht_cell").style.borderColor).toBe("rgb(255, 0, 0)");
});

test("student Subject Overview hides the cohort dropdown", async () => {
    const calls = [];
    const orm = {
        async call(_model, method) {
            calls.push(method);
            if (method === "get_hierarchy_subjects") return [{ id: 1, name: "Student Subject" }];
            if (method === "get_hierarchy_tags") return [];
            if (method === "get_hierarchy_table_data") return [];
            throw new Error(`Unexpected RPC: ${method}`);
        },
    };
    await mountWithCleanup(ResourceHierarchyTable, {
        props: { studentMode: true },
        env: { services: { orm, action: {}, dialog: {} } },
        noMainContainer: true,
        translateFn: (text) => text,
    });

    expect("#rht_cohort_filter").toHaveCount(0);
    expect(calls.includes("get_hierarchy_cohorts")).toBe(false);
});

test("standalone Subject Overview enables wallpaper and uses readable dark-mode headings", async () => {
    const orm = {
        async call(_model, method) {
            if (method === "get_hierarchy_subjects") return [{ id: 1, name: "Dark Test" }];
            if (method === "get_hierarchy_cohorts") return [];
            if (method === "get_hierarchy_tags") {
                return [
                    { id: 1, name: "Current", color_hex: "#ffdd00", color_applies_to_fill: true },
                    { id: 2, name: "Term 1", color_hex: "#00aa00", color_applies_to_fill: true },
                ];
            }
            if (method === "get_hierarchy_table_data") {
                return [{
                    subject_id: 1, subject_name: "Dark Test", total_cols: 1, max_depth: 0,
                    roots: [{ id: 1, name: "Test Unit", children: [], colspan: 1, tag_ids: [1, 2] }],
                }];
            }
            throw new Error(`Unexpected RPC: ${method}`);
        },
    };
    const hadDarkMode = document.body.classList.contains("o_dark_mode");
    const previousStyles = ["--body-color", "--body-bg", "--secondary-bg"].map((property) => [
        property,
        document.body.style.getPropertyValue(property),
    ]);
    const expectedColor = "rgb(240, 240, 240)";
    document.body.classList.add("o_dark_mode");
    document.body.style.setProperty("--body-color", expectedColor);
    document.body.style.setProperty("--body-bg", "#181818");
    document.body.style.setProperty("--secondary-bg", "#1f1f1f");
    patchWithCleanup(user, { hasGroup: async () => false });

    try {
        await mountWithCleanup(ResourceHierarchyTable, {
            env: { services: { orm, action: {}, dialog: {} } },
            noMainContainer: true,
            translateFn: (text) => text,
        });

        expect(queryOne(".rht_root").classList.contains("wallpaper")).toBe(true);
        expect(getComputedStyle(queryOne(".rht_page_title")).color).toBe(expectedColor);
        expect(getComputedStyle(queryOne(".rht_subject_header")).color).toBe("rgb(248, 249, 250)");
        expect(".rht_tag_chip").toHaveCount(1);
        expect(queryOne(".rht_tag_chip span").textContent).toBe("Term 1");
        expect(getComputedStyle(queryOne(".rht_toolbar .form-select")).backgroundColor).toBe("rgb(31, 31, 31)");
        expect(getComputedStyle(queryOne(".rht_toolbar")).backgroundColor).not.toBe("rgba(255, 255, 255, 0.78)");
    } finally {
        if (!hadDarkMode) {
            document.body.classList.remove("o_dark_mode");
        }
        for (const [property, value] of previousStyles) {
            if (value) {
                document.body.style.setProperty(property, value);
            } else {
                document.body.style.removeProperty(property);
            }
        }
    }
});
