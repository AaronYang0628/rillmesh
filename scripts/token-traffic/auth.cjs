"use strict";

const { createHash, randomBytes, timingSafeEqual } = require("node:crypto");
const { readFileSync } = require("node:fs");
const { nodeRoute } = require("./fleet.cjs");

const origin = "https://rillmesh.gateway.invalid";
const cookie = "__Host-rillmesh";
const attributes = "Path=/; Secure; HttpOnly; SameSite=Strict";
const ttl = 24 * 60 * 60;
const login = readFileSync(__dirname + "/login.html", "utf8");
const loginCSS = readFileSync(__dirname + "/login.css");

function loginPage(res, status = 200, message = "") {
    res.writeHead(status, { "Content-Type": "text/html; charset=utf-8" })
        .end(login.replace("<!--message-->", message));
    return false;
}

// The Secret contains a generated, high-entropy password. Compare fixed-size
// values and never keep submitted credentials in session state.
function digest(username, password) {
    return createHash("sha256").update(JSON.stringify([username, password])).digest();
}

function guard(username = process.env.RILLMESH_USERNAME, password = process.env.RILLMESH_PASSWORD) {
    if (!username || username.length > 64 || !password || password.length < 24 || password.length > 128 ||
        username.trim() !== username || password.trim() !== password) {
        throw Error("missing or invalid rillmesh-auth Secret");
    }
    const expected = digest(username, password);
    const sessions = new Map();
    let attempts = [];
    return async (req, res, route) => {
        const { method, headers } = req;
        const read = method === "GET" || method === "HEAD";
        const page = route === "/traffic/" || route === "/traffic/lab/";
        const destination = route === "/traffic/lab/" ? "/lab/" : "/";
        const stop = (status, extra = {}) => {
            res.writeHead(status, extra).end();
            return false;
        };
        if (read && route === "/traffic/login.css") {
            res.writeHead(200, { "Content-Type": "text/css; charset=utf-8" }).end(loginCSS);
            return false;
        }
        const now = Date.now();
        for (const [key, until] of sessions) if (until <= now) sessions.delete(key);
        const pair = (headers.cookie || "").split(/;\s*/).find(part => part.startsWith(cookie + "="));
        const id = pair?.slice(cookie.length + 1);
        if (method === "POST" && (page || route === "/traffic/logout")) {
            if (headers.origin !== origin) return stop(403);
            if (route === "/traffic/logout") {
                sessions.delete(id);
                return stop(303, { Location: "/", "Set-Cookie": `${cookie}=; ${attributes}; Max-Age=0` });
            }
            if (headers["content-type"] !== "application/x-www-form-urlencoded") return stop(415);
            if (Number(headers["content-length"]) > 2048) return stop(413);
            let body = "";
            for await (const chunk of req) {
                body += chunk;
                if (body.length > 2048) return stop(413);
            }
            const at = Date.now();
            attempts = attempts.filter(time => at - time < 60000);
            if (attempts.length >= 30) {
                res.setHeader("Retry-After", "60");
                return loginPage(res, 429, "尝试次数过多，请稍后重试。");
            }
            const fields = new URLSearchParams(body);
            if (fields.size !== 2 || !timingSafeEqual(expected, digest(fields.get("username"), fields.get("password")))) {
                attempts.push(at);
                return loginPage(res, 401, "账号或密码不正确。");
            }
            sessions.delete(id);
            if (sessions.size >= 256) return stop(503);
            const key = randomBytes(32).toString("hex");
            sessions.set(key, at + ttl * 1000);
            return stop(303, { Location: destination, "Set-Cookie": `${cookie}=${key}; ${attributes}; Max-Age=${ttl}` });
        }
        if (!sessions.has(id)) return read && page ? loginPage(res) : stop(401);
        // Only the independent administrator can establish a session. All
        // control writes still require an explicit same-origin API request.
        if (!read) {
            const write = ["/traffic/limit", "/traffic/wrq-limit", "/traffic/rollout", "/traffic/members",
                "/traffic/auto-dns", "/traffic/preview", "/traffic/apply"].includes(route) || nodeRoute.exec(route)?.[3] === "limit";
            if (method !== "POST" || !write) return stop(405, { Allow: "GET, HEAD" });
            if (headers.origin !== origin || headers["x-traffic-control"] !== "1") return stop(403);
        }
        req.trafficAdmin = true;
        return true;
    };
}

module.exports = { guard };
