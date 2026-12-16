// Famulus Publishing — check in the reader's browser that this page is the archived, certified page.
// The publisher's stamp puts this script into the page before certification, so it is part of the certified bytes.
// It reads record.json beside the page (written by `fp site`: the Zenodo record and where the certificate's manifest
// lies on Zenodo), hashes this page with WebCrypto, fetches the certificate's manifest from Zenodo itself (CORS *),
// and compares: the page's sha256 must be the one the manifest records. It then asks Zenodo whether a newer version
// exists. It only reports; it never changes the text, and it loads nothing that counts (the VG Wort mark is in the page).
(function () {
  var base = location.pathname.replace(/[^/]*$/, "");
  function note(text, ok) {
    var p = document.createElement("p");
    p.className = "famulus-verify";
    p.setAttribute("style", "max-width:46rem;margin:.6rem auto;padding:0 16px;font:13px/1.5 -apple-system,sans-serif;color:" +
      (ok ? "#002147" : "#8a1c1c"));
    p.textContent = text;
    document.body.appendChild(p);
  }
  function hex(buf) {
    return Array.prototype.map.call(new Uint8Array(buf), function (b) { return ("0" + b.toString(16)).slice(-2); }).join("");
  }
  fetch(base + "record.json").then(function (r) { return r.ok ? r.json() : null; }).then(function (rec) {
    if (!rec || !rec.manifest_url) return;     // an index page: nothing to check
    return Promise.all([
      fetch(base + "index.html", { cache: "no-store" }).then(function (r) { return r.arrayBuffer(); })
        .then(function (buf) { return crypto.subtle.digest("SHA-256", buf); }).then(hex),
      fetch(rec.manifest_url, { headers: { Accept: "*/*" } }).then(function (r) { return r.ok ? r.json() : null; })
    ]).then(function (x) {
      var mine = x[0], man = x[1];
      if (!man || !man.files) { note("The certificate's manifest could not be read from Zenodo; this page was not checked.", false); return; }
      var ok = mine === man.files[rec.page_in_manifest];
      note(ok ? "This page is byte for byte the page certified in the manifest archived on Zenodo (doi:" + rec.doi + ")."
              : "This page differs from the page certified in the manifest on Zenodo (doi:" + rec.doi + ").", ok);
      return fetch("https://zenodo.org/api/records/" + rec.zenodo + "/versions/latest", { headers: { Accept: "application/json" } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (latest) {
          if (latest && String(latest.id) !== String(rec.zenodo)) {
            note("A newer version of this issue exists: https://doi.org/" + latest.doi, false);
          }
        });
    });
  }).catch(function () { note("The check could not run; this page was not checked.", false); });
})();
