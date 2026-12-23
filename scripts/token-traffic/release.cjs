"use strict";

const { readFile } = require("node:fs/promises");
const { dnsIds } = require("./fleet.cjs");

// Only a whole-fleet drill produces this projection. Never expose the operator receipt.
function projectRelease(raw, fleet, now = Date.now(), audit = null) {
    const ids = dnsIds(fleet);
    if (raw?.schema !== 1 || raw.fleet !== fleet.revision ||
        typeof raw.revision !== "string" || !/^[a-f0-9]{40}$/.test(raw.revision) ||
        !Number.isSafeInteger(raw.at) || raw.at < 1 || raw.at > now + 2000 ||
        !["distributing", "rehearsed", "verifying", "verified", "review"].includes(raw.phase) ||
        !Array.isArray(raw.nodes) || raw.nodes.length !== ids.length) throw Error("invalid release");
    const newer = audit?.schema === 1 && audit.fleet === raw.fleet && audit.revision === raw.revision &&
        Number.isSafeInteger(audit.at) && audit.at >= raw.at && audit.at <= now + 2000 &&
        Array.isArray(audit.nodes) && audit.nodes.length === ids.length;
    const nodes = ids.map(id => {
        const row = raw.nodes.find(n => n.id === id);
        const version = newer ? audit.nodes.find(n => n.id === id) : row;
        if (!row || typeof version?.paired !== "boolean" || !Array.isArray(version.different) ||
            new Set(version.different).size !== version.different.length ||
            version.different.some(k => !["origin", "edge", "scheduler", "router"].includes(k) ||
                (id === "47" && k === "router")) ||
            !["pending", "checking", "restored", "verified"].includes(row.result) ||
            (raw.phase === "verified" && row.result !== "verified") ||
            (raw.phase === "rehearsed" && row.result !== "restored")) throw Error("invalid node");
        return { id, paired: version.paired, different: version.different, result: row.result };
    });
    const host = raw.host;
    const validHost = host && [host.loaded, host.prior].every(k => Number.isInteger(k) && k >= 0 && k <= 64)
        && host.loaded >= host.prior && Number.isSafeInteger(host.at) && host.at > 0 && host.at <= raw.at;
    return { status: "ok", fleet: fleet.revision, revision: raw.revision.slice(0, 8), at: raw.at,
        host: validHost ? { loaded: host.loaded, prior: host.prior, at: host.at } : null,
        phase: raw.phase, stale: now - raw.at > 86400000, auditAt: newer ? audit.at : null, nodes };
}

async function release(fleet) {
    try {
        const raw = await readFile("/run/uptime-traffic/rillmesh-release.json");
        if (raw.length > 16384) throw Error();
        const audit = await readFile("/run/uptime-traffic/rillmesh-versions.json").catch(() => null);
        return projectRelease(JSON.parse(raw), fleet, Date.now(), audit?.length <= 16384 ? JSON.parse(audit) : null);
    } catch {
        return { status: "unavailable" };
    }
}

module.exports = { release, projectRelease };
