/* fr-route.js — the static rerouter of fr: addresses (famulus_reference.static_routes writes routes.json).
 *
 * A static server answers /fr/<address> with its 404 page; this script reads the address from the path, looks it
 * up in routes.json and replaces the location with the reader of the object, as the resolver's ?open does:
 *   <collection>/<document>[/<page>[/<segment>]]  -> edition viewer (?p=, &el= for a paragraph, &fig= for a figure)
 *   publishing[/...]                              -> the house's reading edition or its catalogue entry
 *   a namespace in `delegate`                     -> the rerouter of the site that holds it (e.g. publishing)
 *   anything else                                 -> the live resolver, when one is public; otherwise a named gap.
 * route(address, table) is pure and exported for tests (node). */
(function (root) {
  "use strict";

  function route(address, t) {
    var a = String(address || "").replace(/^\/+|\/+$/g, "").replace(/^fr:/, "");
    a = a.split("?")[0].split("#")[0];
    var view = "";
    var at = a.indexOf("~"); if (at >= 0) { view = a.slice(at + 1); a = a.slice(0, at); }
    a = a.replace(/@[^/]*$/, "").replace(/\/+$/, "");
    if (!a) return { gap: "no address" };
    var parts = a.split("/");
    var ns = parts[0];
    if (ns === "publishing" && t.publishing) {
      var key = parts.join("/");
      var hit = t.publishing[key];
      if (hit) return { url: hit };
    }
    var del = (t.delegate || {})[ns];
    if (del) return { url: del.replace(/\/+$/, "") + "/" + a + (view ? "~" + view : "") };
    var docs = (t.documents || {})[ns];
    if (docs && parts.length >= 2) {
      var d = docs[parts[1]];
      if (!d) return live(a, view, t, "the document " + ns + "/" + parts[1] + " is not served by an edition viewer");
      var url = d[0];
      if (parts.length === 2) return { url: url };
      if (!/^\d{1,6}$/.test(parts[2])) return live(a, view, t, "not a page index: " + parts[2]);
      var pidx = parseInt(parts[2], 10);
      if (d[2] != null && pidx > d[2]) return { gap: "fr:" + a + ": the document has " + d[2] + " pages" };
      var page = pidx + d[1];
      url += (url.indexOf("?") >= 0 ? "&" : "?") + "p=" + page;
      var seg = parts[3];
      if (!seg) return { url: url };
      var S = t.segments || {};
      if (new RegExp(S.paragraph).test(seg)) return { url: url + "&el=" + seg };
      if (new RegExp(S.figure).test(seg)) return { url: url + "&fig=" + seg };
      if (new RegExp(S.sentence).test(seg)) {
        var l = live(a, view, t, null);
        return l.url ? l : { url: url, gap: "the paragraph carrying this sentence needs the page text; the link opens its page" };
      }
      return { url: url };
    }
    return live(a, view, t, "no static reader for " + ns + "; the live resolver is not public");
  }

  function live(a, view, t, gap) {
    if (t.resolver) return { url: t.resolver.replace(/\/+$/, "") + "/fr/" + a + (view ? "~" + view : "") + "?open" };
    return { gap: gap || "no static reader" };
  }

  function go() {
    var m = location.pathname.match(/^\/fr\/(.+)$/);
    if (!m) return;
    var el = document.getElementById("fr-route");
    fetch("/fr/routes.json", { cache: "no-cache" }).then(function (r) { return r.json(); }).then(function (t) {
      var addr = decodeURIComponent(m[1]);
      var r = route(addr, t);
      if (r.url && !r.gap) { location.replace(r.url); return; }
      var head = document.getElementById("fr-head");
      if (head && !r.url) head.textContent = "This fr: address does not open here";
      if (el) el.textContent = "fr:" + addr + " — " + (r.gap || "") + (r.url ? " " : "");
      if (r.url) { location.replace(r.url); }
    }).catch(function () { if (el) el.textContent = "The address table could not be read."; });
  }

  if (typeof module !== "undefined" && module.exports) module.exports = { route: route };
  else if (root && root.document) go();
})(this);
