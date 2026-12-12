import { Component, onMounted, onPatched, onWillStart, useRef, useState } from "@odoo/owl";
import { loadJS } from "@web/core/assets";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

export class AIDashboard extends Component {
    static template = "aps_sis.AIDashboard";
    static props = {
        action: { type: Object, optional: true },
        actionId: { type: Number, optional: true },
        updateActionState: { type: Function, optional: true },
        className: { type: String, optional: true },
        globalState: { type: Object, optional: true },
    };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.modelChartRef = useRef("modelChart");
        this.modelCostChartRef = useRef("modelCostChart");
        this.dailyChartRef = useRef("dailyChart");
        this._modelChart = null;
        this._modelCostChart = null;
        this._dailyChart = null;
        this.state = useState({
            loading: true,
            period: "30",
            dateDomain: [],
            summary: {},
            modelUsage: { labels: [], counts: [], costs: [] },
            modelCost: { labels: [], costs: [] },
            dailyTrend: { labels: [], counts: [], costs: [], batch_counts: [], batch_costs: [] },
            modelStats: [],
        });

        onWillStart(async () => {
            await loadJS("/aps_sis/static/src/lib/chart.js");
            await this.fetchData();
        });

        onMounted(() => this.renderCharts());
        onPatched(() => this.renderCharts());
    }

    async fetchData() {
        this.state.loading = true;
        const data = await this.orm.call("aps.ai.call.log", "get_dashboard_data", [this.state.period], {});
        this.state.dateDomain = data.date_domain || [];
        this.state.summary = data.summary || {};
        this.state.modelUsage = data.model_usage || { labels: [], counts: [], costs: [] };
        this.state.modelCost = data.model_cost || { labels: [], costs: [] };
        this.state.dailyTrend = data.daily_trend || {
            labels: [],
            counts: [],
            costs: [],
            batch_counts: [],
            batch_costs: [],
        };
        this.state.modelStats = data.model_stats || [];
        this.state.loading = false;
        this.destroyCharts();
    }

    destroyCharts() {
        if (this._modelChart) {
            this._modelChart.destroy();
            this._modelChart = null;
        }
        if (this._modelCostChart) {
            this._modelCostChart.destroy();
            this._modelCostChart = null;
        }
        if (this._dailyChart) {
            this._dailyChart.destroy();
            this._dailyChart = null;
        }
    }

    renderCharts() {
        if (this.state.loading) {
            return;
        }
        this.renderModelChart();
        this.renderModelCostChart();
        this.renderDailyChart();
    }

    renderModelChart() {
        const element = this.modelChartRef.el;
        if (!element || this._modelChart || !this.state.modelUsage.labels.length) {
            return;
        }
        this._modelChart = new Chart(element, {
            type: "bar",
            data: {
                labels: this.state.modelUsage.labels,
                datasets: [
                    {
                        label: "Queries",
                        data: this.state.modelUsage.counts,
                        backgroundColor: "rgba(30, 136, 229, 0.75)",
                        borderColor: "rgba(30, 136, 229, 1)",
                        borderWidth: 1,
                        yAxisID: "y",
                    },
                    {
                        label: "Cost",
                        data: this.state.modelUsage.costs,
                        type: "line",
                        borderColor: "rgba(67, 160, 71, 1)",
                        backgroundColor: "rgba(67, 160, 71, 0.2)",
                        borderWidth: 2,
                        tension: 0.3,
                        yAxisID: "y1",
                    },
                ],
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                plugins: {
                    legend: { position: "bottom" },
                    tooltip: {
                        callbacks: {
                            label: (context) => `${context.dataset.label}: ${this.formatNumber(context.parsed.y, 2)}`,
                        },
                    },
                },
                scales: {
                    y: {
                        beginAtZero: true,
                        title: { display: true, text: "Queries" },
                        ticks: { callback: (value) => this.formatNumber(value) },
                    },
                    y1: {
                        beginAtZero: true,
                        position: "right",
                        grid: { drawOnChartArea: false },
                        title: { display: true, text: "Cost" },
                        ticks: { callback: (value) => this.formatNumber(value, 2) },
                    },
                },
            },
        });
    }

    renderModelCostChart() {
        const element = this.modelCostChartRef.el;
        if (!element || this._modelCostChart || !this.state.modelCost.labels.length) {
            return;
        }
        const palette = ["#0f766e", "#2563eb", "#ea580c", "#7c3aed", "#0891b2", "#65a30d", "#dc2626", "#d97706"];
        this._modelCostChart = new Chart(element, {
            type: "doughnut",
            data: {
                labels: this.state.modelCost.labels,
                datasets: [{
                    data: this.state.modelCost.costs,
                    backgroundColor: this.state.modelCost.labels.map((_, index) => palette[index % palette.length] + "B3"),
                    borderColor: this.state.modelCost.labels.map((_, index) => palette[index % palette.length]),
                    borderWidth: 2,
                }],
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                plugins: {
                    legend: { position: "bottom" },
                    tooltip: {
                        callbacks: {
                            label: (context) => `${context.label}: ${this.formatNumber(context.parsed, 2)}`,
                        },
                    },
                },
            },
        });
    }

    renderDailyChart() {
        const element = this.dailyChartRef.el;
        if (!element || this._dailyChart || !this.state.dailyTrend.labels.length) {
            return;
        }
        this._dailyChart = new Chart(element, {
            type: "line",
            data: {
                labels: this.state.dailyTrend.labels,
                datasets: [
                    {
                        label: "Queries",
                        data: this.state.dailyTrend.counts,
                        borderColor: "rgba(37, 99, 235, 1)",
                        backgroundColor: "rgba(37, 99, 235, 0.15)",
                        fill: true,
                        tension: 0.3,
                        yAxisID: "y",
                    },
                    {
                        label: "Cost",
                        data: this.state.dailyTrend.costs,
                        borderColor: "rgba(245, 158, 11, 1)",
                        backgroundColor: "rgba(245, 158, 11, 0.15)",
                        tension: 0.3,
                        yAxisID: "y1",
                    },
                    {
                        label: "Batch Queries",
                        data: this.state.dailyTrend.batch_counts,
                        borderColor: "rgba(124, 58, 237, 1)",
                        backgroundColor: "rgba(124, 58, 237, 0.15)",
                        borderDash: [6, 4],
                        tension: 0.3,
                        yAxisID: "y",
                    },
                    {
                        label: "Batch Cost",
                        data: this.state.dailyTrend.batch_costs,
                        borderColor: "rgba(220, 38, 38, 1)",
                        backgroundColor: "rgba(220, 38, 38, 0.15)",
                        borderDash: [6, 4],
                        tension: 0.3,
                        yAxisID: "y1",
                    },
                ],
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                plugins: {
                    legend: { position: "bottom" },
                    tooltip: {
                        callbacks: {
                            label: (context) => `${context.dataset.label}: ${this.formatNumber(context.parsed.y, 2)}`,
                        },
                    },
                },
                scales: {
                    y: {
                        beginAtZero: true,
                        title: { display: true, text: "Queries" },
                        ticks: { callback: (value) => this.formatNumber(value) },
                    },
                    y1: {
                        beginAtZero: true,
                        position: "right",
                        grid: { drawOnChartArea: false },
                        title: { display: true, text: "Cost" },
                        ticks: { callback: (value) => this.formatNumber(value, 2) },
                    },
                },
            },
        });
    }

    async onChangePeriod(event) {
        this.state.period = event.target.value;
        await this.fetchData();
    }

    openLogs() {
        this.action.doAction({
            type: "ir.actions.act_window",
            name: "AI Call Logs",
            res_model: "aps.ai.call.log",
            views: [[false, "graph"], [false, "pivot"], [false, "list"], [false, "form"]],
            domain: this.state.dateDomain,
        });
    }

    formatNumber(value, maximumFractionDigits = 0, minimumFractionDigits = 0) {
        return new Intl.NumberFormat("en-US", {
            minimumFractionDigits,
            maximumFractionDigits,
        }).format(Number(value || 0));
    }

    formatCost(value, maximumFractionDigits = 2, minimumFractionDigits = 0) {
        return this.formatNumber(value, maximumFractionDigits, minimumFractionDigits);
    }

    formatDuration(value, maximumFractionDigits = 2, minimumFractionDigits = 0) {
        const milliseconds = Number(value || 0);
        if (milliseconds < 1000) {
            return `${this.formatNumber(milliseconds, maximumFractionDigits, minimumFractionDigits)} ms`;
        }
        return `${this.formatNumber(milliseconds / 1000, maximumFractionDigits, minimumFractionDigits)} s`;
    }
}

registry.category("actions").add("aps_ai_dashboard", AIDashboard);