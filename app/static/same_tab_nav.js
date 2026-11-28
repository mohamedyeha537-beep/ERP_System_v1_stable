/**
 * روابط العمل/الاختصارات تفتح في نفس التبويب.
 * يستثنى: خارجي، طباعة/إيصال، أو data-new-tab="1".
 * Ctrl/Cmd/Shift+click أو النقر بالوسط يبقى تبويباً جديداً عمداً.
 */
(function () {
  "use strict";
  var KEEP_BLANK = /receipt|print|voucher|pdf|autoprint|popup=1/i;
  var FORCE_SAME =
    "a.qlink, a.admin-sidebar-link, .quick-grid a[href], .ql-bar a[href], .admin-sidebar a[href], .header-nav a[href]";

  function isExternal(href) {
    if (!href) return false;
    if (href.charAt(0) === "/" || href.charAt(0) === "#" || href.indexOf("javascript:") === 0) {
      return false;
    }
    try {
      return new URL(href, location.href).origin !== location.origin;
    } catch (e) {
      return false;
    }
  }

  function shouldKeepBlank(a) {
    if (!a) return true;
    if (a.getAttribute("data-new-tab") === "1") return true;
    var href = a.getAttribute("href") || "";
    if (isExternal(href)) return true;
    if (KEEP_BLANK.test(href)) return true;
    return false;
  }

  function stripNavBlanks(root) {
    (root || document).querySelectorAll('a[href][target="_blank"]').forEach(function (a) {
      if (shouldKeepBlank(a)) return;
      a.removeAttribute("target");
    });
  }

  function navigateSameTab(e) {
    if (e.defaultPrevented || e.button !== 0) return;
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    var a = e.target && e.target.closest && e.target.closest("a[href]");
    if (!a) return;
    if (shouldKeepBlank(a)) return;
    var force = a.matches(FORCE_SAME);
    if (a.getAttribute("target") === "_blank" || force) {
      e.preventDefault();
      e.stopPropagation();
      a.removeAttribute("target");
      window.location.assign(a.href);
    }
  }

  stripNavBlanks();
  document.addEventListener("DOMContentLoaded", function () {
    stripNavBlanks();
  });
  document.addEventListener("click", navigateSameTab, true);
})();
