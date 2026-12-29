"use strict";

// Same freshness rule for totals, the matrix and the error table.
const isFresh = (f, at) => !!f && at - f.feedAt <= 35000 && at - f.at <= 35000;

function balance(ids, fronts, at, minutes) {
    if (!ids.length || ids.some(id => {
        const f = fronts[id], w = f?.windows?.[minutes];
        return !w || !isFresh(f, at) ||
            ids.some(k => !f.nodes[k] || !w.nodes[k]);
    })) return null;
    const rows = ids.map(id => {
        const w = fronts[id].windows[minutes];
        return { id, entered: ids.reduce((v, k) => v + w.nodes[k].requests, 0),
            executed: ids.reduce((v, k) => v + fronts[k].windows[minutes].nodes[id].requests, 0),
            inflight: ids.reduce((v, k) => v + fronts[k].nodes[id].inflight, 0),
            local: w.nodes[id].requests, rejected: w.rejected };
    });
    const sum = key => rows.reduce((v, row) => v + row[key], 0);
    const requests = sum("entered");
    const coverage = Math.min(...ids.map(id => (fronts[id].at - fronts[id].windows[minutes].since) / 1000));
    return { rows, requests, remote: requests - sum("local"), inflight: sum("inflight"),
        rejects: sum("rejected"), coverage: Math.floor(coverage) };
}

if (typeof module !== "undefined") module.exports = { balance };

const dispatchPanel = typeof document === "undefined" ? null : (() => {
    const topology = topologyPanel();
    const el = id => document.getElementById("dispatch-" + id);
    const table = el("table");
    const buttons = document.querySelectorAll("[data-dispatch]");
    const num = n => n == null ? "—" : n.toLocaleString("zh-CN");
    const element = (tag, text, cls = "") => {
        const node = document.createElement(tag);
        node.textContent = text;
        node.className = cls;
        return node;
    };
    let state = null, view = "map";

    function heading(columns) {
        const tr = table.createTHead().insertRow();
        for (const label of columns) {
            const th = element("th", label);
            th.scope = "col";
            tr.append(th);
        }
    }
    function line(label, columns) {
        const row = (table.tBodies[0] || table.createTBody()).insertRow();
        const th = element("th", label);
        th.scope = "row";
        row.append(th);
        for (const v of columns) row.insertCell().append(v);
        return row;
    }
    function scheduling(ids, fronts, minutes, direct, at) {
        // The matrix is also kept current behind the map.
        const matrix = view !== "errors";
        heading(matrix ? ["入口 ↓ / 执行 →", ...ids.map(nodeName), "合计"] :
            ["入口", "推送年龄", "就绪", "等待中", "曾排队", "改派", "排队拒绝", "后端 503", "传输失败"]);
        let assigned = 0, remote = 0, coverage = minutes * 60, complete = true;
        for (const id of ids) {
            const f = fronts[id], w = f?.windows[minutes];
            const fresh = isFresh(f, at);
            const covered = !!w && ids.every(k => f.nodes[k] && w.nodes[k]);
            const sum = field => covered ? Object.values(w.nodes).reduce((s, n) => s + n[field], 0) : null;
            if (!covered || !fresh) complete = false;
            else {
                coverage = Math.min(coverage, Math.floor((f.at - w.since) / 1000));
                assigned += sum("requests");
                remote += sum("requests") - w.nodes[id].requests;
            }
            if (matrix) {
                const cells = ids.map(k => {
                    const n = f?.nodes[k], count = w?.nodes[k]?.requests;
                    const label = !n ? "无数据" : !fresh ? "过期" : !n.weight ? "停用" :
                        !n.ready ? "未就绪" : `在途 ${n.inflight}`;
                    const cell = element("div", "", !n || !fresh || !n.ready ? "dispatch-off" :
                        id === k ? "dispatch-self" : count ? "dispatch-routed" : "dispatch-idle");
                    cell.append(element("b", fresh ? num(count) : "—"), element("small", label));
                    if (n && fresh) cell.title = `请求权重 ${n.weight} · 当前在途 ${n.inflight}`;
                    return cell;
                });
                line(nodeName(id), [...cells, fresh ? num(sum("requests")) : "—"]);
            } else {
                const ready = fresh ? ids.filter(k => f.nodes[k]?.ready).length : 0;
                line(nodeName(id), [element("span", f ? `${Math.max(0, Math.floor((at - f.feedAt) / 1000))} 秒` : "—",
                    fresh ? "" : "warn"), ...(fresh ? [`${ready}/${ids.length}`, num(f.waiting), num(w?.queued),
                    num(sum("diverted")), num(w?.rejected), num(sum("backend503")), num(sum("failures"))] : Array(7).fill("—"))]);
            }
        }
        const span = coverage < minutes * 60 - 20 ? ` · 最短覆盖 ${coverage} 秒` : "";
        el("summary").textContent = (complete ? `调度 ${num(assigned)} 次 · 跨机 ${num(remote)} 次${span}` :
            "调度样本尚未齐全，暂不合计") + (direct ? "。直连请求不计入矩阵。" : "。");
        el("note").textContent = matrix ?
            "按行看入口、按列看最终处理节点，对角线为本机。数字为时段内分配次数，下方为采样时的在途请求或状态。独立健康探针不计入分配。" :
            "等待中和就绪为当前快照，其余为区间计数。改派只发生在上传前，后端 503 与调度器排队拒绝分别统计。重启或采样中断后重新累计。";
    }
    function render() {
        table.replaceChildren();
        const minutes = Number(el("window").value);
        const stats = state && balance(state.ids, state.fronts, state.at, minutes);
        for (const k of ["requests", "remote", "inflight", "rejects"]) el(k).textContent = num(stats?.[k]);
        el("rejects").classList.toggle("fault", !!stats?.rejects);
        el("mode").classList.add("locked");
        if (!state) {
            el("mode").textContent = "状态未知";
            el("time").textContent = el("ready").textContent = el("note").textContent = "";
            el("summary").textContent = "等待有效的节点清单与采样。";
            el("requests-label").textContent = "调度请求";
            topology?.draw(null);
            return;
        }
        const { ids, fronts, at } = state;
        const mode = id => isFresh(fronts[id], at) ? fronts[id].mode : null;
        const bypassed = ids.filter(id => mode(id) === "direct").length;
        const direct = bypassed === ids.length;
        const enabled = ids.filter(id => mode(id) === "slb").length;
        const sources = ids.filter(id => isFresh(fronts[id], at));
        const paths = ids.flatMap(id => ids.filter(k => k !== id && fronts[id]?.nodes[k]?.ready &&
            isFresh(fronts[id], at)));
        const wanted = ids.length * (ids.length - 1);
        el("mode").textContent = direct ? "公网直连" : enabled ?
            `${enabled} / ${ids.length} 入口已启用${bypassed ? ` · ${bypassed} 直连` : ""}` :
            bypassed ? `${bypassed} / ${ids.length} 入口直连 · 其余待确认` : "入口模式待确认";
        el("mode").classList.toggle("locked", enabled !== ids.length || !stats);
        el("time").textContent = "采样于 " + new Date(at).toLocaleTimeString("zh-CN", { hour12: false });
        el("ready").textContent = `采集 ${sources.length}/${ids.length} 台 · 跨机就绪 ${paths.length}/${wanted}`;
        el("ready").classList.toggle("warn", paths.length !== wanted);
        el("requests-label").textContent = `近 ${minutes === 60 ? "1 小时" : minutes + " 分钟"}调度请求`;
        topology?.draw({ ...state, minutes, stats });
        scheduling(ids, fronts, minutes, bypassed > 0, at);
    }
    for (const button of buttons) button.onclick = () => {
        view = button.dataset.dispatch;
        for (const b of buttons) b.setAttribute("aria-pressed", String(b === button));
        document.getElementById("dispatch").dataset.tab = view;
        table.parentElement.scrollLeft = 0;
        render();
    };
    el("window").onchange = render;
    return { update(fleet, weights, hosts, data, health) {
        const valid = fleet && data?.fleet === fleet.revision;
        state = fleet ? { ids: fleet.nodes.filter(n => n.dns).map(n => n.id), hosts, weights,
            nodes: fleet.nodes, revision: fleet.revision, health: health ?? {},
            fronts: valid ? data.fronts : {}, at: valid ? data.at : Date.now() } : null;
        render();
    } };
})();

