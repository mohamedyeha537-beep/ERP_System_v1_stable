/**
 * طباعة أمر التجهيز / الفاتورة من نقطة البيع.
 * المسار المباشر: POST silent-print (نص ESC/POS عبر الوكيل) — بدون iframe/html2canvas.
 */
(function (global) {
  "use strict";

  function toast(msg, tone) {
    var el = document.createElement("div");
    el.setAttribute("role", "status");
    var bg = tone === "ok" ? "#ecfdf5" : "#fef2f2";
    var border = tone === "ok" ? "#86efac" : "#fecaca";
    var color = tone === "ok" ? "#166534" : "#991b1b";
    el.style.cssText =
      "position:fixed;bottom:1rem;left:50%;transform:translateX(-50%);z-index:10050;" +
      "max-width:92vw;padding:0.65rem 1rem;border-radius:10px;font-size:0.88rem;" +
      "box-shadow:0 8px 24px rgba(0,0,0,0.15);background:" +
      bg +
      ";border:1px solid " +
      border +
      ";color:" +
      color;
    el.textContent = msg;
    document.body.appendChild(el);
    setTimeout(function () {
      el.remove();
    }, tone === "ok" ? 5000 : 9000);
  }

  function financialDocQuery(docKind) {
    if (docKind === "invoice" || docKind === "final") return "doc=invoice";
    if (docKind === "receipt" || docKind === "rcp") return "doc=receipt";
    return "";
  }

  function silentPrintUrl(saleId, docKind) {
    var kind = docKind || "prebill";
    if (kind === "prebill" || kind === "kitchen") {
      return "/pos/prebill/" + encodeURIComponent(String(saleId)) + "/silent-print";
    }
    return "/pos/receipt/" + encodeURIComponent(String(saleId)) + "/silent-print";
  }

  function csrfHeaders() {
    var headers = {
      Accept: "application/json",
      "Content-Type": "application/json",
    };
    var meta = document.querySelector('meta[name="csrf-token"]');
    var token = meta ? (meta.getAttribute("content") || "").trim() : "";
    if (!token) {
      var inp = document.querySelector('input[name="csrf_token"]');
      token = inp ? String(inp.value || "").trim() : "";
    }
    if (token) headers["X-CSRF-Token"] = token;
    return headers;
  }

  function previewPath(saleId, autoprint, docKind) {
    var ap = autoprint !== false ? "1" : "0";
    var kind = docKind || "prebill";
    if (kind === "prebill" || kind === "kitchen") {
      return (
        "/pos/prebill/" +
        encodeURIComponent(String(saleId)) +
        "?autoprint=" +
        ap
      );
    }
    var q = financialDocQuery(kind);
    return (
      "/pos/receipt/" +
      encodeURIComponent(String(saleId)) +
      "?autoprint=" +
      ap +
      (q ? "&" + q : "")
    );
  }

  global.posReceiptPrint = async function (saleId, autoprint, docKind) {
    if (!saleId) return false;
    var kind = docKind || "prebill";
    toast("جاري تجهيز الطباعة…", "ok");
    try {
      var res = await fetch(silentPrintUrl(saleId, kind), {
        method: "POST",
        headers: csrfHeaders(),
        credentials: "same-origin",
        body: JSON.stringify({}),
      });
      var data = {};
      try {
        data = await res.json();
      } catch (e) {
        data = {};
      }
      if (res.ok && data.ok) {
        toast("تم إرسال الطباعة للطابعة", "ok");
        return true;
      }
      var err =
        (data && data.error) ||
        ("تعذّرت الطباعة" + (res.status ? " (" + res.status + ")" : ""));
      toast(err, "err");
      return false;
    } catch (e) {
      toast((e && e.message) || "تعذّرت الطباعة — تحقق من السيرفر ووكيل الطباعة", "err");
      return false;
    }
  };

  global.posReceiptPreview = function (saleId, docKind) {
    if (!saleId) return;
    var kind = docKind || "prebill";
    window.open(
      previewPath(saleId, false, kind),
      "pos_receipt_preview_" + saleId,
      "noopener,width=480,height=720"
    );
  };

  global.posReceiptWhatsApp = async function (saleId, phone) {
    if (!saleId) return false;
    phone = (phone || "").trim();
    if (!phone) {
      toast("أدخل رقم واتساب أولاً", "err");
      return false;
    }
    toast("جاري إرسال الفاتورة على واتساب…", "ok");
    try {
      var res = await fetch(
        "/pos/receipt/" + encodeURIComponent(String(saleId)) + "/send-whatsapp",
        {
          method: "POST",
          headers: csrfHeaders(),
          credentials: "same-origin",
          body: JSON.stringify({ phone: phone }),
        }
      );
      var data = {};
      try {
        data = await res.json();
      } catch (e) {
        data = {};
      }
      if (!res.ok || !data.ok) {
        toast((data && data.error) || "تعذّر الإرسال على واتساب", "err");
        return false;
      }
      toast("تم الإرسال على واتساب" + (data.phone ? " → " + data.phone : ""), "ok");
      return true;
    } catch (e) {
      toast((e && e.message) || "تعذّر الإرسال على واتساب", "err");
      return false;
    }
  };
})(window);
