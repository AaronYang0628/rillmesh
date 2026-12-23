// Offline login navigation. Pin the ephemeral certificate and map both names
// to a loopback server. No real credentials, Kuma, cluster or cloud access.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { createServer } = require("node:https");
const { readFileSync, mkdtempSync, rmSync } = require("node:fs");
const { join } = require("node:path");
const { tmpdir } = require("node:os");
const { execFileSync, execFile } = require("node:child_process");
const { promisify } = require("node:util");
const { X509Certificate, createHash } = require("node:crypto");
const { guard } = require("../scripts/token-traffic/auth.cjs");
const { handler, assets } = require("../scripts/token-traffic/observer.cjs");

test("Chrome: standalone entry → mock Kuma → single-use form → dashboard", {
    skip: !process.env.CHROMIUM,
}, async t => {
    const tmp = mkdtempSync(join(tmpdir(), "mesh-login-"));
    t.after(() => rmSync(tmp, { recursive: true, force: true }));
    execFileSync("openssl", ["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
        "-subj", "/CN=*.72602.space", "-keyout", "fixture.key", "-out", "fixture.crt"],
    { cwd: tmp, stdio: "ignore" });
    const cert = readFileSync(join(tmp, "fixture.crt"));
    const publicKey = new X509Certificate(cert).publicKey.export({ type: "spki", format: "der" });
    const pin = createHash("sha256").update(publicKey).digest("base64");
    const app = handler(assets(), guard(token => token === "fake.user.fixture", () => false), async () => null);
    const seen = [];
    const server = createServer({ key: readFileSync(join(tmp, "fixture.key")), cert }, (req, res) => {
        const path = req.url.split("?")[0];
        res.on("finish", () => seen.push(`${req.method} ${path} ${res.statusCode}`));
        if (path === "/dashboard" && req.headers.host === "uptime.72602.space") {
            res.writeHead(200, { "Content-Type": "text/html" });
            res.end(`<script>fetch('/traffic/session',{method:'POST',headers:{'X-Traffic-Session':'1',
                Authorization:'Bearer fake.user.fixture'}}).then(()=>location.replace('/traffic/'))</script>`);
        } else if (path === "/dns.json") res.writeHead(503).end();
        else if (path === "/rollout" || path === "/auto-dns") res.writeHead(403).end();
        else app(req, res);
    });
    await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
    t.after(() => server.close());
    const local = `127.0.0.1:${server.address().port}`;
    const { stdout } = await promisify(execFile)(process.env.CHROMIUM, [
        "--headless", "--no-first-run", "--no-proxy-server", "--disable-background-networking",
        "--disable-gpu", `--ignore-certificate-errors-spki-list=${pin}`,
        `--host-resolver-rules=MAP rillmesh.72602.space ${local}, MAP uptime.72602.space ${local}, MAP * ~NOTFOUND`,
        "--virtual-time-budget=4000", "--dump-dom", "https://rillmesh.72602.space/",
    ], { timeout: 20000, maxBuffer: 2000000 });
    assert.ok(seen.includes("POST /handoff 303"), seen.slice(0, 10).join(", "));
    assert.ok(stdout.includes('id="pages"'));
    assert.ok(seen.includes("GET /release.js 200"));
});
