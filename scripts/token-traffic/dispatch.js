"use strict";

// Gateway samples are interval deltas, unlike the scheduler's counters.
// Keep the two datasets separate even when their timestamps coincide.
function gatewayWindow(host, end, minutes) {
    if (!host || end - host.at > 35000) return null;
    const start = end - minutes * 60000;
    const rows = host.history.filter(r => r[0] > start && r[0] <= end);
    if (!rows.length || rows[0][0] > start + 20000 || end - rows.at(-1)[0] > 20000 ||
        rows.some((r, i) => i && r[0] - rows[i - 1][0] > 20000)) return null;
    const sum = i => rows.every(r => Number.isFinite(r[i])) ? rows.reduce((n, r) => n + r[i], 0) : null;
    const tx = sum(8);
    const { originActive, originLimit } = host.totals;
    const busy = originLimit === host.latest.limit && Number.isInteger(originActive) ?
        `${Math.max(host.latest.active, originActive)}/${originLimit}` : "—";
    return { encoded: sum(2), tx: tx === null ? null : tx / rows.length, busy,
        edgeBusy: sum(11), originBusy: sum(13), edgeError: sum(3), originError: sum(12) };
}

function distribution(ids, hosts, minutes) {
    const end = Math.max(0, ...ids.map(k => hosts[k]?.at || 0));
    const rows = ids.map(id => ({ id, ...gatewayWindow(hosts[id], end, minutes) }));
    const total = rows.length && rows.every(r => Number.isSafeInteger(r.encoded)) ?
        rows.reduce((sum, r) => sum + r.encoded, 0) : null;
    for (const row of rows) row.share = total ? row.encoded / total * 100 : null;
    return { rows, total };
}

