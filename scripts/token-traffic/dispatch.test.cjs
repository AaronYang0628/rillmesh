const { test } = require("node:test");
const assert = require("node:assert/strict");
const { front } = require("./dispatch.cjs");
const { balance } = require("./dispatch.js");
const { projectRelease } = require("./release.cjs");

const ids = ["47", "115", "120"];
const fleet = { revision: "f".repeat(64), nodes: ids.map(id => ({ id, dns: true })) };
const now = 1800000000000;
const map = fn => Object.fromEntries(ids.map(id => [id, fn(id)]));
const row = {
    local: "47", fleet: fleet.revision, at: now, feedAt: now - 5000, mode: "direct", waiting: 1,
    nodes: map(() => ({ ready: 1, weight: 1, inflight: 0, private: "omit" })),
    windows: { 5: { since: now - 300000, queued: 3, rejected: 2, nodes: map(id =>
        ({ requests: id === "120" ? 7 : 0, diverted: 0, backend_503: 1, transport_failures: 2, private: "omit" })) } },
};

test("dispatch balance counts fronts and workers separately and rejects incomplete data", () => {
    const fronts = map(id => front({ ...row, local: id }, fleet, id, now));
    fronts["115"].nodes["120"].inflight = 3;
    const result = balance(ids, fronts, now, 5);
    assert.equal(result.requests, 21);
    assert.equal(result.remote, 14);
    assert.equal(result.rejects, 6);
    assert.deepEqual(result.rows.map(r => [r.entered, r.executed, r.inflight]), [[7,0,0],[7,0,0],[7,21,3]]);
    assert.equal(balance(ids, fronts, now + 35000, 5), null);
    delete fronts["115"].nodes["120"];
    assert.equal(balance(ids, fronts, now, 5), null);
});

test("release receipt requires all known nodes, omits private fields and labels old evidence", () => {
    const raw = { schema: 1, fleet: fleet.revision, at: now, phase: "verified",
        revision: "a".repeat(40), requestId: "private", host: { loaded: 17, prior: 14, at: now, extra: "private" },
        nodes: ids.map(id => ({ id, paired: true, different: ["edge"], result: "verified", pid: "private" })) };
    const result = projectRelease(raw, fleet, now + 86400001);
    assert.equal(JSON.stringify(result).includes("private"), false);
    assert.equal(result.stale, true);
    assert.equal(result.host.prior, 14);
    const audit = { ...raw, at: now + 100, nodes: raw.nodes.map(n => ({ id:n.id, paired:true, different:[] })) };
    const refreshed = projectRelease(raw, fleet, now + 200, audit);
    assert.equal(refreshed.auditAt, audit.at);
    assert.ok(refreshed.nodes.every(n => n.result === "verified" && !n.different.length));
    for (const diff of [{ fleet:"old" }, { revision:"b".repeat(40) }, { at:now - 1 }]) {
        assert.equal(projectRelease(raw, fleet, now + 200, {...audit,...diff}).auditAt, null);
    }
    for (const diff of [{ fleet:"wrong" }, { at:now + 3000 }, { nodes:raw.nodes.slice(1) },
        { nodes:raw.nodes.map(n => ({...n, result:"pending"})) },
        { nodes:raw.nodes.map(n => ({...n, different:["router"]})) }])
        assert.throws(() => projectRelease({...raw, ...diff}, fleet, now));
});

test("scheduler projection binds the front, fleet and registered worker set", () => {
    const result = front(row, fleet, "47", now);
    assert.equal(result.windows[5].nodes["120"].requests, 7);
    assert.equal(JSON.stringify(result).includes("omit"), false);
    for (const bad of [{ local: "115" }, { fleet: "bad" }, { mode: "unknown-mode" }, { at: now - 35001 },
        { waiting: 33 }, { nodes: { ...row.nodes, e04: row.nodes["115"] } },
        { nodes: { ...row.nodes, "120": { ...row.nodes["120"], inflight: -1 } } },
        { windows: { 5: { ...row.windows[5], nodes: {} } } }]) {
        assert.throws(() => front({ ...row, ...bad }, fleet, "47", now));
    }
});
