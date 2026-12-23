"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { spawnSync } = require("node:child_process");
const { status } = require("../rillmesh");

test("stale or missing front data cannot be interpreted as zero inflight", () => {
    const fleet = { revision: "current", nodes: ["47", "115", "120"].map(id => ({ id, dns: true })) };
    const now = 100000;
    const nodes = Object.fromEntries(fleet.nodes.map(({ id }) => [id, { ready: 1, weight: 1, inflight: 0 }]));
    const row = { mode: "slb", nodes, at: now, feedAt: now };
    const matrix = { fleet: "current", fronts: { "47": row, "115": { ...row, feedAt: now - 35001 } } };
    const report = status(fleet, { fleet: "old", weights: { "47": 100 } }, matrix, now);
    assert.equal(report.status, "partial");
    assert.equal(report.nodes[0].dnsPercent, null);
    assert.equal(report.nodes[0].workers["115"].inflight, 0);
    assert.equal(report.nodes[1].workers, null);
    assert.equal(report.nodes[2].workers, null);
    assert.deepEqual(report.issues.map(i => i.code), ["DNS_UNAVAILABLE", "STALE_FEED", "FRONT_UNAVAILABLE"]);
});

test("JSON errors are machine readable and never echo unexpected arguments", () => {
    const ret = spawnSync(process.execPath, [require.resolve("../rillmesh"), "status", "--json", "unexpected"], { encoding: "utf8" });
    assert.equal(ret.status, 2);
    assert.deepEqual(JSON.parse(ret.stdout), { schemaVersion: 1, status: "error", code: "INVALID_ARGUMENTS" });
    assert.equal(ret.stderr, "");
});
