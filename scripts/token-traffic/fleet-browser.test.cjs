"use strict";

// Opt in with CHROMIUM=/path/to/chromium. Only the self-contained fixture
// is served, on an ephemeral loopback port. No access to production routes.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { execFile } = require("node:child_process");
const { promisify } = require("node:util");
const { createServer } = require("node:http");
const { page } = require("./fleet-demo.cjs");

async function exercise(count) {
    const el = id => document.getElementById(id);
    const assert = (ok, reason) => { if (!ok) throw new Error(reason); };
    const tick = () => new Promise(resolve => setTimeout(resolve, 50));
    window.confirm = () => true;
    try {
        for (let i = 0; i < 10 && el("open-members").hidden; i++) await tick();
        assert(document.querySelectorAll("#node-table .node-row").length === count, "one row per node");
        assert(document.querySelectorAll("#node-table .spark path").length === count * 5, "trends");
        assert(document.querySelectorAll("#sliders input").length === count - 1, "sliders");
        assert(el("capacity-plan").textContent.includes("115 较忙"), "capacity plan");
        assert(el("pool-pressure").textContent.includes("最高 · 115"), "recent pressure");
        const page = async id => {
            document.querySelector(`#pages a[href="#${id}"]`).click();
            await tick();
            assert(el(id).getClientRects().length, "visible page " + id);
            assert(document.documentElement.scrollWidth <= innerWidth, "page overflow " + id);
        };
        assert(el("dispatch-mode").textContent.includes(`${count} / ${count}`), "real routing mode");
        assert(el("dispatch-remote").textContent === "20" &&
            el("dispatch-table").textContent.includes("入口 ↓ / 执行 →"), "matrix by default");
        assert(document.querySelectorAll("#inspector .pair-figures small").length === 2 &&
            /占全部 \d+\.\d%/.test(document.querySelector("#inspector .pair-figures").textContent), "request share");
        await page("releases");
        assert(el("release-list").children.length === count && el("release-done").textContent === `${count} / ${count}` &&
            el("release-phase").textContent === "回退复验通过", "rehearsal receipt");
        assert(el("release-match").textContent !== el("release-done").textContent, "drill is not rollout");
        await page("dispatch");
        assert(el("dispatch-ready").textContent.includes(`${count*(count-1)}/${count*(count-1)}`), "ready links");
        const dispatch = name => document.querySelector(`[data-dispatch="${name}"]`).click();
        dispatch("matrix");
        assert(el("dispatch-summary").textContent.includes("跨机 20 次"), "worker attribution");
        el("dispatch-window").value = "5";
        el("dispatch-window").dispatchEvent(new Event("change"));
        assert(el("dispatch-summary").textContent.includes("跨机 5 次"), "matrix window");
        assert(document.documentElement.scrollWidth <= innerWidth, "matrix overflow");
        dispatch("errors");
        assert(el("dispatch-table").textContent.includes("3 秒"), "feed age");
        await page("live");
        assert(el("failures").hidden && document.querySelector(".load-tabs").hidden, "overview is pool wide");
        assert(el("live-title").textContent.includes("115 最忙"), "busiest headline");
        document.querySelector("#host-115 .node-open").click();
        await tick();
        assert(!el("metric-body").hidden && el("comparison").hidden && el("incident-host").textContent === "115", "row opens node");
        document.querySelector('[data-view="compare"]').click();
        await tick();
        assert(!el("comparison").hidden, "back to all nodes");
        assert(!el("open-members").hidden, "operator access");
        el("open-members").click();
        await tick();
        assert(el("register-member").disabled === (count === 10), "slot limit");
        assert(document.documentElement.scrollWidth <= innerWidth, "members overflow");
        const rename = async (id, name) => {
            document.querySelector(`[data-rename="${id}"]`).click();
            assert(el("alias-editor").open, "edit alias");
            el("alias-input").value = name;
            el("alias-save").click();
            await tick();
            assert(!el("alias-editor").open, "saved alias");
        };
        const alias = "示例区域西湖节点-ABCDEFGHI";
        await rename("115", alias);
        for (const key of ["member-list", "host-115", "live-title", "pool-pressure", "capacity-plan", "sliders",
            "current-shares", "sample-shares", "release-list", "draft", "node-table", "dispatch-table"]) {
            assert(el(key).textContent.includes(alias), "missing alias: " + key);
        }
        assert(document.documentElement.scrollWidth <= innerWidth, "alias overflow");
        el("pause-115").click();
        await rename("47", "主站");
        assert(el("primary-only").textContent.includes("主站") && el("slider-115").value === "0", "keep draft");
        assert(!el("primary-mode") && !el("primary-enable") && !el("primary-bypass"), "read-only routing");
        assert(el("pressure-period").textContent.includes(`${count}/${count}`), "primary in comparison");
        el("rollout-apply").click();
        await tick();
        assert(el("confirm-rollout").open && el("confirm-to").textContent.includes(`${alias} · 0%`) &&
            el("confirm-note").textContent.includes(alias), "alias in confirmation");
        el("rollout-cancel").click();
        el("reset-draft").click();
        await rename("115", "");
        await rename("47", "");
        assert(document.querySelector("#host-115 .node-open").textContent === "115" && !el("current-shares").textContent.includes(alias), "restore IDs");
        if (count === 3) {
            el("member-ip").value = "192.0.2.4";
            el("register-member").click();
            await tick();
            assert(el("member-list").textContent.includes("e04") && !el("slider-e04"), "registration only");
            await rename("e04", "备用节点");
            assert(el("member-list").textContent.includes("备用节点") && !el("slider-e04"), "pending alias");
            document.querySelector('[data-task="preflight"]').click();
            await tick();
            assert(el("member-list").textContent.includes("预检通过"), "preflight result");
            document.querySelector('#member-list [data-slot="e04"]').click();
            await tick();
            assert(!document.querySelector('[data-rename="e04"]'), "cancel reservation");
            el("member-ip").value = "192.0.2.5";
            el("register-member").click();
            await tick();
            document.querySelector('[data-task="preflight"]').click();
            await tick();
            document.querySelector('[data-task="deploy"]').click();
            await tick();
            assert(el("member-list").textContent.includes("健康验收通过") && !el("slider-e05") &&
                !document.querySelector('[data-slot="e05"]'), "healthy, locked, no DNS");
            assert(document.documentElement.scrollWidth <= innerWidth, "commissioning overflow");
            document.querySelector('#member-list [data-slot="115"]').click();
            assert(el("slider-115").value === "0" && el("slider-120").value === "90", "drain draft");
            assert(el("preview-result").textContent.includes("115：40% → 0%，120：50% → 90%"), "pause details");
            assert(el("current-shares").textContent.includes("115 · 40%") && !el("confirm-rollout").open, "no publish");
            el("reset-draft").click();
            assert(!el("preview-result").textContent && el("slider-115").value === "40", "discard pause preview");
            assert(document.querySelectorAll("#slb-demo details").length === 7, "SLB cases");
            const split = [...document.querySelectorAll("#slb-demo details[open] b")].map(n => n.textContent);
            assert(split.join(",") === "12,17,19,0", "SLB skew");
            const skew = [...document.querySelectorAll("#slb-demo details")].find(d => d.textContent.includes("18/24"));
            skew.querySelector("summary").click();
            assert(skew.open && skew.textContent.includes("120 占用 16/24") && skew.textContent.includes("8.3 个百分点"), "pressure gap");
        }
        assert(document.documentElement.scrollWidth <= innerWidth, "overflow");
        await page("allocation-control");
        const id = count === 3 ? "120" : `e${String(count).padStart(2, "0")}`;
        assert(el("slider-" + id).valueAsNumber === (count === 3 ? 50 : 10), "initial");
        el("pause-" + id).click();
        el("preview").click();
        await tick();
        assert(el("preview-result").textContent.includes("仅预览"), "preview");
        assert(el("current-shares").textContent.includes(`${id} · ${count === 3 ? 50 : 10}%`), "draft only");
        el("rollout-apply").click();
        await tick();
        assert(el("confirm-rollout").open && el("confirm-to").textContent.includes(`${id} · 0%`), "dialog");
        el("rollout-confirm").click();
        await tick();
        assert(el("current-shares").textContent.includes(`${id} · 0%`), "readback");
        await page("live");
        const tab = async k => { document.querySelector(`[data-view="${k}"]`).click(); await tick(); };
        await tab(id);
        el("limit-select").value = "12";
        el("limit-select").dispatchEvent(new Event("change"));
        el("limit-apply").click();
        await tick();
        assert(el("limit-result").textContent.includes("已生效"), "limit sync");
        await tab("115");
        assert(el("limit-select").value === "24" && el("incident-host").textContent === "115", "isolated");
        await tab(id);
        assert(el("limit-select").value === "12" && el("incident-host").textContent === id, "paired");
        await tab("47");
        assert(!el("limit-panel").hidden && !el("web-counters").hidden && !el("relay-counters").hidden, "shared entry");
        assert(el("incident-host").textContent === "47" && el("limit-select").value === "24", "primary isolated");
        await page("allocation-control");
        el("auto-enable").click();
        await tick();
        assert(el("primary-only").disabled && el("slider-115").disabled && !el("auto-disable").disabled, "automatic lock");
        el("auto-disable").click();
        await tick();
        assert(!el("primary-only").disabled && el("automation-history").children.length === 2, "manual takeover");
        el("primary-only").click();
        await tick();
        el("rollout-confirm").click();
        await tick();
        assert(el("provider").textContent === "仅 47", "rollback");
        document.body.textContent = "FLEET_OK";
    } catch (err) {
        document.body.textContent = `FLEET_ERROR: ${err.message}`;
    }
}