function balance(ids, fronts, at, minutes) {
    if (!ids.length || ids.some(id => {
        const f = fronts[id], w = f?.windows?.[minutes];
        return !w || at - f.feedAt > 35000 || at - f.at > 35000 ||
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

if (typeof module !== "undefined") module.exports = { distribution, balance };

const dispatchPanel = typeof document === "undefined" ? null : (() => {
    const el = id => document.getElementById("dispatch-" + id);
    const table = el("table");
    const buttons = document.querySelectorAll("[data-dispatch]");
    const num = n => n == null ? "—" : n.toLocaleString("zh-CN");
    const pct = n => n == null ? "—" : `${n.toFixed(1)}%`;
    const pair = (a, b) => `${num(a)} / ${num(b)}`;
    const element = (tag, text, cls = "") => {
        const node = document.createElement(tag);
        node.textContent = text;
        node.className = cls;
        return node;
    };
    let state = null, view = "balance";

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
    function shareBar(share, label = "压缩上传占比") {
        const group = element("div", "", "dispatch-share");
        if (share !== null) {
            const bar = document.createElement("progress");
            bar.max = 100;
            bar.value = share;
            bar.setAttribute("aria-label", label);
            group.append(bar);
        }
        group.append(element("b", pct(share)));
        return group;
    }
    function overview(stats, minutes) {
        el("note").textContent = "入口是请求到达的位置，执行是最终处理的位置。只统计经过调度器的请求；响应仍从原入口返回。";
        if (!stats) {
            el("summary").textContent = "等待完整、有效的调度快照。";
            return;
        }
        const { rows, requests, remote, coverage } = stats;
        const share = count => requests ? count * 100 / requests : null;
        const span = coverage < minutes * 60 - 20 ? ` · 最短覆盖 ${coverage} 秒` : "";
        el("summary").textContent = `本机处理 ${num(requests - remote)} 次 · 跨机 ${num(remote)} 次${span}`;
        heading(["节点", "DNS", "入口请求", "入口占比", "执行请求", "执行占比", "执行在途"]);
        for (const row of rows) {
            const weight = state.weights?.[row.id];
            line(nodeName(row.id), [weight == null ? "—" : `${weight}%`, num(row.entered),
                shareBar(share(row.entered), "入口占比"), num(row.executed),
                shareBar(share(row.executed), "执行占比"), num(row.inflight)]);
        }
    }
    function volume(ids, minutes, direct) {
        const { hosts, weights } = state;
        const { rows, total } = distribution(ids, hosts, minutes);
        heading(["网关", "DNS", "压缩上传", "上传占比", "平均出站", "当前并发", "拒绝 · 入 / 源", "转发失败 · 入 / 源"]);
        for (const r of rows) {
            const dns = weights?.[r.id];
            line(nodeName(r.id), [dns == null ? "—" : `${dns}%`, num(r.encoded), shareBar(r.share),
                r.tx == null ? "—" : `${r.tx.toFixed(2)} Mbps`, r.busy ?? "—",
                element("span", pair(r.edgeBusy, r.originBusy), r.edgeBusy || r.originBusy ? "fault" : ""),
                element("span", pair(r.edgeError, r.originError), r.edgeError || r.originError ? "warn" : "")]);
        }
        let summary = "采样不完整，暂不计算全池占比。";
        if (total === 0) summary = "该时段没有完成压缩的上传。";
        if (total) {
            const sorted = rows.slice().sort((a, b) => b.encoded - a.encoded);
            const high = sorted[0], low = sorted.at(-1);
            summary = `共 ${num(total)} 次压缩上传 · ` + (high.encoded === low.encoded ? "各网关数量相同。" :
                `${nodeName(high.id)} 最高 ${pct(high.share)}，${nodeName(low.id)} 最低 ${pct(low.share)}，相差 ${(high.share - low.share).toFixed(1)} 个百分点。`);
        }
        el("summary").textContent = summary;
        el("note").textContent = (direct ? "公网按 DNS 选择入口，复用连接上的请求仍由本机处理。" : "") +
            "占比只看完成压缩的上传，不含探针和未压缩请求。DNS 为当前配置，出站为整机流量。入 / 源分别为入口和回源事件，不能相加推算失败请求。";
    }
    function scheduling(ids, fronts, minutes, direct, at) {
        const matrix = view === "matrix";
        heading(matrix ? ["入口 ↓ / 执行 →", ...ids.map(nodeName), "合计"] :
            ["入口", "推送年龄", "就绪", "等待中", "曾排队", "改派", "排队拒绝", "后端 503", "传输失败"]);
        let assigned = 0, remote = 0, coverage = minutes * 60, complete = true;
        for (const id of ids) {
            const f = fronts[id], w = f?.windows[minutes];
            const fresh = f && at - f.feedAt <= 35000;
            const peers = Object.values(f?.nodes ?? {});
            const sum = field => w ? Object.values(w.nodes).reduce((s, n) => s + n[field], 0) : null;
            if (!w) complete = false;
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
                    cell.append(element("b", num(count)), element("small", label));
                    if (n) cell.title = `请求权重 ${n.weight} · 当前在途 ${n.inflight}`;
                    return cell;
                });
                line(nodeName(id), [...cells, num(sum("requests"))]);
            } else {
                const ready = fresh ? peers.filter(p => p.ready).length : 0;
                line(nodeName(id), [element("span", f ? `${Math.max(0, Math.floor((at - f.feedAt) / 1000))} 秒` : "—",
                    fresh ? "" : "warn"), f ? `${ready}/${peers.length}` : "—", num(f?.waiting), num(w?.queued),
                    num(sum("diverted")), num(w?.rejected), num(sum("backend503")), num(sum("failures"))]);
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
            return;
        }
        const { ids, fronts, at } = state;
        const direct = ids.every(id => fronts[id]?.mode === "direct");
        const enabled = ids.filter(id => fronts[id]?.mode === "slb").length;
        const sources = ids.filter(id => fronts[id]);
        const paths = ids.flatMap(id => ids.filter(k => k !== id && fronts[id]?.nodes[k]?.ready &&
            at - fronts[id].feedAt <= 35000));
        const wanted = ids.length * (ids.length - 1);
        el("mode").textContent = direct ? "公网直连" : enabled ?
            `${enabled} / ${ids.length} 入口已启用` : "入口模式待确认";
        el("mode").classList.toggle("locked", enabled !== ids.length || !stats);
        el("time").textContent = "采样于 " + new Date(at).toLocaleTimeString("zh-CN", { hour12: false });
        el("ready").textContent = `采集 ${sources.length}/${ids.length} 台 · 跨机就绪 ${paths.length}/${wanted}`;
        el("ready").classList.toggle("warn", paths.length !== wanted);
        if (view === "balance") overview(stats, minutes);
        else if (view === "volume") volume(ids, minutes, direct);
        else scheduling(ids, fronts, minutes, direct, at);
    }
    for (const button of buttons) button.onclick = () => {
        view = button.dataset.dispatch;
        for (const b of buttons) b.setAttribute("aria-pressed", String(b === button));
        table.parentElement.scrollLeft = 0;
        render();
    };
    el("window").onchange = render;
    return { update(fleet, weights, hosts, data) {
        const valid = fleet && data?.fleet === fleet.revision;
        state = fleet ? { ids: fleet.nodes.filter(n => n.dns).map(n => n.id), hosts, weights,
            fronts: valid ? data.fronts : {}, at: valid ? data.at : Date.now() } : null;
        render();
    } };
})();
