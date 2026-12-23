"use strict";

const releasePanel = (() => {
    const el = key => document.getElementById("release-" + key);
    const phases = { distributing: "正在分发", verifying: "独立复验中", rehearsed: "已回退 · 待复验",
        verified: "回退复验通过", review: "中断 · 需核查" };
    const results = { pending: "等待", checking: "核验中", restored: "已回退", verified: "已复验" };
    const labels = { origin: "回源", edge: "网关", router: "入口", scheduler: "调度器" };
    let generation = 0;
    function clear() {
        el("body").hidden = true;
        el("list").replaceChildren();
        el("phase").textContent = "无有效回执";
        el("phase").classList.add("locked");
        el("time").textContent = "尚无与当前清单匹配的全池演练记录。";
    }
    async function refresh(fleet) {
        const current = ++generation;
        if (!fleet) return clear();
        try {
            const res = await fetch("release.json", { credentials: "same-origin", cache: "no-store",
                redirect: "error", signal: AbortSignal.timeout(4000) });
            if (!res.ok) throw Error();
            const data = await res.json();
            if (current !== generation) return;
            if (data.status !== "ok" || data.fleet !== fleet.revision) return clear();
            const rows = data.nodes;
            const fraction = fn => `${rows.filter(fn).length} / ${rows.length}`;
            el("rev").textContent = data.revision;
            el("match").textContent = fraction(n => !n.different.length);
            el("pairs").textContent = fraction(n => n.paired);
            el("done").textContent = fraction(n => n.result === "verified");
            el("phase").textContent = (data.stale ? "历史 · " : "") + phases[data.phase];
            el("phase").classList.toggle("locked", data.stale || data.phase !== "verified");
            el("host").textContent = data.host ?
                `演练前主机检查 · ${data.host.loaded} 个服务实例已加载新配置，${data.host.prior} 个进程仍沿用切换前的实例。` :
                "本次回执无主机配置快照。";
            const stamp = value => new Date(value).toLocaleString("zh-CN", {hour12:false});
            el("time").textContent = `全池演练：${stamp(data.at)} · 运行版本核验：${stamp(data.auditAt ?? data.at)}（快照）`;
            el("list").replaceChildren(...rows.map(n => {
                const row = document.createElement("div");
                row.className = "release-row";
                const name = document.createElement("b");
                name.textContent = nodeName(n.id) === n.id ? n.id : `${nodeName(n.id)} · ${n.id}`;
                const diff = document.createElement("span");
                diff.className = n.different.length ? "warn" : "a";
                diff.textContent = n.different.length ? `差异：${n.different.map(k => labels[k]).join("、")}` : "与目标一致";
                const pair = document.createElement("small");
                pair.textContent = n.paired ? "配对一致" : "配对异常";
                const result = document.createElement("strong");
                result.className = n.result === "verified" ? "badge" : "badge locked";
                result.textContent = results[n.result];
                row.append(name, diff, pair, result);
                return row;
            }));
            el("body").hidden = false;
        } catch {
            if (current === generation) clear();
        }
    }
    return { refresh };
})();