async function topology(count) {
    const el = id => document.getElementById(id);
    const q = selector => document.querySelector(selector);
    const assert = (ok, reason) => { if (!ok) throw new Error(reason); };
    const tick = () => new Promise(resolve => setTimeout(resolve, 50));
    const violations = [];
    document.addEventListener("securitypolicyviolation", event => violations.push(event.violatedDirective));
    window.confirm = () => true;

    // Faults are injected between the page and the offline mock.
    const fault = {};
    const mock = window.fetch;
    window.fetch = async (path, options) => {
        if (fault.lost && path.endsWith(`/${fault.lost}/load.json`)) return new Response("", { status: 503 });
        if (fault.web && path === "primary-load.json") return new Response("", { status: 503 });
        if (fault.dns && path === "dns.json") return new Response("", { status: 503 });
        const response = await mock(path, options);
        if (fault.otherFleet && path === "auto-dns") {
            return Response.json({ ...await response.json(), fleet: "0".repeat(64) });
        }
        if (fault.origin && path.endsWith(`/${fault.origin}/load.json`)) {
            const data = await response.json();
            data.totals.originActive = data.totals.originLimit;
            data.latest.cpu = null;
            return Response.json(data);
        }
        if (fault.partial && path.endsWith(`/${fault.partial}/load.json`)) {
            const data = await response.json();
            data.interval.complete = false;
            return Response.json(data);
        }
        if (fault.gaps && path.endsWith(`/${fault.gaps}/load.json`)) {
            const data = await response.json();
            data.totals.originRejected = null;
            return Response.json(data);
        }
        if (fault.full && path.endsWith(`/${fault.full}/load.json`)) {
            const data = await response.json();
            for (const row of data.history.slice(-3)) row[11] = 2;
            data.latest.active = data.totals.originActive = data.latest.limit;
            return Response.json(data);
        }
        if (fault.stale && path === "dispatch.json") {
            const data = await response.json();
            data.fronts[fault.stale].feedAt -= 60000;
            return Response.json(data);
        }
        return response;
    };
    const until = async (done, reason) => {
        for (let i = 0; i < 60; i++) {
            if (done()) return;
            if (i % 8 === 0) el("refresh").click();
            await tick();
        }
        throw new Error(reason);
    };
    const title = () => el("hero-title").textContent;
    const node = id => q(`#topology [data-node="${id}"]`);
    const press = async (target, key) => {
        if (key) target.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true }));
        else target.dispatchEvent(new MouseEvent("click", { bubbles: true }));
        await tick();
    };
    const op = name => q(`#inspector [data-op="${name}"]`);
    const part = (role, id) => q(`#topology .flow[data-role="${role}"][data-of="${id}"]`);
    const arc = (from, to) => q(`#topology .fan .flow[data-from="${from}"][data-to="${to}"]`);
    const fanSize = () => document.querySelectorAll("#topology .fan .flow").length;
    const hover = async (selector, type = "mouseenter") => {
        q(selector).dispatchEvent(new MouseEvent(type));
        await tick();
    };
    const inspected = () => q("#inspector .identity strong")?.textContent;
    try {
        await until(() => node("47") && title().includes("带宽偏高"), "initial map");
        assert(document.querySelectorAll("#topology [data-node]").length === count * 2, "two plates per node");
        assert(inspected() === "47" && !op("pause"), "primary cannot be paused");

        // The worker's state colours a band, and attention follows the alert.
        fault.full = "115";
        await until(() => title().includes("115 满载"), "alert headline");
        assert(inspected() === "115", "alert selected");
        assert(part("in", "115").classList.contains("tone-alert"), "incoming segment takes the executor's colour");
        assert(part("self", "47").classList.contains("tone-ok"), "healthy local band");
        // The overview never draws a pair link; the one cross pair appears on demand.
        assert(fanSize() === 0 && !q("#topology svg.focused"), "overview without pair links");
        await hover('[data-key="in-47"]');
        assert(fanSize() === 1 && arc("47", "115").classList.contains("tone-alert"), "cross link takes the worker colour");
        await hover('[data-key="in-47"]', "mouseleave");
        assert(fanSize() === 0, "fan follows the pointer");
        const ledger = id => el("host-" + id);
        assert(ledger("115").classList.contains("tone-alert") && ledger("115").textContent.includes("并发已满") &&
            el("live-title").textContent.includes("115 有告警"), "ledger alert");
        delete fault.full;
        await until(() => !title().includes("拒绝"), "alert cleared");

        // Neither a saturated origin nor a missing reading may look healthy or zero.
        fault.origin = "115";
        await until(() => node("115").classList.contains("tone-alert"), "full origin");
        await press(node("115"));
        const cpu = [...document.querySelectorAll("#inspector .gauges > div")].find(n => n.textContent.includes("CPU"));
        assert(cpu.textContent.includes("—") && !cpu.querySelector("progress"), "no meter for unknown");
        assert(ledger("115").querySelectorAll(".node-value")[3].textContent === "—", "unknown CPU in ledger");
        delete fault.origin;
        await until(() => node("115").classList.contains("tone-ok"), "origin cleared");

        // One fan at a time, in one direction. A press keeps it, a second
        // press or Escape drops it, and only then does Escape close the inspector.
        await press(q('[data-key="in-47"]'));
        assert(fanSize() === 1 && q("#topology svg.focused") && q('[data-key="in-47"]').getAttribute("aria-pressed") === "true" &&
            q('[data-key="in-47"]').classList.contains("focus"), "press locks the fan");
        await hover('[data-key="in-47"]', "mouseleave");
        assert(fanSize() === 1, "locked fan stays after the pointer leaves");
        await press(q('[data-key="in-47"]'));
        assert(fanSize() === 0 && !q("#topology svg.focused") && q('[data-key="in-47"]').getAttribute("aria-pressed") === "false", "second press drops the fan");
        await hover('[data-key="ex-115"]');
        assert(fanSize() === 1 && arc("47", "115") && q('[data-key="ex-115"]').classList.contains("focus"), "executor plate shows where the work came from");
        window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
        await tick();
        assert(fanSize() === 0 && !el("inspector").hidden, "Escape drops the fan and keeps the inspector");
        q('[data-key="in-47"]').focus();
        await tick();
        assert(fanSize() === 1, "keyboard focus previews");
        q('[data-key="in-47"]').blur();
        await tick();
        assert(fanSize() === 0, "blur ends the preview");
        // A plate that keeps everything local has nothing to fan out.
        await press(q('[data-key="in-115"]'));
        assert(inspected() === "115" && fanSize() === 0 && !q("#topology svg.focused"), "local-only plate only selects");

        fault.web = true;
        await until(() => node("47").classList.contains("tone-unknown"), "unverified primary");
        assert(ledger("47").classList.contains("tone-unknown"), "unverified row");
        delete fault.web;
        await until(() => node("47").classList.contains("tone-ok"), "primary verified");

        fault.lost = "120";
        await until(() => ledger("120").classList.contains("tone-unknown"), "missing row");
        assert(ledger("120").textContent.includes("读不到") && !ledger("120").querySelector(".spark") &&
            [...ledger("120").querySelectorAll(".node-value")].every(n => n.textContent === "—"), "missing row is not zero");
        delete fault.lost;
        await until(() => ledger("120").classList.contains("tone-ok"), "row back");

        // Neither missing counters nor a failed inventory read may pass for healthy.
        fault.gaps = "120";
        await until(() => ledger("120").classList.contains("tone-unknown"), "missing counters");
        assert(!el("live-kicker").textContent.includes("无告警"), "no all clear with gaps");
        delete fault.gaps;
        await until(() => ledger("120").classList.contains("tone-ok"), "counters back");
        fault.partial = "120";
        await until(() => ledger("120").classList.contains("tone-unknown"), "partial minute");
        delete fault.partial;
        await until(() => ledger("120").classList.contains("tone-ok"), "full minute");
        fault.dns = true;
        await until(() => ledger("120").classList.contains("tone-unknown"), "stale inventory");
        assert(!el("live-kicker").textContent.includes("无告警") &&
            !document.querySelector("#node-table .spark") && !ledger("120").textContent.includes("DNS 1"), "no old readings");
        delete fault.dns;
        await until(() => ledger("120").classList.contains("tone-ok"), "inventory back");

        // The dialog names the node asked for, even without a snapshot of it.
        await press(node("120"));
        await press(op("limit"));
        el("limit-close").click();
        fault.lost = "115";
        await until(() => node("115").classList.contains("tone-unknown"), "115 missing");
        await press(node("115"));
        await press(op("limit"));
        assert(el("limit-title").textContent.includes("115") && el("limit-apply").disabled &&
            el("limit-status").textContent.includes("读不到"), "limit dialog without data");
        el("limit-close").click();
        delete fault.lost;
        await until(() => node("115").classList.contains("tone-ok"), "115 back");

        fault.otherFleet = true;
        el("refresh").click();
        for (let i = 0; i < 6; i++) await tick();
        await press(node("120"));
        await press(op("pause"));
        assert(el("inspector-message").textContent.includes("调度状态待确认") && !el("confirm-rollout").open, "fleet gate");
        delete fault.otherFleet;
        el("refresh").click();
        for (let i = 0; i < 6; i++) await tick();

        // Long aliases never run into the numbers beside them.
        await press(node("115"));
        await press(op("rename"));
        el("alias-input").value = "示例区域西湖主力节点";
        el("alias-save").click();
        await until(() => node("115").textContent.includes("示例区域"), "alias on map");
        for (const plate of document.querySelectorAll('#topology [data-node="115"]')) {
            const boxes = [...plate.querySelectorAll("text")].map(n => n.getBBox()).filter(b => b.width);
            const clash = boxes.some((a, i) => boxes.slice(i + 1).some(b => a.x < b.x + b.width - 1 &&
                b.x < a.x + a.width - 1 && a.y < b.y + b.height - 4 && b.y < a.y + a.height - 4));
            assert(!clash, "labels overlap");
        }
        const tags = [...document.querySelectorAll("#topology .tag rect")].map(n => n.getBBox());
        assert(!tags.some((a, i) => tags.slice(i + 1).some(b => a.x < b.x + b.width && b.x < a.x + a.width &&
            a.y < b.y + b.height && b.y < a.y + a.height)), "flow labels stack");

        op("rename").focus();
        window.dispatchEvent(new Event("traffic-controls"));
        assert(document.activeElement === op("rename"), "focus survives redraw");

        await press(node("120"), "Enter");
        assert(inspected() === "120" && node("120").getAttribute("aria-current") === "true", "keyboard select");

        fault.lost = "120";
        await until(() => title().includes("120 暂无数据"), "missing headline");
        assert(node("120").classList.contains("tone-unknown") && el("topo-out").textContent === "—", "missing is not zero");
        delete fault.lost;
        await until(() => node("120").classList.contains("tone-ok"), "recovered");

        fault.stale = "47";
        await until(() => title().includes("调度样本不完整"), "stale dispatch");
        assert(!q("#topology .flow") && el("dispatch-requests").textContent === "—", "no partial totals");
        const stale = el("dispatch-table").tBodies[0].rows[0];
        assert(el("dispatch-summary").textContent.includes("尚未齐全") &&
            [...stale.querySelectorAll("b")].every(b => b.textContent === "—"), "stale front is not counted");
        delete fault.stale;
        await until(() => part("out", "47") && part("in", "115"), "segments return");

        assert(op("limit"), "limit action");
        await press(op("limit"));
        assert(el("limit-dialog").open && el("limit-title").textContent.includes("120"), "limit dialog");
        el("limit-close").click();

        const share = () => el("slider-120").value;
        const before = share();
        if (count === 3) {
            await press(op("pause"));
            assert(el("inspector-message").textContent.includes("无法") && op("manual") &&
                !el("confirm-rollout").open && share() === before, "no safe plan");
        } else {
            // An unrelated draft survives a cancelled confirmation.
            el("pause-115").click();
            await press(op("pause"));
            for (let i = 0; i < 10 && !el("confirm-rollout").open; i++) await tick();
            assert(el("confirm-rollout").open && el("confirm-to").textContent.includes("120 · 0%"), "confirm in place");
            assert(location.hash !== "#allocation-control", "stays on the map");
            el("refresh").click();
            await tick();
            assert(el("confirm-rollout").open, "refresh keeps the dialog");
            el("rollout-cancel").click();
            await tick();
            assert(share() === before && el("slider-115").value === "0", "earlier draft restored");
            el("reset-draft").click();

            el("auto-enable").click();
            await tick();
            await press(op("pause"));
            assert(el("inspector-message").textContent.includes("自动分流") && !el("confirm-rollout").open, "automatic lock");
            el("auto-disable").click();
            await tick();

            await press(op("pause"));
            for (let i = 0; i < 10 && !el("confirm-rollout").open; i++) await tick();
            el("rollout-confirm").click();
            await until(() => node("120").classList.contains("tone-paused"), "paused");
            const routed = () => q("#inspector .drain-facts li").textContent;
            await until(() => routed().includes(`✓ 0 / ${count}`), "scheduler drained");
            fault.stale = "47";
            await until(() => routed().includes("1 台无数据"), "drain with a stale entry");
            assert(!routed().includes("✓"), "stale entry is not drained");
            delete fault.stale;
        }

        if (count < 10) {
            el("open-members").click();
            await tick();
            el("member-ip").value = "203.0.113.9";
            el("register-member").click();
            await tick();
            el("close-members").click();
            const id = `e${String(count + 1).padStart(2, "0")}`;
            assert(el("topo-pending").textContent.includes(id) && el("topo-pending").textContent.includes("环境预检"), "pending row");
            assert(!node(id), "not routed before commissioning");
        }
        await press(op("close"));
        assert(el("inspector").hidden && document.activeElement?.dataset?.key === "in-120", "inspector closes and focus returns to the node");
        // Escape answers on the map only, not on another page.
        await until(() => part("out", "47"), "segments back after the stale entry");
        await press(q('[data-key="in-47"]'));
        assert(fanSize() === 1, "fan locked again");
        location.hash = "live";
        await tick();
        window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
        await tick();
        assert(el("dispatch").hidden && fanSize() === 1, "Escape is ignored off the map");
        location.hash = "dispatch";
        await tick();
        window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
        await tick();
        assert(fanSize() === 0 && !el("inspector").hidden, "Escape drops the fan on the map");
        window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
        await tick();
        assert(el("inspector").hidden, "second Escape closes the inspector");
        el("refresh").click();
        await tick();
        assert(el("inspector").hidden, "stays closed");
        assert(!violations.length, "CSP " + violations.join(","));
        assert(document.documentElement.scrollWidth <= innerWidth, "overflow");
        document.body.textContent = "FLEET_OK";
    } catch (err) {
        document.body.textContent = `FLEET_ERROR: ${err.message}`;
    }
}

