"use strict";

// A plain shortcut only. Never read or transfer Kuma credentials.
(() => {
    if (location.origin !== "https://uptime.gateway.invalid") return;
    const link = document.createElement("a");
    link.href = "https://rillmesh.gateway.invalid/";
    link.textContent = "RillMesh";
    link.className = "btn btn-normal mx-2";
    function update() {
        const header = document.querySelector("header");
        if (header && !header.contains(link)) header.insertBefore(link, header.querySelector("ul.nav"));
    }
    new MutationObserver(update).observe(document.body, { subtree: true, childList: true });
    update();
})();