// The request topology: DNS allocation → receiving front → executing worker →
// paired origin. Band widths are scheduler counts for the selected window. A
// node has one colour, taken from its state; selection only deepens it.
function topologyPanel() {
    const byKey = id => document.getElementById(id);
    const host = byKey("topology"), scroll = host.parentElement, inspector = byKey("inspector");
    const NS = "http://www.w3.org/2000/svg";
    let state = null, members = null, selected = null, picked = false, message = "", offerManual = false;
    // The overview never draws pair links. One plate in focus expands that
    // node's pairs in one direction: the pointer decides which, a click keeps
    // them when the pointer leaves, Escape returns to the overview.
    let pointer = null, keyed = null, locked = null, lastPoint = null, scene = null;
    const keyOf = focus => focus ? `${focus.id}:${focus.side}` : "";
    // Same query as the one-screen shell in console.css.
    const fitted = window.matchMedia("(min-width: 901px) and (min-height: 560px)");

    function svg(tag, attrs, parent, text) {
        const node = document.createElementNS(NS, tag);
        for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
        if (text !== undefined) node.textContent = text;
        parent?.append(node);
        return node;
    }
    function make(tag, text, cls = "") {
        const node = document.createElement(tag);
        node.textContent = text;
        if (cls) node.className = cls;
        return node;
    }
    const measure = text => [...text].reduce((sum, c) => sum + (c.charCodeAt(0) > 255 ? 12 : 7.4), 12);
    const brief = (name, max = 8) => { const chars = [...name]; return chars.length > max ? chars.slice(0, max - 1).join("") + "…" : name; };
    // A count on a sheet-coloured plate, sized to its text and anchored at x.
    // A segment too thin to carry its count gets a borderless plate instead.
    // data-node stays exclusive to the interactive plates; parts use data-of.
    function tag(parent, x, y, text, tone, { anchor = "middle", role, node, lit, quiet } = {}) {
        const w = measure(text), left = anchor === "end" ? x - w : anchor === "start" ? x : x - w / 2;
        const g = svg("g", { class: `tag tone-${tone}${lit ? " lit" : ""}${quiet ? " quiet" : ""}`,
            ...(role && { "data-role": role, "data-of": node }) }, parent);
        svg("rect", { x: left, y: y - 9, width: w, height: 18 }, g);
        svg("text", { x: left + w / 2, y: y + 4, "text-anchor": "middle" }, g, text);
    }
    const num = n => n == null ? "—" : n.toLocaleString("zh-CN");
    const mbps = n => Number.isFinite(n) ? n.toFixed(1) : "—";
    const percent = (n, digits = 0) => Number.isFinite(n) ? `${n.toFixed(digits)}%` : "—";
    const clock = at => new Date(at).toLocaleTimeString("zh-CN", { hour12: false });

    // Alerts use the monitoring page's own conditions. Missing data is its own
    // state so that it can never pass for a healthy, idle node.
    function status(node) {
        const list = state.health[node.id] ?? [];
        if (list.some(item => item.code !== "unverified")) return { tone: "alert", glyph: "▲", label: "告警", list };
        if (!state.hosts[node.id]) return { tone: "unknown", glyph: "?", label: "无数据", list };
        if (list.length) return { tone: "unknown", glyph: "?", label: "待确认", list };
        if (node.dns && state.weights?.[node.id] === 0) return { tone: "paused", glyph: "○", label: "已暂停分流", list };
        return { tone: "ok", glyph: "●", label: node.dns ? "正常" : "未加入 DNS", list };
    }
    // Counts under different limits cannot be combined into one ratio.
    const busy = d => d && d.totals.originLimit === d.latest.limit && Number.isInteger(d.totals.originActive) &&
        Number.isInteger(d.latest.active) ? Math.max(d.latest.active, d.totals.originActive) : null;
    const partial = () => !!state.stats && state.stats.coverage < state.minutes * 60 - 20;
    const directNodes = () => state.ids.filter(id => isFresh(state.fronts[id], state.at) && state.fronts[id].mode === "direct");
    const directNames = list => list.length === state.ids.length ? "全部入口" : `${list.map(nodeName).join("、")} 入口`;
    // What the schedulers still send to a node. A silent entry might still be sending.
    function routing(id) {
        const fronts = state.ids.map(k => state.fronts[k]).filter(f => f?.nodes[id] && isFresh(f, state.at));
        return { fronts: fronts.length, missing: state.ids.length - fronts.length,
            routed: fronts.filter(f => f.mode !== "direct" && f.nodes[id].weight > 0).length,
            sending: fronts.reduce((sum, f) => sum + f.nodes[id].inflight, 0) };
    }
    const flow = (from, to) => state.stats ? state.fronts[from]?.windows[state.minutes]?.nodes[to]?.requests ?? 0 : 0;

    // Counted conditions look back one minute, so only a full node is "rejecting" now.
    const severity = [["reject", "近 1 分钟拒绝过请求"], ["forward", "近 1 分钟转发失败"], ["full", "并发已满"],
        ["oom", "出现过内存终止"], ["memory", "内存紧张"], ["upstream", "近 1 分钟遇到上游 5xx"],
        ["decode", "近 1 分钟解压校验失败"], ["backhaul", "回程链路异常"], ["fallback", "已回退为透传"]];

    function headline() {
        const kicker = byKey("hero-kicker"), title = byKey("hero-title"), deck = byKey("hero-deck"), out = byKey("topo-out");
        const say = (tone, label, parts, facts) => {
            kicker.textContent = label;
            kicker.className = "hero-kicker tone-" + tone;
            title.replaceChildren(...parts.map(part => typeof part === "string" ? part : make("em", part.id, "tone-" + part.tone)));
            deck.replaceChildren(...facts.filter(Boolean).map(text => make("span", text)));
        };
        if (!state) {
            out.textContent = "—";
            say("unknown", "? 状态未知", ["暂时无法确认集群状态。"], ["节点清单或 DNS 采样不可用，下方不显示拓扑。"]);
            return;
        }
        const rows = state.nodes.map(node => ({ node, ...status(node) }));
        const of = tone => rows.filter(row => row.tone === tone);
        const alerts = of("alert"), unknown = of("unknown"), paused = of("paused"), ok = of("ok");
        const sent = rows.map(r => state.hosts[r.node.id]?.latest.tx);
        out.textContent = sent.every(Number.isFinite) ? mbps(sent.reduce((sum, n) => sum + n, 0)) : "—";
        const names = list => list.map(row => nodeName(row.node.id)).join("、");
        const waiting = members?.pending.length ? `${members.pending.map(n => n.id).join("、")} 接入中` : "";
        // Same 85% of planned bandwidth that the monitoring cards flag.
        const { stats } = capacityPlan({ nodes: state.nodes }, state.weights, state.hosts);
        const busiest = state.nodes.filter(n => stats[n.id]?.tx >= 0.85 * n.plannedMbps);
        // One node keeps the full sentence; several share one line instead of
        // repeating it per node, so the deck does not push the topology down.
        const load = n => percent(stats[n.id].tx * 100 / n.plannedMbps, 1);
        const heavy = busiest.length < 2 ? busiest.map(n => `${nodeName(n.id)} 出站偏高：20 分钟 P95 为规划带宽的 ${load(n)}`) :
            [`出站偏高 · 20 分钟 P95 / 规划带宽：${busiest.map(n => `${nodeName(n.id)} ${load(n)}`).join(" · ")}`];
        const direct = directNodes();
        const bypass = direct.length ? `${directNames(direct)}为公网直连，直连请求不经调度器、不计入次数` : "";
        const isLost = row => !state.hosts[row.node.id];
        const tail = [
            bypass,
            ...heavy,
            ok.length && ok.length < rows.length ? `其余 ${ok.length} 台正常` : "",
            paused.length && alerts.length + unknown.length ? `${names(paused)} 已暂停分流` : "",
            // Behind an alert, say which kind of unknown the other nodes are.
            unknown.length && alerts.length ? `${names(unknown)} ${unknown.every(isLost) ? "无数据" : unknown.some(isLost) ? "无数据或待确认" : "状态待确认"}` : "",
            state.weights ? "" : "DNS 分流比例暂时读不到",
            waiting, state.stats ? "" : "调度样本不完整",
            partial() ? `调度样本最短只覆盖 ${state.stats.coverage} 秒` : "",
        ];
        const subject = (row, text) => ["节点 ", { id: nodeName(row.node.id), tone: row.tone }, ` ${text}。`];
        if (alerts.length) {
            const rank = row => {
                const i = severity.findIndex(([code]) => row.list.some(item => item.code === code));
                return i < 0 ? severity.length : i;
            };
            const first = alerts.slice().sort((a, b) => rank(a) - rank(b))[0], d = state.hosts[first.node.id];
            const facts = [first.list.map(item => item.text).join(" "),
                d ? `${alerts.length > 1 ? nodeName(first.node.id) + " " : ""}网关并发 ${busy(d) ?? "—"}/${d.latest.limit ?? "—"} · CPU ${percent(d.latest.cpu)}` :
                    `${nodeName(first.node.id)} 没有最近 35 秒内的有效快照`];
            const codes = first.list.map(item => item.code);
            const what = codes.includes("reject") && codes.includes("full") ? "满载，刚拒绝过请求" :
                severity[rank(first)]?.[1] ?? "需要关注";
            say("alert", "▲ 需关注", alerts.length > 1 ? [{ id: String(alerts.length), tone: "alert" }, " 台节点需要关注。"] :
                subject(first, what), [...facts, ...tail]);
        } else if (unknown.length) {
            const lost = unknown.filter(row => !state.hosts[row.node.id]);
            const unsure = unknown.flatMap(row => row.list.map(item => item.text)).join(" ");
            say("unknown", "? 数据缺失", unknown.length > 1 ? [`${unknown.length} 台节点状态无法确认。`] :
                subject(unknown[0], lost.length ? "暂无数据" : "状态待确认"),
                [lost.length ? `${names(lost)} 没有最近 35 秒内的有效快照，无法判断是否正常。` : "", unsure, ...tail]);
        } else if (!state.weights) {
            say("unknown", "? 待确认", ["DNS 分流状态待确认。"], ["节点采样正常，当前分流比例暂时读不到。", ...tail]);
        } else if (paused.length) {
            // Pausing DNS does not stop the schedulers, so both are reported.
            const left = paused.map(({ node: { id } }) => {
                const d = state.hosts[id], r = routing(id);
                const sending = !r.fronts ? "无数据" : r.missing ? (r.sending ? `至少 ${num(r.sending)}` : "数据不全") : num(r.sending);
                return `${nodeName(id)} 网关在途 ${busy(d) ?? "—"}、连接 ${num(d.tcp)}、调度器在途 ${sending}` +
                    (r.routed ? `（${r.routed} 个入口仍在派发）` : "");
            });
            say("paused", "○ 暂停中", paused.length > 1 ? [`${paused.length} 台节点已暂停 DNS 分流。`] :
                subject(paused[0], "已暂停 DNS 分流"), [...left, ...tail]);
        } else if (!state.stats) {
            say("unknown", "? 部分数据缺失", ["节点无告警，调度样本不完整。"],
                ["请求分布暂时无法统计，不能据此判断分流是否正常。", bypass, ...heavy, waiting]);
        } else {
            const calm = busiest.length ? "● 无告警" : direct.length ? "● 节点正常" : "● 运行平稳";
            say("ok", direct.length ? `${calm} · 含直连` : calm, busiest.length ?
                ["无告警，", { id: names(busiest.map(node => ({ node }))), tone: "ok" }, " 出站带宽偏高。"] :
                [`全部 ${rows.length} 台节点正常。`],
                [direct.length === state.ids.length ? "" : `跨机处理 ${num(state.stats.remote)} 次`, ...tail]);
        }
    }

    // Only a plate with cross-machine pairs in that direction can take the
    // focus; one that keeps everything local has nothing to fan out.
    function plateFocus(id, part) {
        const row = state?.stats?.rows.find(r => r.id === id);
        return row && (part === "in" ? row.entered - row.local : row.executed - row.local) > 0 ? (part === "in" ? "out" : "in") : null;
    }
    // The pointer previews the plate under it. A keyboard focus only previews
    // while nothing is locked, so tabbing past plates cannot flicker the fan.
    const dropped = { over: "", key: "" };
    function shownFocus() {
        const live = f => f && keyOf(f) !== dropped.over && keyOf(f) !== dropped.key;
        return [pointer, locked ? null : keyed, locked].find(live) ?? null;
    }
    function select(id, side) {
        // A second press on the same plate drops the fan and keeps it dropped
        // while the pointer or the keyboard stays there; closing the inspector
        // drops it as well.
        if (!id || !side) locked = null;
        else if (locked?.id === id && locked.side === side) {
            locked = null;
            dropped.over = dropped.key = keyOf({ id, side });
        } else {
            locked = { id, side };
            dropped.over = dropped.key = "";
        }
        const was = selected;
        selected = id;
        picked = true;
        message = "";
        offerManual = false;
        draw();
        if (!id && was) {
            // Closing the inspector hands the keyboard back to the node's entry plate.
            host.querySelector(`[data-key="in-${was}"]`)?.focus();
            dropped.over = dropped.key = keyOf({ id: was, side: "out" });
            fan();
        }
    }

    // The overview dims and one node's pairs fan out from the plate in focus.
    // Every link in a fan shares one end, so no two of them can cross.
    function highlight(id, side, byPointer) {
        const next = id && side ? { id, side } : null;
        if (byPointer) {
            if (keyOf(next) !== keyOf(pointer)) dropped.over = "";
            pointer = next;
        } else {
            if (keyOf(next) !== keyOf(keyed)) dropped.key = "";
            keyed = next;
        }
        fan();
    }
    function fan() {
        const root = host.querySelector("svg"), layer = host.querySelector(".fan");
        if (!root || !layer || !scene) return;
        const focus = shownFocus();
        root.classList.toggle("focused", !!focus);
        for (const part of root.querySelectorAll("[data-role]")) {
            const role = part.dataset.role;
            part.classList.toggle("lit", !!focus && part.dataset.of === focus.id &&
                (role === "self" || role === focus.side || (role === "origin" && focus.side === "in")));
        }
        for (const plate of root.querySelectorAll(".node")) {
            // Escape and a second press drop the lock without a redraw.
            const side = plate.dataset.key.startsWith("in-") ? "out" : "in";
            plate.setAttribute("aria-pressed", String(locked?.id === plate.dataset.node && locked.side === side));
            plate.classList.toggle("focus", !!focus && plate.dataset.node === focus.id && side === focus.side);
        }
        layer.replaceChildren();
        if (!focus) return;
        const { links, rows, flowX, exX, seam, gap, room, heads, heading } = scene;
        if (heads.all) {
            const named = !focus ? heading : focus.side === "out" ? `${brief(nodeName(focus.id))} 入口转出 → 各执行节点` :
                `各入口 → ${brief(nodeName(focus.id))} 执行转入`;
            heads.all.textContent = measure(named) <= room ? named : heading;
        } else {
            heads.out.classList.toggle("lit", focus?.side === "out");
            heads.in.classList.toggle("lit", focus?.side === "in");
        }
        // Outgoing pairs leave from the seam edge of the node's outgoing
        // segment and incoming pairs arrive at the seam edge of its incoming
        // segment, so the segment is the trunk and the pairs are its branches.
        const far = focus.side === "out";
        const x0 = far ? seam - gap / 2 : flowX, x1 = far ? exX : seam + gap / 2;
        for (const link of links) {
            if ((far ? link.from : link.to) !== focus.id) continue;
            const { from, to, count, h0, h1, y0, y1 } = link;
            const g = svg("g", { class: `flow cross lit tone-${rows[to].tone}`, "data-from": from, "data-to": to }, layer);
            svg("path", { class: "band", d: ribbon(x0, y0, y0 + h0, x1, y1, y1 + h1) }, g);
            tick(g, x0, y0 + h0 / 2, x1, y1 + h1 / 2, Math.min(h0, h1), count);
            svg("title", {}, g, `${nodeName(from)} → ${nodeName(to)} · ${num(count)} 次 · 私网跨机`);
            // The count sits at the far end of its link, one row per link.
            tag(layer, far ? exX - 10 : flowX + 10, far ? y1 + h1 / 2 : y0 + h0 / 2, far ? `→ ${num(count)}` : `${num(count)} →`,
                rows[to].tone, { anchor: far ? "end" : "start", lit: true });
        }
    }

    const ribbon = (x0, a0, b0, x1, a1, b1) => {
        const mid = (x0 + x1) / 2;
        return `M${x0} ${a0}C${mid} ${a0} ${mid} ${a1} ${x1} ${a1}L${x1} ${b1}C${mid} ${b1} ${mid} ${b0} ${x0} ${b0}Z`;
    };
    function tick(parent, x0, y0, x1, y1, height, count) {
        const mid = (x0 + x1) / 2;
        const path = svg("path", { class: "flow-tick", d: `M${x0} ${y0}C${mid} ${y0} ${mid} ${y1} ${x1} ${y1}`,
            "stroke-width": Math.max(1, Math.min(3, height * 0.14)).toFixed(1) }, parent);
        // Faster for busier links. Purely illustrative; not individual requests.
        path.style.animationDuration = `${Math.max(1.8, 6 - Math.log10(count + 1) * 1.6).toFixed(2)}s`;
    }

    function map() {
        const nodes = state.nodes, fit1 = fitted.matches && scroll.clientHeight > 0;
        const width = Math.max(fit1 ? 860 : 1080, Math.floor(scroll.clientWidth)), narrow = width < 1240, top = 28;
        const rowH = fit1 ? Math.max(32, Math.min(140, Math.floor((scroll.clientHeight - top - 6) / nodes.length))) :
            nodes.length <= 5 ? 82 : nodes.length <= 7 ? 70 : 58;
        const compact = rowH < 70, dense = rowH < 50;
        const height = top + rowH * nodes.length + 4;
        // The entry plate takes some of any spare width, for long aliases.
        const dns = narrow ? 86 : 128, inX = dns + 18, inW = narrow ? 150 : Math.round(Math.min(240, 184 + (width - 1240) * 0.25)),
            exW = narrow ? 290 : 318, originW = narrow ? 104 : 150, outW = narrow ? 36 : Math.max(56, width * 0.05);
        const originX = width - originW, exX = originX - outW - exW, flowX = inX + inW;
        const root = svg("svg", { viewBox: `0 0 ${width} ${height}`, width, height, class: dense ? "compact dense" : compact ? "compact" : "",
            role: "group", "aria-label": "请求从 DNS 解析分配经入口节点到执行节点再回源" });
        const title = (x, text, anchor = "start") => svg("text", { x, y: 14, class: "col", "text-anchor": anchor }, root, text);
        title(0, narrow ? "DNS" : "DNS 解析分配");
        title(inX, "入口 · 收到");
        const cross = !state.stats ? "分流" : state.stats.requests ?
            `分流 · 跨机 ${num(state.stats.remote)} 次（${percent(state.stats.remote * 100 / state.stats.requests)}）经云内私网` :
            directNodes().length === state.ids.length ? "分流 · 全部入口直连，不经调度器" : "分流 · 所选时段没有调度请求";
        const seam = (flowX + exX) / 2, gap = narrow ? 12 : 18, room = exX - flowX - 12;
        // While a plate has the focus its header names the node and the
        // direction; the fan itself is unchanged.
        const heads = dense ? { out: title((flowX + seam - gap / 2) / 2, "转出 →", "middle"), in: title((seam + gap / 2 + exX) / 2, "→ 转入", "middle") } :
            { all: title((flowX + exX) / 2, measure(cross) <= room ? cross :
                state.stats?.requests ? `跨机 ${percent(state.stats.remote * 100 / state.stats.requests)}` : "分流", "middle") };
        const heading = heads.all?.textContent ?? "";
        title(exX, "执行 · 处理");
        title(exX + exW, narrow ? "入 / 出 Mbps · 并发 · CPU" : "整机入 / 出 Mbps · 网关并发 · CPU", "end");
        title(originX, narrow ? "回源" : "配对回源");
        svg("line", { x1: 0, x2: width, y1: 21, y2: 21, class: "rule-strong" }, root);

        const rows = Object.fromEntries(nodes.map((node, i) => [node.id,
            { node, i, y: top + i * rowH, cy: top + i * rowH + rowH / 2, ...status(node) }]));
        const statRows = Object.fromEntries((state.stats?.rows ?? []).map(row => [row.id, row]));
        const peak = Math.max(1, ...Object.values(statRows).map(r => Math.max(r.entered, r.executed)));
        const unit = rowH * 0.5 / peak;
        const scale = count => count ? Math.max(1.5, count * unit) : 0;

        // Each node keeps its local share on its own row and hands the rest to
        // the private network: one outgoing segment left of the seam, one
        // incoming segment right of it. No segment crosses another; the pairs
        // behind a segment appear when one plate has the focus.
        const own = {}, cursorIn = {}, cursorOut = {}, links = [];
        for (const id of state.ids) {
            const r = statRows[id];
            const local = scale(r?.local), out = scale(r ? r.entered - r.local : 0), into = scale(r ? r.executed - r.local : 0);
            own[id] = { local, out, into, y0: rows[id].cy - (local + out) / 2, y1: rows[id].cy - (local + into) / 2 };
            cursorOut[id] = own[id].y0 + local;
            cursorIn[id] = own[id].y1 + local;
        }
        // A pair is drawn at its true share of the row height. Segment heights
        // come from the totals above, so the pairs are fitted into them rather
        // than the other way round.
        for (const from of state.ids) {
            for (const to of state.ids) {
                if (from === to) continue;
                const count = flow(from, to);
                if (count) links.push({ from, to, count, raw: Math.max(0.75, count * unit) });
            }
        }
        const sum = (key, id) => links.reduce((total, link) => total + (link[key] === id ? link.raw : 0), 0);
        for (const link of links) {
            const out = sum("from", link.from), into = sum("to", link.to);
            link.h0 = out > own[link.from].out ? link.raw * own[link.from].out / out : link.raw;
            link.h1 = into > own[link.to].into ? link.raw * own[link.to].into / into : link.raw;
            link.y0 = cursorOut[link.from];
            link.y1 = cursorIn[link.to];
            cursorOut[link.from] += link.h0;
            cursorIn[link.to] += link.h1;
        }
        scene = { links, rows, flowX, exX, seam, gap, room, heads, heading };

        const bands = svg("g", {}, root), labels = svg("g", { class: "labels" }, root), fanLayer = svg("g", { class: "fan" }, root);
        // The seam only means something while there are counts on both sides.
        if (state.stats) svg("line", { x1: seam, x2: seam, y1: top + 6, y2: height - 10, class: "seam" }, bands);
        const origin = svg("g", {}, root);
        const executed = state.ids.reduce((sum, id) => sum + (statRows[id]?.executed ?? 0), 0);
        const stack = Math.min(height - top - 12, rowH * 2.6), originTop = top + (height - top - stack) / 2 - 2;
        let cursor = originTop + 8;
        for (const id of state.ids) {
            const count = statRows[id]?.executed, row = rows[id];
            if (!count) continue;
            const h0 = scale(count), h1 = count / executed * (stack - 16);
            const g = svg("g", { class: `tone-${row.tone}`, "data-role": "origin", "data-of": id }, origin);
            svg("path", { class: "band", d: ribbon(exX + exW, row.cy - h0 / 2, row.cy + h0 / 2, originX, cursor, cursor + h1) }, g);
            tick(g, exX + exW, row.cy, originX, cursor + h1 / 2, h0, count);
            cursor += h1;
        }
        for (const id of state.ids) {
            const row = rows[id], o = own[id], r = statRows[id];
            if (!o.local && !o.out && !o.into) continue;
            if (o.local) {
                const g = svg("g", { class: `flow tone-${row.tone}`, "data-role": "self", "data-of": id }, bands);
                svg("path", { class: "band", d: ribbon(flowX, o.y0, o.y0 + o.local, exX, o.y1, o.y1 + o.local) }, g);
                tick(g, flowX, o.y0 + o.local / 2, exX, o.y1 + o.local / 2, o.local, r.local);
                svg("title", {}, g, `${nodeName(id)} 本机处理 · ${num(r.local)} 次`);
            }
            for (const [role, x, width, y, h, count, text] of [
                ["out", flowX, seam - gap / 2 - flowX, o.y0 + o.local, o.out, r.entered - r.local, `转出 ${num(r.entered - r.local)}`],
                ["in", seam + gap / 2, exX - seam - gap / 2, o.y1 + o.local, o.into, r.executed - r.local, `转入 ${num(r.executed - r.local)}`]]) {
                if (!h) continue;
                const g = svg("g", { class: `flow cross tone-${row.tone}`, "data-role": role, "data-of": id }, bands);
                svg("rect", { class: "band", x, y, width, height: h }, g);
                svg("title", {}, g, `${nodeName(id)} ${text} · 经云内私网`);
                // The count rides the segment it measures; tight rows keep the number only.
                const label = dense ? num(count) : text, cx = x + width / 2, w = measure(label);
                const inside = h >= (dense ? 10 : 12) && w <= width - 8;
                // The moving dashes keep clear of a count riding the segment.
                for (const [a, b] of inside ? [[x, cx - w / 2 - 2], [cx + w / 2 + 2, x + width]] : [[x, x + width]]) {
                    if (b - a > 8) tick(g, a, y + h / 2, b, y + h / 2, h, count);
                }
                if (inside) {
                    svg("text", { x: cx, y: y + h / 2 + (dense ? 3.5 : 4), class: `on-band tone-${row.tone}`, "text-anchor": "middle",
                        "data-role": role, "data-of": id }, labels, label);
                } else {
                    // A plate on a thin segment starts below the local band, so
                    // it never touches the local count above the stack.
                    const top = role === "out" ? o.y0 : o.y1;
                    tag(labels, cx, Math.max(y + h / 2, top + 9), label, row.tone, { role, node: id, quiet: h < (dense ? 10 : 12) });
                }
            }
            if (o.local) {
                // Above the start of the local band, inside the row and clear
                // of the outgoing segment.
                const label = dense ? num(r.local) : `本机 ${num(r.local)}`;
                const free = (rowH - o.local - Math.max(o.out, o.into)) / 2;
                if (free >= 20) tag(labels, flowX + 2, o.y0 - 11, label, row.tone, { anchor: "start", role: "self", node: id });
                else svg("text", { x: flowX + 2, y: Math.max(o.y0 - 3, row.y + 11), class: "tiny", "data-role": "self", "data-of": id }, labels, label);
            }
        }

        const hit = (row, part) => {
            const id = row.node.id, stats = statRows[id];
            // The entry plate shows where this node's traffic went; the
            // executor plate shows where its work came from. Pressed is the
            // fan, not the inspector selection, which is aria-current.
            const side = plateFocus(id, part);
            const g = svg("g", { class: `node tone-${row.tone}${selected === id ? " selected" : ""}`, tabindex: 0,
                role: "button", "aria-pressed": String(locked?.id === id && locked.side === side), "data-node": id,
                "data-key": `${part}-${id}`, ...(selected === id && { "aria-current": "true" }),
                "aria-label": `${part === "in" ? "入口" : "执行"}节点 ${nodeName(id)} ${row.label}，` +
                    `${part === "in" ? "收到" : "处理"} ${num(part === "in" ? stats?.entered : stats?.executed)}` }, root);
            g.addEventListener("click", () => select(id, side));
            g.addEventListener("keydown", event => {
                if (event.key !== "Enter" && event.key !== " ") return;
                event.preventDefault();
                select(id, side);
            });
            if (!side) return g;
            g.addEventListener("mouseenter", () => highlight(id, side, true));
            g.addEventListener("mouseleave", () => highlight(null, null, true));
            g.addEventListener("focus", () => highlight(id, side, false));
            g.addEventListener("blur", () => highlight(null, null, false));
            return g;
        };
        for (const row of Object.values(rows)) {
            const { node, y, cy } = row, id = node.id, d = state.hosts[id], name = nodeName(id);
            const main = dense ? cy + 5 : cy - 3, sub = cy + 15;
            svg("line", { x1: 0, x2: exX + exW, y1: y + rowH, y2: y + rowH, class: "rule" }, root);
            const weight = state.weights?.[id];
            const alloc = svg("g", { class: `alloc tone-${row.tone}` }, root);
            svg("text", { x: 0, y: cy + 5, class: "figure" }, alloc, !node.dns ? "—" : weight == null ? "?" : `${weight}%`);
            const barX = narrow ? 44 : 52, barW = narrow ? 34 : 66;
            svg("rect", { x: barX, y: cy - 3, width: barW, height: 6, class: "track" }, alloc);
            if (weight) svg("rect", { x: barX, y: cy - 3, width: Math.max(3, weight * barW / 100), height: 6, class: "fill" }, alloc);
            // Only a node in DNS has a path from its share to its entry.
            if (node.dns) svg("line", { x1: barX + barW + 4, x2: inX - 4, y1: cy, y2: cy, class: "leader" }, alloc);

            const front = hit(row, "in");
            svg("rect", { x: inX, y: y + 2, width: inW, height: rowH - 4, class: "plate" }, front);
            svg("rect", { x: inX, y: y + 2, width: 4, height: rowH - 4, class: "spine" }, front);
            const long = [...name].reduce((sum, c) => sum + (c.charCodeAt(0) > 255 ? 2 : 1), 0) > 6;
            // One line per node when short: the state is its glyph beside the name.
            if (dense) svg("text", { x: inX + 9, y: main, class: "state" }, front, row.glyph);
            svg("text", { x: inX + (dense ? 24 : 14), y: main, class: long ? "name long" : "name", "data-fit": inW - (dense ? 44 : 34),
                "data-beside": `entered-${id}` }, front, name);
            svg("title", {}, front, name === id ? id : `${name}（${id}）`);
            svg("text", { x: inX + inW - 10, y: main, class: "count", "text-anchor": "end", "data-id": `entered-${id}`,
                "data-fit": 90, "data-squeeze": 1 }, front, num(statRows[id]?.entered));
            // An entry bypassing the scheduler has no counted requests of its own.
            const direct = node.dns && isFresh(state.fronts[id], state.at) && state.fronts[id].mode === "direct";
            if (!dense) svg("text", { x: inX + 14, y: sub, class: "state" }, front, `${row.glyph} ${row.label}${direct ? " · 公网直连" : ""}`);

            const worker = hit(row, "ex");
            svg("rect", { x: exX, y: y + 2, width: exW, height: rowH - 4, class: "plate" }, worker);
            svg("rect", { x: exX, y: y + 2, width: 4, height: rowH - 4, class: "spine" }, worker);
            svg("title", {}, worker, name === id ? id : `${name}（${id}）`);
            svg("text", { x: exX + 14, y: main, class: "count", "data-fit": narrow ? 64 : 76, "data-squeeze": 1 }, worker,
                num(statRows[id]?.executed));
            if (!dense) svg("text", { x: exX + 14, y: sub, class: "note", "data-fit": narrow ? 64 : 76 }, worker, name);
            if (!d) {
                svg("text", { x: exX + 96, y: cy + 4, class: "note" }, worker, "暂无有效采样");
                continue;
            }
            const full = row.list.some(item => item.code === "full");
            const rates = narrow ? 84 : 96, slots = exW - (narrow ? 70 : 78);
            for (const [x, value, label, cls, anchor] of [
                [rates, `${mbps(d.latest.rx)} / ${mbps(d.latest.tx)}`, `标称 ${node.mbps} Mbps`, "", "start"],
                [slots, `${busy(d) ?? "—"}/${d.latest.limit ?? "—"}`, "并发", full ? " over" : "", "end"],
                [exW - 10, percent(d.latest.cpu), "CPU", "", "end"],
            ]) {
                const sizing = x === rates ? { "data-fit": slots - rates - 8, "data-beside": `busy-${id}`, "data-squeeze": 1 } :
                    x === slots ? { "data-id": `busy-${id}` } : {};
                svg("text", { x: exX + x, y: main, class: "value" + cls, "text-anchor": anchor, ...sizing }, worker, value);
                if (!dense) svg("text", { x: exX + x, y: sub, class: "note", "text-anchor": anchor }, worker, label);
            }
        }

        const block = svg("g", { class: "origin" }, root);
        svg("rect", { x: originX, y: originTop, width: originW, height: stack }, block);
        svg("rect", { x: originX, y: originTop, width: originW, height: 4, class: "trim" }, block);
        const inset = narrow ? 8 : 16;
        svg("text", { x: originX + inset, y: originTop + stack / 2 - 10, class: "origin-name" }, block, "origin-host");
        svg("text", { x: originX + inset, y: originTop + stack / 2 + 8 }, block, narrow ? "→ Ingress" : "配对回源 → Ingress");
        svg("text", { x: originX + inset, y: originTop + stack / 2 + 24 }, block, "响应经原入口返回");
        return root;
    }

    // Aliases and counts vary in width, so fit them after layout.
    function fit() {
        for (const text of host.querySelectorAll("[data-fit]")) {
            const beside = host.querySelector(`[data-id="${text.dataset.beside}"]`);
            const max = Number(text.dataset.fit) - (beside?.getComputedTextLength() ?? 0);
            if (text.getComputedTextLength() <= max) continue;
            if (text.dataset.squeeze) {
                text.setAttribute("textLength", max);
                text.setAttribute("lengthAdjust", "spacingAndGlyphs");
                continue;
            }
            const chars = [...text.textContent];
            while (chars.length > 1 && text.getComputedTextLength() > max) {
                chars.pop();
                text.textContent = chars.join("") + "…";
            }
        }
    }

    // Registered but not yet in the inventory. Steps mirror the member panel's jobs.
    function pending() {
        const list = byKey("topo-pending");
        list.replaceChildren(...(state ? members?.pending ?? [] : []).map(node => {
            const job = members.jobs[node.id];
            const failed = !!job && !["queued", "running", "ready", "healthy"].includes(job.status);
            let step = 1;
            if (job?.status === "ready") step = 2;
            else if (job?.status === "healthy") step = 4;
            else if (["review", "unverified"].includes(job?.status)) step = 3;
            else if (["queued", "running"].includes(job?.status)) step = job.action === "preflight" ? 1 : job.action === "deploy" ? 2 : 3;
            const row = make("li", "");
            const open = make("button", "");
            open.type = "button";
            open.dataset.key = "pending-" + node.id;
            open.append(make("b", `＋ ${members.aliases[node.id] || node.id}`), make("small", `${node.address} · ${node.mbps} Mbps`));
            open.onclick = () => membersPanel.open();
            const steps = make("span", "", "steps");
            ["登记", "环境预检", "部署", "健康验收", "清单与 DNS 绑定", "启用分流"].forEach((label, i) => {
                const phase = i < step ? "done" : i === step ? failed ? "failed" : "current" : "";
                steps.append(make("span", `${i < step ? "✓" : i === step ? failed ? "!" : "●" : "○"} ${label}`, phase));
            });
            open.append(steps, make("small", members.label(job), failed ? "warn" : ""));
            row.append(open);
            return row;
        }));
    }

    function pause(node) {
        const blocked = dnsBlock();
        if (blocked) {
            message = blocked;
            draw();
            return;
        }
        const fleet = { revision: state.revision, nodes: state.nodes };
        const target = drainDraft(node.id, fleet, state.weights, state.hosts);
        if (!target) {
            message = `暂时无法为 ${nodeName(node.id)} 生成方案。其他节点可能太忙、出现异常或不足 20 分钟数据。可以手动分配比例。`;
            offerManual = true;
            draw();
            return;
        }
        window.dispatchEvent(new CustomEvent("traffic-draft", {
            detail: { fleet: state.revision, expected: state.weights, target, id: node.id,
                inPlace: true, report: reporter(node.id) },
        }));
    }
    function enable(node) {
        const blocked = dnsBlock();
        if (blocked) {
            message = blocked;
            draw();
            return;
        }
        window.dispatchEvent(new CustomEvent("traffic-draft", {
            detail: { fleet: state.revision, expected: state.weights, id: node.id, enable: true,
                target: { ...state.weights, "47": state.weights["47"] - 1, [node.id]: 1 },
                inPlace: true, report: reporter(node.id) },
        }));
    }
    // Preflight is asynchronous; the operator may be looking at another node by then.
    const reporter = (id, revision = state.revision) => text => {
        if (state?.revision !== revision) return;
        if (selected === id) {
            message = text;
            inspect();
        } else if (text) byKey("rollout-result").textContent = `${nodeName(id)}：${text}`;
    };

    // What has to reach zero before a paused node is safe to hand to operations.
    function drainFacts(node, d) {
        // Every entry counts, including the node's own scheduler.
        const { fronts, missing, routed, sending } = routing(node.id);
        const complete = fronts && !missing;
        const quiet = membersPanel.quietFor(d);
        const list = make("ul", "", "drain-facts");
        for (const [label, value, done] of [
            ["调度器仍派发的入口", fronts ? `${routed} / ${fronts}${missing ? ` · ${missing} 台无数据` : ""}` : "无数据",
                complete && !routed],
            ["调度器发往本节点的在途", !fronts ? "无数据" : !missing ? num(sending) :
                sending ? `至少 ${num(sending)}` : "数据不全", complete && !sending],
            ["网关在途请求", num(busy(d)), busy(d) === 0],
            ["剩余连接", num(d.tcp), d.tcp === 0],
            ["近 10 分钟无请求", quiet ? "是" : "尚未确认", quiet],
        ]) {
            const item = make("li", label);
            item.append(make("b", `${done ? "✓ " : ""}${value}`));
            list.append(item);
        }
        return list;
    }

    function inspect() {
        const node = state?.nodes.find(n => n.id === selected);
        inspector.hidden = !node;
        if (!node) {
            inspector.replaceChildren();
            return;
        }
        const id = node.id, d = state.hosts[id], row = status(node), weight = state.weights?.[id];
        inspector.className = "tone-" + row.tone;
        const column = (heading, ...children) => {
            const box = make("div", "");
            box.append(make("h3", heading), ...children);
            return box;
        };
        const button = (text, key, action, cls = "") => {
            const b = make("button", text, cls);
            b.type = "button";
            b.dataset.key = b.dataset.op = key;
            b.onclick = action;
            return b;
        };

        const identity = make("div", "");
        const head = make("p", "", "identity");
        head.append(make("strong", nodeName(id)), make("span", `${row.glyph} ${row.label}`, "status"));
        const close = button("×", "close", () => select(null), "close");
        close.setAttribute("aria-label", "收起节点检查");
        const direct = node.dns && isFresh(state.fronts[id], state.at) && state.fronts[id].mode === "direct";
        const explain = [d ? "" : "没有最近 35 秒内的有效快照。", ...row.list.map(item => item.text)].filter(Boolean).join(" ") ||
            (id === "47" ? "主入口与回退节点，DNS 权重至少 1%。" : "当前没有告警条件。");
        identity.append(close, head, make("p", `${node.address} · 公网标称 ${node.mbps} Mbps`, "address"),
            make("p", direct ? `${explain} 当前为公网直连，请求不经调度器。` : explain, "explain"));

        const stats = state.stats?.rows.find(r => r.id === id);
        const pairs = make("p", "", "pair-figures");
        for (const [label, value] of [["入口收到", stats?.entered], ["实际执行", stats?.executed]]) {
            const cell = make("span", label);
            cell.append(make("b", num(value)));
            if (stats && state.stats.requests) cell.append(make("small", `占全部 ${percent(value * 100 / state.stats.requests, 1)}`));
            pairs.append(cell);
        }
        // One row per peer: where this node's traffic went, and where its work
        // came from. More than five peers split into two column groups so the
        // node actions below stay in view.
        const route = make("div", "", "route");
        if (stats) {
            const peers = state.ids.filter(k => k !== id), groups = peers.length > 5 ? 2 : 1, rows = Math.ceil(peers.length / groups);
            const table = make("table", "", `routes${groups > 1 ? " paired" : ""}`);
            const head = table.insertRow();
            for (let g = 0; g < groups; g++) {
                for (const label of ["对端", "转出", "转入"]) {
                    const th = make("th", label);
                    th.scope = "col";
                    head.append(th);
                }
            }
            // One scale for both directions, so the bars compare across the row.
            const most = Math.max(1, ...peers.flatMap(other => [flow(id, other), flow(other, id)]));
            const cell = value => {
                const td = make("td");
                if (groups === 1 && value) {
                    const bar = document.createElement("progress");
                    bar.max = most;
                    bar.value = value;
                    bar.setAttribute("aria-hidden", "true");
                    td.append(bar);
                }
                td.append(num(value));
                return td;
            };
            for (let i = 0; i < rows; i++) {
                const tr = table.insertRow();
                for (let g = 0; g < groups; g++) {
                    const other = peers[g * rows + i];
                    if (!other) { tr.append(make("td", ""), make("td", ""), make("td", "")); continue; }
                    const peer = make("th", nodeName(other));
                    peer.scope = "row";
                    tr.append(peer, cell(flow(id, other)), cell(flow(other, id)));
                }
            }
            route.append(make("p", `本机处理 ${num(stats.local)} 次`, "self"), table);
        } else route.append(make("p", !node.dns ? "未加入 DNS，不参与调度。" : "调度样本不完整或已过期。"));
        const interval = column(`近 ${state.minutes} 分钟 · 请求次数${partial() ? ` · 最短覆盖 ${state.stats.coverage} 秒` : ""}`, pairs, route);

        const gauges = make("div", "", "gauges");
        const gauge = (label, value, ratio, over) => {
            const cell = make("div", "", over ? "over" : "");
            cell.append(make("small", label), make("b", value));
            // No meter for an unknown reading: it would be announced as zero.
            if (ratio != null) {
                const bar = document.createElement("progress");
                bar.max = 1;
                bar.value = Math.max(0, Math.min(1, ratio));
                bar.setAttribute("aria-label", label);
                cell.append(bar);
            }
            gauges.append(cell);
        };
        const has = code => row.list.some(item => item.code === code);
        gauge("DNS 权重", weight == null ? "—" : `${weight}%`, weight == null ? null : weight / 100);
        const split = d && d.totals.originLimit !== d.latest.limit;
        gauge("网关并发 / 上限", !d ? "—" : split ?
            `入口 ${d.latest.active ?? "—"}/${d.latest.limit ?? "—"} · 回源 ${d.totals.originActive ?? "—"}/${d.totals.originLimit ?? "—"}` :
            `${busy(d) ?? "—"} / ${d.latest.limit ?? "—"}`,
            busy(d) === null ? null : busy(d) / d.latest.limit, has("full"));
        gauge("整机 CPU", percent(d?.latest.cpu, 1), d?.latest.cpu == null ? null : d.latest.cpu / 100);
        const free = d?.latest.available;
        gauge("可用内存", free == null ? "—" : `${Math.round(free / 1048576)} MiB`, free == null ? null : free / d.total,
            has("memory") || has("oom"));
        gauge("入 / 出 Mbps", d ? `${mbps(d.latest.rx)} / ${mbps(d.latest.tx)}` : "—",
            d?.latest.tx == null ? null : d.latest.tx / node.mbps);
        const live = column(d ? `整机实时 · 含私网 · 采样于 ${clock(d.at)}` : "整机实时 · 无数据", gauges);

        const actions = make("div", "", "actions");
        let hint = "";
        if (!node.dns) hint = "尚未绑定 DNS 记录。完成正式清单与记录绑定后才能分流。";
        else if (weight == null) hint = "暂时读不到当前分流比例，不能在此修改 DNS。";
        else if (weight > 0 && id === "47") hint = "主入口至少保留 1% DNS 权重，不可暂停。";
        else if (weight > 0) {
            actions.append(button("暂停 DNS", "pause", () => pause(node), "primary"));
            hint = "先预检再确认。缓存约 10 分钟，已有请求不中断。";
        } else {
            actions.append(membersPanel.canEnable(id, state.weights, state.hosts) ?
                button("预览启用 1%", "enable", () => enable(node), "primary") :
                button("调整分流比例", "weights", () => { location.hash = "allocation-control"; }, "primary"));
            hint = "DNS 已暂停。在途请求和连接结束前请勿停机。";
        }
        if (node.mode === "relay") actions.append(button("调整并发", "limit", () => loadPanel.openLimit(id)),
            button("异常记录", "failures", () => loadPanel.open(id, "failures")));
        actions.append(button("监测详情", "detail", () => loadPanel.open(id, "live")));
        if (membersPanel.canRename()) actions.append(button("设置别名", "rename", () => membersPanel.rename(id)));
        const feedback = make("p", message, "feedback");
        feedback.id = "inspector-message";
        feedback.setAttribute("role", "status");
        const operate = column("节点操作", actions, make("p", hint, "hint"), feedback);
        if (offerManual) operate.append(button("手动分配比例", "manual", () => { location.hash = "allocation-control"; }));
        if (node.dns && weight === 0 && d) operate.append(drainFacts(node, d));
        const focused = inspector.contains(document.activeElement) ? document.activeElement.dataset.key : null;
        inspector.replaceChildren(identity, interval, live, operate);
        if (focused) inspector.querySelector(`[data-key="${focused}"]`)?.focus();
    }

    function draw(next) {
        if (next !== undefined) {
            // A different inventory invalidates any pending feedback.
            if (next?.revision !== state?.revision) { message = ""; offerManual = false; }
            state = next;
        }
        const active = document.activeElement?.dataset?.key;
        headline();
        const note = byKey("topo-note");
        note.textContent = !state ? "" : !state.stats ? "调度样本不完整或已过期，暂不绘制分流段，避免算出偏斜的占比。「排队与异常」标签可查看各入口。" :
            partial() ? `调度样本最短只覆盖 ${state.stats.coverage} 秒，下面的次数不代表完整时段。` :
            directNodes().length ? `${directNames(directNodes())}为公网直连，图中不含直连请求。` :
            !state.stats.requests ? "所选时段没有经过调度器的请求。" : "";
        if (state) {
            // Follow the node that needs attention until the operator picks one.
            // A closed inspector stays closed.
            if (!picked || (selected && !state.nodes.some(n => n.id === selected))) {
                selected = (state.nodes.find(n => status(n).tone === "alert") ?? state.nodes[0]).id;
                picked = false;
            }
            if (locked && !state.nodes.some(n => n.id === locked.id)) locked = null;
            if (keyed && !state.nodes.some(n => n.id === keyed.id)) keyed = null;
            if (scroll.clientWidth) {
                host.replaceChildren(map());
                fit();
                // A redraw removes the element under the pointer without a
                // mouseleave, so ask the document what is under it now.
                const under = lastPoint && document.elementFromPoint(...lastPoint)?.closest?.("[data-key]");
                const part = under?.dataset.key.split("-")[0], side = under && plateFocus(under.dataset.node, part);
                pointer = side ? { id: under.dataset.node, side } : null;
                fan();
            }
        } else {
            scene = null;
            pointer = keyed = locked = null;
            host.replaceChildren();
        }
        pending();
        inspect();
        if (active && document.activeElement === document.body) document.querySelector(`[data-key="${active}"]`)?.focus();
    }

    window.addEventListener("traffic-members", ({ detail }) => { members = detail; draw(); });
    window.addEventListener("traffic-controls", () => { if (state) inspect(); });
    host.addEventListener("mousemove", event => { lastPoint = [event.clientX, event.clientY]; });
    // Escape returns to the overview: first the expanded pairs, then the
    // inspector. It only answers on the map itself.
    window.addEventListener("keydown", event => {
        const page = byKey("dispatch");
        if (event.key !== "Escape" || event.defaultPrevented || document.querySelector("dialog[open]") ||
            page.hidden || page.dataset.tab !== "map") return;
        const shown = shownFocus();
        if (shown) {
            dropped.over = dropped.key = keyOf(shown);
            locked = null;
            fan();
        } else if (selected) select(null);
    });
    // Also covers the page becoming visible again after another tab.
    if (window.ResizeObserver) {
        let size = "";
        new ResizeObserver(() => {
            // Hidden reports zero, so returning to the page always redraws.
            const next = `${scroll.clientWidth}x${fitted.matches ? scroll.clientHeight : 0}`;
            if (next === size) return;
            size = next;
            if (scroll.clientWidth && state) draw();
        }).observe(scroll);
    }
    return { draw };
}