for (const [count, width] of [[3, 1366], [4, 375], [5, 1366], [5, 375], [10, 1366], [10, 375]]) {
    test(`isolated Traffic UI: ${count} entries at ${width}px`, { skip: !process.env.CHROMIUM }, async t => {
        await run(t, page(count, exercise, count === 3), width, 4000);
    });
}
for (const count of [3, 5, 10]) {
    test(`topology states and node actions: ${count} entries`, { skip: !process.env.CHROMIUM }, async t => {
        await run(t, page(count, topology), 1366, 30000);
    });
}

// The shape a busy pool settles into: every node hands most of its requests
// to the others. The overview must stay free of pair links and crossings.
async function mesh(count) {
    const el = id => document.getElementById(id);
    const q = selector => document.querySelector(selector);
    const assert = (ok, reason) => { if (!ok) throw new Error(reason); };
    const tick = () => new Promise(resolve => setTimeout(resolve, 50));
    try {
        for (let i = 0; i < 60 && !q('#topology .flow[data-role="out"]'); i++) await tick();
        const ids = [...document.querySelectorAll('#topology [data-key^="in-"]')].map(n => n.dataset.node);
        const { fronts } = await (await window.fetch("dispatch.json")).json();
        const req = (from, to) => fronts[from].windows[20].nodes[to].requests;
        const entered = id => ids.reduce((sum, to) => sum + req(id, to), 0);
        const executed = id => ids.reduce((sum, from) => sum + req(from, id), 0);
        const zh = n => n.toLocaleString("zh-CN");
        assert(ids.length === count && !q("#topology .fan .flow") && !q("#topology svg.focused"), "overview without pair links");
        for (const id of ids) {
            const text = role => q(`#topology .flow[data-role="${role}"][data-of="${id}"] title`).textContent;
            assert(text("out").includes(`转出 ${zh(entered(id) - req(id, id))}`) && text("in").includes(`转入 ${zh(executed(id) - req(id, id))}`) &&
                text("self").includes(`本机处理 · ${zh(req(id, id))} 次`), `segment totals for ${id}`);
        }
        // A segment's height is its total, not a per-pair floor added up.
        const tall = id => Number(q(`#topology .flow[data-role="out"][data-of="${id}"] rect`).getAttribute("height"));
        for (const a of ids) for (const b of ids) {
            const [ha, hb] = [tall(a), tall(b)], [na, nb] = [entered(a) - req(a, a), entered(b) - req(b, b)];
            assert(Math.abs(ha * nb - hb * na) < 0.5, `segment height follows the count: ${a} vs ${b}`);
        }
        const boxes = [...document.querySelectorAll("#topology .labels :is(.tag rect, .on-band, .tiny)")].map(n => n.getBBox());
        const clash = (a, b) => a.x < b.x + b.width - 1 && b.x < a.x + a.width - 1 && a.y < b.y + b.height - 1 && b.y < a.y + a.height - 1;
        assert(!boxes.some((a, i) => boxes.slice(i + 1).some(b => clash(a, b))), "overview labels do not overlap");
        // Each direction: one link per peer, none crossing another, one count
        // at the far end of each link.
        for (const [key, near, far] of [["in", "from", "to"], ["ex", "to", "from"]]) {
            const plate = q(`[data-key="${key}-${ids[1]}"]`);
            plate.dispatchEvent(new MouseEvent("mouseenter"));
            await tick();
            const links = [...document.querySelectorAll("#topology .fan .flow")];
            assert(links.length === count - 1 && links.every(l => l.dataset[near] === ids[1]), `${key} fan has one link per peer`);
            const lines = links.map(link => {
                const path = link.querySelector("path"), length = path.getTotalLength(), points = [];
                for (let i = 0; i <= 24; i++) { const p = path.getPointAtLength(length * i / 24); points.push([p.x, p.y]); }
                return points;
            });
            const yAt = (points, x) => {
                for (let i = 1; i < points.length; i++) {
                    if (points[i][0] < x) continue;
                    const [x0, y0] = points[i - 1], [x1, y1] = points[i];
                    return y0 + (y1 - y0) * (x - x0) / (x1 - x0 || 1);
                }
                return points.at(-1)[1];
            };
            const x0 = lines[0][0][0], x1 = lines[0].at(-1)[0];
            for (let k = 1; k < 24; k++) {
                const x = x0 + (x1 - x0) * k / 24;
                const byRow = links.map((link, i) => [ids.indexOf(link.dataset[far]), yAt(lines[i], x)]).sort((a, b) => a[0] - b[0]);
                assert(byRow.every(([, y], i) => i === 0 || y >= byRow[i - 1][1] - 0.01), `${key} fan keeps its row order at x=${x.toFixed(0)}`);
            }
            const tags = [...document.querySelectorAll("#topology .fan .tag rect")].map(n => n.getBBox());
            assert(tags.length === count - 1 && !tags.some((a, i) => tags.slice(i + 1).some(b => clash(a, b))), `${key} fan counts do not overlap`);
            plate.dispatchEvent(new MouseEvent("mouseleave"));
            await tick();
            assert(!q("#topology .fan .flow"), `${key} fan closes`);
        }
        // The inspector lists every peer with both directions, in one or two groups.
        const groups = count - 1 > 5 ? 2 : 1;
        assert(document.querySelectorAll("#inspector .routes tr").length === Math.ceil((count - 1) / groups) + 1 &&
            document.querySelectorAll("#inspector .routes th[scope=row]").length === count - 1, "peer table");
        assert(el("inspector").scrollHeight <= el("inspector").clientHeight, "inspector fits without scrolling");
        assert(document.documentElement.scrollWidth <= innerWidth, "overflow");
        document.body.textContent = "FLEET_OK";
    } catch (err) {
        document.body.textContent = `FLEET_ERROR: ${err.message}`;
    }
}
for (const count of [3, 5, 10]) {
    test(`topology with a full mesh: ${count} entries`, { skip: !process.env.CHROMIUM }, async t => {
        await run(t, page(count, mesh, false, "mesh"), 1366, 30000);
    });
}

async function run(t, html, width, budget) {
    const server = createServer((req, res) => {
        if (req.url !== "/") return res.writeHead(404).end();
        res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" }).end(html);
    });
    await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
    t.after(() => server.close());
    const { stdout } = await promisify(execFile)(process.env.CHROMIUM, [
        "--headless", "--disable-background-networking", "--disable-gpu", "--no-first-run",
        `--window-size=${width},900`, `--virtual-time-budget=${budget}`, "--dump-dom",
        `http://127.0.0.1:${server.address().port}/`,
    ], { timeout: 30000, maxBuffer: 4000000 });
    assert.equal(stdout.match(/<body>([^<]{1,160})<\/body>/)?.[1], "FLEET_OK");
}
