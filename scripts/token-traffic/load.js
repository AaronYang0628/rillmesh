"use strict";

(() => {
    const find = id => document.getElementById(id);
    const put = (id, value) => { find("metric-" + id).textContent = value; };
    const mib = n => n / 1048576;
    const mb = n => `${mib(n).toFixed(1)} MiB`;
    const volume = n => mib(n) < 1024 ? mb(n) : `${(mib(n) / 1024).toFixed(1)} GiB`;
    const number = n => n === null ? "—" : n.toLocaleString("zh-CN");
    const rate = n => n === null ? "—" : `${n.toFixed(2)} Mbps`;
    let fleet = null, entries = {}, shares = null, weights = null;
    const clock = at => new Date(at).toLocaleTimeString("zh-CN", { hour12: false });
    const percent = n => n === null ? "—" : `${n.toFixed(1)}%`;
    const available = d => `${Math.round(mib(d.latest.available))} MiB`;
    const memoryLabel = d => ({ normal: "内存正常", watch: "关注内存", high: "内存紧张" })[d.memoryState];
    const total = (a, b) => a == null || b == null ? null : a + b;
    const saving = t => t.plain ? percent((1 - t.wire / t.plain) * 100) : "—";
    const usage = p => `${p.active} / ${p.limit} · ${percent(p.active / p.limit * 100)}`;
    let tabs = [], hosts = {}, relays = {};
    let view = "compare", primaryMode = "unknown", webHost = {};
    let dispatchData = {}, epoch = 0;
    window.addEventListener("primary-status", ({ detail }) => {
        primaryMode = detail;
        if (fleet && view === "compare") compare();
        if (fleet && Object.keys(hosts).length) dispatchPanel.update(fleet, weights, hosts, dispatchData.data, health());
    });
    const incidents = find("failures");
    const incidentFilter = find("incident-filter");
    const incidentTime = new Intl.DateTimeFormat("zh-CN", {
        timeZone: "Asia/Shanghai", month: "2-digit", day: "2-digit",
        hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
    });
    const incidentTypes = [
        ["forward", "入口转发失败"], ["forward", "回源转发失败"],
        ["busy", "入口并发拒绝 503"], ["busy", "回源并发拒绝 503"],
        ["upstream", "上游 HTTP 5xx"], ["decode", "回源解压校验失败"],
    ];
    let incidentLimit = 30;
    let busy = false;
    const select = find("limit-select");
    for (let n = 8; n <= 24; n++) select.add(new Option(String(n), String(n)));

    function make(tag, value, cls = "") {
        const el = document.createElement(tag);
        el.className = cls;
        el.textContent = value;
        return el;
    }

    function outbound(id, current) {
        const value = make("span", rate(current), "outbound");
        value.append(make("span", ` / ${rate(entries[id].mbps)}`, "bandwidth-cap"));
        value.title = "网卡实时出站 / 公网标称带宽";
        return value;
    }

    const protocols = {
        chat: "Chat Completions", responses: "Responses", messages: "Messages",
        embeddings: "Embeddings", images: "Images", gemini: "Gemini",
    };
    function showCandidate(detail, at, counts, incidentData) {
        const [edge, origin, , , upstream] = counts;
        if (!edge && !origin && !upstream) return;
        if (!origin && !upstream) {
            detail.append(make("small", "仅入口记录异常，无法定位请求 ID 或模型。"));
            return;
        }
        const matches = incidentData.candidates;
        if (matches === undefined) return;
        const candidate = matches?.[at];
        if (!candidate || typeof candidate !== "object") {
            const state = { multiple: "同区间有多个候选", none: "未找到匹配异常", unconfirmed: "无法唯一关联" };
            const note = state[candidate] ?? (matches === null ? "关联数据不可用" : "等待关联或缺少日志");
            detail.append(make("small", `${note} · 请求 ID、协议和模型未确认`));
            return;
        }
        const c = candidate;
        const info = make("div", "", "incident-candidate");
        info.append(make("small", `Ingress 候选 · ${incidentTime.format(c.at)} · ${protocols[c.protocol]} · HTTP/1.1 · 模型未确认`));
        const factor = c.status === 499 ?
            (c.hasStatus ? "下游连接提前关闭" : "未收到上游状态码时下游连接已关闭，断开方未确认") :
            "服务端错误，具体原因未确认";
        info.append(make("small", `HTTP ${c.status} · ${(c.ms / 1000).toFixed(3)} 秒 · ${factor}`));
        const line = make("div", "", "incident-id");
        const code = make("code", c.id);
        const copy = make("button", "复制 ID");
        copy.onclick = async () => {
            try {
                await navigator.clipboard.writeText(c.id);
                copy.textContent = "已复制";
            } catch {
                window.getSelection().selectAllChildren(code);
                copy.textContent = "请手动复制";
            }
        };
        line.append(make("small", "候选请求 ID"), code, copy);
        info.append(line);
        detail.append(info);
    }

    function showIncidents() {
        const list = find("incident-list");
        const summary = find("incident-summary");
        const more = find("incident-more");
        const period = find("incident-period");
        const coverage = find("incident-coverage");
        const id = relays[view] ? view : Object.keys(relays)[0];
        find("incident-host").textContent = nodeName(id);
        const data = relays[id].incidents;
        list.replaceChildren();
        more.hidden = true;
        summary.className = "warn";
        period.textContent = coverage.textContent = "";
        if (!data) {
            summary.textContent = "记录不可用，请刷新";
            return;
        }
        const errors = data.events.filter(row => row.slice(3).some(n => n > 0)).reverse();
        const gaps = data.events.filter(row => row.slice(3).includes(null)).reverse();
        const stale = data.status === "stale";
        const stamp = at => incidentTime.format(at);
        summary.className = stale ? "warn" : errors.length ? "fault" : "";
        summary.textContent = (stale ? "采集超时 · " : "") + (errors.length ?
            `${errors.length} 个异常区间 · 最近 ${stamp(errors[0][0])}` : "已采样区间未记录异常");
        period.textContent = `北京时间 ${stamp(data.since)} — ${stamp(data.at)}`;
        coverage.textContent = `最多保留 24 小时 · ${gaps.length} 个采样缺口` +
            (gaps.length ? "（缺失或重启期间不按零次计算）" : "") + (stale ? " · 仅显示历史记录" : "");
        const type = incidentFilter.value;
        const rows = type === "gap" ? gaps : errors.filter(row =>
            type === "all" || incidentTypes.some(([kind], i) => kind === type && row[3 + i] > 0));
        for (const [at, requests, encoded, ...counts] of rows.slice(0, incidentLimit)) {
            const li = make("li", "");
            const when = make("time", stamp(at));
            when.dateTime = new Date(at).toISOString();
            const detail = make("div", "");
            const messages = counts.flatMap((n, i) => n > 0 ? [`${incidentTypes[i][1]} ${number(n)} 次`] : []);
            if (messages.length) detail.append(make("strong", messages.join(" · "), "fault"));
            if (counts.includes(null)) detail.append(make("strong", "部分或全部计数缺失", "warn"));
            detail.append(make("small", `同期接收 ${number(requests)} · 压缩完成 ${number(encoded)}`));
            showCandidate(detail, at, counts, data);
            li.append(when, detail);
            list.append(li);
        }
        if (!rows.length) list.append(make("li", type === "gap" ? "未检测到采样缺口。" : "已采集的记录中没有符合条件的异常。"));
        more.hidden = rows.length <= incidentLimit;
    }

    async function readIncidents(relay) {
        try {
            const r = await fetch(relay.prefix + "incidents.json", { cache: "no-store", credentials: "same-origin",
                redirect: "error", signal: AbortSignal.timeout(6000) });
            if (r.status === 401) { location.replace("/dashboard?traffic=dns"); return; }
            if (!r.ok) throw new Error();
            const data = await r.json();
            relay.incidents = ["ok", "stale"].includes(data.status) && Array.isArray(data.events) ? data : null;
        } catch {
            relay.incidents = null;
        }
    }
    incidentFilter.onchange = () => { incidentLimit = 30; incidents.scrollTop = 0; showIncidents(); };
    // A reopened log starts at its summary and newest entries.
    incidents.ontoggle = () => { incidents.scrollTop = 0; };
    find("incident-more").onclick = () => { incidentLimit += 30; showIncidents(); };
    function focusIncidents() {
        if (location.hash !== "#failures") return;
        if (!fleet) return;
        if (!relays[view]) view = Object.keys(relays)[0];
        incidents.open = true;
        render();
        // observe.js unhides the page in a later hashchange listener.
        requestAnimationFrame(() => incidents.scrollIntoView({ block: "start" }));
    }

    function line(history, index, start, range, ceiling) {
        let last = null, path = "";
        for (const row of history) {
            const at = row[0], value = row[index];
            if (value == null || at < start) { last = null; continue; }
            const x = ((at - start) * 480 / range).toFixed(1);
            const y = (69 - value * 65 / ceiling).toFixed(1);
            path += last && at - last < 30000 ? `L${x} ${y}` : `M${x} ${y}L${x} ${y}`;
            last = at;
        }
        return path;
    }

    function plot(name, history, index, label, format) {
        const values = history.map(row => row[index]).filter(n => n !== null);
        const peak = values.length ? Math.max(...values) : null;
        const start = history[0][0], range = Math.max(10000, history.at(-1)[0] - start);
        find(name + "-path").setAttribute("d", line(history, index, start, range, Math.max(peak, 1)));
        find(name + "-label").textContent = `${label} · 区间峰值 ${peak === null ? "—" : format(peak)}`;
    }

    const relayPlots = [
        ["active", "采样并发", r => r[9]],
        ["fail", "转发失败 / 区间", r => total(r[3], r[12])],
        ["reject", "并发拒绝 503 / 区间", r => total(r[11], r[13])],
        ["http", "上游 5xx / 区间", r => r[14]],
    ];
    for (const [id, label] of relayPlots) {
        const container = make("div", "");
        const heading = make("small", label);
        heading.id = id + "-label";
        const ns = "http://www.w3.org/2000/svg";
        const svg = document.createElementNS(ns, "svg");
        svg.setAttribute("viewBox", "0 0 480 72");
        svg.setAttribute("preserveAspectRatio", "none");
        svg.setAttribute("role", "img");
        svg.setAttribute("aria-labelledby", heading.id);
        const path = document.createElementNS(ns, "path");
        path.id = id + "-path";
        path.setAttribute("stroke", "currentColor");
        path.setAttribute("stroke-width", "2");
        path.setAttribute("fill", "none");
        svg.append(path);
        container.append(heading, svg);
        find("relay-plots").append(container);
    }

    function showLimit() {
        const node = relays[view];
        if (!node) return;
        const { setting, writing, pending } = node;
        const data = hosts[view];
        find("limit-title").textContent = `${nodeName(view)} · 并发上限`;
        select.value = node.draft ?? "";
        const ready = data && setting?.synced && setting.limit === data.latest.limit &&
            setting.limit === data.totals.originLimit;
        find("limit-status").textContent = !data ? "暂时读不到这台节点的负载数据，现在不能调整上限。" :
            !setting ? "当前仅可查看，请检查管理权限或服务状态。" :
            ready ? `最多同时处理 ${setting.limit} 个请求，入口和回源端已同步。` : `正在确认两端的上限是否都已设为 ${setting.limit}。`;
        select.disabled = writing || !ready;
        find("limit-apply").disabled = select.disabled || Number(select.value) === setting?.limit;
        if (pending && ready) {
            node.result = setting.limit === pending.limit && setting.revision === pending.revision ?
                `已生效：${setting.limit} 并发。` : "配置已变化，请核对当前值。";
            node.pending = null;
        }
        find("limit-result").textContent = node.result;
    }
    select.onchange = () => {
        if (!relays[view]) return;
        relays[view].draft = select.value;
        showLimit();
    };
    async function readLimit(node) {
        if (node.writing) return;
        const before = node.setting;
        try {
            const res = await fetch(node.prefix + "limit", { cache: "no-store", credentials: "same-origin",
                redirect: "error", signal: AbortSignal.timeout(4000) });
            if (!res.ok) throw new Error();
            const value = await res.json();
            if (node.writing || node.setting !== before) return;
            if (value.revision !== before?.revision) node.draft = String(value.limit);
            node.setting = value;
        } catch {
            if (!node.writing && before === node.setting) node.setting = null;
        }
    }
    find("limit-apply").onclick = async () => {
        const id = view, node = relays[id];
        if (!node || node.writing || find("limit-apply").disabled || !node.setting?.synced) return;
        const { setting } = node, data = hosts[id];
        // The snapshot may have been replaced since the button was enabled.
        if (!data || setting.limit !== data.latest.limit || setting.limit !== data.totals.originLimit) return showLimit();
        const limit = Number(select.value), revision = setting.revision;
        if (!confirm(`将 ${nodeName(id)} 与回源端并发上限从 ${setting.limit} 调整为 ${limit}？已有请求会继续。`)) return;
        node.writing = true;
        node.result = "正在保存并等待网关确认…";
        showLimit();
        try {
            const res = await fetch(node.prefix + "limit", { method: "POST", credentials: "same-origin", mode: "same-origin",
                redirect: "error", signal: AbortSignal.timeout(5000),
                headers: { "Content-Type": "application/json", "X-Traffic-Control": "1" },
                body: JSON.stringify({ limit, revision }) });
            if (res.status === 401) { location.replace("/dashboard?traffic=dns"); return; }
            if (res.status === 409) { node.result = "设置已变化或尚未同步。请刷新后重新选择。"; return; }
            if (!res.ok) throw new Error();
            node.setting = await res.json();
            node.pending = { limit, revision: node.setting.revision };
            node.result = "已保存，正在确认是否生效。可稍后刷新查看。";
        } catch {
            node.result = "未确认修改结果，请刷新核对。";
            node.setting = null;
        } finally {
            node.writing = false;
            if (view === id && node === relays[id]) showLimit();
            refreshLoad();
        }
    };

    // Same precedence as the topology: an alert outranks missing data, and
    // missing or unverified data never passes for healthy.
    function tone(id, list) {
        if (list.some(item => item.code !== "unverified")) return ["alert", "▲ 告警"];
        if (!hosts[id]) return ["unknown", "? 无数据"];
        if (list.length) return ["unknown", "? 待确认"];
        if (entries[id].dns && weights?.[id] === 0) return ["paused", "○ 已暂停分流"];
        return ["ok", entries[id].dns ? "● 正常" : "● 未加入 DNS"];
    }

    // One ledger row per node. The row is built once so that keyboard focus on
    // the node name survives the periodic redraw.
    function nodeRow(id) {
        const body = document.createElement("tbody");
        body.id = "host-" + id;
        const row = body.insertRow();
        row.className = "node-row";
        const head = make("th", "");
        head.scope = "row";
        const open = make("button", "", "node-open");
        open.type = "button";
        head.append(open, make("div", "", "node-meta"));
        row.append(head);
        for (let i = 0; i < 7; i++) row.insertCell();
        // The button's click bubbles here, so the whole row is one target.
        row.onclick = event => {
            if (!event.target.closest("button") && window.getSelection()?.toString()) return;
            selectView(id);
            find("live").scrollIntoView({ block: "start" });
        };
        const reason = body.insertRow();
        reason.className = "node-reason";
        const cell = reason.insertCell();
        cell.colSpan = 8;
        cell.append(make("div", ""));
        return body;
    }

    function spark(rows, value, axis, ceiling, label, cap = ceiling) {
        const ns = "http://www.w3.org/2000/svg";
        const svg = document.createElementNS(ns, "svg");
        svg.setAttribute("viewBox", "0 0 480 72");
        svg.setAttribute("preserveAspectRatio", "none");
        svg.setAttribute("role", "img");
        svg.setAttribute("aria-label", label);
        svg.setAttribute("class", "spark");
        const path = document.createElementNS(ns, "path");
        path.setAttribute("d", line(rows.map(r => [r[0], value(r)]), 1, axis.start, axis.range, ceiling));
        svg.append(path);
        if (cap < ceiling) {
            const mark = document.createElementNS(ns, "line");
            const y = (69 - cap * 65 / ceiling).toFixed(1);
            for (const [key, value] of [["x1", 0], ["x2", 480], ["y1", y], ["y2", y]]) mark.setAttribute(key, value);
            svg.append(mark);
        }
        return svg;
    }

    function figure(cell, value, notes = [], chart = null) {
        const big = make("b", "", "node-value");
        big.append(value);
        const captions = notes.filter(Boolean).map(note => typeof note === "string" ? make("small", note) : make("small", ...note));
        cell.title = captions.map(note => note.textContent).join(" · ");
        cell.replaceChildren(big, ...(chart ? [chart] : []), ...captions);
    }

    const share = id => !entries[id].dns ? "仅监控 · 未加入 DNS" : !shares ? "权重未知" :
        shares[id] ? `DNS ${shares[id]}%` : "已暂停";

    function updateRow(id, data, budget, axis) {
        const body = find("host-" + id), [row, reason] = body.rows;
        const list = health()[id] ?? [];
        const [state, label] = tone(id, list);
        body.className = "tone-" + state;
        const relayed = !!relays[id], name = nodeName(id);
        const type = id === "47" && primaryMode !== "compressed" ?
            (primaryMode === "unknown" ? "主入口" : "透传中") : "压缩入口";
        const { address, mbps, plannedMbps } = entries[id];
        const allocation = share(id);
        const [head, ...cells] = row.cells;
        head.querySelector(".node-open").textContent = name;
        const meta = [make("small", `${address} · ${allocation}`),
            ...(data ? [make("small", `${clock(data.at)} · ${memoryLabel(data)}` +
                (mbps !== plannedMbps ? ` · 应急 ${mbps}M` : ""), data.memoryState === "normal" ? "" : "warn")] : [])];
        head.querySelector(".node-meta").replaceChildren(make("span", `${label} · ${type}`, "node-state"), ...meta);
        head.title = meta.map(item => item.textContent).join(" · ") + (mbps !== plannedMbps ? ` · 规划 ${plannedMbps}M` : "");

        const text = [...(data ? [] : ["暂时读不到这台节点的负载数据。"]), ...list.map(item => item.text)].join(" ");
        reason.cells[0].firstChild.textContent = text;
        reason.hidden = !text;

        const strained = !!budget && budget.tx >= 0.85 * plannedMbps;
        const p95 = budget ? [[`P95 ${budget.tx.toFixed(2)} · 规划的 ${percent(budget.tx * 100 / plannedMbps)}`,
            strained ? "warn" : ""]] : [];
        if (!data) {
            cells.forEach((cell, i) => { cell.className = ""; figure(cell, "—", i ? [] : p95); });
            return;
        }
        const rows = axis.series[id] ?? [];
        const peak = index => {
            const values = rows.map(r => r[index]).filter(v => v != null);
            return values.length ? Math.max(...values) : null;
        };
        const fixed = n => n === null ? "—" : n.toFixed(2);
        const [tx, rx, load, cpu, memory, requests, faults] = cells;
        const t = data.totals;

        tx.className = strained ? "strained" : "";
        figure(tx, outbound(id, data.latest.tx), [`区间峰值 ${fixed(peak(8))}`, ...p95],
            spark(rows, r => r[8], axis, Math.max(mbps, peak(8) ?? 0), `${name} 出站趋势`, mbps));
        // Short rows hide the cap beside the value, so the tooltip carries it.
        tx.title = `标称 ${mbps} Mbps · ${tx.title}`;
        tx.querySelector(".outbound").title = tx.title;
        figure(rx, rate(data.latest.rx), [`区间峰值 ${fixed(peak(7))}`],
            spark(rows, r => r[7], axis, axis.inbound, `${name} 入站趋势`));
        if (relayed) {
            const { active, limit } = data.latest;
            figure(load, `${active} / ${limit}`, [`${percent(active / limit * 100)} · 近一小时峰值 ${t.peak}`],
                spark(rows, r => r[9], axis, Math.max(limit, peak(9) ?? 0), `${name} 并发趋势`, limit));
            load.classList.toggle("over", active >= limit);
        } else {
            figure(load, number(data.tcp), ["全站 HTTPS 当前连接，不是网关并发"]);
        }
        figure(cpu, percent(data.latest.cpu), [`${data.cores} 核 · 区间峰值 ${percent(peak(6))}`],
            spark(rows, r => r[6], axis, 100, `${name} CPU 趋势`));
        const lowest = rows.map(r => r[4]).filter(v => v != null);
        figure(memory, available(data), [
            `可用 ${Math.round(data.latest.available * 100 / data.total)}% · 总 ${Math.round(mib(data.total))} MiB`,
            `最低 ${lowest.length ? Math.round(mib(Math.min(...lowest))) : "—"} · ${relayed ? "网关" : "HAProxy"} ${Math.round(mib(data.edge.current))} MiB`,
        ], spark(rows, r => r[4], axis, data.total, `${name} 可用内存趋势`));

        if (relayed) {
            figure(requests, data.interval ? number(data.interval.requests) : "—", [
                data.interval?.complete === false ? "部分区间" : "",
                id === "47" && primaryMode !== "compressed" ? "透传连接不计入" : "",
                `累计压缩 ${number(t.encoded)}`, `正文节省 ${saving(t)}`]);
        } else {
            figure(requests, number(data.interval?.connections ?? null), ["新建连接数，不是请求数",
                data.interval?.complete === false ? "部分区间" : "",
                `443 累计接收 ${volume(t.bytesIn)}`, `发送 ${volume(t.bytesOut)}`]);
        }
        const counts = relayed ? [["转发失败", total(t.failures, t.originFailures)],
            ["拒绝 503", total(t.rejected, t.originRejected)], ["上游 5xx", t.upstream]] :
            [["WireGuard", t.wgUp ? "正常" : "异常"], ["SSH 备用", t.sshUp ? "正常" : "异常"]];
        faults.replaceChildren(...counts.map(([title, value]) => {
            const item = make("div", "", (typeof value === "number" && value > 0) || value === "异常" ? "fault" : "");
            item.append(make("span", title), make("b", typeof value === "string" ? value : number(value)));
            return item;
        }));
    }

    function showPressure() {
        const { stats, sorted, spread, count } = relayCapacity(fleet, weights, hosts, Date.now(), primaryMode === "compressed");
        const grid = find("pool-pressure");
        grid.replaceChildren();
        find("pressure-period").textContent = !weights ? "近 1 分钟 · 分流比例未知" :
            `近 1 分钟 · 参与分流 ${sorted.length}/${count} 台有效`;
        const item = (title, value, note) => {
            const figures = make("div", "");
            figures.append(make("small", title), make("b", value), make("small", note));
            grid.append(figures);
        };
        if (spread !== null) {
            const high = sorted[0], low = sorted.at(-1);
            for (const [id, title] of [[high, "负载最高"], [low, "负载最低"]]) {
                const s = stats[id];
                item(`${title} · ${nodeName(id)}`, percent(100 * s.pressure), `出站 ${rate(s.tx)} · 并发 ${s.used}/${s.limit}`);
            }
            item("负载差距", `${(spread * 100).toFixed(1)} 个百分点`, `${nodeName(high)} 与 ${nodeName(low)}`);
            grid.lastChild.id = "pool-gap";
            const s = stats[low];
            item(`${nodeName(low)} · 估算出站余量`, rate(Math.max(0, s.budget - s.tx)), `规划带宽 ${rate(s.budget)}`);
        }
        find("pool-note").textContent = !weights ? "正在读取 DNS 分流比例。" : count < 2 ?
            "至少需要两台正在分流的压缩节点才能对比负载。" : spread === null ?
            "正在收集各节点的带宽和并发数据，数据齐全后会显示对比。" :
            "负载看两项：近一分钟的平均出站带宽使用率和当前并发使用率，取较高的一项。带宽统计包含内网流量。";

        // The headline answers "which node needs attention" before any figure.
        const states = Object.keys(entries).map(id => ({ id, tone: tone(id, health()[id] ?? [])[0] }));
        const named = id => make("em", nodeName(id), "tone-" + states.find(s => s.id === id).tone);
        const alerts = states.filter(s => s.tone === "alert");
        const missing = states.filter(s => !hosts[s.id]);
        const unsure = states.filter(s => s.tone === "unknown");
        const subject = (list, one, many) => list.length === 1 ? ["节点 ", named(list[0].id), ` ${one}`] :
            [`${list.length} 台节点${many}`];
        let kind = "ok", parts, compared = false;
        if (alerts.length) [kind, parts] = ["alert", subject(alerts, "有告警。", "有告警。")];
        else if (missing.length) [kind, parts] = ["unknown", subject(missing, "暂无数据。", "暂无数据。")];
        else if (unsure.length) [kind, parts] = ["unknown", subject(unsure, "状态待确认。", "状态待确认。")];
        else if (!weights) [kind, parts] = ["unknown", ["正在读取 DNS 分流比例。"]];
        else if (spread === null && count < 2) parts = ["可对比的分流节点不足两台。"];
        else if (spread === null) [kind, parts] = ["unknown", ["负载对比数据不足。"]];
        else if (spread < 0.1) parts = [`分流节点负载接近，最高 ${percent(100 * stats[sorted[0]].pressure)}。`];
        else {
            parts = [named(sorted[0]), " 最忙，比 ", named(sorted.at(-1)), ` 高 ${Math.round(spread * 100)} 个百分点。`];
            compared = true;
        }
        find("live-title").replaceChildren(...parts);
        const kicker = find("live-kicker");
        kicker.className = "hero-kicker tone-" + kind;
        kicker.textContent = { ok: "● 无告警", alert: "▲ 需关注", unknown: "? 数据不全" }[kind] + (compared ? " · 只比较参与分流的节点" : "");
        // The headline already states the gap when it can; otherwise keep it as a figure.
        if (compared) find("pool-gap")?.remove();
    }

    const fitted = window.matchMedia("(min-width: 901px) and (min-height: 560px)");
    function density() {
        const table = find("node-table"), room = table.parentElement.clientHeight;
        // console.css sizes the trend lines from this and the height of the box.
        table.style.setProperty("--rows", Object.keys(entries).length);
        // A hidden page reports no height; keep the last choice until it shows.
        if (!fitted.matches) table.dataset.density = "normal";
        else if (room) table.dataset.density = Object.keys(entries).length * 86 + 60 > room ? "dense" : "normal";
        // One line per node has no room for the three labels, so the heading names them.
        find("failure-scale").textContent = table.dataset.density === "dense" ? "失败 / 503 / 5xx · 累计" : "进程启动后累计";
    }
    if (window.ResizeObserver) new ResizeObserver(() => { if (fleet) density(); }).observe(find("node-table").parentElement);

    function compare() {
        if (!fleet) return;
        const { stats, target, reason } = capacityPlan(fleet, weights, hosts, Date.now(), nodeName);
        find("capacity-plan").textContent = `分流建议（近 20 分钟）：${reason}` + (target ?
            "：" + Object.keys(target).filter(id => weights[id] !== target[id])
                .map(id => `${nodeName(id)} ${weights[id]}% → ${target[id]}%`).join("，") + "。请先确认后端能承接这些请求。建议不会自动生效。" : "。");

        // Every sparkline shares one time axis so that rows can be compared.
        const live = Object.entries(hosts).filter(([, data]) => data);
        const end = Math.max(0, ...live.map(([, d]) => d.at));
        const cutoff = end - Number(find("compare-window").value) * 60000;
        const series = Object.fromEntries(live.map(([id, data]) => [id, data.history.filter(r => r[0] >= cutoff)]));
        const all = Object.values(series).flat();
        const start = all.length ? Math.min(...all.map(r => r[0])) : 0;
        const axis = { series, start, range: Math.max(10000, end - start),
            inbound: Math.max(1, Math.ceil(Math.max(0, ...all.map(r => r[7] ?? 0)) * 10)) / 10 };
        find("compare-range").textContent = all.length ? `${clock(start)} — ${clock(end)}` : "";
        find("inbound-scale").textContent = `线顶 ${axis.inbound.toFixed(1)}`;
        density();
        for (const id of Object.keys(entries)) updateRow(id, hosts[id], stats[id], axis);
        showPressure();
    }

    function issues(data) {
        const list = [];
        const add = (code, text) => list.push({ code, text });
        if (data.memoryState !== "normal") add("memory", "整机可用内存偏低、进程接近上限或出现内存等待，请先减少并发。");
        if (data.edge.killed + (data.direct?.killed ?? 0) > 0) add("oom", "检测到进程曾因内存耗尽被终止。");
        if (data.direct) {
            if (data.totals.originLimit === null) add("origin", "回源采样缺失，合计数不可用。");
            else if (data.totals.originLimit !== data.latest.limit) add("sync", "两端并发上限尚未同步。");
            if (data.latest.active >= data.latest.limit) add("full", "并发已满，新增请求可能被拒绝。");
            const recent = data.history.filter(r => data.at - r[0] < 60000);
            for (const [code, name, keys] of [["forward", "转发失败", [3, 12]], ["reject", "并发拒绝 503", [11, 13]],
                ["upstream", "上游 5xx", [14]], ["decode", "解压校验失败", [15]]]) {
                const count = recent.reduce((n, r) => n + keys.reduce((s, k) => s + (r[k] ?? 0), 0), 0);
                if (count) add(code, `近 1 分钟检测到 ${name} ${count} 次。`);
            }
        }
        if (data.totals.wgUp === 0 || data.totals.sshUp === 0) add("backhaul", "Web 回程存在异常，请检查主备链路。");
        return list;
    }

    // What the topology needs to colour a node. No data is never healthy.
    function health() {
        return Object.fromEntries(Object.keys(entries).map(id => {
            const d = hosts[id], list = d ? issues(d) : [];
            const add = (code, text) => list.push({ code, text });
            if (d?.direct && Number.isInteger(d.totals.originActive) && d.totals.originActive >= d.totals.originLimit &&
                !list.some(item => item.code === "full") && Number.isInteger(d.totals.originLimit)) add("full", "回源端并发已满，新增请求可能被拒绝。");
            const recent = d?.direct ? d.history.filter(r => d.at - r[0] < 60000) : [];
            if (d?.direct && (["originFailures", "originRejected", "upstream", "invalid"].some(k => d.totals[k] == null) ||
                recent.some(r => [3, 11, 12, 13, 14, 15].some(k => r[k] == null)))) add("unverified", "部分错误计数缺失，不能确认没有异常。");
            if (d && [d.latest.cpu, d.latest.tx, d.latest.rx].some(n => n == null)) add("unverified", "部分实时指标缺失。");
            if (d && !d.interval?.complete) add("unverified", "最近 1 分钟的采样不完整。");
            if (id === "47") {
                // "unverified" is not an alert, but it rules out calling the node healthy.
                if (!webHost.data) add("unverified", "全站 HTTPS 与回程快照不可用。");
                else if (!webHost.data.totals.wgUp || !webHost.data.totals.sshUp) add("backhaul", "全站主备线路异常。");
                if (primaryMode === "unknown") add("unverified", "主入口当前的处理模式未确认。");
                if (primaryMode === "fallback") add("fallback", "主入口已自动回退为透传，请求未经压缩处理。");
            }
            return [id, list];
        }));
    }

    function relay(data) {
        const { direct, totals, latest, interval } = data;
        put("title", `${nodeName(view)} · 压缩入口`);
        put("scope", "网关 HTTP 请求数包含网页、模型列表、推理和健康检查。");
        put("process", "压缩网关内存");
        put("rpm", interval ? `${number(interval.requests)} 次${interval.complete ? "" : "（部分）"}` : "—");
        put("last", latest.requests === null ? "等待下一次采样" :
            `最近区间 +${number(latest.requests)} · 压缩 ${number(latest.encoded)}`);
        put("total", number(totals.requests));
        put("tcp", `现有 ${data.tcp} 条 TCP 连接`);
        put("zstd", number(totals.encoded));
        put("saving", totals.plain ? `请求体节省 ${((1 - totals.wire / totals.plain) * 100).toFixed(1)}%` : "尚无压缩样本");
        put("active", usage(latest));
        put("peak-hour", `近一小时峰值 ${totals.peak} · 回源并发 ${number(totals.originActive)} / ${number(totals.originLimit)}`);
        for (const [key, value] of [["errors", total(totals.failures, totals.originFailures)],
            ["rejected", total(totals.rejected, totals.originRejected)], ["upstream", totals.upstream], ["invalid", totals.invalid]]) {
            put(key, number(value));
            find("metric-" + key).classList.toggle("fault", value > 0);
        }
        put("error-detail", `入口 ${number(totals.failures)} · 回源 ${number(totals.originFailures)}`);
        put("reject-detail", `入口 ${number(totals.rejected)} · 回源 ${number(totals.originRejected)}`);
        showLimit();
        for (const [id, label, value] of relayPlots) plot(id, data.history.map(r => [r[0], value(r)]), 1, label, number);
        put("bytes", `域名分流进程 ${mb(direct.current)}，${direct.max ? "上限 " + mb(direct.max) : "未单独设限"} · 已压缩请求体 ${mb(totals.plain)} → ${mb(totals.wire)}`);
        put("note", "累计值从各进程本次启动算起。转发失败为两端代理错误事件之和，不含并发拒绝和上游 HTTP 5xx。并发峰值包含采样间的短请求，最多回看一小时。");
    }

    function web({ totals, latest, interval, tcp }) {
        put("title", `${nodeName(view)} · HAProxy 全站 HTTPS`);
        put("scope", "443 由多个域名共用。这里统计全站 TCP 连接，不是 Sub2API 的 HTTP 请求。");
        put("process", "HAProxy 内存");
        put("connections", interval ? `${number(interval.connections)} 条${interval.complete ? "" : "（部分）"}` : "—");
        put("new", latest.connections === null ? "等待下一次采样" : `最近区间 +${latest.connections}`);
        put("open", `${number(tcp)} 条`);
        put("peak", `峰值 ${number(totals.peakConnections)} 条`);
        for (const key of ["wg", "ssh"]) {
            put(key, totals[key + "Up"] ? "正常" : "异常");
            put(key + "-current", `当前 ${number(totals[key + "Current"])} 条连接`);
        }
        put("bytes", `443 前端累计接入 ${number(totals.connections)} 条连接 · 接收 ${volume(totals.bytesIn)} · 发送 ${volume(totals.bytesOut)}`);
        put("note", "连接计数从当前 HAProxy 工作进程启动时算起。Web 主备回程只覆盖默认后端，连接数之和不一定等于 443 前端总数。整机负载和网卡流量包含其他服务。");
    }

    function details(data) {
        const primary = !relays[view];
        const { edge, direct, latest, history } = data;
        const shared = view === "47" && !primary;
        find("web-counters").hidden = !primary && !(shared && webHost.data);
        find("web-caption").hidden = !shared;
        if (shared) {
            if (webHost.data) web(webHost.data);
            find("web-caption").textContent = webHost.data ? "全站 HTTPS · 含其他域名，连接数不是 Token 请求量" : "全站 HTTPS 数据暂时不可用";
        }
        find("relay-counters").hidden = primary;
        find("relay-plots").hidden = primary;
        find("limit-panel").hidden = primary;
        find("open-limit").hidden = primary;
        if (primary) web(data); else relay(data);
        // Everything a short ledger row leaves out.
        const node = entries[view];
        const budget = capacityPlan(fleet, weights, hosts, Date.now(), nodeName).stats[view];
        find("metric-facts").classList.toggle("warn", !!budget && budget.tx >= 0.85 * node.plannedMbps);
        put("facts", [node.address, share(view),
            node.mbps !== node.plannedMbps ? `应急 ${node.mbps} Mbps / 规划 ${node.plannedMbps} Mbps` : `标称 ${node.mbps} Mbps`,
            budget ? `出站 20 分钟 P95 ${budget.tx.toFixed(2)} Mbps（规划的 ${percent(budget.tx * 100 / node.plannedMbps)}）` : "出站 20 分钟 P95 暂无",
        ].filter(Boolean).join(" · "));
        if (shared) put("scope", "仅统计压缩网关处理的请求，含 HAProxy 健康检查。故障时自动透传的新连接只计入全站统计。");
        put("memory", available(data));
        put("capacity", `总计 ${Math.round(mib(data.total))} MiB · 可用 ${Math.round(100 * latest.available / data.total)}%`);
        put("edge", mb(edge.current));
        put("edge-limit", `峰值 ${mb(edge.peak)} · ${edge.max ? `上限 ${mib(edge.max)} MiB` : "未单独设限"}`);
        put("cpu", percent(latest.cpu));
        put("load", `${data.cores} 核 · 负载 ${data.load.map(n => n.toFixed(2)).join(" / ")}`);
        find("metric-tx").replaceChildren(outbound(view, latest.tx));
        put("rx", `入站 ${rate(latest.rx)}`);
        put("range", `${clock(history[0][0])} — ${clock(data.at)}`);
        plot("req", history, 1, primary ? "443 新连接 / 采样区间" : "HTTP 请求 / 采样区间", number);
        plot("mem", history, 5, primary ? "HAProxy 内存" : "网关内存", mb);
        put("detail", `监测进程 OOM 终止 ${edge.killed + (direct?.killed ?? 0)} 次 · 整机 Swap 已用 ${mb(data.swap)} · 内存等待 ${data.pressure.toFixed(2)}%`);
        put("activity-title", `最近的${primary ? "全站 443 连接" : "请求"}活动（按约 10 秒汇总）`);
        const rows = history.filter(row => row[1] > 0 || row[2] > 0 || row[3] > 0 ||
            (!primary && row.slice(11).some(n => n > 0))).slice(-30).reverse();
        find("metric-events").replaceChildren(...rows.map(([at, requests, encoded, failures, , edgeBytes, , , , , , rejected, originFailures, originRejected, upstream, invalid]) => {
            const li = document.createElement("li");
            const when = document.createElement("time");
            when.textContent = clock(at);
            const value = document.createElement("span");
            value.textContent = primary ?
                `新连接 +${requests} · 接收 ${mb(encoded)} · 发送 ${mb(failures)} · HAProxy ${mb(edgeBytes)}` :
                `接收 ${number(requests)} · 压缩 ${number(encoded)} · 转发失败 ${number(total(failures, originFailures))} · 拒绝 ${number(total(rejected, originRejected))} · 上游 5xx ${number(upstream)} · 解压异常 ${number(invalid)}`;
            li.append(when, value);
            return li;
        }));
        if (!rows.length) find("metric-events").textContent = "暂无活动增量。";
    }

    function render() {
        if (!fleet) return;
        for (const button of tabs) button.setAttribute("aria-pressed", String(button.dataset.view === view));
        const both = view === "compare";
        // Each log belongs to one node, so it only shows on that node's page.
        incidents.hidden = both || !relays[view];
        if (!incidents.hidden) showIncidents();
        find("comparison").hidden = !both;
        document.querySelector(".load-tabs").hidden = both;
        find("metric-body").hidden = both || !hosts[view];
        const visible = both ? Object.keys(entries) : [view];
        const messages = [];
        const conditions = health();
        for (const id of visible) {
            const texts = [...(hosts[id] ? [] : ["没有最近 35 秒内的有效快照。"]), ...(conditions[id] ?? []).map(item => item.text)];
            if (texts.length) messages.push(`${nodeName(id)}：${texts.join(" ")}`);
        }
        const shade = both ? "ok" : tone(view, conditions[view] ?? [])[0];
        // Not a tone- class: those also recolour every word inside.
        find("metric-body").dataset.tone = shade;
        find("metric-warning").className = shade === "alert" ? "fault" : "warn";
        // The overview prints each reason under its own row.
        put("warning", both ? "" : messages.join(" "));
        put("time", both ? "每 10 秒采集" : hosts[view] ? `采样于 ${clock(hosts[view].at)}` : "");
        put("state", both ? `${visible.filter(id => hosts[id]).length}/${visible.length} 台有数据` :
            !hosts[view] ? "数据不可用" : shade === "ok" ? memoryLabel(hosts[view]) : tone(view, conditions[view])[1]);
        find("metric-state").classList.toggle("locked", messages.length > 0);
        if (both) compare();
        else if (hosts[view]) details(hosts[view]);
        // Without a snapshot details() never runs; the dialog must still name this node.
        if (find("limit-dialog").open) {
            find("limit-panel").hidden = !relays[view];
            showLimit();
        }
    }

    async function read(id, url, output) {
        try {
            const res = await fetch(url, { cache: "no-store", credentials: "same-origin",
                redirect: "error", signal: AbortSignal.timeout(6000) });
            if (res.status === 401) { location.replace("/dashboard?traffic=dns"); return; }
            if (!res.ok) throw new Error("unavailable");
            const data = await res.json();
            output[id] = data.status === "ok" ? data : null;
        } catch {
            output[id] = null;
        }
    }
    async function readDetails() {
        // Only fetch the selected entry's 24-hour history and admin setting.
        const relay = view === "compare" ? Object.values(relays)[0] : relays[view];
        if (relay) await Promise.all([readLimit(relay), readIncidents(relay)]);
    }
    async function refreshLoad() {
        if (!fleet || busy || document.hidden) return;
        const current = fleet, started = epoch;
        busy = true;
        await Promise.all([readDetails(), read("data", "primary-load.json", webHost),
            read("data", "dispatch.json", dispatchData), ...fleet.nodes.map(({ id }) =>
            read(id, `nodes/${fleet.revision}/${id}/load.json`, hosts))]);
        if (current !== fleet || started !== epoch) return;
        busy = false;
        dispatchPanel.update(fleet, weights, hosts, dispatchData.data, health());
        render();
        window.dispatchEvent(new CustomEvent("traffic-capacity", { detail: viewerOnly ? null : { fleet, weights, hosts } }));
    }
    function install(next) {
        fleet = next;
        if (find("limit-dialog").open) find("limit-dialog").close();
        entries = {}; hosts = {}; relays = {}; webHost = {};
        dispatchData = {};
        dispatchPanel.update(null);
        busy = false;
        const bar = document.querySelector(".load-tabs");
        const ledger = find("node-table");
        tabs = [bar.querySelector('[data-view="compare"]')];
        bar.replaceChildren(...tabs);
        for (const body of [...ledger.tBodies]) body.remove();
        find("metric-body").hidden = incidents.hidden = true;
        find("comparison").hidden = false;
        find("pool-pressure").replaceChildren();
        find("live-title").textContent = "正在收集负载数据…";
        find("live-kicker").textContent = "状态读取中";
        find("live-kicker").className = "hero-kicker";
        bar.hidden = true;
        if (!fleet) {
            find("live-title").textContent = "节点清单不可用。";
            find("live-kicker").textContent = "? 状态未知";
            find("pool-note").textContent = find("pressure-period").textContent = "";
            find("fleet-summary").textContent = "";
            find("capacity-plan").textContent = "";
            put("warning", "节点清单不可用。");
            put("state", "未知");
            return;
        }
        for (const node of fleet.nodes) {
            const { id, mode } = node;
            entries[id] = node;
            if (mode === "relay") relays[id] = {
                prefix: `nodes/${fleet.revision}/${id}/`, setting: null, pending: null, writing: false, result: "",
            };
            const tab = make("button", "");
            tab.dataset.view = id;
            tabs.push(tab);
            bar.append(tab);
            ledger.append(nodeRow(id));
        }
        const planned = fleet.nodes.filter(n => n.dns).reduce((sum, n) => sum + n.plannedMbps, 0);
        find("fleet-summary").textContent = `${fleet.nodes.length} 台入口 · ${Object.keys(relays).length} 台压缩 · ` +
            `已登记 DNS 节点的规划带宽合计 ${planned} Mbps（含共享业务，非可用吞吐）`;
        view = "compare";
        try {
            const saved = sessionStorage.getItem("uptime-load-view");
            if (Object.hasOwn(entries, saved)) view = saved;
        } catch { /* storage may be disabled */ }
        for (const button of tabs) button.onclick = () => { if (fleet) selectView(button.dataset.view); };
        focusIncidents();
    }
    async function selectView(id) {
        const previous = view, focused = document.activeElement;
        const inside = !!focused?.closest("#comparison, .load-tabs");
        view = id;
        try { sessionStorage.setItem("uptime-load-view", view); } catch { /* optional */ }
        // An open log would cover the node being switched to.
        find("metric-activity").open = incidents.open = false;
        incidentLimit = 30;
        render();
        if (inside && previous !== id) {
            const target = id === "compare" ? find("host-" + previous)?.querySelector(".node-open") :
                document.querySelector(`.load-tabs [data-view="${id}"]`);
            target?.focus({ preventScroll: true });
        }
        await readDetails();
        render();
    }
    function openLimit(id) {
        if (!relays[id]) return;
        find("limit-dialog").showModal();
        selectView(id);
    }
    find("open-limit").onclick = () => openLimit(view);
    find("limit-close").onclick = () => find("limit-dialog").close();
    window.loadPanel = {
        openLimit,
        // Without a fresh inventory the old readings must not stay "normal".
        stale() {
            if (!fleet) return;
            epoch++;
            busy = false;
            hosts = {}; webHost = {}; dispatchData = {};
            shares = weights = null;
            render();
            window.dispatchEvent(new CustomEvent("traffic-capacity", { detail: null }));
        },
        open(id, page) {
            if (!Object.hasOwn(entries, id)) return;
            selectView(id);
            location.hash = page;
        },
    };
    find("compare-window").onchange = compare;
    window.addEventListener("hashchange", focusIncidents);
    let viewerOnly = true;
    window.addEventListener("traffic-fleet", ({ detail }) => {
        viewerOnly = detail.viewerOnly;
        shares = detail.config?.shares ?? null;
        weights = detail.config?.fleet === detail.fleet?.revision ? detail.config?.weights ?? null : null;
        if (viewerOnly || !detail.fleet || detail.fleet.revision !== fleet?.revision) {
            window.dispatchEvent(new CustomEvent("traffic-capacity", { detail: null }));
        }
        if (!detail.fleet || detail.fleet.revision !== fleet?.revision) install(detail.fleet);
        for (const tab of tabs.slice(1)) {
            const id = tab.dataset.view;
            tab.textContent = `${nodeName(id)} · ${relays[id] ? "压缩" : "主入口"}`;
        }
        refreshLoad();
    });
})();
