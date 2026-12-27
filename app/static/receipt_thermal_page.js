/**
 * طباعة حرارية: ارتفاع صفحة ويندوز يتبع محتوى الإيصال.
 * العرض يبقى 80/58مم حتى لا تُزاح الفاتورة ولا تُقص.
 */
(function (global) {
  "use strict";

  var STYLE_ID = "receipt-thermal-page-size";
  var PX_PER_MM = 96 / 25.4;
  var EXTRA_MM = 8;
  var MIN_MM = 40;

  function pageEl() {
    return (
      document.querySelector(".receipt-page.paper-80mm, .receipt-page.paper-58mm") ||
      document.querySelector(".receipt-page") ||
      document.querySelector(".ticket-page") ||
      document.querySelector(".page")
    );
  }

  function thermalWidthMm() {
    var page = pageEl();
    if (page && page.classList.contains("paper-58mm")) return 58;
    if (document.body && document.body.classList.contains("paper-58mm")) return 58;
    if (page && page.classList.contains("paper-80mm")) return 80;
    if (document.body && document.body.classList.contains("paper-80mm")) return 80;
    if (document.querySelector(".ticket-page") || document.querySelector(".page")) {
      return 80;
    }
    return 0;
  }

  function contentRoot() {
    return (
      document.getElementById("receipt-capture-root") ||
      document.querySelector(".receipt-capture-root") ||
      pageEl()
    );
  }

  function contentHeightPx() {
    var root = contentRoot();
    if (!root) return 0;
    var rect = root.getBoundingClientRect();
    return Math.max(
      root.scrollHeight || 0,
      root.offsetHeight || 0,
      Math.ceil(rect.height || 0)
    );
  }

  function applyThermalPageSize() {
    var width = thermalWidthMm();
    if (!width) return null;
    var px = contentHeightPx();
    if (!px) return null;
    var heightMm = Math.max(MIN_MM, Math.ceil(px / PX_PER_MM) + EXTRA_MM);
    var css =
      "@page { size: " + width + "mm " + heightMm + "mm; margin: 0; }";
    var style = document.getElementById(STYLE_ID);
    if (!style) {
      style = document.createElement("style");
      style.id = STYLE_ID;
      document.head.appendChild(style);
    }
    style.textContent = css;
    return { widthMm: width, heightMm: heightMm };
  }

  function scheduleApply() {
    applyThermalPageSize();
    global.setTimeout(applyThermalPageSize, 50);
    global.setTimeout(applyThermalPageSize, 300);
  }

  global.applyThermalPageSize = applyThermalPageSize;

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", scheduleApply);
  } else {
    scheduleApply();
  }
  global.addEventListener("load", scheduleApply);
  global.addEventListener("beforeprint", applyThermalPageSize);
})(window);
