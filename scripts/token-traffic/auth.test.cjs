const { test } = require("node:test");
const assert = require("node:assert/strict");
const { guard } = require("./auth.cjs");
const { assets, handler } = require("./observer.cjs");

const host = "rillmesh.gateway.invalid";
const origin = "https://" + host;
const form = { origin, "content-type": "application/x-www-form-urlencoded" };
const password = "test-only-generated-secret-for-offline-tests";
const body = new URLSearchParams({ username: "admin", password }).toString();
const files = assets();

function app() {
    const serve = handler(files, guard("admin", password), async () => null);
    return async (url, method = "GET", headers = {}, content = "") => {
        const res = {
            headers: {},
            setHeader(k, v) { this.headers[k] = v; },
            writeHead(status, h) { this.status = status; Object.assign(this.headers, h); return this; },
            end(body) { this.body = body; },
        };
        await serve({ url, method, headers: { host, ...headers }, async *[Symbol.asyncIterator]() { yield content; } }, res);
        return res;
    };
}

async function login(request, path = "/", headers = {}) {
    const result = await request(path, "POST", { ...form, ...headers }, body);
    assert.equal(result.status, 303);
    assert.equal(result.headers.Location, path);
    const header = result.headers["Set-Cookie"];
    for (const attribute of ["__Host-rillmesh=", "HttpOnly", "Secure", "SameSite=Strict", "Path=/", "Max-Age=86400"]) {
        assert.ok(header.includes(attribute));
    }
    assert.ok(!header.includes("Domain=") && !header.includes(password));
    return { cookie: header.split(";")[0] };
}

test("root and lab present only the local login form; APIs and application files stay private", async () => {
    const request = app();
    for (const url of ["/", "/lab/"]) {
        const res = await request(url);
        assert.equal(res.status, 200);
        assert.match(res.body, /autocomplete="current-password"/);
        assert.doesNotMatch(res.body, /uptime\.|id="pages"/);
        assert.equal(res.headers.Location, undefined);
        assert.equal(res.headers["Cache-Control"], "no-store");
    }
    assert.equal((await request("/login.css")).status, 200);
    for (const url of [...files.keys()].map(k => k.slice(8)).filter(x => !x.endsWith("/"))
        .concat("/dns.json", "/dispatch.json", "/release.json", "/load.json", "/incidents.json", "/control", "/members")) {
        for (const method of ["GET", "HEAD"]) {
            const res = await request(url + "?test=1", method, { cookie: "__Host-uptime-traffic=unknown" });
            assert.equal(res.status, 401, url);
            assert.equal(res.body, undefined);
        }
    }
});

test("only old bookmarks redirect; Kuma host cannot establish a session or read data", async () => {
    const request = app();
    const old = { host: "uptime.gateway.invalid", ...await login(request) };
    for (const path of ["/", "/lab/"]) {
        const res = await request("/traffic" + path + "?next=https://example.org", "GET", old);
        assert.equal(res.status, 302);
        assert.equal(res.headers.Location, origin + path);
    }
    assert.equal((await request("/traffic/session", "POST", old)).status, 404);
    assert.equal((await request("/traffic/dns.json", "GET", old)).status, 404);
    assert.equal((await request("/handoff", "POST", form)).status, 401);
    assert.equal((await request("/", "GET", { host: "elsewhere.invalid" })).status, 421);
});

test("invalid Secret, foreign login, oversized body and incorrect credentials fail closed", async () => {
    assert.throws(() => guard("", password));
    assert.throws(() => guard("admin", "short"));
    const request = app();
    for (const from of ["", "null", "https://uptime.gateway.invalid"]) {
        assert.equal((await request("/", "POST", { ...form, origin: from }, body)).status, 403);
    }
    assert.equal((await request("/", "POST", { origin }, body)).status, 415);
    assert.equal((await request("/", "POST", form, "x".repeat(2049))).status, 413);
    for (const input of [body + "x", body.replace("admin", "other"), body + "&username=admin", ""]) {
        const res = await request("/", "POST", form, input);
        assert.equal(res.status, 401);
        assert.equal(res.headers["Set-Cookie"], undefined);
        assert.ok(!res.body.includes(password));
    }
});

test("login failures are rate limited across both pages and recover after a minute", async t => {
    t.mock.timers.enable({ apis: ["Date"], now: 100000 });
    const request = app();
    for (let i = 0; i < 30; i++) assert.equal((await request("/", "POST", form, "")).status, 401);
    assert.equal((await request("/lab/", "POST", form, body)).status, 429);
    t.mock.timers.tick(61000);
    await login(request);
});

test("control writes require the administrator session, exact origin and control header", async () => {
    const request = app();
    const auth = await login(request);
    const control = { ...auth, origin, "x-traffic-control": "1" };
    for (const path of ["/limit", "/wrq-limit", "/rollout", "/members", "/auto-dns", "/preview", "/apply",
        `/nodes/${"a".repeat(64)}/e04/limit`]) {
        assert.equal((await request(path, "POST")).status, 401);
        assert.equal((await request(path, "POST", { ...auth, origin })).status, 403);
        assert.equal((await request(path, "POST", { ...control, origin: "https://uptime.gateway.invalid" })).status, 403);
    }
    assert.equal((await request("/apply", "POST", control)).status, 423);
    assert.equal((await request("/release.json", "POST", control)).status, 405);
    assert.equal((await request("/primary-mode", "POST", control)).status, 405);
});

test("session rotates, expires, and can be explicitly revoked only from the console", async t => {
    t.mock.timers.enable({ apis: ["Date"], now: 100000 });
    const request = app();
    const first = await login(request, "/lab/");
    const auth = await login(request, "/", first);
    assert.notEqual(first.cookie, auth.cookie);
    assert.equal((await request("/release.json", "GET", first)).status, 401);
    for (const file of files.keys()) assert.equal((await request(file.slice(8), "GET", auth)).status, 200);
    assert.equal((await request("/logout", "POST", auth)).status, 403);
    assert.equal((await request("/release.json", "GET", auth)).status, 200);
    const logout = await request("/logout", "POST", { ...auth, origin });
    assert.equal(logout.status, 303);
    assert.match(logout.headers["Set-Cookie"], /Max-Age=0/);
    assert.equal((await request("/release.json", "GET", auth)).status, 401);
    const next = await login(request);
    t.mock.timers.tick(86400000);
    assert.equal((await request("/release.json", "GET", next)).status, 401);
});
